"""PO / order reference fields: real numbers only, never "As per below", never mixed into Description.

Problem (2026-12-04, Sandeep More, Invoice template): the header said "PO No.: As per below" and the real
PO numbers were printed on the line items. The model copied the phrase into PO Number, and/or left the PO
inside the Description cell ("HP 24 inch monitor PO No: 4500123456").

What this module does (code, not the model, has the last word):
  1. augment_schema  - if a document-level PO field exists but no row-level one, ask the model for the PO
                       printed on each line too (same key, so the existing Excel column gets per-line values).
  2. clean_doc_refs  - placeholder text ("As per below", "Refer annexure", "Various", "-") -> blank, so the
                       verify step re-asks for it.
  3. fix_reference_fields - per row: placeholder -> blank; a PO found inside another cell (Description ...)
                       is moved to the PO cell and cut out of that cell; rows still blank get the PO printed
                       nearest to that line in the PDF text; the header PO = the PO numbers of the lines.
"""
import logging
import re

logger = logging.getLogger("apex.pdf_extractor")

# --- which fields are PO references -----------------------------------------------------------------
_PO_KEY = re.compile(r"(^|_)(po|cust_?po|customer_po|buyer_?po|purchase_order|buyers?_order|order_ref)(_|$)", re.I)
_PO_LABEL = re.compile(r"\bP\.?\s?O\.?\b|purchase\s+order|buyer'?s?\s+order|customer\s+order|your\s+order", re.I)
_NOT_NUMBER = re.compile(r"date|dt\b|amount|value|qty|quantity|line|item|status", re.I)


def is_po_field(f: dict) -> bool:
    key, label = str(f.get("key", "")), str(f.get("label", ""))
    if _NOT_NUMBER.search(key) or _NOT_NUMBER.search(label):
        return False
    return bool(_PO_KEY.search(key) or _PO_LABEL.search(label))


# --- placeholder values -----------------------------------------------------------------------------
_PLACEHOLDER = re.compile(
    r"\b(as\s+per|per\s+(below|above|annex\w*|attach\w*|list|details?)|refer\w*|see\s|vide|mentioned|"
    r"given\s+(below|above)|below|above|annex\w*|attach\w*|enclosed|various|multiple|several|separate|"
    r"not\s+(applicable|available|mentioned)|n\.?\s?a\.?$|nil$|none$|tbd$|tba$)",
    re.I)
_DASHES = re.compile(r"^[\s\-–—_./:*#]*$")
_CODE = re.compile(r"[A-Z0-9][A-Z0-9\-/_.]*\d[A-Z0-9\-/_.]*", re.I)


def _codes(s: str) -> list:
    """Reference-like tokens (contain a digit, length >= 4), e.g. 4500123456, PO/26-27/0153."""
    out = []
    for m in _CODE.finditer(s or ""):
        v = m.group(0).strip(".-/_")
        if len(v) >= 4 and sum(ch.isdigit() for ch in v) >= 3 and not _DATE.match(v):
            out.append(v)
    return out


_DATE = re.compile(r"^\d{1,4}[\-/.]\d{1,2}[\-/.]\d{1,4}$")


def clean_ref_value(v) -> str:
    """Return a real reference number, or "" for placeholders / prose.
    'As per below' -> ''   '4500123456' -> '4500123456'   'PO No: 4500123456 dt 01.12' -> '4500123456'
    'Ref annexure 4500123456' -> '4500123456'   'HP 24 inch monitor 4500123456' (prose) -> '4500123456'"""
    s = str(v or "").strip()
    if not s or _DASHES.match(s):
        return ""
    codes = _codes(s)
    plain = s.upper() in {c.upper() for c in codes} or (len(s.split()) <= 2 and codes and not _PLACEHOLDER.search(s))
    if plain:
        return codes[0] if s.upper() not in {c.upper() for c in codes} else s
    # labelled ("PO No: 4500..."), placeholder with a number, or prose: keep only the PO number(s)
    labelled = [m.group(1).strip(".-/_") for m in PO_IN_TEXT.finditer(s)]
    if labelled:
        return ", ".join(dict.fromkeys(labelled))
    if _PLACEHOLDER.search(s) and not codes:
        return ""
    if not codes:
        return ""                                    # words only, no number: not a PO number
    return codes[0] if len(codes) == 1 else ", ".join(dict.fromkeys(codes))


# "PO No: 4500123456", "P.O. # 4500123456", "Purchase Order No. PO/26-27/153", "Buyer's Order No 12345",
# "Cust PO-4500123456", "PO-4500123456". Value must contain >= 3 digits and must not be a date.
_LBL = (r"(?:\bP\.?\s?O\.?(?=[\s:#.\-]|No|NO|Num|Ref)|\bPurchase\s+Order|\bBuyer'?s?\s+Order|\bCustomer\s+Order"
        r"|\bCust(?:omer)?\.?\s*P\.?O\.?|\bYour\s+Order)")
PO_IN_TEXT = re.compile(
    _LBL + r"\s*(?:No\.?|Number|Num\.?|Nr\.?|#|Ref\.?)?\s*[:#.\-]?\s*(?:No\.?\s*)?[:#.\-]?\s*"
    r"(?!(?:date|dt|as\b|refer|per\b|see\b))([A-Z0-9][A-Z0-9\-/_.]{3,})", re.I)


_PO_DATE_TAIL = re.compile(r"\s*[,/]?\s*(?:dt|dated|date)\b\.?\s*[:.\-]?\s*"
                           r"(?:\d{1,4}[\-/.]\d{1,2}[\-/.]\d{1,4}|\d{1,2}[\-\s][A-Za-z]{3,9}[\-\s,]+\d{2,4})", re.I)


def _po_matches(text: str):
    """[(start, end, value)] of labelled PO numbers in the text; end includes a trailing "dt 18.11.2026"."""
    out = []
    text = text or ""
    for m in PO_IN_TEXT.finditer(text):
        v = m.group(1).strip(".-/_")
        if sum(ch.isdigit() for ch in v) >= 3 and not _DATE.match(v):
            end = m.end()
            t = _PO_DATE_TAIL.match(text, end)
            out.append((m.start(), t.end() if t else end, v))
    return out


def _cut(s: str, start: int, end: int) -> str:
    """Remove s[start:end] and tidy the separators around it."""
    out = (s[:start].rstrip(" ,;:/|-–(") + " " + s[end:].lstrip(" ,;:/|-–)")).strip()
    return re.sub(r"\s{2,}", " ", out).strip(" ,;:/|-–")


# --- 1. schema --------------------------------------------------------------------------------------
def augment_schema(schema: dict) -> dict:
    """Doc-level PO field and line items but no row-level PO field -> add one with the SAME key, so the model
    also reads per-line PO numbers ("PO No: As per below" invoices). Returns a new dict."""
    doc_po = [f for f in schema.get("doc_fields", []) if is_po_field(f)]
    rows = schema.get("row_fields", [])
    if not doc_po or not rows or not schema.get("has_rows", bool(rows)) or any(is_po_field(f) for f in rows):
        return schema
    f = doc_po[0]
    extra = {"key": f["key"], "label": f"{f.get('label', f['key'])} printed on this line item (if any)",
             "type": "text"}
    return {**schema, "row_fields": [*rows, extra]}


# --- 2. header placeholders -------------------------------------------------------------------------
def clean_doc_refs(schema: dict, result: dict) -> dict:
    """Placeholder header PO -> "" (so verify re-asks), before verify runs. Remembers the raw value."""
    doc = result.setdefault("doc_data", {})
    for f in schema.get("doc_fields", []):
        if is_po_field(f):
            raw = doc.get(f["key"])
            clean = clean_ref_value(raw)
            if str(raw or "").strip() != clean:
                logger.info("[ref] header %s %r -> %r", f["key"], raw, clean)
                result.setdefault("_raw_refs", {})[f["key"]] = raw
                doc[f["key"]] = clean
                for r in result.get("rows", []):
                    if r.get(f["key"]) == raw:
                        r[f["key"]] = clean
    return result


# --- 3. rows ----------------------------------------------------------------------------------------
def _row_anchor(row: dict, row_fields: list, text_up: str, after: int) -> int:
    """Position of this row in the PDF text: its item code, else the start of its description."""
    keys = sorted((f["key"] for f in row_fields),
                  key=lambda k: (0 if re.search(r"model|item|part|code|sku|material", k, re.I) else
                                 1 if re.search(r"desc", k, re.I) else 2))
    for k in keys:
        v = str(row.get(k) or "").strip().upper()
        if len(v) < 4 or is_po_field({"key": k}):
            continue
        for probe in (v, v[:25]):
            p = text_up.find(probe, after)
            if p >= 0:
                return p
    return -1


def fix_reference_fields(text: str, schema: dict, result: dict) -> dict:
    doc_fields = schema.get("doc_fields", [])
    row_fields = schema.get("row_fields", [])
    po_keys = list(dict.fromkeys(f["key"] for f in [*doc_fields, *row_fields] if is_po_field(f)))
    if not po_keys:
        return result
    key = po_keys[0]
    doc = result.setdefault("doc_data", {})
    rows = result.setdefault("rows", [])
    raw_header = (result.get("_raw_refs") or {}).get(key, doc.get(key))
    text_cols = [f["key"] for f in row_fields if f.get("type", "text") == "text" and f["key"] not in po_keys]
    moved = 0

    for r in rows:
        v = r.get(key)
        if v == raw_header and raw_header and not clean_ref_value(raw_header):
            v = ""                                            # header placeholder copied onto the row
        r[key] = clean_ref_value(v)
        # PO written inside another cell (Description ...): move it out
        for c in text_cols:
            s = str(r.get(c) or "")
            hits = _po_matches(s)
            if not hits:
                continue
            found = [h[2] for h in hits]
            for start, end, _ in reversed(hits):
                s = _cut(s, start, end)
            r[c] = s
            if not r[key]:
                r[key] = ", ".join(dict.fromkeys(found))
            moved += 1

    # rows still blank: PO printed nearest to that line in the PDF text
    if any(not r.get(key) for r in rows):
        hits = _po_matches(text)
        if hits:
            up = (text or "").upper()
            pos, after = [], 0
            for r in rows:
                p = _row_anchor(r, row_fields, up, after)
                pos.append(p)
                if p >= 0:
                    after = p + 1
            known = [p for p in pos if p >= 0]
            header_style = bool(known) and hits[0][0] < min(known)   # PO above its lines (group header)
            for i, r in enumerate(rows):
                if r.get(key) or pos[i] < 0:
                    continue
                nxt = min([p for p in pos[i + 1:] if p > pos[i]] or [len(up)])
                if header_style:
                    before = [h for h in hits if h[0] < pos[i]]
                    pick = before[-1][2] if before else ""
                else:
                    inside = [h for h in hits if pos[i] <= h[0] < nxt]
                    pick = inside[0][2] if inside else ""
                if pick:
                    r[key] = pick

    # header PO: keep a real one; else the line POs; else the only PO in the text.
    # Lines with different POs and the header holding just one of them -> header lists all of them.
    line_pos = list(dict.fromkeys(p for r in rows for p in str(r.get(key) or "").split(", ") if p))
    head = clean_ref_value(doc.get(key))
    if not head:
        if not line_pos:
            line_pos = list(dict.fromkeys(h[2] for h in _po_matches(text)))
        doc[key] = ", ".join(line_pos)
    elif len(line_pos) > 1 and head in line_pos:
        doc[key] = ", ".join(line_pos)
    else:
        doc[key] = head
    # rows without their own PO take the header one (only when there is exactly one)
    if doc.get(key) and "," not in doc[key]:
        for r in rows:
            if not r.get(key):
                r[key] = doc[key]

    if moved:
        logger.info("[ref] moved PO out of another cell on %d row(s)", moved)
    if doc.get(key) and result.get("warnings"):
        label = next((f.get("label", key) for f in [*doc_fields, *row_fields] if f["key"] == key), key)
        ws = []
        for w in result["warnings"]:
            if w.startswith("Not found in document: "):
                left = [x for x in w[len("Not found in document: "):].split(", ") if x != label]
                if left:
                    ws.append("Not found in document: " + ", ".join(left))
            else:
                ws.append(w)
        result["warnings"] = ws
        if not ws:
            result.pop("warnings")
    if any(not r.get(key) for r in rows) and rows:
        result.setdefault("warnings", []).append(
            f"PO number not found for {sum(1 for r in rows if not r.get(key))} line(s) - please check the PDF.")
    result.pop("_raw_refs", None)
    return result
