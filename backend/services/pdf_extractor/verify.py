"""Post-extraction checks for custom PDF extraction.

The model occasionally (a) skips a line item in a long table and (b) leaves a
header field like Invoice No blank. Both happened on a real 48-line Oura
invoice (2026-10-07): one row dropped -> rows summed to 5,707.04 vs the
printed 5,746.03, and Invoice No came back "". These checks are deterministic
where possible and only call the model again for the specific gap found.
"""
import json
import logging
import re

logger = logging.getLogger("apex.pdf_extractor")

# ── Missing-row detection via item-code pattern ─────────────────────────────
_CODE_KEY_HINTS = ("model", "item", "code", "part", "sku", "material", "article")
_AMOUNT_KEY_HINTS = ("amount", "total", "value", "net")
_AMOUNT_KEY_EXCLUDE = ("unit", "rate", "price", "tax", "gst", "cgst", "sgst", "igst", "vat", "pct", "percent")


def _code_shape(code: str):
    """'JZ90-61615-06' -> regex for [A-Z]{2}\\d{2}-\\d{5}-\\d{2}. None if the
    value doesn't look like a structured code (needs a digit + a letter or
    separator, length >= 5) — plain words or bare numbers are too ambiguous."""
    code = (code or "").strip()
    if len(code) < 5 or " " in code or not re.search(r"\d", code):
        return None
    if not re.search(r"[A-Za-z\-/._]", code):
        return None
    parts = []
    for run in re.findall(r"[A-Za-z]+|\d+|[^A-Za-z\d]", code):
        if run.isalpha():
            parts.append(f"[A-Za-z]{{{len(run)}}}")
        elif run.isdigit():
            parts.append(f"\\d{{{len(run)}}}")
        else:
            parts.append(re.escape(run))
    return "".join(parts)


def _code_key(row_fields, rows):
    for f in row_fields:
        k = f["key"].lower()
        if any(h in k for h in _CODE_KEY_HINTS) and "desc" not in k:
            filled = [r.get(f["key"]) for r in rows if r.get(f["key"])]
            if len(filled) >= max(3, len(rows) // 2):
                return f["key"]
    return None


def find_missing_codes(text: str, row_fields, rows):
    """Item codes that appear in the document with the same shape as the
    extracted codes but are absent from every extracted row."""
    key = _code_key(row_fields, rows)
    if not key:
        return None, []
    shapes = {}
    for r in rows:
        s = _code_shape(str(r.get(key, "")))
        if s:
            shapes[s] = shapes.get(s, 0) + 1
    if not shapes:
        return key, []
    # Only shapes shared by several rows — a one-off shape could match noise.
    shapes = [s for s, n in shapes.items() if n >= 3]
    if not shapes:
        return key, []
    have = {str(r.get(key, "")).strip().upper() for r in rows}
    seen, missing = set(), []
    for s in shapes:
        for m in re.finditer(rf"(?<![A-Za-z0-9]){s}(?![A-Za-z0-9])", text):
            c = m.group(0).upper()
            if c not in have and c not in seen:
                seen.add(c)
                missing.append(c)
    return key, missing


def _context_lines(text: str, codes, radius: int = 2) -> str:
    lines = text.split("\n")
    keep = set()
    for i, ln in enumerate(lines):
        up = ln.upper()
        if any(c in up for c in codes):
            keep.update(range(max(0, i - radius), min(len(lines), i + radius + 1)))
    return "\n".join(lines[i] for i in sorted(keep))


# ── Document total vs row sum ────────────────────────────────────────────────
# Thousands separator = comma only. A space separator glued neighbouring
# columns ("Total  108  97,750.00" -> 10,897,750) into a false difference warning.
_NUM = r"\d{1,3}(?:,\d{2,3})*(?:\.\d{1,2})|\d+(?:\.\d{1,2})"


def to_float(v):
    if v in (None, ""):
        return None
    s = re.sub(r"[^\d.,\-]", "", str(v))
    if not s:
        return None
    if "," in s and "." in s and s.rfind(",") > s.rfind("."):
        s = s.replace(".", "").replace(",", ".")      # 1.234,56
    else:
        s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def amount_key(row_fields):
    best = None
    for f in row_fields:
        k = (f["key"] + " " + f.get("label", "")).lower()
        if any(x in k for x in _AMOUNT_KEY_EXCLUDE):
            continue
        if f.get("type") in ("currency", "number") and any(h in k for h in _AMOUNT_KEY_HINTS):
            if best is None or "amount" in k:
                best = f["key"]
    return best


def document_totals(text: str, doc_fields, doc_data):
    """Candidate grand totals: any total-like doc field the model filled, plus
    every amount printed on a line containing 'total'."""
    vals = []
    for f in doc_fields:
        if "total" in f["key"].lower():
            v = to_float(doc_data.get(f["key"]))
            if v:
                vals.append(v)
    for ln in text.split("\n"):
        if re.search(r"\btotal\b", ln, re.I):
            for m in re.findall(_NUM, ln):
                v = to_float(m)
                if v and v >= 1:
                    vals.append(v)
    return vals


# ── Header-field fallback ────────────────────────────────────────────────────
_INVOICE_NO_RE = re.compile(
    r"\b(?:tax\s+)?invoice\s*(?:no\.?|number|num\.?|#|nr\.?|id)\s*[:#.\-]?\s*([A-Z0-9][A-Z0-9\-/_.]{2,})",
    re.I)
_DATE_LIKE = re.compile(r"^\d{1,4}[\-/.]\d{1,2}[\-/.]\d{1,4}$")


def regex_invoice_no(text: str):
    for m in _INVOICE_NO_RE.finditer(text):
        v = m.group(1).strip(".-/_")
        if len(v) >= 3 and re.search(r"\d", v) and not _DATE_LIKE.match(v):
            return v
    return None


def _is_invoice_no_key(f):
    s = (f["key"] + " " + f.get("label", "")).lower()
    return "invoice" in s and any(x in s for x in ("no", "number", "num", "#"))


# ── Orchestration ────────────────────────────────────────────────────────────
def verify_and_repair(text: str, schema: dict, result: dict, llm_extract_rows, llm_fill_fields) -> dict:
    """Mutates and returns result, adding result["warnings"] (list[str]).

    llm_extract_rows(snippet, missing_codes, examples) -> list[row dict]
        examples = [(source_line, extracted_row)] from correctly extracted
        neighbours, so the model learns which number is qty/price/amount.
    llm_fill_fields(header_text, fields)     -> dict of key -> value
    """
    doc_fields = schema.get("doc_fields", [])
    row_fields = schema.get("row_fields", [])
    has_rows = schema.get("has_rows", bool(row_fields))
    doc_data = result.setdefault("doc_data", {})
    rows = result.setdefault("rows", [])
    warnings = []

    # 1. Blank header fields: focused re-ask on the header part of the doc,
    #    then a regex fallback for invoice numbers.
    blank = [f for f in doc_fields if doc_data.get(f["key"]) in ("", None)]
    if blank:
        try:
            filled = llm_fill_fields(text[:12000], blank) or {}
        except Exception as e:
            logger.warning("[verify] header re-ask failed: %s", e)
            filled = {}
        for f in blank:
            v = (filled.get(f["key"]) or "").strip()
            if not v and _is_invoice_no_key(f):
                v = regex_invoice_no(text) or ""
            if v:
                logger.info("[verify] filled blank doc field %s=%r", f["key"], v)
                doc_data[f["key"]] = v
        still = [f.get("label", f["key"]) for f in blank if not doc_data.get(f["key"])]
        if still:
            warnings.append("Not found in document: " + ", ".join(still))

    # 2. Rows the model skipped — find by item-code pattern, re-extract only those.
    if has_rows and rows:
        code_key, missing = find_missing_codes(text, row_fields, rows)
        if missing:
            logger.warning("[verify] %d item code(s) in document but not extracted: %s", len(missing), missing[:20])
            renumber = _is_sequential(rows, row_fields)
            snippet = _context_lines(text, missing)
            row_keys = [f["key"] for f in row_fields]
            examples = []
            for ln in snippet.split("\n"):
                up = ln.upper()
                if any(c in up for c in missing):
                    continue
                for r in rows:
                    c = str(r.get(code_key, "")).strip().upper()
                    if c and c in up:
                        examples.append((ln, {k: r.get(k, "") for k in row_keys}))
                        break
                if len(examples) >= 3:
                    break
            try:
                extra = llm_extract_rows(snippet, missing, examples) or []
            except Exception as e:
                logger.warning("[verify] missing-row re-extract failed: %s", e)
                extra = []
            missing_set = set(missing)
            have = {str(r.get(code_key, "")).strip().upper() for r in rows}
            added = 0
            for r in extra:
                c = str(r.get(code_key, "")).strip().upper()
                if c in missing_set and c not in have:
                    rows.append(r)
                    have.add(c)
                    added += 1
            # Keep document order: sort by first position of the code in the text.
            up = text.upper()
            pos = {c: up.find(c) for c in have}
            if all(pos.get(str(r.get(code_key, "")).strip().upper(), -1) >= 0 for r in rows):
                rows.sort(key=lambda r: pos[str(r.get(code_key, "")).strip().upper()])
                if renumber:
                    for i, r in enumerate(rows, 1):
                        r[renumber] = str(i)
            logger.info("[verify] recovered %d/%d missing rows", added, len(missing))
            left = [c for c in missing if c not in have]
            if left:
                warnings.append(f"{len(left)} item(s) in the PDF could not be extracted: " + ", ".join(left[:10]))

        # 3. Rows sum vs printed totals.
        akey = amount_key(row_fields)
        if akey:
            vals = [to_float(r.get(akey)) for r in rows]
            if any(v is not None for v in vals):
                row_sum = round(sum(v for v in vals if v is not None), 2)
                totals = document_totals(text, doc_fields, doc_data)
                result["row_sum"] = row_sum
                if totals and not any(abs(t - row_sum) <= 0.05 for t in totals):
                    grand = max(totals)
                    warnings.append(
                        f"Line items add up to {row_sum:,.2f} but the document shows a total of {grand:,.2f} "
                        f"(difference {grand - row_sum:,.2f}) — may include tax/freight, or a line may be missing. Please check.")

    # Header values belong on every row (also the single row of a no-table doc).
    for r in rows:
        for k, v in doc_data.items():
            if r.get(k) in ("", None):
                r[k] = v

    if warnings:
        result["warnings"] = warnings
    return result


def _is_sequential(rows, row_fields):
    """Return the line-number key if rows are numbered exactly 1..n (model
    numbering we can safely redo after inserting rows), else None."""
    for f in row_fields:
        k = f["key"].lower()
        if k in ("line_no", "sr_no", "line", "s_no", "sno", "line_number", "item_no") or k.endswith("line_no"):
            try:
                nums = [int(str(r.get(f["key"], "")).strip()) for r in rows]
            except ValueError:
                return None
            if nums and sorted(nums) == list(range(1, len(nums) + 1)):
                return f["key"]
    return None
