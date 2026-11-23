"""Credit Agent: partner financial statements (PDF) -> the credit team's
Financial template, with every number taken from the document by code.

The model never writes a number. Code finds every amount printed in the
statements, repairs OCR digit splits ("5 4,92,624" -> 54,92,624) and groups the
amounts into rows (one printed line item each). The model only classifies each
row of the Balance Sheet / P&L page into a template bucket (a JSON schema
limits it to row ids that exist and to the bucket names), and splits
borrowings / cost of goods sold from the notes. Code then copies the printed
amounts, picks the year column from the column headers, converts the unit,
applies the credit team's mapping rules, merges the files per company and
checks everything against the totals printed in the document. Nothing is shown
as verified unless one of those code checks passed.
"""
from __future__ import annotations

import io
import itertools
import json
import logging
import os
import re
import threading
import time
from collections import Counter, defaultdict

from services import request_log

logger = logging.getLogger("apex.credit")

# ── Amounts: OCR repair + tagging ────────────────────────────────────────────
# OCR of scanned statements inserts spaces inside numbers: "2 ,11,91,609",
# "11, 15,745.03", "174 .34", "1,6 0,000.00", and "5 4,92,624" (= 54,92,624).
_FIX_SPACE_BEFORE_COMMA = re.compile(r"(?<=\d) +(?=,\d)")
_FIX_SPACE_AFTER_COMMA  = re.compile(r"(?<=\d,) +(?=\d{2,3}(?:[,.]\d|\b))")
_FIX_SPACE_BEFORE_POINT = re.compile(r"(?<=\d) +(?=\.\d{2}\b)")
_FIX_BROKEN_GROUP       = re.compile(r"(?<=,\d) +(?=\d)")            # "1,6 0,000.00"
_INDIAN  = re.compile(r"^\d{1,2}(?:,\d{2})*,\d{3}$")
_WESTERN = re.compile(r"^\d{1,3}(?:,\d{3})+$")
# optional lone leading digit (an OCR split or a note number), then the amount
# a bare whole-rupee amount ('| 20007326') counts only as the whole cell of an OCR table row (Tally exports
# OCR'd without thousand separators, 2026-10-21); never a year
_TOKEN = re.compile(
    r"(?<![\w.,/])(?P<pre>\d )?(?P<num>\d[\d,]*,\d{2,3}(?:\.\d{1,3})?|\d+\.\d{2,3}"
    r"|(?:(?<=\| )|(?<=\|)|(?<=\| -)|(?<=\|-))(?!(?:19|20)\d{2}\s*(?:\||$))\d{3,13}(?=\s*(?:\||$)))(?![\d,]|\.\d|%|/)")
_NIL = re.compile(r"(?:(?<=\s)|(?<=\|)|^)[-–—](?=\s|\||$)")
_PAGE_MARK = re.compile(r"^\[Page (\d+)/(\d+)\]\s*$", re.M)


def repair_line(line: str) -> str:
    for rx in (_FIX_SPACE_BEFORE_COMMA, _FIX_BROKEN_GROUP, _FIX_SPACE_AFTER_COMMA, _FIX_SPACE_BEFORE_POINT):
        line = rx.sub("", line)
    line = re.sub(r"[ \t]*\|[ \t]*", " | ", line).strip() if "|" in line else line   # '  |  ' (PaddleOCR) -> ' | '
    return _FIX_POINT_FOR_COMMA.sub(r"\1,", line)


# two whole-rupee amounts the OCR glued together: '3,68,16,23467,18,528' = 3,68,16,234 | 67,18,528
_GLUED_INDIAN = re.compile(r"(?<![\d.,])\d{1,2}(?:,\d{2})*,\d{4,5}(?:,\d{2})*,\d{3}(?![\d,]|\.\d)")


def _split_glued_indian(t: str):
    groups = t.split(",")
    for i, g in enumerate(groups):
        if 4 <= len(g) <= 5:
            left, right = ",".join(groups[:i] + [g[:3]]), ",".join([g[3:]] + groups[i + 1:])
            if _INDIAN.match(left) and _INDIAN.match(right):
                return left, right
    return None


def unglue_lines(page: str) -> str:
    """A line whose every amount is two glued amounts (two partners' capital printed one above the
    other, read as one line) becomes two lines: the first amounts, then the second ones."""
    out = []
    for line in page.split("\n"):
        found = list(_GLUED_INDIAN.finditer(line))
        pairs = [_split_glued_indian(m.group(0)) for m in found]
        others = _TOKEN.findall(_GLUED_INDIAN.sub("", line))
        if found and all(pairs) and not others:
            first, cursor = [], 0
            for m, (a, _) in zip(found, pairs):
                first.append(line[cursor:m.start()] + a)
                cursor = m.end()
            out += ["".join(first) + line[cursor:], "(second line of the above) | " + " | ".join(b for _, b in pairs)]
        else:
            out.append(line)
    return "\n".join(out)


# OCR reading an Indian grouping comma as a point: '8.98,91,841.36' -> '8,98,91,841.36'
_FIX_POINT_FOR_COMMA = re.compile(r"(?<![\d.,])(\d{1,2})\.(?=\d{2},(?:\d{2},)*\d{3}(?:\.\d{1,2})?(?![\d,]))")


def _grouping_ok(intpart: str) -> bool:
    return "," not in intpart or bool(_INDIAN.match(intpart) or _WESTERN.match(intpart))


def _to_float(s: str) -> float:
    return float(s.replace(",", ""))


class Amount:
    __slots__ = ("id", "page", "line_no", "pos", "text", "value", "alt", "negative", "label", "nil", "own", "note", "alt_why",
                 "column")     # 'last' / 'first_of_two': the empty table cell next to it shows its column, else None

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))

    def signed(self, value=None):
        v = self.value if value is None else value
        return -v if self.negative else v


def _negative(line: str, start: int, end: int) -> bool:
    """'-13,67,614.66' (minus against the number), '(-) 20,26,900' and '(11,05,588.00)'.
    A dash with a space after it is a separator ('Reserve & Surplus - 5,24,95,174'), not a sign."""
    before, after = line[:start].rstrip(), line[end:].lstrip()
    if before.endswith("(-)") or line[max(0, start - 1):start] in ("-", "−"):
        return True
    return before.endswith("(") and after.startswith(")")


def _label_before(line: str, start: int, prev_end: int) -> str:
    seg = line[prev_end:start]
    seg = re.sub(r"\[a\d+\]", " ", seg)
    seg = re.sub(r"[|()\-–—₹]|\bRs\.?|\bNote\b", " ", seg)
    seg = re.sub(r"(?<!\w)[\d,]+(?:\.\d+)?(?!\w)", " ", seg)      # note numbers, stray digits
    return re.sub(r"\s+", " ", seg).strip(" .:,")


_NOTE_REF = re.compile(r"(?:^|[|\s])(\d{1,2}(?:\.\d{1,2})?)\s*\|?\s*$")


def _nil_dashes(line: str):
    """Spans of '-' printed in an amount column: a lone dash with only dashes and
    numbers after it to the end of the line ('Rent Payable - 61,128')."""
    out = []
    for m in _NIL.finditer(line):
        if _AMOUNT_TAIL.match(line[m.end():]):
            out.append((m.start(), m.end()))
    for m in _NIL_WORD.finditer(line):          # an OCR table cell that just says 'NIL'
        if _AMOUNT_TAIL.match(_NIL_WORD.sub("|", line[m.end():])):
            out.append((m.start(1), m.end(1)))
    return sorted(out)


_LAST_TWO_CELLS = re.compile(r"\|\s*(\(?\d[\d,]*(?:\.\d{1,2})?\)?|-)\s*\|\s*(\(?\d[\d,]*(?:\.\d{1,2})?\)?|-)\s*$")
_NIL_WORD = re.compile(r"(?<=\|)\s*(nil)\s*(?=\||$)", re.I)


# what may follow a nil dash: separators, more dashes, amounts (grouped digits or with paise) and
# note numbers — not a bare long number such as a PIN code ('Bengaluru - 560076')
_AMOUNT_TAIL = re.compile(r"^(?:[\s|]|[-–—]|\(?-?(?:\d{1,3}(?:, ?\d{2,3})+(?:\.\d+)?|\d+\.\d{1,3}|\d{1,3}(?:\.\d{1,2})?)\)?(?![\d,]))*$")


def tag_pages(pages: list[str]):
    """-> (tagged_pages, amounts{id: Amount}). Every page keeps its own lines;
    each amount (and each '-' printed for nil in an amount column) gets a global
    id, written in front of it as [aN]."""
    amounts, tagged, n = {}, [], 0
    for pno, text in enumerate(pages, 1):
        out_lines, last_label = [], ""
        note_col = bool(re.search(r"\|\s*(?:note|sch)[\w.\s]{0,8}\|", text, re.I))   # a 'Note No' column header
        two_years = any(len(set(period_end_fys(l))) >= 2 for l in text.split("\n")[:30])  # header naming 2+ year columns
        for line_no, raw in enumerate(text.split("\n")):
            line = repair_line(raw)
            events = []                       # (start, end, shown, value, alt, nil)
            for m in _TOKEN.finditer(line):
                num, pre = m.group("num"), m.group("pre")
                intpart = num.split(".")[0]
                if pre and "," in intpart and len(intpart.split(",")[0]) == 1 and _grouping_ok(pre[0] + intpart):
                    certain = intpart.startswith("0") or not _grouping_ok(intpart)
                    events.append((m.start(), m.end(), pre[0] + num, _to_float(pre[0] + num),
                                   None if certain else _to_float(num), False))
                elif _grouping_ok(intpart):
                    events.append((m.start("num"), m.end(), num, _to_float(num), None, False))
                # else: unreadable grouping such as "13,71,87,89" — never guessed
            if re.search(r"[A-Za-z]{3}", line):
                taken = [(e[0], e[1]) for e in events]
                for a, b in _nil_dashes(line):
                    if not any(x <= a < y for x, y in taken):
                        events.append((a, b, "-", 0.0, None, True))
            if two_years:   # the two year columns of a table row: its last two cells, whatever their size
                m = _LAST_TWO_CELLS.search(line)
                if m and re.search(r"[A-Za-z]{3}", line[:m.start()]):
                    for g in (1, 2):
                        cell, a, b = m.group(g), m.start(g), m.end(g)
                        if cell.startswith("(") and cell.endswith(")"):
                            a, b = a + 1, b - 1
                        if not any(e[0] <= a < e[1] for e in events) and _grouping_ok(line[a:b].split(".")[0]):
                            events.append((a, b, line[a:b], _to_float(line[a:b]), None, False))
            events.sort()
            # a note number such as '2.10' in the Note column reads like an amount: dropped when two
            # or more amounts (or nil dashes) follow it on the line
            if note_col and len(events) >= 3 and not events[0][5] and re.fullmatch(r"\d{1,2}\.\d{1,2}", events[0][2]) \
                    and "|" in line[:events[0][0]] and "|" in line[events[0][1]:events[1][0]]:
                events = events[1:]
            pieces, cursor, prev_end, first_label = [], 0, 0, ""
            for pos, (start, end, shown, value, alt, nil) in enumerate(events):
                n += 1
                aid = f"a{n}"
                own = _label_before(line, start, prev_end)
                ref = _NOTE_REF.search(line[prev_end:start])
                label = own or first_label or (last_label and f"(no text; after '{last_label}')")
                first_label = first_label or own
                amounts[aid] = Amount(id=aid, page=pno, line_no=line_no, pos=pos, text=shown, value=value, alt=alt,
                                      negative=(not nil) and _negative(line, start, end), label=label, nil=nil,
                                      own=bool(own), note=ref.group(1) if ref else None, column=_cell_column(line, start, end))
                pieces.append(line[cursor:start] + f"[{aid}]" + shown)
                cursor = prev_end = end
            pieces.append(line[cursor:])
            if re.search(r"[A-Za-z]{3}", line):
                last_label = _label_before(line, len(line), 0)[:80] or last_label
            out_lines.append("".join(pieces))
        tagged.append("\n".join(out_lines))
    return tagged, amounts


# ── Dates / financial years ──────────────────────────────────────────────────
_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
           "sep": 9, "oct": 10, "nov": 11, "dec": 12}
# never inside an amount: '3,282.10' is not 28-2-10 (no digit / comma / point before the day,
# and a month written as a number needs a separator)
_DATE = re.compile(
    r"(?<![\d,.])(28|29|30|31)(?:st|th)?(?:[\s.\-/]+(?=\d)|[\s.\-/]*(?=[a-z]))(0?[1-9]|1[0-2]|jan\w*|feb\w*|mar\w*|apr\w*|may|"
    r"jun\w*|jul\w*|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*)[\s.\-/,']*((?:19|20)\d{2}|\d{2})(?![\d,]|\.\d)", re.I)
_NOT_PERIOD = re.compile(r"assessment\s*year|ass(?:t|es)\.?\s*y(?:ea)?r|a\.\s*y\.?|\bay\b|dated?\b|udin|date\s*of", re.I)


_DATE_MDY = re.compile(r"(?<![a-z])(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*(?:28|29|30|31)(?:st|th)?\s*,?\s*"
                       r"((?:19|20)\d{2})(?![\d,]|\.\d)", re.I)


# a capitalised month glued to the word before it by the OCR ('As atMarch 31, 2024', 'toMarch 31, 2024')
_GLUED_MONTH = re.compile(r"(?<=[a-z])(?=(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s*\d)")


# a year column headed by the FY itself: '2024-25', '2024-2025', 'FY 24-25', 'F.Y. 2024-25'
_FY_RANGE = re.compile(r"(?<![\d./-])(?:(20\d{2})|(?:f\.?\s*y\.?|fy)\s*(\d{2}))\s*[-–]\s*(?:20)?(\d{2})(?![\d./-])", re.I)


def period_end_fys(line: str) -> list[int]:
    """FY end years of the period-end dates on a line, in order ('31.03.2025' -> 2025;
    '31-Dec-25' -> 2026, the FY it falls in; a column headed '2024-25' -> 2025).
    Assessment-year and signing dates are ignored."""
    line = _GLUED_MONTH.sub(" ", line)      # OCR 'As atMarch 31, 2024' -> 'As at March 31, 2024'
    found = []
    for m in _DATE.finditer(line):
        if _NOT_PERIOD.search(line[max(0, m.start() - 25):m.start()]):
            continue
        mon = m.group(2).lower()
        month = int(mon) if mon.isdigit() else _MONTHS.get(mon[:3])
        year = int(m.group(3))
        year = year + 2000 if year < 100 else year
        if not month:
            continue
        found.append((m.start(), year if month <= 3 else year + 1))
    for m in _DATE_MDY.finditer(line):      # 'As at March 31, 2025'
        if _NOT_PERIOD.search(line[max(0, m.start() - 25):m.start()]) or any(m.start() <= p < m.end() for p, _ in found):
            continue
        month, year = _MONTHS[m.group(1).lower()[:3]], int(m.group(2))
        found.append((m.start(), year if month <= 3 else year + 1))
    for m in _FY_RANGE.finditer(line):
        if _NOT_PERIOD.search(line[max(0, m.start() - 25):m.start()]) or any(m.start() <= p < m.end() for p, _ in found):
            continue
        start = int(m.group(1) or m.group(2)) % 100
        if int(m.group(3)) == (start + 1) % 100:
            found.append((m.start(), 2000 + int(m.group(3))))
    return [fy for _, fy in sorted(found)]


def fy_label(fy_end: int) -> str:
    return f"{(fy_end - 1) % 100:02d}-{fy_end % 100:02d}"


_PERIOD_KIND = re.compile(r"\b(?:(year|twelve\s+months|12\s+months)|(period|quarter|half[\s-]*year|"
                          r"(?:three|six|nine|3|6|9)\s+months))\s+(?:ended|ending)", re.I)


def _period_kinds(lines: list[str], n: int):
    """Listed-company results print quarter / half-year columns next to the full-year ones
    ('For the period ended | ... | For the year ended'). -> ['period', ..., 'year'] for the n
    date columns, from the nearest header line naming exactly n periods; None if there is none."""
    for l in reversed(lines):
        ks = ["year" if m.group(1) else "period" for m in _PERIOD_KIND.finditer(l)]
        if len(ks) == n:
            return ks
    return None


def page_columns(page_text: str) -> dict[int, list[int]]:
    """{line_no: [fy, fy, ...]} — the year order of the amount columns in force
    at each line, from the column headers ('As at 31.03.2025 | As at 31.03.2024')."""
    cols, window, out = [], [], {}
    lines = page_text.split("\n")
    for i, line in enumerate(lines):
        fys = period_end_fys(line)
        if len(fys) >= 3:
            kinds = _period_kinds(lines[max(0, i - 3):i + 1], len(fys))
            if kinds and "year" in kinds and len(set(kinds)) > 1:
                cols = [f if k == "year" else None for f, k in zip(fys, kinds)]
                window = []
                out[i] = list(cols)
                continue
        if fys:
            window = [w for w in window if i - w[0] <= 2] + [(i, f) for f in fys]
            seq = []
            for _, f in window:
                if not seq or seq[-1] != f:
                    seq.append(f)
            n = len(set(seq))
            if len(fys) >= 2 and len(set(fys)) == len(fys):
                cols = fys              # one header line naming every column wins over a title above it
            elif n >= 2 and len(seq) % n == 0 and seq == seq[:n] * (len(seq) // n) and len(set(seq[:n])) == n:
                cols = seq[:n]          # a T-format page prints the year columns once per side
            elif len(seq) == 1 and not cols:
                cols = seq
        out[i] = list(cols)
    return out


# ── Pages ────────────────────────────────────────────────────────────────────
_BS_HEAD = re.compile(r"balance\s*[-\s]*sheet|statement\s+of\s+(?:assets|financial\s+position)", re.I)
_PL_HEAD = re.compile(r"profit\s*(?:and|&)\s*loss|statement\s+of\s+profit|statement\s+of\s+(?:standalone\s+|consolidated\s+)?(?:audited\s+|unaudited\s+)?financial\s+results|income\s*(?:and|&)\s*expenditure|trading\s+(?:and|&)?\s*(?:profit|a/?c|account)", re.I)
_SCANNER_FONTS = re.compile(r"hidden.?horz.?ocr|glyphless|hiddenocr|ocr", re.I)
_BROKEN_NUM = re.compile(r"\d,\s+\d|\d\s+\.\d{2}\b|\d\s+,\d|,\s*[A-Za-z]\s*,\d")
MAX_PAGES = 60


_DATE_COMMA = re.compile(r"\d,\s+(?:19|20)\d\d\b")


def _poppler_layout(raw: bytes, n: int) -> list[str] | None:
    """Per-page text from `pdftotext -layout`, columns joined with ' | ' like pdfplumber tables."""
    import subprocess
    try:
        out = subprocess.run(["pdftotext", "-layout", "-l", str(n), "-", "-"], input=raw,
                             capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
    except Exception:
        return None
    pages = out.split("\f")[:n]
    if len(pages) < n:
        return None
    return ["\n".join(re.sub(r"(?<=\S) {3,}(?=\S)", " | ", l.strip()) for l in p.split("\n")) for p in pages]


def load_pages(raw: bytes, name: str) -> tuple[list[str], str]:
    """Per-page text. A real text layer is used as is; a scanned PDF, or one whose
    text comes from a scanner's hidden OCR layer (Adobe Scan) or has broken
    numbers, is OCR'd with our model. -> (pages, how)."""
    import fitz
    import pdfplumber
    from services.pdf_extractor.extractor import split_glued_amounts

    with fitz.open(stream=raw, filetype="pdf") as doc:
        scanner_layer = any(_SCANNER_FONTS.search(f[3] or "") for p in doc for f in p.get_fonts())
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        layer = [(p.extract_text() or "") for p in pdf.pages[:MAX_PAGES]]
    joined = "\n".join(layer)
    good = len(re.findall(r"\d{1,3}(?:,\d{2,3})+(?:\.\d{2})?", joined))
    broken = len(_BROKEN_NUM.findall(joined))
    if not scanner_layer and len(joined.strip()) > 200 * max(1, len(layer)) // 4 and broken <= max(2, good // 50):
        return [split_glued_amounts(t) for t in layer], "text layer"
    if not scanner_layer and len(joined.strip()) > 200 * max(1, len(layer)) // 4:
        # letter-spaced digits ('3 ,404.83', '1 56.75') break pdfplumber's numbers; poppler's layout
        # mode reads the same text layer by glyph position and keeps them whole — far better than OCR
        alt = _poppler_layout(raw, len(layer))
        stmt = [t for t in (alt or []) if classify(t) in ("bs", "pl")]     # judged on the statements only
        if stmt:
            aj = "\n".join(stmt)
            a_good = len(re.findall(r"\d{1,3}(?:,\d{2,3})+(?:\.\d{2})?", aj))
            a_broken = len(_BROKEN_NUM.findall(_DATE_COMMA.sub(" ", aj)))     # 'March 31, 2026' is not a broken number
            if a_good >= 10 and a_broken <= max(2, a_good // 50):
                return [split_glued_amounts(t) for t in alt], "text layer (layout)"
    from services.ocr import ocr_pdf
    res = ocr_pdf(raw, max_chars=400000, max_pages=MAX_PAGES, name=name)
    pages = res.get("pages") or []
    if not pages:
        text = res.get("text") or ""
        parts = _PAGE_MARK.split(text)
        pages = parts[3::3] if len(parts) > 3 else [text]
    return [split_glued_amounts(p) for p in pages], f"OCR ({res.get('engine_used')})"


_NOTES_HEAD = re.compile(r"notes?\s+(?:forming|to|on|annexed)|forming\s+part\s+of|^\W*(?:schedules?|annexures?)\b|"
                         r"^\W*notes?\s*[-:.]?\s*\d", re.I | re.M)      # not '(As per Schedule B)' / 'Note No.' columns
_REF_COLUMN = re.compile(r"^\s*(?:particulars\s*\|\s*)?(?:schedules?|sch\.?|notes?)(?:\s*no\.?)?\s*\|", re.I)


def classify(page: str) -> str:
    """'bs' / 'pl' for the statement pages themselves (title on a short heading line),
    'notes', 'tax' (3CA/3CD, ITR, audit report text) or 'other'."""
    from blueprints.assistant import _page_kind
    kind = _page_kind(page)
    # short heading lines, plus the first two lines whatever their length (OCR often glues the company
    # name, address and title into one line: 'PART I – Form of BALANCE SHEET<name><address>Balance Sheet As On ...')
    lines = page.split("\n")[:12]
    heads = [l for i, l in enumerate(lines) if 0 < len(l.strip()) and (i < 2 or len(l.strip()) <= 90)]
    head = "\n".join(heads)
    # a notes title stands above the figures: a short statement page's footer ('Significant accounting
    # policies & notes to the accounts') is not one; nor is a 'Schedule' / 'Note' column header
    first_amt = next((i for i, l in enumerate(lines) if i >= 2 and _TOKEN.search(repair_line(l))), len(lines))
    titles = "\n".join(l for i, l in enumerate(lines) if l in heads and (i < 2 or i < first_amt)
                        and not _REF_COLUMN.match(l))
    if kind != "tax/audit" and not _NOTES_HEAD.search(titles):
        if _BS_HEAD.search(head):
            return "bs"
        if _PL_HEAD.search(head):
            return "pl"
    return {"financial": "notes", "tax/audit": "tax", "other": "other"}[kind]


# ── Template buckets ─────────────────────────────────────────────────────────
BS_BUCKETS = {
    "share_capital": "share capital; for a proprietorship / partnership / LLP the capital account, owner's funds, partners' capital",
    "reserves": "reserves & surplus, incl. a Profit & Loss A/c balance shown on the liabilities side",
    "borrowings_current": "short-term borrowings whose security is NOT printed on this line (split later from the notes)",
    "borrowings_noncurrent": "long-term borrowings whose security is NOT printed on this line (split later from the notes)",
    "secured_loans_current": "short-term SECURED loans: bank OD / overdraft, cash credit (CC), channel / cash finance (CF), working-capital loans; also secured loans whose tenure is not printed",
    "unsecured_loans_current": "short-term UNSECURED loans, incl. loans from directors / relatives / partners",
    "secured_loans_noncurrent": "long-term SECURED loans: term loans, incl. vehicle / equipment / property loans",
    "unsecured_loans_noncurrent": "long-term UNSECURED loans, incl. loans from directors / relatives / partners",
    "sundry_creditors": "trade payables / sundry creditors",
    "other_current_liabilities": "every other current liability: short-term provisions, duties & taxes, statutory dues, salary / expense payables, advances from customers, other current liabilities",
    "other_noncurrent_liabilities": "long-term provisions, deferred tax liability, other long-term liabilities",
    "closing_stock": "inventories / closing stock",
    "sundry_debtors": "trade receivables / sundry debtors",
    "cash": "cash and bank balances, cash in hand, bank accounts",
    "current_investments": "current investments, fixed deposits shown under investments",
    "short_term_loans_advances": "short-term loans and advances, loans & advances (asset)",
    "other_current_assets": "other current assets: security deposits, TDS / GST receivable, refunds due, salary advance, other current assets",
    "fixed_assets": "fixed assets / property, plant & equipment (net), CWIP, intangibles",
    "long_term_loans_advances": "long-term loans and advances",
    "other_noncurrent_assets": "deferred tax asset, non-current investments, other non-current assets",
    "total_liabilities": "the GRAND TOTAL of the liabilities side (equity + liabilities)",
    "total_assets": "the GRAND TOTAL of the assets side",
    "subtotal": "a subtotal / group total whose items are listed with their own amounts (e.g. a 'Current Liabilities' line with an amount, above its own items)",
    "not_an_amount": "anything else: headings, note numbers, dates, share counts, duplicated figures",
}
PL_BUCKETS = {
    "turnover": "revenue from operations / sales / turnover (net, as printed) — NOT other income",
    "other_income": "other income / indirect income",
    "purchases": "purchases of stock-in-trade / goods",
    "purchase_deductions": "amounts deducted from purchases (purchase returns, discount on purchases)",
    "opening_stock": "opening stock",
    "closing_stock_pl": "closing stock (as a P&L / trading account line)",
    "change_in_inventories": "the single line 'changes in inventories' (as printed, with its sign)",
    "direct_expenses": "direct expenses, freight / carriage inward",
    "cost_of_goods_sold": "a single line 'cost of goods sold' / 'cost of materials consumed' / 'cost of sales'",
    "employee_expenses": "employee benefit expenses, salaries",
    "interest_cost": "finance cost, interest paid",
    "depreciation": "depreciation and amortisation",
    "other_expenses": "other / indirect / administrative expenses",
    "tax": "tax expense: current tax, deferred tax, earlier-year tax (P&L lines only)",
    "pbt": "profit before tax",
    "pat": "profit after tax / net profit for the year (partnership / proprietor: the TOTAL net profit transferred to "
           "the partners' / proprietor's capital — the amount printed after the last partner's share, not a share)",
    "subtotal": "a subtotal / total line (total income, total expenses, gross profit c/d, the grand total at the foot of a "
                "T-format side, etc.)",
    "not_an_amount": "anything else: headings, note numbers, earnings per share, duplicated figures",
}
NOTE_BUCKETS = {
    "secured_loans_current": "short-term secured loan item (OD, CC, CF, working capital loan)",
    "unsecured_loans_current": "short-term unsecured loan item (incl. from directors / relatives)",
    "secured_loans_noncurrent": "long-term secured loan item (term loan, vehicle loan)",
    "unsecured_loans_noncurrent": "long-term unsecured loan item (incl. from directors / relatives)",
    "purchases": "purchases (inside the cost of goods sold / materials consumed note)",
    "purchase_deductions": "deductions from purchases (returns, discount)",
    "opening_stock": "opening stock (inside the cost of goods sold note)",
    "closing_stock_pl": "closing stock (inside the cost of goods sold note)",
    "direct_expenses": "freight inward / direct expenses inside the cost of goods sold note",
    "other": "anything else, incl. totals of these notes",
}
LIABILITY_BUCKETS = ["share_capital", "reserves", "secured_loans_current", "unsecured_loans_current",
                     "sundry_creditors", "other_current_liabilities", "secured_loans_noncurrent",
                     "unsecured_loans_noncurrent", "other_noncurrent_liabilities"]
ASSET_BUCKETS = ["closing_stock", "sundry_debtors", "cash", "current_investments", "short_term_loans_advances",
                 "other_current_assets", "fixed_assets", "long_term_loans_advances", "other_noncurrent_assets"]
LOAN_FIELDS = ["secured_loans_current", "unsecured_loans_current", "secured_loans_noncurrent", "unsecured_loans_noncurrent"]
COGS_PARTS = ["purchases", "purchase_deductions", "opening_stock", "closing_stock_pl", "direct_expenses"]
# value field names used outside this module (template / tests)
PRINTED = {"total_liabilities": "bs_total_liabilities_printed", "total_assets": "bs_total_assets_printed"}


# ── Rows ─────────────────────────────────────────────────────────────────────
class Row:
    __slots__ = ("id", "page", "line_no", "label", "amounts", "side", "lone", "fixed_block")

    def __init__(self, id, page, line_no, label, amounts):
        self.id, self.page, self.line_no, self.label, self.amounts = id, page, line_no, label, amounts
        self.side = None        # 'L' / 'R' on a two-sided page, when the line itself shows it
        self.lone = False       # the only row on its line of a two-sided page (its side is not shown)
        self.fixed_block = False    # between a 'Fixed Assets' heading and the next asset heading (Tally)


def build_rows(amounts: dict, pages_wanted: set) -> list[Row]:
    """One row per printed line item: consecutive amounts on a line that share a label
    (a two-sided Tally line holds two rows)."""
    by_line = defaultdict(list)
    for a in amounts.values():
        if a.page in pages_wanted:
            by_line[(a.page, a.line_no)].append(a)
    rows = []
    for (page, line_no), amts in sorted(by_line.items()):
        amts.sort(key=lambda a: a.pos)
        cur = None
        for a in amts:
            if cur is None or (a.own and cur.amounts):
                cur = Row(None, page, line_no, a.label, [])
                rows.append(cur)
            cur.amounts.append(a)
    for i, r in enumerate(rows, 1):
        r.id = f"r{i}"
    return rows


_NOTE_HEADING = re.compile(r"^\s*(?:note\s*[-:]?\s*)?(\d{1,2}(?:\.\d{1,2})?)\.?\s+([A-Za-z][A-Za-z &'()/,.-]{3,60})", re.I)


def _note_title_by_amounts(row, amounts, pages):
    """A text-less statement row whose amounts (both years) are the total of exactly one
    note takes that note's title, e.g. '32.74 | 2.24' -> 'note 5.2: Deferred Tax Assets (Net)'."""
    vals = [a for a in row.amounts if not a.nil]
    if len(vals) < 2:
        return None
    found = set()
    by_line = defaultdict(list)
    for a in amounts.values():
        if a.page != row.page:
            by_line[(a.page, a.line_no)].append(a)
    for (p, ln), amts in by_line.items():
        amts.sort(key=lambda a: a.pos)
        texts = [a.text for a in amts if not a.nil]
        if texts[:len(vals)] == [a.text for a in vals] or texts[-len(vals):] == [a.text for a in vals]:
            lines = pages[p - 1].split("\n")
            for back in range(ln, max(-1, ln - 25), -1):
                m = _NOTE_HEADING.match(lines[back])
                if m:
                    found.add(f"note {m.group(1)}: {m.group(2).strip(' .,|')}")
                    break
    return found.pop() if len(found) == 1 else None


_TEXT_CELL = re.compile(r"[A-Za-z]{3}")


def side_lone_rows(rows, amounts, pages):
    """Two-sided (T-format) pages: on a line holding one item, a text cell before the item's own cell
    is the other side's heading ('UNSECURED LOAN | CLOSING STOCK | 63,39,203'): the item is on the
    right side and its label is the cell next to its amount. A text cell after the amounts
    ('BHOOMIKA BAI LOAN | 1,72,971 | INVESTMENTS') puts it on the left side."""
    lines = defaultdict(list)
    for row in rows:
        lines[(row.page, row.line_no)].append(row)
    two_sided = Counter(p for (p, _), g in lines.items() if len(g) == 2)
    for (p, ln), group in lines.items():
        if len(group) != 1 or two_sided[p] < 3:
            continue
        row = group[0]
        row.lone = True
        cells = [c.strip() for c in repair_line(pages[p - 1].split("\n")[ln]).split("|")]
        amt_cells = [i for i, c in enumerate(cells) if _TOKEN.search(c) or c in ("-", "–", "—")]
        if not amt_cells:
            continue
        before = [c for c in cells[:amt_cells[0]] if _TEXT_CELL.search(c)]
        after = [c for c in cells[amt_cells[-1] + 1:] if _TEXT_CELL.search(c)]
        if len(before) >= 2 and not after:
            row.side = "R"
            label = _label_before(before[-1], len(before[-1]), 0)
            if label and not re.match(r"(?i)\(?\s*as\s+per\b", label):       # '(As per Annexure B)' is no name
                row.label = label
                for a in row.amounts:
                    if a.own:
                        a.label = label
        elif after and before:
            row.side = "L"


_GLUED = re.compile(r"[a-z][A-Z][a-z]")         # two headings joined without a space by the PDF text layer


def name_rows_from_notes(rows, amounts, pages):
    """'4.2 | 480.32 | 135.40' has no text, but note 4.2 is titled in the notes
    ('4.2 Other current liabilities'): use that title as the row's label."""
    for row in rows:
        a = row.amounts[0]
        merged = len(row.label) > 60 or len(_GLUED.findall(row.label)) >= 2   # 'FundsShare capitalReserves and surplus'
        if a.own and not (merged and a.note):     # several OCR-merged headings: use the note's title
            continue
        if not a.note:
            title = _note_title_by_amounts(row, amounts, pages)
            if title:
                row.label = title
                for x in row.amounts:
                    x.label = title
            continue
        rx = re.compile(rf"(?m)^\s*(?:note\s*[-:]?\s*)?{re.escape(a.note)}\.?\s+([A-Za-z][A-Za-z &'()/,.-]{{3,60}})", re.I)
        found = [(text, m) for p, text in enumerate(pages, 1) if p != row.page for m in rx.finditer(text)]
        # '2.1 Basis of preparation' (accounting policies, prose) vs '2.1 Share Capital ... | 100 | 100':
        # prefer the heading with amounts right after it
        with_amounts = [m for text, m in found if _TOKEN.search("\n".join(text[m.start():].split("\n")[:6]))]
        m = (with_amounts or [m for _, m in found] or [None])[0]
        if m:
            row.label = f"note {a.note}: {m.group(1).strip(' .,|')}"
            for x in row.amounts:
                x.label = row.label


def render_rows(pages: list[str], amounts: dict, rows: list[Row], page_nos: list[int]) -> str:
    """The pages' text with each row's first amount marked {rN}; amounts shown as printed."""
    first = {(r.page, r.line_no, r.amounts[0].pos): r.id for r in rows}
    by_line = defaultdict(list)
    for a in amounts.values():
        if a.page in page_nos:
            by_line[(a.page, a.line_no)].append(a)
    out = []
    for p in page_nos:
        rendered = []
        for i, line in enumerate(pages[p - 1].split("\n")):
            amts = sorted(by_line.get((p, i), []), key=lambda a: a.pos)
            if not amts:
                if line.strip():
                    rendered.append(line.strip())
                continue
            parts = []
            for a in amts:
                rid = first.get((p, i, a.pos))
                row_label = next((r.label for r in rows if r.id == rid), "") if rid else ""
                head = f"{{{rid}}} " + (row_label if row_label.startswith("note ") else a.label if a.own
                                         else "(no text on this line)") + " " if rid else ""
                parts.append(head + (f"({a.text})" if a.negative else a.text))
            rendered.append(" | ".join(parts))
        out.append(f"=== Page {p} ===\n" + "\n".join(rendered))
    return "\n\n".join(out)


# ── Model calls ──────────────────────────────────────────────────────────────
_COMMON = """You classify the rows of an Indian company's financial statements into the credit team's template.
Each row is marked {rN} and shows its printed label and amount(s). You NEVER write numbers: only a bucket per row.
Rules:
- Classify EVERY row. A row whose items are listed below it with their own amounts is a "subtotal" (so nothing is counted twice).
- Bank OD / overdraft, cash credit (CC) and channel / cash finance (CF) are secured current loans.
- Loans from relatives / directors / partners / family are unsecured loans.
- Provisions are other current liabilities unless printed as long-term.
- Numbers on a line without text are usually totals: decide from their position (e.g. the last line of each side is its grand total).
- Two-sided (T-format / Tally) statements: when two rows share a line, the FIRST is the left side (liabilities, or expenses in the P&L)
  and the SECOND is the right side (assets, or income in the P&L). Never give a right-side row a left-side bucket or the reverse.
"""


def _row_schema(rows, buckets, with_group=False, identity=False):
    props = {}
    if identity:
        props.update({"company_name": {"type": "string"}, "pan": {"type": "string"},
                      "entity_type": {"type": "string", "enum": ["company", "llp", "partnership", "proprietorship", "unknown"]}})
    item = {"type": "string", "enum": list(buckets)}
    if with_group:
        item = {"type": "object", "properties": {"bucket": item, "inside_a_group_above": {"type": "boolean"}},
                "required": ["bucket", "inside_a_group_above"], "additionalProperties": False}
    for r in rows:
        props[r.id] = item
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _call(model, system, user, schema, name):
    from services import llm_client
    res = llm_client.chat(model, [{"role": "system", "content": system}, {"role": "user", "content": user}],
                          json_schema=schema, schema_name=name, options={"temperature": 0, "num_predict": 6000},
                          precise=True, timeout=900)
    text = res.get("message", {}).get("content", "") or "{}"
    try:
        return json.loads(text)
    except ValueError:
        m = re.search(r"\{.*\}", text, re.S)
        try:
            return json.loads(m.group(0)) if m else {}
        except ValueError:
            logger.warning("[Credit] %s: unparseable model reply %r", name, text[:300])
            return {}


def _classify_statement(model, pages, amounts, page_nos, buckets, doc_name, kind):
    rows = build_rows(amounts, set(page_nos))
    name_rows_from_notes(rows, amounts, pages)
    side_lone_rows(rows, amounts, pages)
    if not rows:
        return rows, {}
    text = render_rows(pages, amounts, rows, page_nos)
    pl = kind == "pl"
    system = _COMMON + ("- For the P&L: set inside_a_group_above=true for an item listed under a group line that already "
                        "carries the group's total (e.g. an interest line listed under an 'Indirect Expenses' line with its total); classify the "
                        "item by what it is (interest_cost) and the group line by what the group is (other_expenses).\n" if pl else "")
    system += ("- Also return company_name (the reporting entity, never the auditor / CA firm), its PAN if printed "
               "(else \"\") and entity_type.\n")
    system += "\nBuckets:\n" + "\n".join(f"- {k}: {v}" for k, v in buckets.items())
    ans = _call(model, system, f"File: {doc_name}\n\n{text}", _row_schema(rows, buckets, with_group=pl, identity=True),
                f"{kind}_rows")
    return rows, ans


def _classify_notes(model, pages, amounts, page_nos, doc_name):
    rows = build_rows(amounts, set(page_nos))
    if not rows:
        return rows, {}
    text = render_rows(pages, amounts, rows, page_nos)
    system = _COMMON + "These are the notes to the accounts. Only borrowing items and the items inside the cost of goods " \
        "sold / materials consumed note matter; everything else is 'other'.\n\nBuckets:\n" + \
        "\n".join(f"- {k}: {v}" for k, v in NOTE_BUCKETS.items())
    return rows, _call(model, system, f"File: {doc_name}\n\n{text}", _row_schema(rows, NOTE_BUCKETS), "note_rows")


# ── Balance Sheet section (Schedule III headings) ───────────────────────────
# 'Other financial assets' / 'Provisions' / 'Borrowings' are printed under BOTH the Non-current and the
# Current heading; the model sees only the label, so the heading above the line decides the side.
_BS_SECTION_HEAD = re.compile(
    r"^[\W_]*(?:[a-z]\W\s*|[ivx]+\W\s*|\d+\W\s*)?(non[\s-]*current|current)\s+(assets|liabilities)[\W_]*$", re.I)
_BS_SECTION_END = re.compile(r"^[\W_]*(?:assets|equity|equity\s+and\s+liabilities|liabilities|shareholders'?\s+funds?)[\W_]*$", re.I)
_TO_NONCURRENT = {
    "ncl": {"other_current_liabilities": "other_noncurrent_liabilities", "sundry_creditors": "other_noncurrent_liabilities",
            "borrowings_current": "borrowings_noncurrent", "secured_loans_current": "secured_loans_noncurrent",
            "unsecured_loans_current": "unsecured_loans_noncurrent"},
    "cl": {"other_noncurrent_liabilities": "other_current_liabilities", "borrowings_noncurrent": "borrowings_current",
           "secured_loans_noncurrent": "secured_loans_current", "unsecured_loans_noncurrent": "unsecured_loans_current"},
    "nca": {"current_investments": "other_noncurrent_assets", "other_current_assets": "other_noncurrent_assets",
            "short_term_loans_advances": "long_term_loans_advances"},
    "ca": {"other_noncurrent_assets": "other_current_assets", "long_term_loans_advances": "short_term_loans_advances"},
}
_SECTION_NAME = {"ncl": "Non-current liabilities", "cl": "Current liabilities",
                 "nca": "Non-current assets", "ca": "Current assets"}
_LABEL_NONCURRENT = re.compile(r"non[\s-]*current|long[\s-]*term", re.I)
_LABEL_CURRENT = re.compile(r"(?<!non)(?<!non-)(?<!non )\bcurrent\b|short[\s-]*term", re.I)


def bs_section(pages, bs_pages, page: int, line_no: int):
    """'nca' / 'ca' / 'ncl' / 'cl' from the nearest Schedule III heading above the line (a statement may
    run onto the next Balance Sheet page), or None (Tally / T-format pages print no such headings)."""
    for p in [page] + [q for q in sorted(bs_pages, reverse=True) if q < page]:
        lines = pages[p - 1].split("\n")
        start = line_no - 1 if p == page else len(lines) - 1
        for i in range(min(start, len(lines) - 1), -1, -1):
            t = lines[i].split("|")[0].strip()      # 'Current assets | 42,60,282.00' (OCR put the subtotal on it)
            m = _BS_SECTION_HEAD.match(t)
            if m:
                nc = m.group(1).lower().startswith("non")
                return ("nc" if nc else "c") + ("a" if m.group(2).lower().startswith("asset") else "l")
            if _BS_SECTION_END.match(t):
                return None
    return None


def section_bucket(bucket: str, section, label: str = ""):
    """The bucket on the side its Schedule III heading says, or the same bucket. A label that names its own
    side ('Short-term Loans', 'Other Current Assets', 'Long-term Provisions') is never moved."""
    moved = _TO_NONCURRENT.get(section or "", {}).get(bucket, bucket)
    if moved == bucket:
        return bucket
    own = "nc" if _LABEL_NONCURRENT.search(label or "") else "c" if _LABEL_CURRENT.search(label or "") else None
    if own and own != ("nc" if section.startswith("nc") else "c"):
        return bucket                      # the label itself says the other side: keep the model's bucket
    return moved


# ── Code rules ───────────────────────────────────────────────────────────────
_SECURED_CURRENT_LABEL = re.compile(r"\bo\.?\s?d\b|over\s*draft|cash\s*credit|\bc\.?\s?c\b|\bc\.?\s?f\b|channel\s*financ|cash\s*financ", re.I)
_RELATIVE_LABEL = re.compile(r"relative|director|partner|proprietor|family|friend|shareholder|promoter", re.I)
_PROVISION_LABEL = re.compile(r"provision", re.I)
# a label that says the tenure itself (or names a facility whose tenure is fixed: OD / CC / CF, term loan)
_TENURE_LABEL = re.compile(_SECURED_CURRENT_LABEL.pattern + r"|short|long|current|term\s*loan|working\s*capital|"
                           r"repayable|maturit|within\s+(?:one|1|12)", re.I)
# tax paid / deducted is not the year's tax expense: advance tax, TDS / TCS claimed, self-assessment tax
_NOT_PL_TAX = re.compile(r"payable|refund|total\s+income|computation|\bitr\b|acknowledg|taxes\s+paid|net\s+tax|"
                         r"advance\s+tax|\btds\b|\btcs\b|claimed|self[-\s]*assessment|tax\s+paid|"
                         r"relating\s+to\s+items|reclassified|comprehensive", re.I)   # OCI tax (Ind AS), not the year's tax
# earnings-per-share block of a P&L: never a P&L amount (EPS 3,488.95 was taken as PAT, 2026-10-21)
_EPS_LABEL = re.compile(r"earnings?\s+per\s+(equity\s+)?share|per\s+equity\s+share|basic\s*(&|and)\s*diluted|"
                        r"\beps\b|weighted\s+average\s+(number|no)|number\s+of\s+(equity\s+)?shares|face\s+value", re.I)
# 'Profit/(Loss) for the Year (VI-VII)', 'Net profit after tax' — the model sometimes leaves it unclassified
_OCI_ITEM_LABEL = re.compile(r"re-?\s?measurements?\b|\breclassified\b|through\s+(?:other\s+comprehensive|oci)\b|"
                             r"\bOCI\b|other\s+comprehensive", re.I)
_PAT_LABEL = re.compile(r"^\W*(?:[ivx]+\.?\s+)?(?:net\s+)?profit\s*(?:/\s*\(?loss\)?)?\s+(?:for\s+the\s+(?:year|period)|after\s+tax)"
                        r"|^\W*net+\s+(?:profit|loss)\W*$", re.I)       # Tally: 'Nett Profit:'
_DEPRECIATION_LABEL = re.compile(r"\bdep(?:reciation|n\b|\.)", re.I)
_INTEREST_PAID_LABEL = re.compile(r"\binterest\b(?!.*(?:rec(?:eived|eivable)?|income|earned|on\s+(?:fd|deposit)))", re.I)
_PAID_TAX_EXPENSE = re.compile(r"self[-\s]*assessment|tax(es)?\s+paid|income\s*tax\s+paid", re.I)
_NOT_CAPITAL = re.compile(r"opening\s+balance|current\s+(?:period|year)|profit|loss|surplus|reserve", re.I)
_LESS_LABEL = re.compile(r"^\W*less\b", re.I)
_EXPENSE_LABEL = re.compile(r"interest|charges|expenses?\b|\bpaid\b|fees|commission", re.I)
_PAN = re.compile(r"\b([A-Z]{3}[ABCFGHJLPT][A-Z]\d{4}[A-Z])\b")
_PAN_4TH = {"company": "C", "llp": "F", "partnership": "F", "proprietorship": "P"}


def pick_pan(text: str, model_pan: str, entity: str) -> str:
    """The reporting entity's PAN: the model's pick if it is printed in the file and its 4th letter
    (the holder type) fits the entity — a director's / auditor's personal PAN (P) printed in a
    company's file is not the company's — else the most frequent printed PAN of that type."""
    pans = _PAN.findall(text)
    model_pan = model_pan.strip().upper()
    want = _PAN_4TH.get(entity)
    if model_pan in pans and (not want or model_pan[3] == want):
        return model_pan
    ranked = Counter(p for p in pans if not want or p[3] == want).most_common(1)
    return ranked[0][0] if ranked else ""


def mapping_rule(bucket: str, label: str) -> str | None:
    """Credit team rules on the printed label: OD/CC/CF -> secured current loans,
    relatives' loans -> unsecured, provisions -> other current liabilities."""
    label = label or ""
    if len(label) > 60:          # several headings run together by the OCR — not one item's name
        return None
    loanish = bucket in LOAN_FIELDS or bucket.startswith("borrowings") or bucket == "other_current_liabilities"
    if loanish and _SECURED_CURRENT_LABEL.search(label) and bucket != "secured_loans_current":
        return "secured_loans_current"
    if (bucket.startswith("secured_loans") or bucket.startswith("borrowings")) and _RELATIVE_LABEL.search(label):
        return "unsecured_loans_noncurrent" if bucket.endswith("noncurrent") else "unsecured_loans_current"
    if _PROVISION_LABEL.search(label) and bucket in ("sundry_creditors", "secured_loans_current", "unsecured_loans_current",
                                                      "borrowings_current"):
        return "other_current_liabilities"
    return None


# ── Year columns ─────────────────────────────────────────────────────────────
def _cell_column(line: str, start: int, end: int):
    """Which of two year columns a lone amount sits in, when the table row keeps its empty cell
    ('Current Tax |  |  | 10.39' -> 'last'; 'Rent | 5,000 |  ' -> 'first_of_two')."""
    if "|" not in line:
        return None
    after, before = line[end:].split("|"), line[:start].split("|")
    if len(after) == 1 and len(before) >= 2 and not before[-2].strip() and before[-1].strip(" ()-") == "":
        return "last"
    if len(after) == 2 and not after[1].strip() and after[0].strip(" )") == "":
        return "first_of_two"
    return None


def row_years(row: Row, cols: list[int], fy_cur: int, single_period: bool):
    """-> (assignment {fy: Amount}, alternative or None). Decided by the column headers:
    one amount per column -> by position; item+subtotal pairs per year -> the item;
    a lone amount under two columns is ambiguous (alternative = the other column)."""
    amts = row.amounts
    if None in cols:        # results format: only the full-year columns are used, matched by position
        if len(amts) == len(cols):
            return {fy: a for fy, a in zip(cols, amts) if fy is not None}, None
        return {}, None
    if single_period or len(cols) < 2:
        return {fy_cur: amts[0]}, None
    if len(amts) == len(cols):
        return dict(zip(cols, amts)), None
    if len(amts) == 2 * len(cols):
        n = len(cols)
        if [a.value for a in amts[:n]] == [a.value for a in amts[n:]]:     # both sides of a T-format page print
            return dict(zip(cols, amts[:n])), None                          # the same grand totals
        return {fy: amts[2 * i] for i, fy in enumerate(cols)}, None
    if len(amts) == 1:
        if len(cols) == 2 and amts[0].column == "last":
            return {cols[1]: amts[0]}, None
        if len(cols) == 2 and amts[0].column == "first_of_two":
            return {cols[0]: amts[0]}, None
        return {cols[0]: amts[0]}, {cols[1]: amts[0]}
    return dict(zip(cols, amts)), None


# ── Document ─────────────────────────────────────────────────────────────────
class Contribution:
    __slots__ = ("field", "amount", "row", "alt_fy", "doc", "in_group", "note_alt", "via_note")

    def __init__(self, field, amount, row, doc, alt_fy=None):
        self.field, self.amount, self.row, self.doc, self.alt_fy = field, amount, row, doc, alt_fy
        self.in_group = False
        self.note_alt = None        # (Amount, "Note 2: Reserves & Surplus") — the same line's total in its note
        self.via_note = None        # set when that note figure replaced the Balance Sheet figure


class DocResult:
    def __init__(self, name):
        self.name, self.how, self.company, self.pan, self.entity = name, "", "", "", "unknown"
        self.unit, self.factor, self.unit_note = "rupees", 1.0, ""
        self.fy_current, self.single_period = None, False
        self.contrib = defaultdict(list)        # fy -> [Contribution]
        self.sections = defaultdict(set)        # fy -> {"bs","pl"}
        self.amounts, self.pages, self.notes = {}, [], []
        self._identity = {}                     # fy -> statement-level contributions (P&L identity check)


def _pages_of(kinds, kind):
    return [i + 1 for i, k in enumerate(kinds) if k == kind]


def _note_pages(pages, kinds, want_loans, want_cogs, budget=40000):
    pat = []
    if want_loans:
        pat.append(r"borrowing|loans?\b|secured|overdraft|cash\s*credit")
    if want_cogs:
        pat.append(r"cost\s+of\s+(?:goods|materials?|sales)|purchases|consumed")
    if not pat:
        return []
    rx = re.compile("|".join(pat), re.I)
    out, used = [], 0
    for i, k in enumerate(kinds):
        if k == "notes" and rx.search(pages[i]) and used + len(pages[i]) <= budget:
            out.append(i + 1)
            used += len(pages[i])
    return out


_NOTE_WORD = re.compile(r"^\s*(?:notes?|schedule|sch\.?)\s*(?:no\.?)?\s*[-:.]?\s*(\d{1,2}(?:\.\d{1,2})?)(?![\d,])", re.I)


def _note_sections(pages, kinds, wanted=()) -> dict:
    """{note number: [section, ...]}; a section is the list of (page, line_no, text) from a note's
    heading to the next note heading, across pages. Headings are either 'Note 2' / 'NOTE-2' /
    'Schedule 2' or '2. Reserves and Surplus' / '4.1 Trade payables': the style that holds more of
    the note numbers the statements refer to (`wanted`) is used."""
    lines = [(p, i, l) for p, (text, k) in enumerate(zip(pages, kinds), 1) if k not in ("bs", "pl", "tax")
             for i, l in enumerate(text.split("\n"))]
    found = []
    for heading in (_NOTE_WORD, _NOTE_HEADING):
        out, cur = defaultdict(list), None
        for p, i, l in lines:
            m = heading.match(l)
            if m:
                cur = [(p, i, l)]
                out[m.group(1)].append(cur)
            elif cur is not None:
                cur.append((p, i, l))
        found.append(out)
    return max(found, key=lambda o: (len(set(wanted) & set(o)), o is found[0]))


def _note_title(section) -> str:
    for _, _, l in section[:3]:
        t = _NOTE_WORD.sub("", l, count=1) if _NOTE_WORD.match(l) else _NOTE_HEADING.sub(r"\2", l, count=1)
        t = re.split(r"\||\d{1,2}[.\-/]\d{1,2}[.\-/]\d{2,4}|\bas\s+(?:at|on)\b|\bfor\s+the\b", t, flags=re.I)[0]
        t = re.sub(r"\s+", " ", t).strip(" .:-|")
        if len(re.findall(r"[A-Za-z]", t)) >= 3:
            return t[:60]
    return ""


def _note_figures(row, assign, sections, by_line, cols_by_page) -> dict:
    """{fy: (Amount, 'Note 2: Reserves & Surplus')} for each year whose Balance Sheet figure differs
    from the same line's total in its own note. The note's total is its last line with one amount per
    year column; with two or more years it counts only if every OTHER year agrees with the Balance
    Sheet (so it is the right note). Used only by run_checks, and only when the Balance Sheet figures
    do not add up to the printed total but the note figures do."""
    note = row.amounts[0].note
    if not note or note not in sections:
        return {}
    order = list(assign)
    out = {}
    for sec in sections[note]:
        label = f"Note {note}" + (f": {_note_title(sec)}" if _note_title(sec) else "")
        total = None
        for p, ln, _ in sec:
            amts = sorted(by_line.get((p, ln), []), key=lambda a: a.pos)
            if len(amts) == len(order) and not all(a.nil for a in amts):
                total = (p, ln, amts)
        if not total:
            continue
        p, ln, amts = total
        cols = cols_by_page[p].get(ln, [])
        years = cols if len(cols) == len(order) and set(cols) == set(order) else order
        vals = dict(zip(years, amts))
        for fy in order:
            same_others = all(abs(vals[x].signed() - assign[x].signed()) < 0.5 for x in order if x != fy)
            if same_others and abs(vals[fy].signed() - assign[fy].signed()) >= 0.5:
                out[fy] = (vals[fy], label)
    return out


_STMT_NUM = re.compile(r"\d{1,3}(?:,\d{2,3})+\.\d{2}|\d+\.\d{2}")


def _statement_kinds(pages: list[str]) -> list[str]:
    kinds = [classify(p) for p in pages]
    for i in range(1, len(kinds)):      # a statement running onto the next page (no heading of its own)
        head = "\n".join(pages[i].split("\n")[:8])
        if kinds[i] in ("notes", "other") and kinds[i - 1] in ("bs", "pl") and \
                not _NOTES_HEAD.search(head) and not re.search(r"cash\s*flow|statement\s+of|significant", head, re.I):
            kinds[i] = kinds[i - 1]
    # the same statement scanned twice (a duplicate page) would count every line twice: keep the first
    seen = []
    for i, k in enumerate(kinds):
        if k not in ("bs", "pl"):
            continue
        nums = set(_STMT_NUM.findall(pages[i]))
        if len(nums) >= 8 and any(k == k2 and len(nums & n2) >= 0.7 * min(len(nums), len(n2)) for k2, n2 in seen):
            kinds[i] = "other"
            continue
        seen.append((k, nums))
    return kinds


def _section_scores(r: DocResult) -> dict:
    """{'bs': score, 'pl': score} of a read: +2 per check that passes, -1 per check that fails or
    could not run, -1 for a statement with no checks at all."""
    score = {"bs": 0, "pl": 0}
    try:
        companies = build_companies([r])
    except Exception:
        return {"bs": -99, "pl": -99}
    for co in companies:
        for y in co["years"]:
            for sec, has in (("bs", y.has_bs), ("pl", y.has_pl)):
                mine = [c for c in y.checks if c[0].startswith("P&L") == (sec == "pl")]
                if not has or not mine:
                    score[sec] -= 1
                score[sec] += sum(2 if passed(c[1]) else -1 for c in mine)
    return score


_VISION_PROMPT = (
    "Transcribe this page of a financial statement exactly as printed, top to bottom, as plain text.\n"
    "- Keep the company name, its PAN / CIN line, the statement title, the column headers (with their dates / years) and every line of "
    "the statement table: headings, items, totals, each on its own line. Leave out the address, e-mail, signatures, "
    "auditor / CA firm details, dates of signing and text below the table.\n"
    "- ALWAYS separate table cells with ' | ' (space, vertical bar, space): label | amount | amount ... with the amounts "
    "in the order of the printed columns. Keep an empty cell empty between bars ('Current Tax |  | 10.39' when only the "
    "second column has a figure); a printed dash is written as -.\n"
    "- When an item's amount is printed on a separate line under the item name (for example 'As per Schedule' or 'As "
    "per Annexure'), write the item name and its amount on one line: 'SECURED LOAN | 10,79,479.00'.\n"
    "- A two-sided page (liabilities left, assets right, or debit / credit): keep both parts of a printed line on "
    "one line, left part first: 'Sundry Creditors | 1,55,27,447.44 | Sundry Debtors | 1,18,74,612.72'.\n"
    "- Copy every number exactly: all digits, commas, decimal points, brackets and minus signs. Never round, "
    "compute, add, correct or summarise anything. No markdown, no commentary.")


_VISION_RR = itertools.count()
_VISION_SLOTS = defaultdict(lambda: threading.BoundedSemaphore(int(os.getenv("CREDIT_VISION_SLOTS", "4"))))


def _vision_urls() -> list[str]:
    """CREDIT_VISION_URL: one or more /v1/chat/completions URLs, comma-separated (one per vision server)."""
    return [u.strip() for u in (os.getenv("CREDIT_VISION_URL") or "").split(",") if u.strip()]


def _vision_pages(raw: bytes, idx: list[int], progress=None, name="") -> dict:
    """{page index: text} — the statement pages read by a vision model from the page image (it sees which
    number sits in which row and column; the OCR text sometimes shifts or drops digits). Off unless
    CREDIT_VISION_URL (an OpenAI-style /v1/chat/completions URL) is set."""
    import base64
    import requests
    from services import ocr
    urls, model = _vision_urls(), os.getenv("CREDIT_VISION_MODEL", "qwen3-vl")
    imgs = ocr._pdf_to_images(raw, zoom=float(os.getenv("CREDIT_VISION_ZOOM", "2.5")), max_pages=max(idx) + 1)
    if progress:
        progress(f"Reading {len(idx)} statement page(s) of {name} with the vision model…")

    def one(i):
        buf = io.BytesIO()
        imgs[i].save(buf, "PNG")
        body = {"model": model, "temperature": 0, "max_tokens": 6000,
                "stop": ["| | | |\n| | | |\n| | | |\n| | | |", "| |\n| |\n| |\n| |\n| |"],     # a loop of empty rows
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()}},
                    {"type": "text", "text": _VISION_PROMPT}]}]}
        first = next(_VISION_RR) % len(urls)
        text = None
        for url in urls[first:] + urls[:first]:         # the next server when one fails
            try:
                with _VISION_SLOTS[url]:                # waits here, not in the server's queue (no time-outs)
                    t0 = time.monotonic()
                    try:
                        res = requests.post(url, json=body, timeout=300)
                    except Exception as e:
                        request_log.record("vision", model, url, t0, status="error", error=e)
                        raise
                    request_log.record("vision", model, url, t0, response=res,
                                       error=None if res.ok else res.text[:300])
                res.raise_for_status()
                text = res.json()["choices"][0]["message"]["content"] or ""
                break
            except Exception as exc:
                logger.warning("[Credit] vision model %s failed on %s page %d: %s", url, name, i + 1, exc)
        if text is None:
            return i, None
        text = re.sub(r"^```\w*\n?|```$", "", text.strip()).strip()
        return i, "\n".join(l for l in text.split("\n") if not re.fullmatch(r"[\s|:-]*", l) or not l.strip())

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(3) as ex:       # the vision server takes up to 4 requests at once
        got = list(ex.map(request_log.carry(one), idx))
    if any(t is None for _, t in got):
        return {}
    return {i: t for i, t in got if t}


_PADDLE_LOCK = threading.BoundedSemaphore(int(os.getenv("CREDIT_PADDLE_AT_ONCE", "2")))   # PaddleOCR runs on the CPU
# (~1 GB and 3-4 cores per document): two documents at a time


def _paddle_pages(raw: bytes, idx: list[int]) -> dict:
    """{page index: text} — the statement pages read again with PaddleOCR (rows rebuilt from each
    word's position on the page; Unlimited-OCR sometimes shifts an amount onto the next row).
    One worker process per document, pages read one after another."""
    import subprocess
    import tempfile
    from services import ocr
    imgs = ocr._pdf_to_images(raw, zoom=3.0, max_pages=max(idx) + 1)
    with tempfile.TemporaryDirectory() as tmp, _PADDLE_LOCK:
        paths = []
        for i in idx:
            paths.append(os.path.join(tmp, f"p{i}.png"))
            imgs[i].save(paths[-1], "PNG")
        try:     # (setting OMP_NUM_THREADS makes this PaddleOCR build segfault)
            proc = subprocess.run([ocr.OCR_VENV_PYTHON, ocr.PADDLE_WORKER, *paths],
                                  capture_output=True, text=True, timeout=600)
            pages = json.loads(proc.stdout.strip().splitlines()[-1]).get("pages") or []
        except Exception as exc:
            logger.warning("[Credit] PaddleOCR failed: %s", exc)
            return {}
    return {i: t for i, t in zip(idx, pages) if t.strip()}


def extract_document(raw: bytes, name: str, model: str, progress=None, pages=None) -> DocResult:
    """pages: already-read page texts (tests / re-runs); read from raw when None.
    A scanned PDF whose checks do not all pass has its Balance Sheet / P&L pages read again with
    the second OCR engine; per statement, the read whose printed totals agree is kept."""
    r = _extract_document(raw, name, model, progress, pages)
    if pages is not None:
        return r
    s1, ok = _section_scores(r), _sections_ok(r)
    kinds = _statement_kinds(r.pages)
    want = [i for i, k in enumerate(kinds) if k in ("bs", "pl") and not ok[k]]
    if not want:
        return r
    # a scanned PDF: the vision model (GPU, other Spark) and PaddleOCR (CPU, here) read the failing statement pages
    # in the background while the model classifies the first reading once more — together, not one after the other
    readers = fut_v = fut_p = None
    if r.how.startswith("OCR") and os.getenv("CREDIT_SECOND_OCR", "1") == "1":
        from concurrent.futures import ThreadPoolExecutor
        readers = ThreadPoolExecutor(2)
        if progress:
            progress(f"Some totals of {name} do not agree — reading its statement pages again (vision model and second OCR)…")
        fut_v = readers.submit(request_log.carry(_vision_pages), raw, want, None, name) if os.getenv("CREDIT_VISION_URL") else None
        fut_p = readers.submit(_paddle_pages, raw, want)
    try:
        return _best_reading(raw, name, model, progress, r, s1, ok, kinds, fut_v, fut_p)
    finally:
        if readers:
            readers.shutdown(wait=False, cancel_futures=True)


def _best_reading(raw, name, model, progress, r, s1, ok, kinds, fut_v, fut_p):
    want = [i for i, k in enumerate(kinds) if k in ("bs", "pl") and not ok[k]]
    r_again = _extract_document(raw, name, model, None, r.pages)   # the model classifies a line differently now and then
    s_again = _section_scores(r_again)
    if sum(s_again.values()) > sum(s1.values()):
        r_again.how = r.how
        r, s1, ok = r_again, s_again, _sections_ok(r_again)
        want = [i for i, k in enumerate(kinds) if k in ("bs", "pl") and not ok[k]]
    if not want or fut_p is None:
        return r
    vision = {i: t for i, t in (fut_v.result() if fut_v else {}).items() if i in want}
    if vision:
        pages_v = [vision.get(i, p) for i, p in enumerate(r.pages)]
        rv = _extract_document(raw, name, model, progress, pages_v)
        sv, okv = _section_scores(rv), _sections_ok(rv)
        logger.info("[Credit] %s vision read: first %s, vision %s", name, s1, sv)
        if sum(sv.values()) > sum(s1.values()):
            rv.how = r.how + " + vision model on statement pages"
            if all(okv[kinds[i]] for i in want):
                return rv
            r, s1, ok = rv, sv, okv
            want = [i for i, k in enumerate(kinds) if k in ("bs", "pl") and not ok[k]]
    alt = {i: t for i, t in (fut_p.result() or {}).items() if i in want}
    if not alt:
        return r
    if _second_reading_alts(r, alt):    # amounts the two OCR engines read differently: tried by the repairs
        s1, ok = _section_scores(r), _sections_ok(r)
        if all(ok[kinds[i]] for i in want):
            r.how += " + second OCR readings"
            return r
    pages2 = [alt.get(i, p) for i, p in enumerate(r.pages)]
    r2 = _extract_document(raw, name, model, progress, pages2)
    s2 = _section_scores(r2)
    best = {sec: (2 if s2[sec] > s1[sec] else 1) for sec in ("bs", "pl")}
    logger.info("[Credit] %s second OCR: first %s, second %s", name, s1, s2)
    if best["bs"] == best["pl"]:
        pick = r2 if best["bs"] == 2 else r
    else:   # one statement reads better with each engine: combine the pages
        src = {1: r.pages, 2: pages2}
        pages3 = [src[best[kinds[i]]][i] if kinds[i] in ("bs", "pl") else p for i, p in enumerate(r.pages)]
        r3 = _extract_document(raw, name, model, progress, pages3)
        s3 = _section_scores(r3)
        logger.info("[Credit] %s combined OCR: %s", name, s3)
        pick = max((r, r2, r3), key=lambda x: sum(_section_scores(x).values()))
    pick.how = r.how if pick is r else r.how + " + PaddleOCR on statement pages"
    return pick


def _second_reading_alts(r: DocResult, alt_pages: dict) -> int:
    """Give an amount of the first OCR an alternative reading where the second OCR read the same line
    (same label, same position on it) as a different number — e.g. 'Staff Salary 1,077,735.00' vs
    '1,07,73,758.00'. The check repairs use it only if the printed totals then agree. -> how many."""
    norm = lambda t: re.sub(r"[^a-z0-9]", "", (t or "").lower())[:40]
    n = 0
    for idx, text in alt_pages.items():
        _, amts = tag_pages([text])
        lines = defaultdict(list)
        for a in amts.values():
            lines[a.line_no].append(a)
        by_label = {}
        for line_amts in lines.values():
            key = norm(next((x.label for x in line_amts if x.own), ""))
            if len(key) >= 4:       # a label printed twice is ambiguous: not used
                by_label[key] = None if key in by_label else [x for x in line_amts if not x.nil]

        def same(k, key):    # equal, or one OCR slip in the first character ('$taff Salary')
            return k == key or (len(key) >= 8 and (k[1:] == key or key[1:] == k or (len(k) == len(key) and k[1:] == key[1:])))
        for a in r.amounts.values():
            if a.page != idx + 1 or a.nil or a.alt is not None or not a.own:
                continue
            key = norm(a.label)
            match = [k for k in by_label if same(k, key) and by_label[k] is not None]
            if len(match) != 1:
                continue
            same_line = [x for x in r.amounts.values() if x.page == a.page and x.line_no == a.line_no and not x.nil]
            other = by_label[match[0]]
            if len(other) != len(same_line) or a not in same_line:
                continue
            b = other[same_line.index(a)]
            if abs(b.value - a.value) > 0.5 and b.negative == a.negative:
                a.alt, a.alt_why, n = b.value, f"the second OCR read {b.text} —", n + 1
    return n


def _sections_ok(r: DocResult) -> dict:
    """{'bs': bool, 'pl': bool}: every year that has the statement has checks and all of them pass."""
    ok, seen = {"bs": True, "pl": True}, {"bs": False, "pl": False}
    try:
        companies = build_companies([r])
    except Exception:
        return {"bs": False, "pl": False}
    for co in companies:
        for y in co["years"]:
            for sec, has in (("bs", y.has_bs), ("pl", y.has_pl)):
                mine = [c for c in y.checks if c[0].startswith("P&L") == (sec == "pl")]
                seen[sec] = seen[sec] or has
                if has and (not mine or not all(passed(c[1]) for c in mine)):
                    ok[sec] = False
    return {sec: ok[sec] and seen[sec] for sec in ok}     # a statement page that gave no figures is not ok


def _extract_document(raw: bytes, name: str, model: str, progress=None, pages=None) -> DocResult:
    from blueprints.assistant import _detect_units
    r = DocResult(name)
    if pages is None:
        if progress:
            progress(f"Reading {name}…")
        pages, r.how = load_pages(raw, name)
    else:
        r.how = "cached pages"
    pages = [unglue_lines(p) if k == "bs" else p for p, k in zip(pages, _statement_kinds(pages))]  # partners' capital lines
    r.pages = pages
    _, r.amounts = tag_pages(pages)
    kinds = _statement_kinds(pages)
    bs_pages, pl_pages = _pages_of(kinds, "bs"), _pages_of(kinds, "pl")

    unit = _detect_units("\n".join(f"[Page {i}/{len(pages)}]\n{p}" for i, p in enumerate(pages, 1)))
    if unit.get("unit"):
        r.unit, r.factor, r.unit_note = unit["unit"], float(unit["factor"]), unit.get("note", "")

    # statement year: the latest period-end date in the Balance Sheet / P&L column headers
    cols_by_page = {i + 1: page_columns(p) for i, p in enumerate(pages)}
    firsts = [f[0] for p in bs_pages + pl_pages for c in cols_by_page[p].values() for f in [[y for y in c if y]] if f]
    if not firsts:
        r.notes.append("The statement year could not be read from the Balance Sheet / P&L headers.")
        return r
    r.fy_current = Counter(firsts).most_common(1)[0][0]
    r.single_period = all(len([y for y in c if y]) < 2 for p in bs_pages + pl_pages for c in cols_by_page[p].values())

    if progress:
        progress(f"Classifying the Balance Sheet lines of {name}…")
    bs_rows, bs_ans = _classify_statement(model, pages, r.amounts, bs_pages, BS_BUCKETS, name, "bs")
    if progress:
        progress(f"Classifying the Profit & Loss lines of {name}…")
    pl_rows, pl_ans = _classify_statement(model, pages, r.amounts, pl_pages, PL_BUCKETS, name, "pl")

    ident = bs_ans if (bs_ans.get("company_name") or "").strip() else pl_ans
    r.company = (ident.get("company_name") or "").strip()
    # the legal form printed in the name ('Pvt Ltd' / 'Limited' / 'LLP') outranks the model's entity type
    r.entity = ("llp" if re.search(r"\bl\.?l\.?p\b", r.company, re.I) else
                "company" if re.search(r"\b(?:limited|ltd|pvt)\b", r.company, re.I) else
                ident.get("entity_type") or "unknown")
    r.pan = pick_pan("\n".join(pages), ident.get("pan") or "", r.entity)

    sections = _note_sections(pages, kinds, {a.note for a in r.amounts.values() if a.note and a.page in bs_pages})
    by_line = defaultdict(list)
    for a in r.amounts.values():
        by_line[(a.page, a.line_no)].append(a)

    def add(section, rows, ans, buckets, with_group):
        out = []
        for row in rows:
            got = ans.get(row.id)
            if got is None:
                continue
            bucket, in_group = (got.get("bucket"), got.get("inside_a_group_above")) if with_group else (got, False)
            if section == "pl" and bucket in ("not_an_amount", "subtotal", "other", None) \
                    and _PAT_LABEL.search(row.label or "") and not _EPS_LABEL.search(row.label or ""):
                r.notes.append(f"'{row.label}' (page {row.page}): read as PAT (its printed label).")
                bucket = "pat"
            if bucket == "other_expenses" and section == "pl" and not in_group:   # own template columns (Interest Cost, Depreciation)
                if _DEPRECIATION_LABEL.search(row.label or ""):
                    bucket = "depreciation"
                elif _INTEREST_PAID_LABEL.search(row.label or "") and not re.search(r"penalt|late\s+fee", row.label or "", re.I):
                    bucket = "interest_cost"
            if bucket == "pat" and re.search(r"comprehensive", row.label or "", re.I):
                bucket = "subtotal"     # total comprehensive income = PAT + other comprehensive income, not PAT
            if bucket == "pbt" and re.search(r"before\s+dep", row.label or "", re.I):
                bucket = "subtotal"     # 'Profit before Depreciation' is not profit before tax
            if section == "pl" and bucket not in ("pat", "pbt", "tax", "not_an_amount", "subtotal", "other", None) \
                    and _OCI_ITEM_LABEL.search(row.label or ""):
                # Ind AS other comprehensive income ('Remeasurement of defined benefit obligation') sits below
                # PAT: not income or an expense of the year (it also made the income group end at the OCI line)
                r.notes.append(f"'{row.label}' (page {row.page}) is other comprehensive income, not a P&L "
                               f"{bucket.replace('_', ' ')} line — not used.")
                continue
            if section == "pl" and bucket in ("not_an_amount", "subtotal", "other", None) \
                    and re.search(r"^\W*(?:[ivx]+\.?\s+)?(?:net\s+)?profit\b.{0,30}\bbefore\s+(?:income\s+)?tax", row.label or "", re.I) \
                    and not re.search(r"exceptional|extraordinary", row.label or "", re.I):
                bucket = "pbt"
            if bucket in ("not_an_amount", "subtotal", "other", None):
                continue
            ruled = mapping_rule(bucket, row.label)
            if ruled:
                r.notes.append(f"'{row.label}' (page {row.page}): {bucket} → {ruled} (credit team rule).")
                bucket = ruled
            if section == "bs" and row.page in bs_pages and row.side is None and not row.lone:
                sec = bs_section(pages, bs_pages, row.page, row.line_no)
                moved = section_bucket(bucket, sec, row.label)
                if moved != bucket:
                    r.notes.append(f"'{row.label}' (page {row.page}) is printed under '{_SECTION_NAME[sec]}': "
                                   f"{bucket} → {moved}.")
                    bucket = moved
            if bucket == "share_capital" and _NOT_CAPITAL.search(row.label or ""):
                r.notes.append(f"'{row.label}' (page {row.page}): part of the profit & loss balance — reserves, not share capital.")
                bucket = "reserves"
            if bucket in ("secured_loans_current", "secured_loans_noncurrent") and not _TENURE_LABEL.search(row.label or ""):
                r.notes.append(f"'{row.label}' (page {row.page}): the loan's tenure is not printed — shown as "
                               f"{'current (working capital)' if bucket.endswith('_current') else 'long-term (term loan)'} "
                               f"secured loans; please check.")
            if bucket == "tax" and (_NOT_PL_TAX.search(row.label or "") or kinds[row.page - 1] == "tax"):
                if section == "pl" and kinds[row.page - 1] == "pl" and _PAID_TAX_EXPENSE.search(row.label or ""):
                    r.notes.append(f"'{row.label}' (page {row.page}) is listed among the P&L expenses — counted as "
                                   f"other expenses, not as Tax.")
                    bucket = "other_expenses"
                else:
                    r.notes.append(f"'{row.label}' (page {row.page}) is not a P&L tax line — not used as Tax.")
                    continue
            if section == "pl" and _EPS_LABEL.search(row.label or ""):
                r.notes.append(f"'{row.label}' (page {row.page}) is earnings per share — not used as {bucket}.")
                continue
            cols = cols_by_page[row.page].get(row.line_no, [])
            assign, alt = row_years(row, cols, r.fy_current, r.single_period)
            if bucket == "pat" and r.single_period and len(row.amounts) > 1 and not any(a.nil for a in row.amounts):
                # one year, a share and the total on one line ('Jatinder Sethi | 79,28,979.39 | 1,58,57,958.79'):
                # the profit is the total, printed last
                assign = {r.fy_current: row.amounts[-1]}
            in_notes = _note_figures(row, assign, sections, by_line, cols_by_page) \
                if section == "bs" and bucket not in PRINTED else {}
            for fy, amt in assign.items():
                if bucket == "change_in_inventories" and section == "pl" and _income_side(pages[row.page - 1], row.line_no):
                    amt = Amount(**{k: getattr(amt, k) for k in Amount.__slots__})
                    amt.negative = not amt.negative     # printed among the income lines: the opposite sign of an expense
                if bucket == "depreciation" and section == "pl" and amt.negative:
                    amt = Amount(**{k: getattr(amt, k) for k in Amount.__slots__})
                    amt.negative = False    # '(4,04,428.10)' printed as a deduction: depreciation is always an expense
                if section == "bs" and _LESS_LABEL.match(row.label or "") and not amt.negative and not amt.nil:
                    amt.negative = True     # 'Less: Depn @40% | 1,17,414.00 | 2,66,140.14' is a deduction
                alt_fy = next(iter(alt)) if alt else None
                c = Contribution(PRINTED.get(bucket, bucket), amt, row, name, alt_fy)
                c.in_group = in_group
                c.note_alt = in_notes.get(fy)
                out.append((fy, c))
                if section:
                    r.sections[fy].add(section)
        return out

    _fix_sides(bs_rows, bs_ans, False, r)
    _fix_sides(pl_rows, pl_ans, True, r)
    _below_gross_profit(pl_rows, pl_ans, r)
    if _is_tally(pl_rows):
        pl_ans = _tally_pl(pl_rows, r)
    if _is_tally(bs_rows):
        _tally_bs_labels(bs_rows, bs_ans, r)
        _tally_bs_fixed_assets(bs_rows, bs_ans, r)
    stmt = add("bs", bs_rows, bs_ans, BS_BUCKETS, False) + add("pl", pl_rows, pl_ans, PL_BUCKETS, True)
    stmt = _grand_totals(stmt, r)
    stmt = _drop_subtotals(stmt, r)
    stmt = _net_current_assets_layout(stmt, r, pages, bs_pages)

    # P&L: a field taken from group lines when it has one, else from the items inside a group
    by_fy_field = defaultdict(list)
    for fy, c in stmt:
        by_fy_field[(fy, c.field)].append(c)
    for (fy, field), cs in by_fy_field.items():
        top = [c for c in cs if not c.in_group]
        if field in ("pbt", "pat") and len(top) > 1:     # the last one printed; a printed 0 only when nothing else is
            top = [max([c for c in top if c.amount.value] or top, key=lambda c: (c.row.page, c.row.line_no))]
        elif top:
            # group items above the first group line of the field belong to no group line of it (items under
            # an amount-less 'Indirect Expenses' heading on page 1, more expense lines on page 2): kept
            first = min((c.row.page, c.row.line_no) for c in top)
            top = top + [c for c in cs if c.in_group and (c.row.page, c.row.line_no) < first]
        r.contrib[fy] += top or cs
        r._identity.setdefault(fy, []).extend(top)

    want_loans = any(c.field.startswith("borrowings") for cs in r.contrib.values() for c in cs)
    want_cogs = any(c.field == "cost_of_goods_sold" for cs in r.contrib.values() for c in cs)
    note_pages = _note_pages(pages, kinds, want_loans, want_cogs)
    if note_pages:
        if progress:
            progress(f"Reading the notes of {name} (borrowings / cost of goods sold)…")
        n_rows, n_ans = _classify_notes(model, pages, r.amounts, note_pages, name)
        _apply_note_splits(r, n_rows, n_ans, cols_by_page, pages, kinds)
    # whatever borrowing line could not be split stays as printed: secured / unsecured from its own note's
    # heading when that note names only one kind for this tenure ('B Current — Unsecured debentures'),
    # else shown as secured and flagged
    for fy, cs in r.contrib.items():
        for c in cs:
            if c.field.startswith("borrowings"):
                tenure = "noncurrent" if c.field.endswith("noncurrent") else "current"
                kind = _note_only_security(pages, kinds, c, tenure)
                c.field = f"{kind or 'secured'}_loans_{tenure}"
                if c.amount.nil or not c.amount.value:
                    continue
                if kind:
                    r.notes.append(f"FY {fy_label(fy)}: '{c.row.label}' (page {c.row.page}) — its note's heading says "
                                   f"{kind.capitalize()}, so it is shown as {kind} {tenure} loans.")
                    continue
                r.notes.append(f"FY {fy_label(fy)}: '{c.row.label}' (page {c.row.page}) — the notes do not split it into "
                               f"secured / unsecured, so it is shown as secured {tenure} loans; please check.")
    return r


LEFT_BS = set(LIABILITY_BUCKETS) | {"borrowings_current", "borrowings_noncurrent", "total_liabilities"}
RIGHT_BS = set(ASSET_BUCKETS) | {"total_assets"}
RIGHT_PL = {"turnover", "other_income", "closing_stock_pl"}
LEFT_PL = set(PL_BUCKETS) - RIGHT_PL - {"subtotal", "not_an_amount", "pbt", "pat"}


def _fix_sides(rows, ans, pl, r):
    """T-format: of two rows on one line the first is the left side, the second the right; a line
    with one row is on the side its 'To …' (debit) / 'By …' (credit) says, and lines after it without
    either word stay on that side. A row the model put on the wrong side takes the bucket of the row
    above it on its side (a lone P&L row: other expenses / other income)."""
    left, right = (LEFT_PL, RIGHT_PL) if pl else (LEFT_BS, RIGHT_BS)
    get = (lambda v: v.get("bucket") if isinstance(v, dict) else v)
    lines = defaultdict(list)
    for row in rows:
        lines[(row.page, row.line_no)].append(row)
    last = {"L": None, "R": None}
    run = None              # side of the current run of one-row lines ('To …' = debit / left, 'By …' = credit / right)
    for key in sorted(lines):
        group = lines[key]
        if len(group) != 2:
            if len(group) == 1:
                lab = (group[0].label or "").strip()
                run = "L" if re.match(r"(?i)to\s", lab) else "R" if re.match(r"(?i)by\s", lab) else run
                side = group[0].side or run
                sided = [(side, group[0])] if side else []
            else:
                run, sided = None, []
        else:
            run, sided = None, list(zip("LR", group))
        for side, row in sided:
            b = get(ans.get(row.id))
            if b in ("total_assets", "total_liabilities"):      # both sides print the same grand total
                continue
            want, wrong = (left, right) if side == "L" else (right, left)
            lone = len(group) == 1
            if lone and not pl:
                # a lone Balance Sheet row: copying the bucket above it could pass the totals with the
                # figure in the wrong field — the model's bucket stays, and a wrong one fails the check
                if b in want:
                    last[side] = b
                continue
            if pl and b in wrong and _CARRIED.search(row.label or ""):
                ans[row.id] = {"bucket": "subtotal", "inside_a_group_above": False}   # 'Gross Profit c/d', 'Total'
                continue
            if b in wrong and (last[side] or pl):
                # a P&L row takes its side's plain bucket: copying the row above could make an income line
                # closing stock, a salary / interest line, or drop it as an item inside a group
                new = ("other_expenses" if side == "L" else "other_income") if pl else last[side]
                ans[row.id] = {"bucket": new, "inside_a_group_above": False} if pl else new
                r.notes.append(f"'{row.label}' (page {row.page}) is on the {'left' if side == 'L' else 'right'} side — "
                               f"{b} → {new}.")
            elif b in want:
                last[side] = b


_CARRIED = re.compile(r"\bc\s*/\s*[df]\b|\bb\s*/\s*[df]\b|carried|brought|^\W*total\b|gross\s+profit", re.I)


_TALLY_GROUPS = re.compile(r"^(sales|purchase)\s+accounts?|^(in)?direct\s+(expenses|incomes?)|^loans\s*\(?\s*liabilit|"
                           r"^capital\s+account|^current\s+(liabilities|assets)|^loans\s*&\s*advances", re.I)
_TALLY_PL = [(re.compile(r"^sales\s+accounts?", re.I), "turnover"),
             (re.compile(r"^purchase\s+accounts?", re.I), "purchases"),
             (re.compile(r"^direct\s+expenses", re.I), "direct_expenses"),
             (re.compile(r"^direct\s+incomes?", re.I), "other_income"),
             (re.compile(r"^indirect\s+expenses", re.I), "other_expenses"),
             (re.compile(r"^indirect\s+incomes?", re.I), "other_income"),
             (re.compile(r"^opening\s+stock", re.I), "opening_stock"),
             (re.compile(r"^closing\s+stock", re.I), "closing_stock_pl"),
             (re.compile(r"^net+\s+(profit|loss)", re.I), "pat")]
_TALLY_ITEMS = [(re.compile(r"^(?!.*\b(?:fd|fdr|deposits?)\b).*\bint(?:erest|t)\.?\b(?!.*(?:rec|income|earned|fd\b|deposit))", re.I),
                 "interest_cost"),
                (re.compile(r"\bdep(?:reciation|\.?\s*exp)", re.I), "depreciation"),
                (re.compile(r"income\s*tax|provision\s+for\s+tax|current\s+tax", re.I), "tax")]


_TALLY_BS = [(re.compile(r"^sundry\s+creditors", re.I), "sundry_creditors"),
             (re.compile(r"^sundry\s+debtors", re.I), "sundry_debtors"),
             (re.compile(r"^duties\s*&\s*taxes|^provisions?$", re.I), "other_current_liabilities"),
             (re.compile(r"^cash[-\s]*in[-\s]*hand|^bank\s+accounts?$", re.I), "cash"),
             (re.compile(r"^closing\s+stock|^stock[-\s]*in[-\s]*hand", re.I), "closing_stock"),
             (re.compile(r"^reserves?\s*&\s*surplus|^profit\s*&\s*los+\s*a/?c", re.I), "reserves"),
             (re.compile(r"^share\s+capital", re.I), "share_capital"),
             (re.compile(r"^bank\s+o\.?d\.?\b", re.I), "secured_loans_current"),
             (re.compile(r"^deposits\s*\(?\s*asset", re.I), "other_current_assets"),
             (re.compile(r"^loans\s*&\s*advances\s*\(?\s*asset", re.I), "short_term_loans_advances")]


_GP_BD = re.compile(r"(?i)^(?:by\s+)?gross\s+profit(?:\s+b/?d|\s+brought)?\b")


def _below_gross_profit(rows, ans, r):
    """Trading and P&L account: after the gross profit is carried down ('By Gross Profit' / 'Gross
    Profit b/d') every expense is indirect, so it is not a direct expense / purchase / stock line."""
    get = (lambda v: v.get("bucket") if isinstance(v, dict) else v)
    order = sorted(rows, key=lambda x: (x.page, x.line_no, x.amounts[0].pos))
    start = next((i for i, row in enumerate(order) if _GP_BD.match((row.label or "").strip())
                  and not re.search(r"(?i)c/?d|carried", row.label or "")), None)
    if start is None:
        return
    for row in order[start + 1:]:
        b = get(ans.get(row.id))
        if b in ("direct_expenses", "purchases", "opening_stock"):
            ans[row.id] = {**ans[row.id], "bucket": "other_expenses"} if isinstance(ans[row.id], dict) else "other_expenses"
            r.notes.append(f"'{row.label}' (page {row.page}) is below the gross profit line — an indirect expense, "
                           f"{b} → other_expenses.")


def _tally_bs_labels(rows, ans, r):
    """Tally's ledger groups have fixed names; a row printed under one of them is that bucket,
    whatever the model said (it sometimes takes 'Sundry Creditors' for a heading)."""
    for row in rows:
        field = next((f for rx, f in _TALLY_BS if rx.search((row.label or "").strip())), None)
        if field and ans.get(row.id) != field:
            r.notes.append(f"'{row.label}' (page {row.page}) is Tally's '{row.label}' group — {ans.get(row.id)} → {field}.")
            ans[row.id] = field


def _tally_bs_fixed_assets(rows, ans, r):
    """Tally prints the assets side in a fixed order: Fixed Assets, then Investments / Current
    Assets. An asset row between the 'Fixed Assets' heading and the next of those headings is a
    fixed asset. The headings are looked for in the page text (a heading often has no amount of
    its own, so it is not a row); without a 'Fixed Assets' heading nothing is changed."""
    start = re.compile(r"^fixed\s+assets?\b", re.I)
    stop = re.compile(r"^(investments?|current\s+assets|loans\s*&\s*advances|deposits)\b", re.I)
    begin = end = None
    for p in sorted({row.page for row in rows}):
        for i, line in enumerate(r.pages[p - 1].split("\n")):
            cells = [c.strip() for c in line.split("|")]
            if begin is None and any(start.search(c) for c in cells):
                begin = (p, i)
            elif begin is not None and end is None and any(stop.search(c) for c in cells):
                end = (p, i)
    if begin is None:
        return
    for row in sorted(rows, key=lambda x: (x.page, x.line_no, x.amounts[0].pos)):
        if (row.page, row.line_no) < begin or (end and (row.page, row.line_no) >= end):
            continue
        row.fixed_block = True
        if any(rx.search((row.label or "").strip()) for rx, _ in _TALLY_BS):   # a named Tally group stays itself
            continue
        b = ans.get(row.id)
        if b in ASSET_BUCKETS and b != "fixed_assets":
            ans[row.id] = "fixed_assets"
            r.notes.append(f"'{row.label}' (page {row.page}) is listed under Fixed Assets in the Tally layout — {b} → fixed_assets.")


def _is_tally(rows) -> bool:
    return sum(bool(_TALLY_GROUPS.search(r.label or "")) for r in rows) >= 2


def _tally_pl(rows, r):
    """Tally P&L: the printed group lines (Sales Accounts, Purchase Accounts, Direct / Indirect
    Expenses and Incomes, Opening / Closing Stock, Nett Profit) give the template figures and the
    profit check; interest, depreciation and tax come from the items listed inside the groups.
    Decided here from Tally's fixed group names, not by the model."""
    ans = {}
    for row in rows:
        label = re.sub(r"(?i)^\W*(?:add|less)\s*:?\s*", "", (row.label or "").strip())   # 'Add: Purchase Accounts'
        field = next((f for rx, f in _TALLY_PL if rx.search(label)), None)
        if field:
            ans[row.id] = {"bucket": field, "inside_a_group_above": False}
            continue
        item = next((f for rx, f in _TALLY_ITEMS if rx.search(label)), None)
        ans[row.id] = {"bucket": item or "not_an_amount", "inside_a_group_above": True}
    r.notes.append("Tally-format P&L: figures taken from its group lines; interest / depreciation / tax from the items.")
    return ans


def _income_side(page: str, line_no: int) -> bool:
    """A line of a vertical P&L printed under 'Income' and above 'Expenditure' / 'Expenses'."""
    lines = page.split("\n")
    inc = next((i for i, l in enumerate(lines) if re.match(r"^\W*(?:[ivx]+\W+)?(?:income|revenue)\W*$", l, re.I)), None)
    exp = next((i for i, l in enumerate(lines) if re.match(r"^\W*(?:[ivx]+\W+)?(?:expenditure|expenses)\W*:?\W*$", l, re.I)), None)
    return inc is not None and exp is not None and inc < line_no < exp


_LESS_CL = re.compile(r"less\W*current\s+liabilities", re.I)
_NET_CA = re.compile(r"net\s+current\s+assets", re.I)


def _net_current_assets_layout(stmt, r, pages, bs_pages):
    """Old vertical layout: 'Application of funds' deducts 'Less: Current liabilities' from current
    assets ('Net Current Assets'), so the printed total (sources = application) is net. The template
    wants gross: the total is printed total + those current liabilities, and the net total line printed
    a second time at the foot of the page is not an asset."""
    for pno in bs_pages:
        lines = pages[pno - 1].split("\n")
        a = next((i for i, l in enumerate(lines) if _LESS_CL.search(l)), None)
        b = next((i for i, l in enumerate(lines) if _NET_CA.search(l)), None)
        if a is None or b is None or b < a:
            continue
        on_page = [x for x in r.amounts.values() if x.page == pno and not x.nil and not x.own]
        counts = Counter(round(x.value, 2) for x in on_page)
        repeated = [v for v, n in counts.items() if n >= 2]
        if not repeated:
            continue
        net = max(repeated)
        out = []
        for fy in {fy for fy, _ in stmt}:
            cl = [c for f, c in stmt if f == fy and c.row.page == pno and a <= c.row.line_no < b
                  and c.field in LIABILITY_BUCKETS and not c.amount.nil]
            if not cl:
                continue
            gross = net + sum(c.amount.signed() for c in cl)
            r.notes.append(f"FY {fy_label(fy)}: the Balance Sheet (page {pno}) deducts current liabilities from current "
                           f"assets; its printed total {inr(net)} is net — the gross total {inr(gross)} (with the current "
                           f"liabilities) is used for the checks.")
            shown = Amount(id=f"nca{pno}", page=pno, line_no=b, pos=0, text=inr(gross), value=gross, alt=None,
                           negative=False, label="(gross total: printed total + current liabilities)", nil=False,
                           own=False, note=None, alt_why=None)
            row = Row(f"nca{pno}", pno, b, shown.label, [shown])
            for field in PRINTED.values():
                out.append((fy, Contribution(field, shown, row, r.name)))
        if not out:
            continue
        fys = {fy for fy, _ in out}
        stmt = [(fy, c) for fy, c in stmt if not (fy in fys and (c.field in PRINTED.values() or
                (c.row.page == pno and c.row.line_no == b) or      # the 'Net Current Assets' line itself
                (c.row.page == pno and not c.amount.own and abs(c.amount.value - net) < 0.01)))] + out
    return stmt


def _grand_totals(stmt, r):
    """One printed grand total per year: the largest line the model marked as a total
    (subtotals such as 'Total current liabilities' are sometimes marked too)."""
    keep, best = [], {}
    for fy, c in stmt:
        if c.field in PRINTED.values():
            if fy not in best or abs(c.amount.value) > abs(best[fy].amount.value):
                best[fy] = c
        else:
            keep.append((fy, c))
    for fy, c in best.items():
        for field in PRINTED.values():
            keep.append((fy, Contribution(field, c.amount, c.row, c.doc)))
    return keep


_HEADING = re.compile(r"^(?:\(?[a-z0-9]{1,3}\)?\s*)?(?:non[- ]?current|current)\s+(?:assets|liabilities)$|^(?:sub[- ]?)?total\b|"
                      r"shareholders'?\s*funds$|^\(no text", re.I)
_FAMILIES = [set(LIABILITY_BUCKETS) | {"borrowings_current", "borrowings_noncurrent"}, set(ASSET_BUCKETS),
             {"turnover", "other_income"},
             set(PL_BUCKETS) - {"turnover", "other_income", "subtotal", "not_an_amount", "pbt", "pat", "closing_stock_pl"}]


def _drop_subtotals(stmt, r):
    """A counted line equal to the sum of the counted lines right below it (a group line above
    its items) or right above it (a subtotal under its items), on the same side, is a subtotal:
    counting it too would double the figure. Detected here, in code."""
    out = list(stmt)
    for fam in _FAMILIES:
        for fy in {fy for fy, _ in stmt}:
            seq = sorted([c for f, c in stmt if f == fy and c.field in fam and not c.in_group and not c.amount.nil],
                         key=lambda c: (c.row.page, c.row.line_no, c.amount.pos))
            vals = [c.amount.signed() for c in seq]
            drop = set()
            for i, c in enumerate(seq):
                if abs(vals[i]) < 1:
                    continue
                lab = c.row.label or ""
                need = 1 if (_TALLY_GROUPS.search(lab) or re.match(r"(?i)investments?$", lab) or _HEADING.search(lab)) else 2
                for rng in (range(i + 1, len(seq)), range(i - 1, -1, -1)):
                    total, n = 0.0, 0
                    for j in rng:
                        if j in drop:
                            continue
                        total += vals[j]
                        n += 1
                        if n >= need and abs(total - vals[i]) <= max(1.0, abs(vals[i]) * 1e-7):
                            drop.add(i)
                            break
                        if abs(total) > abs(vals[i]) * 1.5 + 1:
                            break
                    if i in drop:
                        break
            for i in drop:
                c = seq[i]
                r.notes.append(f"FY {fy_label(fy)}: '{c.row.label}' {c.amount.text} (page {c.row.page}) is the total of the "
                               f"lines next to it — not counted again.")
                out = [(f, x) for f, x in out if x is not c]
    return out


def _sum(cs, factor=1.0):
    return sum(c.amount.signed() for c in cs) * factor


_NOTE_REF_IN_LABEL = re.compile(r"(?:^|\s)(\d{1,2})[A-Za-z]?\s*$")      # 'i. Borrowings 15A' -> '15'
_NOTE_TOTAL_LABEL = re.compile(r"^[\W_]*(?:sub[\s-]*)?total\b", re.I)
_NOTE_TENURE_HEAD = re.compile(r"^[\W_]*(?:[a-z]\W?\s+|[ivx]+\W\s*|\(?[a-z]\)\s*)?(non[\s-]*current|long[\s-]*term|current|short[\s-]*term)\b"
                               r"(?:\s+(?:borrowings?|portion|maturities|loans?))?[\W_]*$", re.I)
_NOTE_SECURITY_HEAD = re.compile(r"^[\W_]*(?:[a-z]\W?\s+|[ivx]+\W\s*|\(?[a-z]\)\s*)?(unsecured|secured)\b[^|\d]{0,40}$", re.I)


def _loan_note_lines(r: DocResult, pages, kinds):
    """{(page, line_no): text} of the note(s) the Balance Sheet borrowing lines point to ('Borrowings 15A'
    -> note 15), or None when those lines name no note that can be found (then every notes page is used)."""
    refs = set()
    for cs in r.contrib.values():
        for c in cs:
            if c.field.startswith("borrowings"):
                n = re.match(r"\d{1,2}", str(c.amount.note or ""))
                m = _NOTE_REF_IN_LABEL.search(c.row.label or "")
                refs.add(n.group(0) if n else (m.group(1) if m else None))
    refs.discard(None); refs.discard("")
    if not refs:
        return None
    secs = _note_sections(pages, kinds, refs)
    lines = {}
    for ref in refs:
        for sec in secs.get(ref, []):
            for pg, ln, txt in sec:
                lines[(pg, ln)] = txt
    return lines or None


def _loan_note_context(lines, page, line_no):
    """(tenure 'current'/'noncurrent' or None, 'secured'/'unsecured' or None) from the headings above an
    item inside its note ('A Non-current' / 'B Current', 'Unsecured debentures')."""
    tenure = security = None
    keys = sorted(k for k in lines if k < (page, line_no))
    for k in reversed(keys):
        t = lines[k].replace("|", " ").strip()
        if security is None:
            m = _NOTE_SECURITY_HEAD.match(t)
            if m:
                security = m.group(1).lower()
        if tenure is None:
            m = _NOTE_TENURE_HEAD.match(t)
            if m:
                w = m.group(1).lower()
                tenure = "noncurrent" if w.startswith(("non", "long")) else "current"
        if tenure and security:
            break
    return tenure, security


def _note_only_security(pages, kinds, c, tenure):
    """'secured' / 'unsecured' when the note this statement line points to prints exactly one kind of
    security heading for the line's tenure (the 'A Non-current' / 'B Current' part of the note), else None."""
    n = re.match(r"\d{1,2}", str(c.amount.note or ""))
    m = _NOTE_REF_IN_LABEL.search(c.row.label or "")
    ref = n.group(0) if n else (m.group(1) if m else None)
    if not ref or pages is None or kinds is None:
        return None
    lines = {(pg, ln): txt for sec in _note_sections(pages, kinds, {ref}).get(ref, []) for pg, ln, txt in sec}
    seen = set()
    for k in sorted(lines):
        hm = _NOTE_SECURITY_HEAD.match(lines[k].split("|")[0].strip())
        if hm and _loan_note_context(lines, *k)[0] in (tenure, None):
            seen.add(hm.group(1).lower())
    return seen.pop() if len(seen) == 1 else None


def _apply_note_splits(r: DocResult, rows, ans, cols_by_page, pages=None, kinds=None):
    """Replace a statement borrowings / cost-of-goods-sold line by its note items, per FY,
    only when the items add up to the statement figure (checked here, in code)."""
    items = defaultdict(list)                    # (fy, group) -> [Contribution]
    ambiguous = []
    loan_lines = _loan_note_lines(r, pages, kinds) if pages is not None and kinds is not None else None
    for row in rows:
        bucket = ans.get(row.id)
        if bucket in (None, "other"):
            continue
        if bucket in LOAN_FIELDS and _EXPENSE_LABEL.search(row.label or ""):
            continue
        ruled = mapping_rule(bucket, row.label)
        if ruled:
            bucket = ruled
        if bucket in LOAN_FIELDS and loan_lines is not None:
            # only the note the Balance Sheet line points to; its own total is not an item;
            # the note's headings ('B Current', 'Unsecured ...') outrank the model's guess
            if (row.page, row.line_no) not in loan_lines or _NOTE_TOTAL_LABEL.match(row.label or ""):
                continue
            tenure, security = _loan_note_context(loan_lines, row.page, row.line_no)
            new = f"{security or bucket.split('_')[0]}_loans_{tenure or bucket.rsplit('_', 1)[1]}"
            if new in LOAN_FIELDS and new != bucket:
                said = " / ".join(x for x in ({"unsecured": "Unsecured", "secured": "Secured"}.get(security),
                                              {"noncurrent": "Non-current", "current": "Current"}.get(tenure)) if x)
                r.notes.append(f"'{(row.label or '')[:60]}' (page {row.page}): the note's headings say {said} — "
                               f"{bucket} → {new}.")
                bucket = new
        group = "loans_" + ("noncurrent" if bucket.endswith("noncurrent") else "current") if bucket in LOAN_FIELDS else "cogs"
        cols = cols_by_page[row.page].get(row.line_no, [])
        assign, alt = row_years(row, cols, r.fy_current, r.single_period)
        for fy, amt in assign.items():
            c = Contribution(bucket, amt, row, r.name, next(iter(alt)) if alt else None)
            items[(fy, group)].append(c)
            if alt:
                ambiguous.append((fy, group, c))

    for fy in list(r.contrib):
        for group, stmt_fields in (("loans_current", ["borrowings_current"]), ("loans_noncurrent", ["borrowings_noncurrent"]),
                                   ("cogs", ["cost_of_goods_sold"])):
            stmt = [c for c in r.contrib[fy] if c.field in stmt_fields]
            if not stmt:
                continue
            target = _sum(stmt)
            cand = items.get((fy, group), [])
            # lone amounts printed under two year columns may belong to either year
            cand = cand + [c for (afy, g, c) in ambiguous if g == group and afy != fy and c.alt_fy == fy]
            cand = cand[:14]
            best = None
            for k in range(len(cand), 0, -1):          # most detail first
                for combo in itertools.combinations(cand, k):
                    if abs(_cogs_or_loans(combo, group) - target) <= _tol(target):
                        best = list(combo)
                        break
                if best:
                    break
            if best:
                r.contrib[fy] = [c for c in r.contrib[fy] if c not in stmt] + best
                what = {"loans_current": "short-term borrowings", "loans_noncurrent": "long-term borrowings"}.get(group, "cost of goods sold")
                r.notes.append(f"FY {fy_label(fy)}: {what} split from the note items (they add up to the statement line).")
            elif cand:
                what = {"loans_current": "short-term borrowings", "loans_noncurrent": "long-term borrowings"}.get(group, "cost of goods sold")
                r.notes.append(f"FY {fy_label(fy)}: the note items for {what} do not add up to the statement line — "
                               f"the statement line is used.")


def _cogs_or_loans(cs, group):
    if group.startswith("loans"):
        return _sum(cs)
    sign = {"purchases": 1, "purchase_deductions": -1, "opening_stock": 1, "closing_stock_pl": -1, "direct_expenses": 1}
    return sum(sign.get(c.field, 0) * c.amount.signed() for c in cs)


# ── Companies, values, checks ────────────────────────────────────────────────
_NAME_NOISE = re.compile(r"\b(m/?s\.?|messrs|private|pvt|limited|ltd|llp|the|india|co|company)\b|proprietor.*$", re.I)


def company_key(name: str) -> str:
    n = _NAME_NOISE.sub(" ", (name or "").lower())
    return re.sub(r"[^a-z0-9]+", "", n)[:24]


class FyData:
    """One company-year: field -> value in RUPEES, plus where each came from."""
    def __init__(self, fy):
        self.fy = fy
        self.values, self.sources = {}, defaultdict(list)
        self.contrib, self.identity = [], []
        self.checks, self.notes = [], []
        self.from_notes = {}            # field -> why its figure was taken from a note, not the Balance Sheet
        self.has_bs = self.has_pl = False


def _values(contribs, factor_of):
    v = defaultdict(float)
    for c in contribs:
        v[c.field] += c.amount.signed() * factor_of[c.doc]
    return dict(v)


_NAME_SYN = ((r"&", " and "), (r"\benterprises?\b", "enterprise"), (r"\btrad(?:ers?|ing)\b", "trade"),
             (r"\bindustries\b", "industry"), (r"\bsolutions?\b", "solution"), (r"\bsystems?\b", "system"),
             (r"\btechnolog(?:y|ies)\b", "tech"), (r"\bassociates?\b", "associate"))


def _match_key(name: str) -> str:
    n = (name or "").lower()
    for pat, rep in _NAME_SYN:
        n = re.sub(pat, rep, n)
    return company_key(n)


def _same_name(a: str, b: str) -> bool:
    """Same partner despite spelling / suffix / OCR differences ('ABC Traders' = 'ABC Trading Co. Pvt Ltd')."""
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 5 and long_.startswith(short):
        return True
    from difflib import SequenceMatcher
    return len(short) >= 5 and SequenceMatcher(None, a, b).ratio() >= 0.86


def _group_sections(g):
    return {s for d in g["docs"] for secs in d.sections.values() for s in secs}


def _group_years(g):
    return {fy for d in g["docs"] for fy in d.contrib}


def _merge_into(dst, src, why):
    dst["docs"] += src["docs"]
    dst["pan"] = dst["pan"] or src["pan"]
    if src["named"] and not dst["named"]:      # otherwise keep the Balance Sheet's name
        dst["name"] = src["name"]
    dst["named"] = dst["named"] or src["named"]
    dst["merge_notes"].append(why)
    dst["merge_notes"] += src["merge_notes"]


def group_docs(docs: list[DocResult]) -> list[dict]:
    """Files of the same partner -> one group. Same PAN, or the same name allowing spelling /
    suffix differences. Then a file with no readable name, or a lone Balance Sheet + lone P&L pair
    for the same years, is joined to its partner — with a note saying so."""
    groups = []
    for d in docs:
        key = _match_key(d.company)
        g = next((g for g in groups
                  if (d.pan and d.pan == g["pan"]) or
                  (key and _same_name(key, g["key"]) and not (d.pan and g["pan"] and d.pan != g["pan"]))), None)
        if g is None:
            g = {"key": key or _match_key(d.name), "name": d.company or d.name, "pan": d.pan, "docs": [],
                 "named": bool(key), "merge_notes": []}
            groups.append(g)
        elif g["name"] != (d.company or g["name"]):
            g["merge_notes"].append(f"{d.name} ('{d.company}') was taken as the same partner as '{g['name']}'.")
        g["docs"].append(d)
        g["pan"] = g["pan"] or d.pan
        if d.company and (len(d.company) > len(g["name"]) or not g["named"]):
            g["name"] = d.company
        g["named"] = g["named"] or bool(key)

    def pan_ok(a, b):
        return not (a["pan"] and b["pan"] and a["pan"] != b["pan"])

    # a file whose company name could not be read: if there is only one partner, it is that partner's
    for g in [g for g in groups if not g["named"]]:
        others = [o for o in groups if o is not g and o["named"] and pan_ok(o, g)]
        if len(others) == 1:
            _merge_into(others[0], g, f"{', '.join(d.name for d in g['docs'])}: company name not printed / not read, "
                                      f"taken as {others[0]['name']} (the only partner in this upload).")
            groups.remove(g)

    # Balance Sheet in one file, P&L in another, same years, names differ: join them only when the pair is unambiguous
    while True:
        bs_only = [g for g in groups if _group_sections(g) == {"bs"}]
        pl_only = [g for g in groups if _group_sections(g) == {"pl"}]
        pairs = [(b, p) for b in bs_only for p in pl_only if pan_ok(b, p) and _group_years(b) & _group_years(p)]
        if len(pairs) != 1 or len(bs_only) != 1 or len(pl_only) != 1:
            break
        b, p = pairs[0]
        _merge_into(b, p, f"Balance Sheet ({', '.join(d.name for d in b['docs'])}) and P&L "
                          f"({', '.join(d.name for d in p['docs'])}) were joined as one partner although the "
                          f"names read differ ('{b['name']}' / '{p['name']}') — please confirm.")
        groups.remove(p)
    return groups


def build_companies(docs: list[DocResult]) -> list[dict]:
    """Group files by company and merge them: per FY the Balance Sheet and the P&L each come
    from the file whose own statement year is that FY (another file's comparative column only
    fills a year no file reports as its own)."""
    groups = group_docs(docs)

    companies = []
    for g in groups:
        factor_of = {d.name: d.factor for d in g["docs"]}
        years = []
        for fy in sorted({fy for d in g["docs"] for fy in d.contrib}):
            data = FyData(fy)
            for section, fields in (("bs", set(BS_BUCKETS) | set(PRINTED.values()) | set(LOAN_FIELDS)),
                                    ("pl", set(PL_BUCKETS) | set(COGS_PARTS))):
                cands = sorted((d for d in g["docs"] if section in d.sections.get(fy, ())),
                               key=lambda d: (d.fy_current != fy, -len(d.contrib[fy])))
                if not cands:
                    continue
                src = cands[0]
                setattr(data, "has_" + section, True)
                mine = [c for c in src.contrib[fy] if c.field in fields]
                data.contrib += mine
                data.identity += [c for c in getattr(src, "_identity", {}).get(fy, []) if c.field in fields]
                data.notes += [n for n in src.notes if n.startswith(f"FY {fy_label(fy)}") and n not in data.notes]
            data.values = _values(data.contrib, factor_of)
            data.identity_values = _values(data.identity, factor_of)
            run_checks(data, factor_of)
            years.append(data)
        notes = list(dict.fromkeys(g.get("merge_notes", []) + [n for d in g["docs"] for n in d.notes if not n.startswith("FY ")]))
        companies.append({"name": g["name"], "pan": g["pan"], "years": years, "docs": g["docs"], "notes": notes,
                          "units": {d.name: (d.unit, d.unit_note) for d in g["docs"]}})
    return companies


def inr(x) -> str:
    """Indian digit grouping: 12345678.5 -> '1,23,45,678.50'."""
    neg, x = x < 0, abs(x)
    whole, frac = f"{x:.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    while len(head) > 2:
        tail = head[-2:] + "," + tail
        head = head[:-2]
    return ("-" if neg else "") + (head + "," if head else "") + tail + "." + frac


def _tol(printed):
    # ₹100, or 0.01% of the figure: absorbs paise / rounding, never a missed line item
    return max(100.0, abs(printed or 0) * 1e-4)


def _status(diff, printed, rounding=0.0):
    """'PASS' only when the figures agree exactly (to the paisa). A difference inside the tolerance
    is shown with its size ('PASS within ₹200.00'), never as a clean pass. rounding: what the
    printed unit's rounding can add up to (statements in lakhs / thousands)."""
    tol = max(_tol(printed), rounding)
    if abs(diff) < 0.005:
        return "PASS", ""
    if abs(diff) <= tol:
        return f"PASS within ₹{inr(abs(diff))}", f"; allowed tolerance ₹{inr(tol)}"
    return "FAIL", ""


def passed(status: str) -> bool:
    return status.startswith("PASS")


def _check_list(data: FyData, values, idv):
    out = []
    if data.has_bs:
        ta = sum(values.get(k, 0.0) for k in ASSET_BUCKETS)
        tl = sum(values.get(k, 0.0) for k in LIABILITY_BUCKETS)
        for label, mine, key in (("Total Asset = printed Balance Sheet total", ta, "bs_total_assets_printed"),
                                 ("Total Liabilities = printed Balance Sheet total", tl, "bs_total_liabilities_printed")):
            printed = values.get(key)
            if printed is None:
                out.append((label, "NOT CHECKED", "the printed total was not found", True))
            else:
                diff = mine - printed
                st, tol = _status(diff, printed)
                out.append((label, st, f"{inr(mine)} vs printed {inr(printed)} (difference {inr(diff)}{tol})", True))
        pa, pl_ = values.get("bs_total_assets_printed"), values.get("bs_total_liabilities_printed")
        if pa is not None and pl_ is not None:
            da, dl = ta - pa, tl - pl_
            # one side short and the other over by the same amount is a line on the wrong side, not rounding
            # (one rounding step of the printed unit each way — ₹10 in a statement in thousands — is rounding)
            if abs(da) >= 1 and abs(da) > getattr(data, "round_step", 0.01) * 1.001 and abs(da + dl) < 0.01:
                why = (f"; the assets are {inr(abs(da))} {'short' if da < 0 else 'over'} and the liabilities "
                       f"{inr(abs(dl))} {'short' if dl < 0 else 'over'} — a line of {inr(abs(da))} is on the wrong side")
                out[-2:] = [(c[0], "FAIL", re.sub(r"; allowed tolerance[^)]*", "", c[2])[:-1] + why + ")", c[3]) for c in out[-2:]]
    if data.has_pl:
        profit_key = "pbt" if "pbt" in idv else "pat"
        if profit_key in idv and "turnover" in idv:
            cogs = (idv.get("purchases", 0) - idv.get("purchase_deductions", 0) + idv.get("opening_stock", 0)
                    - idv.get("closing_stock_pl", 0) + idv.get("change_in_inventories", 0) + idv.get("direct_expenses", 0)
                    + idv.get("cost_of_goods_sold", 0))
            mine = (idv.get("turnover", 0) + idv.get("other_income", 0) - cogs - idv.get("employee_expenses", 0)
                    - idv.get("interest_cost", 0) - idv.get("depreciation", 0) - idv.get("other_expenses", 0))
            if profit_key == "pat":
                mine -= idv.get("tax", 0)
            printed = idv[profit_key]
            diff = mine - printed
            # each of ~10 lines rounded to the printed unit ('Rs. in lakhs', 2 decimals = ₹1,000 a line)
            step = getattr(data, "round_step", 0.01)
            st, tol = _status(diff, printed, 3 * step if step > 1 else 0.0)
            out.append((f"P&L: income − expenses = printed {'profit before tax' if profit_key == 'pbt' else 'net profit'}",
                        st, f"{inr(mine)} vs printed {inr(printed)} (difference {inr(diff)}{tol})", True))
        else:
            out.append(("P&L: income − expenses = printed profit", "NOT CHECKED", "turnover or profit line not found", True))
        if "pbt" in idv and "pat" in idv:
            diff = idv["pbt"] - idv.get("tax", 0) - idv["pat"]
            step = getattr(data, "round_step", 0.01)
            st, tol = _status(diff, idv["pat"], 2 * step if step > 1 else 0.0)
            out.append(("P&L: profit before tax − Tax = PAT", st,
                        f"{inr(idv['pbt'])} − {inr(idv.get('tax', 0))} vs {inr(idv['pat'])} (difference {inr(diff)}{tol})", True))
        elif "pbt" in idv:
            out.append(("P&L: profit before tax − Tax = PAT", "NOT CHECKED", "no profit-after-tax line was found", True))
    return out


_REPAIR_TOL = 100.0     # ₹: a repair is kept only if it makes a failing check agree to within this


def _diff(check):
    m = re.search(r"difference (-?[\d,.]+)", check[2])
    return abs(float(m.group(1).replace(",", ""))) if m else 0.0


def run_checks(data: FyData, factor_of):
    """Code-only validation. When a check fails, these code repairs are tried; one is kept only
    if it turns a failing check into a pass within ₹100 without breaking another check:
      - the note's figure for Balance Sheet lines whose figure differs from their own note (the
        Balance Sheet face does not add up to its printed total but the notes do),
      - the other reading of an ambiguous OCR split ('5 4,92,624' = 54,92,624 or note 5 + 4,92,624),
      - a minus sign the OCR lost on one line,
      - leaving out one or two lines counted twice (a subtotal or a repeated tax line).
    Each kept repair is written into the notes."""
    def other_side(c):
        if c.field in LIABILITY_BUCKETS:
            return "fixed_assets" if c.row.fixed_block else "other_current_assets"
        return "other_current_liabilities"

    def trial(flips=(), signs=(), drops=(), subs=(), moves=()):
        v, idv = dict(data.values), dict(data.identity_values)
        for c in moves:
            amt = c.amount.signed() * factor_of[c.doc]
            v[c.field] = v.get(c.field, 0) - amt
            v[other_side(c)] = v.get(other_side(c), 0) + amt
        for c, delta in ([(c, (c.note_alt[0].signed() - c.amount.signed()) * factor_of[c.doc]) for c in subs] +
                         [(c, (c.amount.signed(c.amount.alt) - c.amount.signed()) * factor_of[c.doc]) for c in flips] +
                         [(c, -2 * c.amount.signed() * factor_of[c.doc]) for c in signs] +
                         [(c, -c.amount.signed() * factor_of[c.doc]) for c in drops]):
            v[c.field] = v.get(c.field, 0) + delta
            if c in data.identity:
                idv[c.field] = idv.get(c.field, 0) + delta
        return v, idv, _check_list(data, v, idv)

    paise = any("." in (c.amount.text or "") for c in data.contrib if not c.amount.nil)
    data.round_step = (0.01 if paise else 1.0) * max(factor_of.values() or [1.0])   # last printed digit, in rupees
    checks = _check_list(data, data.values, data.identity_values)
    printed = max([abs(data.values.get(k) or 0) for k in PRINTED.values()] + [0])
    repair_tol = max(_REPAIR_TOL, printed * 1e-5)
    for _round in range(3):
        failing = {ch[0] for ch in checks if ch[1] == "FAIL"}
        if not failing:
            break
        amb = [c for c in data.contrib if c.amount.alt is not None][:6]
        # headings / text-less lines first: a misplaced subtotal is likelier than a doubled item
        pool = sorted((c for c in data.contrib if c.field not in PRINTED.values() and not c.amount.nil),
                      key=lambda c: not _HEADING.search(c.row.label or ""))
        # the notes first: printed evidence, fewest lines replaced first
        noted = [c for c in data.contrib if c.note_alt is not None and c.via_note is None][:10]
        # lone lines of a two-sided page whose side the line does not show (both sides must then agree exactly)
        lone = [c for c in data.contrib if c.row.lone and (c.field in LIABILITY_BUCKETS or c.field in ASSET_BUCKETS)
                and not c.amount.nil][:24]
        attempts = [((), (), (), s) for k in range(1, len(noted) + 1) for s in itertools.combinations(noted, k)] + \
                   [((c,), (), (), ()) for c in amb] + [((), (c,), (), ()) for c in pool if c.amount.signed() > 0] + \
                   [((), (), d, ()) for k in (1, 2) for d in itertools.combinations(pool, k)]
        attempts = [a + ((),) for a in attempts]
        bs_checks = {"Total Asset = printed Balance Sheet total", "Total Liabilities = printed Balance Sheet total"}
        if bs_checks <= failing:        # tried before dropping lines: it must make both sides exact
            n_notes = sum(1 for a in attempts if a[3])
            attempts[n_notes:n_notes] = [((), (), (), (), m) for k in (1, 2, 3) for m in itertools.combinations(lone, k)
                                         if len({other_side(c) in ASSET_BUCKETS for c in m}) == 1]
        for flips, signs, drops, subs, moves in attempts:
            v, idv, res = trial(flips, signs, drops, subs, moves)
            now = {ch[0]: ch for ch in res}
            fixed = [n for n in failing if passed(now[n][1]) and _diff(now[n]) <= repair_tol]
            broken = [ch for ch in res if ch[1] == "FAIL" and ch[0] not in failing]
            if moves:   # a move must make both sides exact, or one side exact and the other closer
                exact = [n for n in bs_checks if passed(now[n][1]) and _diff(now[n]) <= repair_tol]
                before = {ch[0]: ch for ch in checks}
                rest = [n for n in bs_checks if n not in exact]
                if not exact or (rest and _diff(now[rest[0]]) >= _diff(before[rest[0]])):
                    continue
            if fixed and not broken:
                for c in moves:
                    new = other_side(c)
                    data.notes.append(f"FY {fy_label(data.fy)}: '{c.row.label}' {c.amount.text} (page {c.amount.page}) — its "
                                      f"line does not show which side it is on; read as {new} instead of {c.field}, the "
                                      f"only way both sides agree with the printed totals. Please check.")
                    c.field = new
                for c in subs:
                    new, label = c.note_alt
                    shown = lambda a: ("(" + a.text + ")") if a.negative else a.text
                    why = (f"FY {fy_label(data.fy)}: '{c.row.label}' — the Balance Sheet (page {c.amount.page}) shows "
                           f"{shown(c.amount)} but {label} (page {new.page}) shows {shown(new)}. The Balance Sheet lines "
                           f"do not add up to its printed total and the notes' figures do, so the note figure is used "
                           f"(highlighted in the sheet).")
                    data.notes.append(why)
                    data.from_notes.setdefault(c.field, []).append(why)
                    c.via_note = f"{label} (page {new.page}); Balance Sheet showed {shown(c.amount)}"
                    c.amount = new
                for c in flips:
                    if c.amount.alt_why:
                        data.notes.append(f"FY {fy_label(data.fy)}: '{c.row.label}' (page {c.amount.page}) — the first OCR read "
                                          f"{c.amount.text}, {c.amount.alt_why} {inr(c.amount.alt)}; the second reading is used, "
                                          f"the one with which the printed totals agree. Please check.")
                    else:
                        data.notes.append(f"FY {fy_label(data.fy)}: OCR showed '{c.amount.text[0]} {c.amount.text[1:]}' for "
                                          f"'{c.row.label}' — read as {inr(c.amount.alt)}, the reading with which the printed totals agree.")
                    c.amount.value, c.amount.alt = c.amount.alt, None
                for c in signs:
                    data.notes.append(f"FY {fy_label(data.fy)}: '{c.row.label}' {c.amount.text} (page {c.amount.page}) — the "
                                      f"minus sign was lost in the scan; read as negative, the only way the printed totals agree.")
                    c.amount.negative = not c.amount.negative
                for c in drops:
                    data.notes.append(f"FY {fy_label(data.fy)}: '{c.row.label}' {c.amount.text} (page {c.amount.page}) was "
                                      f"counted twice in {c.field} — left out; the printed totals agree only without it.")
                    data.contrib.remove(c)
                data.values, data.identity_values, checks = v, idv, res
                break
        else:
            break
    data.sources = defaultdict(list)
    for c in data.contrib:
        a = c.amount
        printed = "-" if a.nil else ("(" + a.text + ")" if a.negative else a.text)
        data.sources[c.field].append((c.doc, a.page, c.row.label, printed, a.signed() * factor_of[c.doc],
                                      c.via_note or "Balance Sheet / P&L"))
    data.checks = checks


def verified(data: FyData) -> bool:
    required = [c for c in data.checks if c[3]]
    return bool(required) and all(passed(c[1]) for c in required)


def clean_pass(data: FyData) -> bool:
    """Verified with every check exact and every figure from the statement itself."""
    return verified(data) and all(c[1] == "PASS" for c in data.checks) and not data.from_notes
