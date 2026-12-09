"""Row-per-file extraction for many-file uploads that ask for an Excel with
named columns (e.g. 36 credit-note PDFs -> one row each).

Why: the generic many-file path summarizes every file and then asks the model
to write ALL rows in one final answer. On a 36-PDF upload (2026-12-04) that
final step dropped a row, multiplied one row's figures by 4 and rounded a
total. Here the model only ever sees ONE file and returns ONE JSON row; the
workbook is built by code, so a file can never be skipped or merged, and every
number-like cell is checked against that file's own text (not found -> the
cell is highlighted for review, never silently trusted).

Used by blueprints/assistant.py (General Chat, many-file branch only) and by
the PDF Extractor's Credit Note template (check_row).
"""
import io
import logging
import re

logger = logging.getLogger("apex.rowwise")

NOT_FOUND = "Not found in the document"
_EXCEL_ASK = re.compile(r"\b(excel|xlsx|spreadsheet|sheet|workbook)\b", re.I)
_COLS_AT = re.compile(r"\bcolumns?\b\s*(?:like|as|named|:|-|–)?\s*:?\s*", re.I)
_COLS_END = re.compile(r"(?:\.\s*\n|\n\s*\n|\brules?\s*:|\bnote\s*:|\.\s*$)", re.I)
_FILENAME_COL = re.compile(r"^(file\s*name|filename|source\s*file|file|source)$", re.I)
_NUM_TOKEN = re.compile(r"\d[\d,]*(?:\.\d+)?")
_NUMBER_LIKE = re.compile(r"^[\s(]*[-+−]?\s*(?:₹|rs\.?|inr)?\s*[-+−]?\d[\d,]*(?:\.\d+)?\s*%?\)?\s*$", re.I)
_DATE_LIKE = re.compile(r"^\s*\d{1,4}[/\-.]\d{1,2}[/\-.]\d{1,4}\s*$")


def wanted_columns(user_input: str):
    """Column names when the request is 'make an Excel with these columns', else None.
    Needs an Excel/sheet word AND an explicit list of at least 2 columns."""
    text = user_input or ""
    if not _EXCEL_ASK.search(text):
        return None
    m = _COLS_AT.search(text)
    if not m:
        return None
    rest = text[m.end():]
    end = _COLS_END.search(rest)
    chunk = rest[:end.start()] if end else rest[:600]
    cols = []
    for part in re.split(r",|;|\n|\t|\|", chunk):
        c = re.sub(r"^\s*(?:\d+[.)]|[-*•])\s*", "", part).strip(" .:\"'`")
        c = re.sub(r"^and\s+", "", c, flags=re.I).strip()
        if c and len(c) <= 60 and c.lower() not in {x.lower() for x in cols}:
            cols.append(c)
    return cols if 2 <= len(cols) <= 40 else None


def _schema(columns):
    return {"type": "object",
            "properties": {c: {"type": "string"} for c in columns},
            "required": list(columns), "additionalProperties": False}


def extract_row(name, text, columns, model, user_input, llm_client, num_ctx=None):
    """One file -> one dict {column: value}. Filename-type columns are filled by code."""
    ask = [c for c in columns if not _FILENAME_COL.match(c)]
    system = (
        "You extract ONE row of data from ONE uploaded file for a spreadsheet. The user's full request "
        "(it covers many files; you see only this one) is:\n\"\"\"\n" + user_input + "\n\"\"\"\n\n"
        "Return a JSON object with exactly these keys: " + ", ".join(f'"{c}"' for c in ask) + ".\n"
        "Rules:\n"
        "- Take every value ONLY from this file's text below. Copy numbers, dates and IDs EXACTLY as printed "
        "(same digits, same sign, same decimals) -- never round, add up, multiply or recompute anything.\n"
        "- If the file lists several line items, use the FIRST (main) line item for item-level columns "
        "(e.g. Description, Quantity) and the document totals for total columns.\n"
        f"- If a value is not present in this file, write \"{NOT_FOUND}\".\n"
        "- Follow the user's own rules above (e.g. what to write for an invalid / unreadable file).\n\n"
        f"File name: {name}\nFile text:\n{text}"
    )
    opts = {"temperature": 0.0, "num_predict": 1200}
    if num_ctx:
        opts["num_ctx"] = num_ctx
    res = llm_client.chat(model, [{"role": "system", "content": system},
                                  {"role": "user", "content": "Return the JSON row for this file."}],
                          json_schema=_schema(ask), schema_name="file_row", precise=True,
                          options=opts, timeout=900)
    raw = (res.get("message", {}) or {}).get("content", "") or ""
    import json
    try:
        data = json.loads(raw)
    except ValueError:
        m = re.search(r"\{.*\}", raw, re.S)
        data = json.loads(m.group(0)) if m else {}
    row = {}
    for c in columns:
        row[c] = name if _FILENAME_COL.match(c) else str(data.get(c, "") if data.get(c) is not None else "").strip()
    return row


def _num_set(text):
    out = set()
    for tok in _NUM_TOKEN.findall(text or ""):
        t = tok.replace(",", "")
        out.add(t)
        if "." in t:
            out.add(t.rstrip("0").rstrip("."))
    return out


def check_row(row: dict, text: str, skip=()):
    """Columns whose number/date value does not appear in the file's own text.
    Only number-like and date-like cells are checked; words are left alone."""
    flat = re.sub(r"\s+", " ", text or "")
    nums = _num_set(flat)
    bad = []
    for col, val in row.items():
        v = str(val or "").strip()
        if not v or v == NOT_FOUND or col in skip or _FILENAME_COL.match(col):
            continue
        if not (_NUMBER_LIKE.match(v) or _DATE_LIKE.match(v)):
            continue
        if v in flat:
            continue
        toks = [t.replace(",", "") for t in _NUM_TOKEN.findall(v)]
        if not all(t in nums or (("." in t) and t.rstrip("0").rstrip(".") in nums) for t in toks):
            bad.append(col)
    return bad


def _cell_value(v: str):
    """Amounts (with a comma or decimals) become numbers; IDs and dates stay text."""
    s = (v or "").strip()
    if re.fullmatch(r"[-−]?\s*(?:₹\s*)?\d{1,3}(?:,\d{2,3})*(?:\.\d+)?|[-−]?\d+\.\d+", s) and ("," in s or "." in s):
        try:
            return float(s.replace(",", "").replace("₹", "").replace("−", "-").replace(" ", "")), "#,##0.00"
        except ValueError:
            pass
    if re.fullmatch(r"[-−]?\d{1,5}", s):
        return int(s.replace("−", "-")), "0"
    return s, None


def build_workbook(columns, rows, flags, failed=()) -> bytes:
    """rows: list of {column: value} in upload order; flags: {row_index: [columns]}."""
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Extracted Data"
    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill, head_font = PatternFill("solid", start_color="1E7B4B"), Font(bold=True, color="FFFFFF")
    yellow, red = PatternFill("solid", start_color="FFF2A8"), PatternFill("solid", start_color="F8D0D0")
    for ci, c in enumerate(columns, 1):
        cell = ws.cell(row=1, column=ci, value=c)
        cell.fill, cell.font, cell.border = head_fill, head_font, border
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for ri, row in enumerate(rows):
        for ci, c in enumerate(columns, 1):
            val, fmt = _cell_value(row.get(c, ""))
            cell = ws.cell(row=ri + 2, column=ci, value=val)
            cell.border = border
            if fmt:
                cell.number_format = fmt
            if ri in failed:
                cell.fill = red
            elif c in flags.get(ri, ()):
                cell.fill = yellow
                cell.comment = Comment("This value was not found in the file's text - please check it against the PDF.", "Apex")
    for ci, c in enumerate(columns, 1):
        width = max([len(c)] + [len(str(r.get(c, ""))) for r in rows]) + 2
        ws.column_dimensions[get_column_letter(ci)].width = min(max(width, 12), 60)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{len(rows) + 1}"
    n = len(rows) + 3
    ws.cell(row=n, column=1, value=f"{len(rows)} file(s), one row per file.").font = Font(italic=True, color="666666")
    if flags:
        ws.cell(row=n + 1, column=1, value="Yellow = value not found in that file's text; please check it against the PDF.").font = Font(italic=True, color="666666")
    if failed:
        ws.cell(row=n + 2, column=1, value="Red = the file could not be read.").font = Font(italic=True, color="666666")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def summary_markdown(columns, rows, flags, failed, file_name, saved: bool, total_files: int):
    out = [f"**{file_name}** — {len(rows)} of {total_files} file(s), one row per file"
           + (" — saved to your File Hub." if saved else ".")]
    if failed:
        out.append("")
        out.append("**Could not be read:** " + ", ".join(rows[i].get(next((c for c in columns if _FILENAME_COL.match(c)), columns[0]), "?") for i in sorted(failed)))
    if flags:
        fname_col = next((c for c in columns if _FILENAME_COL.match(c)), None)
        out.append("")
        out.append("**Please check these values** (highlighted yellow — not found in that file's text):")
        for i in sorted(flags)[:15]:
            who = rows[i].get(fname_col) if fname_col else f"Row {i + 1}"
            out.append(f"- {who}: " + ", ".join(f"{c} = {rows[i].get(c)}" for c in flags[i]))
        if len(flags) > 15:
            out.append(f"- …and {len(flags) - 15} more rows (see the yellow cells).")
    else:
        out.append("")
        out.append("Every number and date in the sheet was found in its own file's text.")
    return "\n".join(out)
