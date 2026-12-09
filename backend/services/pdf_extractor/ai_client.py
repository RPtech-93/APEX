import hashlib, json, logging, re, requests, os
from services.pdf_extractor.config import EXTRACT_PROMPT, OUTPUT_FIELDS
from services.ocr import validate_pan
from services import llm_client
from blueprints.assistant import _keep_alive_for
import llm_config

logger = logging.getLogger("apex.pdf_extractor")

OLLAMA_URL       = llm_config.OLLAMA_API_URL
OLLAMA_BASE      = llm_config.OLLAMA_BASE
EXTRACTION_MODEL = llm_config.EXTRACTION_MODEL   # accurate for PO/MO extraction
SUGGEST_MODEL    = llm_config.SUGGEST_MODEL      # fast field detection
OLLAMA_MODEL     = EXTRACTION_MODEL   # legacy alias
CTX              = llm_config.LLM_CONTEXT_TOKENS
CACHE_TTL        = 86400              # seconds — re-uploaded PDFs skip the LLM entirely
# Scanned PDFs go through OCR first, which produces noisier/longer text than a
# native-text PDF, and the 72B model has a single shared GPU slot — a real
# extraction call has been observed taking 4+ minutes under concurrent load.
# 300s was too tight and surfaced as a raw "Read timed out" error to the user;
# stay comfortably under the frontend's 660s proxy timeout (next.config.mjs).
EXTRACTION_TIMEOUT = 600


def _cache_get(key: str):
    try:
        from extensions import redis_client
        if redis_client is None:
            return None
        raw = redis_client.get(key)
        return json.loads(raw) if raw else None
    except Exception:
        return None


def _cache_set(key: str, value: dict):
    try:
        from extensions import redis_client
        if redis_client is None:
            return
        redis_client.set(key, json.dumps(value), ex=CACHE_TTL)
    except Exception:
        pass

'''SKIP_KEYWORDS = [
    'Freight Payment', 'Ship Method', 'Gross Weight',
    'Net Weight', 'No. of Pack', 'Customer pick-up',
    'CERTIFIED TRUE', 'RECEIVED BY','Export HTS', 'Import HTS', 'US ECCN', 
    'HAZ CLASS', 'R/N NBR', 'EAR99',  
]'''

def smart_trim(text: str, max_chars: int = 80000) -> str:
    # max_chars badha diya — 128K context hai ab
    lines = text.split('\n')
    useful_lines = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if len(stripped) > 400:
            continue
        useful_lines.append(stripped)
    result = '\n'.join(useful_lines)
    logger.debug("Smart trim: %d -> %d chars", len(text), len(result))
    return result[:max_chars]


def _suggest_trim(text: str, max_chars: int = 18000) -> str:
    """Light trimming for AI field suggestion — preserves all column headers and structure.
    Does NOT apply SKIP_KEYWORDS so EXIM-specific fields are not lost."""
    lines = text.split('\n')
    useful_lines = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if len(stripped) > 600:  # Only drop very long noise lines
            continue
        useful_lines.append(stripped)
    result = '\n'.join(useful_lines)
    logger.debug("Suggest trim: %d -> %d chars", len(text), len(result))
    return result[:max_chars]

def fix_incomplete_json(raw: str) -> dict:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("JSON incomplete — trimming to last complete item...")
        last_brace = raw.rfind('},')
        if last_brace != -1:
            raw = raw[:last_brace+1] + '\n  ]\n}'
            return json.loads(raw)
        raise

# ── JSON schemas for vLLM structured output ──────────────────────────────────
# On LLM_BACKEND=vllm every extraction call sends one of these as
# response_format, so the server can only emit JSON matching it — no repair
# needed. (Ollama keeps the old free-text + extract_json_object path.)
_FIELD_DEF_SCHEMA = {
    "type": "object",
    "properties": {"key": {"type": "string"}, "label": {"type": "string"},
                   "type": {"type": "string", "enum": ["text", "number", "date", "currency", "yesno"]}},
    "required": ["key", "label", "type"], "additionalProperties": False,
}
FIELDS_SCHEMA = {
    "type": "object",
    "properties": {"doc_fields": {"type": "array", "items": _FIELD_DEF_SCHEMA},
                   "row_fields": {"type": "array", "items": _FIELD_DEF_SCHEMA},
                   "has_rows": {"type": "boolean"}, "row_label": {"type": "string"},
                   "user_request": {"type": "string"}},
    "required": ["doc_fields", "row_fields", "has_rows", "row_label"], "additionalProperties": False,
}


def _flat_object_schema(keys) -> dict:
    keys = list(dict.fromkeys(keys))
    return {"type": "object", "properties": {k: {"type": "string"} for k in keys},
            "required": keys, "additionalProperties": False}


STD_SCHEMA = {
    "type": "object",
    "properties": {"vendor_name": {"type": "string"},
                   "line_items": {"type": "array", "items": _flat_object_schema(OUTPUT_FIELDS)}},
    "required": ["vendor_name", "line_items"], "additionalProperties": False,
}


def custom_schema(doc_fields, row_fields, has_rows) -> dict:
    return {
        "type": "object",
        "properties": {
            "doc_data": _flat_object_schema(f["key"] for f in doc_fields),
            "rows": ({"type": "array", "items": _flat_object_schema(f["key"] for f in row_fields)}
                     if has_rows else {"type": "array", "maxItems": 0}),
        },
        "required": ["doc_data", "rows"], "additionalProperties": False,
    }


def _parse_reply(reply: dict) -> dict:
    """JSON from an llm_client.chat() reply. On vLLM with a schema the content
    is already valid JSON; only a reply cut off at max_tokens (done_reason
    "length") falls back to the old repair path."""
    raw = (reply.get("message", {}).get("content", "") or "").strip()
    if llm_config.IS_VLLM:
        if reply.get("done_reason") != "length":
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                logger.warning("vLLM structured output did not parse — falling back to repair. Raw: %s", raw[:200])
        else:
            logger.warning("vLLM reply hit max_tokens (%d chars) — repairing truncated JSON", len(raw))
    return extract_json_object(raw)


def extract_json_object(raw: str) -> dict:
    """Robustly parse JSON from LLM output regardless of code fences or think tags."""
    # Strip DeepSeek R1 <think>...</think> reasoning blocks
    raw = re.sub(r'<think>.*?</think>', '', raw, flags=re.DOTALL)
    # Strip markdown code fences
    raw = re.sub(r'```[\w]*', '', raw).strip()
    # Slice from the first { to the last }
    start = raw.find('{')
    end = raw.rfind('}')
    if start == -1 or end == -1:
        raise ValueError(f"No JSON object found in LLM response. Raw: {raw[:300]}")
    json_str = raw[start:end+1]
    return fix_incomplete_json(json_str)

def clean_number(val):
    if not val:
        return ''
    val = str(val).strip().replace(' ', '')
    if ',' in val and '.' in val:
        if val.index(',') < val.index('.'):
            val = val.replace(',', '')
        else:
            val = val.replace('.', '').replace(',', '.')
    elif ',' in val:
        parts = val.split(',')
        if len(parts[-1]) == 3:
            val = val.replace(',', '')
        else:
            val = val.replace(',', '.')
    return val

def validate_and_fix_rows(items: list) -> list:
    fixed = []
    for row in items:
        if not isinstance(row, dict):
            continue
        if not row.get('description') and not row.get('model_item_no') and not row.get('qty'):
            continue
        desc = row.get('description', '') or ''
        for marker in ['Customer Part#:', 'Customer Part:', 'Cust Part#:']:
            if marker in desc:
                desc = desc[:desc.index(marker)].strip()
        row['description'] = desc
        try:
            qty = float(clean_number(str(row.get('qty', '') or '')))
            up  = float(clean_number(str(row.get('unit_price', '') or '')))
            amt = float(clean_number(str(row.get('amount', '') or '')))
            if qty > 0 and up > 0 and amt > 0:
                calc = round(qty * up, 2)
                if abs(calc - amt) > 1:
                    calc2 = round(qty * amt, 2)
                    if abs(calc2 - up) < 1:
                        row['unit_price'], row['amount'] = row['amount'], row['unit_price']
                        logger.debug("Fixed unit_price/amount swap — line %s", row.get('line_no'))
            row['unit_price'] = clean_number(str(row.get('unit_price', '') or ''))
            row['amount'] = clean_number(str(row.get('amount', '') or ''))
        except:
            pass
        fixed.append(row)
    return fixed

def suggest_fields_from_text(text: str) -> dict:
    """Scan a PDF and suggest extractable fields."""
    useful = _suggest_trim(text, max_chars=18000)
    prompt = f"""You are a data-extraction analyst. Read the document text below and identify every extractable field.

Document text:
{useful}

FINDING THE LINE-ITEM TABLE — this is the part most often under-reported, so treat it as the priority:
- PDF-to-text extraction rarely keeps clean column alignment — a table row often comes through as one line with values separated by irregular spacing, or as several short lines in a row. Do not dismiss a section as "not a table" just because it doesn't look like a neat grid.
- Look for a run of 3+ consecutive lines that repeat the same shape: similar number of value-chunks per line, with numbers (qty/rate/amount/code) landing in roughly the same relative position each time. That repeating pattern is the table body.
- The header row is usually the line(s) immediately above that repeating pattern, or a cluster of short labels (Sr No, HSN Code, Description of Goods, Qty, Unit, Rate, Amount, Country of Origin, CIF Value, etc.) — headers are sometimes split one-per-line by the PDF extractor, so join adjacent short label-like lines into one header set rather than treating each as unrelated.
- List EVERY column the table actually has. Under-counting columns (e.g. reporting 4 when there are really 8-10) is the single most common mistake — before finalizing your answer, recount the value-chunks in two or three sample rows and make sure row_fields has that many entries.
- Numeric-looking values (quantities, rates, amounts, codes) are strong anchors — use their count per row to sanity-check your column count.

FINDING HEADER FIELDS (outside the table):
- One-off values appearing once in the whole document: invoice/PO number, dates, exporter/consignee/buyer/seller, incoterms, totals, bank details, addresses, etc.

Decide has_rows=true only if you actually found a repeating table; otherwise false.

Return ONLY this JSON, no explanation, no markdown:
{{
  "doc_type": "Invoice|EXIM Invoice|Purchase Order|Resume|Contract|Receipt|Report|Other",
  "summary": "One sentence describing this document",
  "doc_fields": [
    {{"key": "invoice_no", "label": "Invoice No", "type": "text"}},
    {{"key": "invoice_date", "label": "Invoice Date", "type": "date"}}
  ],
  "row_fields": [
    {{"key": "sr_no", "label": "Sr No", "type": "number"}},
    {{"key": "hsn_code", "label": "HSN Code", "type": "text"}},
    {{"key": "description", "label": "Description", "type": "text"}},
    {{"key": "qty", "label": "Qty", "type": "number"}},
    {{"key": "unit_price", "label": "Unit Price", "type": "currency"}},
    {{"key": "amount", "label": "Amount", "type": "currency"}}
  ],
  "has_rows": true,
  "row_label": "Line Items"
}}

Rules:
- key = snake_case version of the column/field label
- type: text | number | date | currency | yesno
- doc_fields = fields that appear ONCE per document (exporter, buyer, invoice no, dates, totals, bank details, shipping terms)
- row_fields = EVERY column from the table — recount before answering; missing a column is worse than adding a borderline one
- Capture ALL fields you see — do not summarize or reduce
- If no table rows truly exist, set has_rows=false and row_fields=[]"""
    try:
        reply = llm_client.chat(
            SUGGEST_MODEL, [{"role": "user", "content": prompt}], precise=True,
            keep_alive=_keep_alive_for(SUGGEST_MODEL),
            options={"num_ctx": CTX, "num_predict": 1024, "temperature": 0.1},
            json_schema=FIELDS_SCHEMA, schema_name="field_suggestions", timeout=300, check=False)
        logger.debug("suggest_fields raw response: %s", reply.get("message", {}).get("content", "")[:400])
        return _parse_reply(reply)
    except Exception as e:
        logger.error("suggest_fields error: %s", e)
        raise


def parse_nl_to_fields(nl_text: str) -> dict:
    """Parse a natural language extraction request into structured field definitions."""
    prompt = f"""Parse this extraction request and return structured field definitions.

Request: "{nl_text}"

Return ONLY valid JSON (no explanation):
{{
  "doc_fields": [
    {{"key": "snake_case_key", "label": "Human Label", "type": "text"}}
  ],
  "row_fields": [
    {{"key": "snake_case_key", "label": "Human Label", "type": "text"}}
  ],
  "has_rows": true,
  "row_label": "Line Items",
  "user_request": "{nl_text}"
}}

Types: text, number, date, currency, yesno
doc_fields = non-repeating (vendor name, date, total, IDs)
row_fields = repeating entries (products, people, transactions, tasks)
If no repeating entries, has_rows=false and row_fields=[]
Use snake_case for key names."""
    try:
        reply = llm_client.chat(
            SUGGEST_MODEL, [{"role": "user", "content": prompt}], precise=True,
            keep_alive=_keep_alive_for(SUGGEST_MODEL),
            options={"num_ctx": CTX, "num_predict": 256},
            json_schema=FIELDS_SCHEMA, schema_name="field_definitions", timeout=300, check=False)
        logger.debug("parse_nl raw response: %s", reply.get("message", {}).get("content", "")[:300])
        return _parse_reply(reply)
    except Exception as e:
        logger.error("parse_nl error: %s", e)
        raise


def _apply_pan_validation(d: dict, ocr_confidence) -> None:
    """Validate/correct any PAN-like field in-place (mutates `d`).

    Matches keys whose underscore-separated segments include "pan" (e.g.
    "pan", "pan_no", "buyer_pan") — not a bare substring match, so words like
    "company" or "expand" are never mistaken for a PAN field. Corrected values
    replace the original; a low-confidence-or-unrecoverable result sets
    pan_needs_review=True on the same dict so the frontend can flag it."""
    for key in list(d.keys()):
        if "pan" not in key.lower().split("_"):
            continue
        value = d.get(key)
        if not value or not isinstance(value, str):
            continue
        result = validate_pan(value, ocr_confidence)
        if result["valid"] and result["corrected"]:
            d[key] = result["pan"]
        if result["needs_review"]:
            d["pan_needs_review"] = True


def _call_ai_custom_single(text: str, schema: dict, ocr_confidence: float = None) -> dict:
    """Extract data using a user-defined schema. Uses Qwen 72B for accuracy."""
    cache_key = "pdfextract:custom:" + hashlib.sha256(
        (text + json.dumps(schema, sort_keys=True)).encode("utf-8")
    ).hexdigest()
    cached = _cache_get(cache_key)
    if cached is not None:
        logger.debug("call_ai_custom cache hit")
        return cached

    useful = smart_trim(text, max_chars=120000)
    doc_fields = schema.get("doc_fields", [])
    row_fields = schema.get("row_fields", [])
    user_request = schema.get("user_request", "")
    has_rows = schema.get("has_rows", bool(row_fields))

    doc_fields_str = "\n".join(f'  - "{f["key"]}": {f.get("label", f["key"])} ({f.get("type","text")})' for f in doc_fields) or "  (none)"
    row_fields_str = "\n".join(f'  - "{f["key"]}": {f.get("label", f["key"])} ({f.get("type","text")})' for f in row_fields) or "  (none)"
    example_doc = {f["key"]: "" for f in doc_fields}
    example_row = {f["key"]: "" for f in row_fields}

    prompt = f"""Extract data from this document.
{f'Task: {user_request}' if user_request else ''}

Document-level fields (one value per document):
{doc_fields_str}

{"Row-level fields (extract ALL repeating entries):" if has_rows else ""}
{row_fields_str if has_rows else ""}

Return ONLY valid JSON:
{{
  "doc_data": {json.dumps(example_doc)},
  "rows": {json.dumps([example_row]) if has_rows else "[]"}
}}

Rules:
- Copy every number EXACTLY as printed in the document — same digits, same decimal places. Never round, estimate, recompute, or "correct" a value, even if it looks unusual.
- If a value is split across a line break or a page break, join it back into one number rather than dropping it.
- A field's value may appear under a differently-worded label than the one given above (e.g. an abbreviation, a synonym, or different capitalization) — match by meaning, not exact string, before giving up on a field.
- Do not invent data not present in the document
- Use "" for missing fields — a blank is far better than a guessed value
- For currency/number fields, return the numeric value only (no symbols)
- Reference fields (PO number, order number, invoice number, SO number) must be the actual number/code as printed (e.g. "4500123456", "PO/26-27/0153"). NEVER return a phrase such as "As per below", "As per above", "Refer annexure", "See below", "Various" — that phrase means the real number is printed elsewhere (usually on or under each line item): find it there. Use "" if no number is printed anywhere.
- Keep every field in its own key: never put a PO number, order number or serial number inside Description, and never put description text inside a number field.
- Before finalizing, recount: for row-level tables, re-scan for any repeating row you may have skipped; missing a row is worse than including a borderline one. Repeat ALL rows found, do not truncate.

Document text:
{useful}"""
    try:
        reply = llm_client.chat(
            EXTRACTION_MODEL, [{"role": "user", "content": prompt}], precise=True,
            keep_alive=_keep_alive_for(EXTRACTION_MODEL),
            # temperature was previously unset (Ollama defaults to ~0.8, tuned
            # for creative generation) -- extraction is a copy-the-number-
            # exactly-as-printed task, so it needs the model as close to
            # deterministic as possible, same as every other factual-only
            # call in this codebase (e.g. the SAP SQL generator uses 0.0).
            options={"num_ctx": CTX, "num_predict": 8192, "temperature": 0.1},
            json_schema=custom_schema(doc_fields, row_fields, has_rows), schema_name="custom_extraction",
            timeout=EXTRACTION_TIMEOUT, check=False)
        data = _parse_reply(reply)
        doc_data = data.get("doc_data", {})
        rows = data.get("rows", [])
        if not rows and doc_data and not has_rows:
            rows = [doc_data]
        elif rows and doc_data:
            # A blank row value must not overwrite a filled header value
            # (e.g. invoice_no present in both doc and row fields).
            rows = [{**doc_data, **{k: v for k, v in row.items() if v not in ("", None) or k not in doc_data}}
                    for row in rows]
        logger.debug("[custom extract] doc_data keys=%s, rows=%d", list(doc_data.keys()), len(rows))

        _apply_pan_validation(doc_data, ocr_confidence)
        for row in rows:
            _apply_pan_validation(row, ocr_confidence)

        result = {"rows": rows, "doc_data": doc_data}
        _cache_set(cache_key, result)
        return result
    except requests.exceptions.Timeout:
        logger.error("call_ai_custom timed out after %ss", EXTRACTION_TIMEOUT)
        raise Exception("This document took too long to process (the AI model is busy or the scan is very large). Please try again in a moment.")
    except Exception as e:
        logger.error("call_ai_custom error: %s", e)
        raise


def _call_ai_single(text: str) -> dict:
    """Standard extraction using Qwen 72B for PO/MO accuracy."""
    cache_key = "pdfextract:std:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    cached = _cache_get(cache_key)
    if cached is not None:
        logger.debug("call_ai cache hit")
        return cached

    useful = smart_trim(text, max_chars=80000)
    logger.debug("Full PDF chars after trim: %d", len(useful))

    prompt = EXTRACT_PROMPT.replace("{text}", useful)

    try:
        logger.debug("Calling %s: %s", llm_client.backend_name(), EXTRACTION_MODEL)
        reply = llm_client.chat(
            EXTRACTION_MODEL, [{"role": "user", "content": prompt}], precise=True,
            keep_alive=_keep_alive_for(EXTRACTION_MODEL),
            options={"num_ctx": CTX, "num_predict": 8192, "temperature": 0.1},
            json_schema=STD_SCHEMA, schema_name="line_items",
            timeout=EXTRACTION_TIMEOUT, check=False)
        raw = reply.get("message", {}).get("content", "").strip()

        if not raw:
            raise Exception("Empty response from Ollama")

        data = _parse_reply(reply)

        items = data.get('line_items', [])
        items = [item for item in items if isinstance(item, dict)]
        items = validate_and_fix_rows(items)
        vendor_name = data.get('vendor_name', 'Unknown') or 'Unknown'

        logger.debug("Total rows extracted: %d", len(items))
        result = {"vendor_name": vendor_name, "line_items": items}
        _cache_set(cache_key, result)
        return result

    except requests.exceptions.Timeout:
        logger.error("call_ai timed out after %ss", EXTRACTION_TIMEOUT)
        raise Exception("This document took too long to process (the AI model is busy or the scan is very large). Please try again in a moment.")
    except Exception as e:
        logger.error("Ollama error: %s", e)
        raise


# ── Chunking for large PDFs ─────────────────────────────────────────────────
# Splits long documents into pieces that fit the 32K context, processes them
# in parallel (spread across both DGXs via the load balancer), then merges.
CHUNK_CHARS = 15000
CHUNK_WORKERS = 4


def _split_into_chunks(text: str, max_chars: int = CHUNK_CHARS) -> list:
    cleaned = smart_trim(text, max_chars=10**9)
    if len(cleaned) <= max_chars:
        return [cleaned]
    chunks, current, size = [], [], 0
    for line in cleaned.split("\n"):
        if current and size + len(line) + 1 > max_chars:
            chunks.append("\n".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks


def _run_chunks(func, chunks, *args):
    if len(chunks) == 1:
        return [func(chunks[0], *args)]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(CHUNK_WORKERS, len(chunks))) as pool:
        return list(pool.map(lambda c: func(c, *args), chunks))


def _llm_fill_fields(header_text: str, fields: list) -> dict:
    """Focused re-ask for header fields the main extraction left blank."""
    fields_str = "\n".join(f'  - "{f["key"]}": {f.get("label", f["key"])}' for f in fields)
    prompt = f"""Find these specific values in the document below. They were missed on a first pass, so look carefully:
check headers, title blocks, boxes in the top-right corner, and label/value pairs where the value is on the NEXT line
or in a column under the label. Labels may be worded differently (e.g. "Invoice No" may appear as "Invoice Number",
"Invoice #", "Inv. No", "Document No", "Bill No", "Our Ref"). Copy each value exactly as printed.
Reference numbers (PO / order / invoice no) must be the actual number or code, never a phrase like
"As per below" / "Refer annexure" - if the header says that, take the number printed on or under the line items.
Use "" only if the value truly does not appear.

Fields:
{fields_str}

Document text:
{header_text}"""
    reply = llm_client.chat(
        EXTRACTION_MODEL, [{"role": "user", "content": prompt}], precise=True,
        keep_alive=_keep_alive_for(EXTRACTION_MODEL),
        options={"num_ctx": CTX, "num_predict": 512, "temperature": 0.0},
        json_schema=_flat_object_schema(f["key"] for f in fields), schema_name="missing_fields",
        timeout=EXTRACTION_TIMEOUT, check=False)
    return _parse_reply(reply)


def _llm_extract_rows(row_fields: list):
    def run(snippet: str, codes: list, examples: list) -> list:
        fields_str = "\n".join(f'  - "{f["key"]}": {f.get("label", f["key"])} ({f.get("type","text")})' for f in row_fields)
        ex_str = "\n\n".join(f"Line: {ln}\nRow: {json.dumps(r)}" for ln, r in examples)
        prompt = f"""These line items were missed on a first pass: {", ".join(codes)}
Extract exactly one row for each of those item codes from the text below — nothing else.
Copy every number exactly as printed. Numbers only for qty/price/amount (no currency symbols). Use "" if absent.

Row fields:
{fields_str}

{"Neighbouring lines from the SAME table that were already extracted correctly — follow the same column mapping:" if examples else ""}
{ex_str}

Text:
{snippet}"""
        reply = llm_client.chat(
            EXTRACTION_MODEL, [{"role": "user", "content": prompt}], precise=True,
            keep_alive=_keep_alive_for(EXTRACTION_MODEL),
            options={"num_ctx": CTX, "num_predict": 4096, "temperature": 0.0},
            json_schema={"type": "object", "properties": {"rows": {"type": "array",
                         "items": _flat_object_schema(f["key"] for f in row_fields)}},
                         "required": ["rows"], "additionalProperties": False},
            schema_name="missing_rows", timeout=EXTRACTION_TIMEOUT, check=False)
        return _parse_reply(reply).get("rows", [])
    return run


# Bump when post-processing changes so stale (pre-fix) results aren't served.
VERIFY_VERSION = "v2"   # v2 2026-12-04: PO reference fix (ref_fields.py)


def call_ai_custom(text: str, schema: dict, ocr_confidence: float = None, verify: bool = True) -> dict:
    """verify=False for the 3-page preview — totals/missing-row checks against a
    partial document would only raise false alarms."""
    from services.pdf_extractor import ref_fields
    schema = ref_fields.augment_schema(schema)   # also ask for the PO printed on each line
    if not verify:
        result = _call_ai_custom_raw(text, schema, ocr_confidence)
        result = {"rows": [dict(r) for r in result.get("rows", [])], "doc_data": dict(result.get("doc_data") or {})}
        ref_fields.clean_doc_refs(schema, result)
        return ref_fields.fix_reference_fields(text, schema, result)
    from services.pdf_extractor.verify import verify_and_repair
    cache_key = f"pdfextract:verified:{VERIFY_VERSION}:" + hashlib.sha256(
        (text + json.dumps(schema, sort_keys=True)).encode("utf-8")).hexdigest()
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached
    result = _call_ai_custom_raw(text, schema, ocr_confidence)
    result = {"rows": [dict(r) for r in result.get("rows", [])], "doc_data": dict(result.get("doc_data") or {})}
    ref_fields.clean_doc_refs(schema, result)     # "As per below" -> blank, so verify re-asks for it
    try:
        verify_and_repair(text, schema, result,
                          _llm_extract_rows(schema.get("row_fields", [])), _llm_fill_fields)
    except Exception as e:
        logger.error("verify_and_repair failed (returning unverified result): %s", e)
    try:
        ref_fields.fix_reference_fields(text, schema, result)
    except Exception as e:
        logger.error("fix_reference_fields failed: %s", e)
    _cache_set(cache_key, result)
    return result


def _call_ai_custom_raw(text: str, schema: dict, ocr_confidence: float = None) -> dict:
    chunks = _split_into_chunks(text)
    logger.info("call_ai_custom: %d chunk(s)", len(chunks))
    results = _run_chunks(_call_ai_custom_single, chunks, schema, ocr_confidence)
    if len(results) == 1:
        return results[0]

    has_rows = schema.get("has_rows", bool(schema.get("row_fields", [])))
    doc_data = {}
    for r in results:
        for k, v in (r.get("doc_data") or {}).items():
            if v not in ("", None) and doc_data.get(k) in ("", None):
                doc_data[k] = v
    for f in schema.get("doc_fields", []):
        doc_data.setdefault(f["key"], "")

    if has_rows:
        rows = []
        for r in results:
            for row in r.get("rows", []):
                merged = dict(row)
                for k, v in doc_data.items():
                    if merged.get(k) in ("", None):
                        merged[k] = v
                rows.append(merged)
    else:
        rows = [doc_data]
    return {"rows": rows, "doc_data": doc_data}


def call_ai(text: str) -> dict:
    chunks = _split_into_chunks(text)
    logger.info("call_ai: %d chunk(s)", len(chunks))
    results = _run_chunks(_call_ai_single, chunks)
    if len(results) == 1:
        return results[0]
    vendor = next((r.get("vendor_name") for r in results
                   if r.get("vendor_name") and r.get("vendor_name") != "Unknown"), "Unknown")
    items = []
    for r in results:
        items.extend(r.get("line_items", []))
    return {"vendor_name": vendor, "line_items": items}
