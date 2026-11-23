"""Warehouse "Document check" — Phase A: DIGITAL PDFs only (text layer, no OCR, no photos).

A supplier invoice / delivery challan uploaded in the Warehouse agent chat is compared with
SAP, read-only (services/warehouse_doccheck_sap.py). Steps, all by code except one:
    1. store the upload in data/wh_docs/ (only the backend user can read it; deleted after 7 days)
    2. read the text layer page by page; mask bank details (never reach the model, logs or results)
    3. drop copy pages (ORIGINAL / DUPLICATE / TRIPLICATE / "Copy" of the same page)
    4. the model fills FIXED fields (header + lines), each with page + line   <- the only model step
    5. code checks every value really is on that page/line, cleans the PO number, validates
       GSTINs, reads the e-invoice QR and cross-checks the header with it
    6. SAP lookup + matching + the answer text: code only
Nothing is written to SAP; nothing is sent.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime

logger = logging.getLogger("apex.warehouse_doccheck")

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE_DIR = os.getenv("WH_DOC_DIR") or os.path.join(_BACKEND, "data", "wh_docs")
RETENTION_DAYS = 7
MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 30
MODEL = "qwen3-coder:30b"


class DocError(Exception):
    """A problem to tell the user plainly (not a PDF, scanned, too big, not yours...)."""


# ── storage: 7 days, backend-only folder ─────────────────────────────────────
def _dir():
    os.makedirs(STORE_DIR, mode=0o700, exist_ok=True)
    os.chmod(STORE_DIR, 0o700)
    return STORE_DIR


def sweep(now=None) -> int:
    """Delete stored uploads older than RETENTION_DAYS. Returns how many files were removed."""
    now, gone = now or time.time(), 0
    for name in os.listdir(_dir()):
        path = os.path.join(STORE_DIR, name)
        try:
            if os.path.isfile(path) and now - os.path.getmtime(path) > RETENTION_DAYS * 86400:
                os.remove(path)
                gone += 1
        except OSError:
            logger.exception("[DocCheck] could not delete %s", name)
    if gone:
        logger.info("[DocCheck] retention: deleted %d file(s) older than %d days", gone, RETENTION_DAYS)
    return gone


def save_upload(filename, raw, email) -> str:
    if len(raw) > MAX_BYTES:
        raise DocError(f"the file is larger than {MAX_BYTES // (1024 * 1024)} MB")
    sweep()
    doc_id = uuid.uuid4().hex[:16]
    base = os.path.join(_dir(), doc_id)
    fd = os.open(base + ".pdf", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    fd = os.open(base + ".json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"doc_id": doc_id, "file": os.path.basename(filename)[:120], "email": email.lower(),
                   "uploaded": time.time()}, f)
    logger.info("[DocCheck] stored upload %s (%d bytes) for %s", doc_id, len(raw), email)
    return doc_id


def load(doc_id, email):
    if not re.fullmatch(r"[0-9a-f]{16}", str(doc_id or "")):
        raise DocError("unknown document id")
    sweep()
    base = os.path.join(_dir(), doc_id)
    try:
        meta = json.load(open(base + ".json"))
        raw = open(base + ".pdf", "rb").read()
    except FileNotFoundError:
        raise DocError(f"this document is no longer stored (uploads are kept {RETENTION_DAYS} days) - upload it again")
    if meta.get("email") != (email or "").lower():
        raise DocError("this document was uploaded by someone else")
    return meta, raw


def latest_upload(email):
    """doc_id of this user's newest stored upload (the Warehouse agent has one chat per user), or None."""
    email, best = (email or "").lower(), (0, None)
    for name in os.listdir(_dir()):
        if name.endswith(".json"):
            try:
                with open(os.path.join(STORE_DIR, name)) as f:
                    meta = json.load(f)
            except (OSError, ValueError):
                continue
            if meta.get("email") == email and os.path.exists(os.path.join(STORE_DIR, meta.get("doc_id", "") + ".pdf")):
                best = max(best, (meta.get("uploaded") or 0, meta.get("doc_id")))
    return best[1]


# ── reading ──────────────────────────────────────────────────────────────────
_BANK_RE = re.compile(r"\b(bank|a/c|acc(?:oun)?t\.?\s*(?:no|number|#)|account\s*no|ifsc|swift|micr|rtgs|neft|iban|"
                      r"remittance|beneficiary)\b", re.I)
_BANK_HEAD_RE = re.compile(r"^\W*(bank\s*details?|remittance\s*details?)\W*$", re.I)
BANK_MASK = "[bank details hidden]"


def mask_bank(lines):
    """Hide every line that carries bank details (and the line after a bare 'Bank Detail' heading)."""
    out, n, hide_next = [], 0, False
    for ln in lines:
        if hide_next or _BANK_RE.search(ln):
            out.append(BANK_MASK)
            n += 1
            hide_next = bool(_BANK_HEAD_RE.match(ln))
            continue
        out.append(ln)
    return out, n


def read_pdf(raw):
    """-> {"pages": [{"no", "lines"}], "n_pages", "masked_lines"}. Raises DocError for scans/photos."""
    import pdfplumber
    if not raw[:5] == b"%PDF-":
        raise DocError("only PDF files can be checked for now (photos come in Phase B)")
    try:
        pdf = pdfplumber.open(io.BytesIO(raw))
    except Exception:
        raise DocError("the PDF could not be opened")
    with pdf:
        if len(pdf.pages) > MAX_PAGES:
            raise DocError(f"the PDF has {len(pdf.pages)} pages; at most {MAX_PAGES} can be checked")
        pages, masked = [], 0
        for i, p in enumerate(pdf.pages):
            # layout mode keeps table columns lined up under their headings (plain mode loses them:
            # the model then read the row number "10" as the quantity "102")
            text = p.extract_text(layout=True, x_density=4.5) or ""
            lines = [ln.rstrip() for ln in text.split("\n") if ln.strip()]
            lines, n = mask_bank(lines)
            masked += n
            pages.append({"no": i + 1, "lines": lines})
    chars = sum(len("".join(p["lines"])) for p in pages)
    if not pages or chars < 200 * len(pages) // 2:
        raise DocError("this PDF has no text layer (a scan or photo) - that needs OCR, which comes in Phase B")
    return {"pages": pages, "n_pages": len(pages), "masked_lines": masked}


_COPY_WORDS = re.compile(r"\b(original|duplicate|triplicate|quadruplicate|extra|copy|for\s+(recipient|transporter|"
                         r"supplier|buyer|consignee|assessee)|office|customer)\b", re.I)


def _fingerprint(lines):
    body = "\n".join(lines)
    body = _COPY_WORDS.sub("", body)
    body = re.sub(r"page\s*\d+\s*(of|/)\s*\d+", "", body, flags=re.I)
    return re.sub(r"\s+", "", body).lower()


def unique_pages(pages):
    """-> (kept pages, {copy page no: page it repeats}). A copy = same page text apart from its copy label."""
    seen, kept, copies = {}, [], {}
    for p in pages:
        fp = _fingerprint(p["lines"])
        if fp in seen:
            copies[p["no"]] = seen[fp]
            continue
        seen[fp] = p["no"]
        kept.append(p)
    return kept, copies


# ── e-invoice QR (signed JWT from the IRP) ───────────────────────────────────
def read_qr(raw):
    """Decode the signed e-invoice QR from the PDF's images. -> (payload dict, page) or (None, None).
    The NIC signature is NOT verified here (needs NIC's public key) - the QR is a cross-check only."""
    try:
        import cv2
        import fitz
        import numpy as np
    except ImportError:
        return None, None
    det = cv2.QRCodeDetector()
    doc = fitz.open(stream=raw, filetype="pdf")
    tried = set()
    for pno, page in enumerate(doc):
        for img in page.get_images(full=True):
            if img[0] in tried:
                continue
            tried.add(img[0])
            try:
                pix = fitz.Pixmap(doc, img[0])
                if pix.width < 60 or pix.width > 3000 or abs(pix.width - pix.height) > 0.3 * pix.width:
                    continue                                       # not square: a logo, not a QR
                if pix.n - pix.alpha != 1:
                    pix = fitz.Pixmap(fitz.csGRAY, pix)
                g = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)[:, :, 0]
            except Exception:
                continue
            for scale in (1, 2, 3, 4):
                a = cv2.resize(g, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST) if scale > 1 else g
                for b in (a, cv2.threshold(a, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]):
                    b = cv2.copyMakeBorder(b, 40, 40, 40, 40, cv2.BORDER_CONSTANT, value=255)
                    try:
                        txt, _, _ = det.detectAndDecode(b)
                    except cv2.error:
                        txt = ""
                    payload = _jwt_payload(txt) if txt else None
                    if payload:
                        return payload, pno + 1
    return None, None


def _jwt_payload(txt):
    parts = txt.strip().split(".")
    if len(parts) != 3:
        return None
    try:
        p = parts[1] + "=" * (-len(parts[1]) % 4)
        d = json.loads(base64.urlsafe_b64decode(p))
        d = json.loads(d["data"]) if isinstance(d.get("data"), str) else d
        return d if d.get("DocNo") else None
    except Exception:
        return None


# ── checks done by code ──────────────────────────────────────────────────────
_GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_ok(g) -> bool:
    """Format + check digit (GSTN mod-36 algorithm)."""
    g = (g or "").strip().upper()
    if not _GSTIN_RE.match(g):
        return False
    total = 0
    for i, ch in enumerate(g[:14]):
        v = _GST_CHARS.index(ch) * (2 if i % 2 else 1)
        total += v // 36 + v % 36
    return _GST_CHARS[(36 - total % 36) % 36] == g[14]


def clean_po(raw):
    """'4503880263A125' / '4503737329-R1306HE' -> '4503880263' (SAP POs are 10 digits). -> (po, note)."""
    s = re.sub(r"\s+", "", str(raw or "")).upper()
    m = re.match(r"^(\d{10})(?!\d)", s)
    if m:
        return m.group(1), (f"cleaned from '{raw}'" if s != m.group(1) else None)
    m = re.search(r"(?<!\d)(\d{10})(?!\d)", s)
    if m:
        return m.group(1), f"10-digit number taken from '{raw}'"
    return None, f"no 10-digit PO number in '{raw}'" if s else None


_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                         "dec"], 1)}


def iso_date(s):
    s = (s or "").strip()
    for rx, order in ((r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", "ymd"), (r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", "dmy"),
                      (r"(\d{1,2})[\s-]+([A-Za-z]{3})[a-z]*[\s-]+(\d{4})", "dMy")):
        m = re.search(rx, s)
        if not m:
            continue
        try:
            if order == "ymd":
                y, mo, d = map(int, m.groups())
            elif order == "dmy":
                d, mo, y = map(int, m.groups())
            else:
                d, mo, y = int(m.group(1)), _MONTHS[m.group(2).lower()], int(m.group(3))
            return datetime(y, mo, d).date().isoformat()
        except (KeyError, ValueError):
            return None
    return None


def _norm(s):
    return re.sub(r"[\s,]", "", str(s or "")).upper()


def _on_line(v, text, token):
    if token:      # numbers / codes: a whole token, so "10" is not "found" inside "102"
        return re.search(r"(?<![A-Z0-9.,])" + re.escape(v) + r"(?![A-Z0-9]|[.,]\d)", text.upper()) is not None
    return _norm(v) in _norm(text)


def locate(value, pages, page_no, line_no, token=False):
    """Is the value printed on the cited page/line (or the line next to it)? -> (ok, page, line, how)."""
    v = str(value or "").strip().upper() if token else _norm(value)
    if not v:
        return False, None, None, "empty"
    byno = {p["no"]: p for p in pages}
    p = byno.get(page_no)
    if p and line_no:
        for ln in (line_no, line_no - 1, line_no + 1):
            if 1 <= ln <= len(p["lines"]) and _on_line(v, p["lines"][ln - 1], token):
                return True, page_no, ln, "as cited" if ln == line_no else "next line"
    for p in pages:                                # cited place wrong: find it anywhere
        for i, text in enumerate(p["lines"], 1):
            if _on_line(v, text, token):
                return True, p["no"], i, "found elsewhere"
    return False, None, None, "not in the document text"


_SERIAL_TOKEN = re.compile(r"(?:(?<=/)|(?<=^))([A-Z0-9]{5,20})(?=/|$)")


def printed_serials(pages):
    """Serial numbers printed as '/'-separated lists on serial-number pages (code only, no model)."""
    out = []
    for p in pages:
        if not any(re.search(r"serial", ln, re.I) for ln in p["lines"][:40]):
            continue
        for ln in p["lines"]:
            if "/" not in ln:
                continue
            for part in re.split(r"\s+", ln.strip()):
                if part.startswith("/") or part.count("/") >= 2:      # a list, not "GSTIN/Unique" or "SO No/Date"
                    out += _SERIAL_TOKEN.findall(part.upper())
    return list(dict.fromkeys(out))


def _to_num(v):
    """'7,11,000.00 INR' -> 711000.0; anything with no single clear number -> None."""
    found = re.findall(r"-?\d[\d,]*(?:\.\d+)?", str(v or ""))
    if len(found) != 1:
        return None
    try:
        return float(found[0].replace(",", ""))
    except ValueError:
        return None


# ── the model step: fixed fields with page/line ──────────────────────────────
_FIELD = {"type": "object", "properties": {"value": {"type": ["string", "null"]}, "page": {"type": ["integer", "null"]},
                                            "line": {"type": ["integer", "null"]}},
          "required": ["value", "page", "line"]}
SCHEMA = {"type": "object", "properties": {
    "doc_type": {"type": "string", "enum": ["tax_invoice", "delivery_challan", "other"]},
    "invoice_no": _FIELD, "invoice_date": _FIELD, "supplier_gstin": _FIELD, "buyer_gstin": _FIELD, "po_no": _FIELD,
    "lines": {"type": "array", "items": {"type": "object", "properties": {
        "item_no": _FIELD, "part_no": _FIELD, "description": _FIELD, "qty": _FIELD, "uom": _FIELD,
        "unit_rate": _FIELD, "line_value": _FIELD},
        "required": ["item_no", "part_no", "description", "qty", "uom", "unit_rate", "line_value"]}}},
    "required": ["doc_type", "invoice_no", "invoice_date", "supplier_gstin", "buyer_gstin", "po_no", "lines"]}

_PROMPT = """You read a supplier document (tax invoice or delivery challan) received by RP tech India (buyer).
The text is given line by line as [p<page> L<line>] text. Fill the fields of the JSON schema.
Rules:
- Copy every value EXACTLY as printed (same characters). Give the page and line where you read it.
- invoice_no = the supplier's invoice / challan number (labelled e.g. "Invoice No", "Number", "Document No"),
  NOT an internal reference, sales order, billing document, delivery or e-way bill number.
- supplier_gstin = the SELLER's GSTIN (the company that issued the document). buyer_gstin = the BILL TO
  GSTIN (RP tech / Rashi), NOT the Ship To / consignee GSTIN.
- po_no = the buyer's purchase order number as printed (with any suffix).
- lines = the goods in the main item table, ONE entry per item row. Read ONE copy only: if the same table is
  printed again (duplicate / triplicate / copy pages) or repeated on a serial-number list or an HSN / tax
  summary, do NOT add those rows again.
- part_no = the supplier's part / material number of the item; qty = the number in the Qty / Quantity column
  of that row (not the Sr No / item number). Columns are lined up under their headings; a row can span
  2-3 lines (description above, figures below).
- unit_rate = the rate per unit; line_value = the taxable / net value of that row (before tax).
- If a field is not printed, use null for value, page and line. Never guess.
"""


def extract(pages):
    from services import llm_client
    text = "\n".join(f"[p{p['no']} L{i}] {ln}" for p in pages for i, ln in enumerate(p["lines"], 1) if ln.strip())
    msgs = [{"role": "system", "content": _PROMPT}, {"role": "user", "content": text}]
    res = llm_client.chat(MODEL, msgs, json_schema=SCHEMA, schema_name="supplier_document", precise=True,
                          options={"temperature": 0, "num_predict": 4096}, timeout=240)
    try:
        return json.loads(res["message"]["content"])
    except Exception:
        raise DocError("the document could not be read into fields (model output was not valid)")


_TOKEN_FIELDS = {"invoice no", "supplier gstin", "buyer gstin", "po no", "item no", "part no", "qty", "uom",
                 "unit rate", "line value"}


def _field(raw_field, pages, label, review):
    """Verify one extracted field against the text. Adds a review reason when needed."""
    f = raw_field or {}
    val = (f.get("value") or "").strip() if isinstance(f.get("value"), str) else f.get("value")
    if val in (None, ""):
        return {"value": None, "source": None}
    ok, page, line, how = locate(val, pages, f.get("page"), f.get("line"), token=label in _TOKEN_FIELDS)
    out = {"value": str(val), "source": f"page {page}, line {line}" if ok else None}
    if not ok:
        review.append(f"{label} '{val}' was not found in the document text")
        out["needs_review"] = True
    elif how == "found elsewhere":
        out["note"] = f"model cited page {f.get('page')} line {f.get('line')}; found on page {page} line {line}"
    return out


def analyse(raw, filename=""):
    """Read + extract + verify (no SAP yet). -> dict used by the matcher and the reply."""
    doc = read_pdf(raw)
    kept, copies = unique_pages(doc["pages"])
    ext = extract(kept)
    review = []
    hdr = {k: _field(ext.get(k), kept, k.replace("_", " "), review)
           for k in ("invoice_no", "invoice_date", "supplier_gstin", "buyer_gstin", "po_no")}
    if hdr["invoice_date"]["value"]:
        hdr["invoice_date"]["iso"] = iso_date(hdr["invoice_date"]["value"])
    for k in ("supplier_gstin", "buyer_gstin"):
        g = hdr[k]["value"]
        if g and not gstin_ok(g):
            review.append(f"{k.replace('_', ' ')} '{g}' fails the GSTIN check digit")
            hdr[k]["needs_review"] = True
    po, po_note = clean_po(hdr["po_no"]["value"])
    hdr["po_no"]["clean"], hdr["po_no"]["clean_note"] = po, po_note

    lines, seen = [], set()
    for raw_line in ext.get("lines") or []:
        r = []
        ln = {k: _field(raw_line.get(k), kept, k.replace("_", " "), r)
              for k in ("item_no", "part_no", "description", "qty", "uom", "unit_rate", "line_value")}
        ln["qty"]["number"] = _to_num(ln["qty"]["value"])
        if ln["qty"]["number"] is None or ln["qty"]["number"] <= 0:
            r.append(f"quantity '{ln['qty']['value']}' is not a positive number")
        # reading check only (NOT a price check): qty x rate must give the printed line value,
        # otherwise the quantity was probably read from the wrong column
        rate, value = _to_num(ln["unit_rate"]["value"]), _to_num(ln["line_value"]["value"])
        if ln["qty"]["number"] and rate and value and abs(ln["qty"]["number"] * rate - value) > max(1.0, 0.005 * value):
            r.append(f"quantity reading check failed: qty {ln['qty']['value']} x rate {ln['unit_rate']['value']} "
                     f"does not give the line value {ln['line_value']['value']}")
        ln["qty_check"] = "ok" if (ln["qty"]["number"] and rate and value and not r) else None
        ln.pop("unit_rate"), ln.pop("line_value")              # rate / value are not shown or compared
        key = (re.sub(r"^0+", "", ln["item_no"]["value"] or ""), _norm(ln["part_no"]["value"]))
        if key[1] and key in seen:
            continue                                   # same item row read twice (copy / serial page): count once
        seen.add(key)
        ln["review"] = r
        lines.append(ln)

    qr, qr_page = read_qr(raw)
    qr_check = None
    if qr:
        qr_check = {"page": qr_page, "irn": (qr.get("Irn") or "")[:12] + "…", "mismatches": []}
        pairs = [("invoice no", hdr["invoice_no"]["value"], qr.get("DocNo")),
                 ("invoice date", hdr["invoice_date"].get("iso"), iso_date(qr.get("DocDt"))),
                 ("supplier GSTIN", hdr["supplier_gstin"]["value"], qr.get("SellerGstin")),
                 ("buyer GSTIN", hdr["buyer_gstin"]["value"], qr.get("BuyerGstin")),
                 ("number of lines", str(len(lines)), str(qr.get("ItemCnt")) if qr.get("ItemCnt") is not None else None)]
        for label, doc_v, qr_v in pairs:
            if qr_v is None:
                continue
            if _norm(doc_v) != _norm(qr_v):
                qr_check["mismatches"].append(f"{label}: document '{doc_v}' vs QR '{qr_v}'")
        review += [f"e-invoice QR differs - {m}" for m in qr_check["mismatches"]]
    serials = printed_serials(kept)
    total_qty = sum(l["qty"]["number"] or 0 for l in lines)
    if serials and abs(len(serials) - total_qty) > 0.001:
        review.append(f"{len(serials)} serial numbers are printed but the total quantity is {total_qty:g}")
    return {"file": filename, "n_pages": doc["n_pages"], "copies": copies, "masked_lines": doc["masked_lines"],
            "doc_type": ext.get("doc_type"), "header": hdr, "lines": lines, "qr": qr_check,
            "serials": serials, "review": review}
