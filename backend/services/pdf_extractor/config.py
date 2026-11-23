"""PDF Extractor configuration — columns, extraction prompt."""
import os

OUTPUT_COLS = [
    "Invoice No", "Invoice Date", "PO#", "Line#",
    "Model / Item#", "Description", "Qty", "Unit Price", "Amount", "COO",
]

OUTPUT_FIELDS = [
    "invoice_no", "invoice_date", "po_no", "line_no",
    "model_item_no", "description", "qty", "unit_price", "amount", "coo",
]

FIELD_LABELS = OUTPUT_COLS

EXTRACT_PROMPT = """Extract all line items from this business document (Invoice / PO / Material Order / Packing List). Return JSON only — no markdown, no explanation.

HEADER (once per document):
- vendor_name: supplier/seller name
- invoice_no: document number (Invoice / PO / MO / Order No)
- invoice_date: document date
- po_no: PO/MO/order reference

LINE ITEMS (one object per row, repeat header fields on every row):
- line_no: line / item / Sr No / Pos number
- model_item_no: part/material/item code — short alphanumeric only, never a sentence
- description: item text only, no codes
- qty: number only
- unit_price: rate per unit — number only, no symbols
- amount: line total — number only, NEVER copy unit_price here
- coo: country of origin (e.g. CN, IN, US)

RULES:
- Extract EVERY data row. Skip header, total and metadata rows (HTS, ECCN, weight, packing).
- Use "" for missing fields. Never invent data.

Return ONLY:
{
  "vendor_name": "",
  "line_items": [
    {"invoice_no": "", "invoice_date": "", "po_no": "", "line_no": "", "model_item_no": "", "description": "", "qty": "", "unit_price": "", "amount": "", "coo": ""}
  ]
}

Document text:
{text}
"""
