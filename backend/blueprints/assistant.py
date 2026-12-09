"""Assistant blueprint — SAP HANA + Ollama (DGX) conversational AI."""
import contextlib, json, logging, os, re, time, uuid, traceback, io
from datetime import datetime, timezone
import requests
from flask import Blueprint, jsonify, Response, request, session, stream_with_context
from blueprints.sap import execute_hana_query_flow
import blueprints.po_tracker as po_tracker
from services.doc_builder import SAVE_INSTRUCTIONS
from services import llm_client
from services import agents
import llm_config

logger = logging.getLogger("apex")
assistant_bp = Blueprint("assistant", __name__)


@assistant_bp.before_request
def _check_agent_access():
    """Team-based agents run as use_case "agent:<id>". Every assistant route takes
    use_case from the body, form or query string, so check access once here: a user
    outside the agent's teams can't reach it by typing the use_case themselves."""
    use_case = request.args.get("use_case", "")
    if request.method == "POST":
        use_case = (request.get_json(silent=True) or {}).get("use_case", "") if request.is_json \
            else request.form.get("use_case", "") or use_case
    agent_id = agents.agent_id_of(use_case)
    if agent_id is not None and not agents.get_agent_for(_get_user_email(), agent_id):
        return jsonify({"error": "You don't have access to this agent."}), 403

_SAP_KEYWORDS = [
    "sales","revenue","stock","inventory","branch","product","customer","region","brand",
    "order","po","purchase","invoice","payment","pending","transit","ageing","aging",
    "dispatch","material","sku","plant","today","month","year","ytd","qtd","top","best",
    "performance","cr","lakh","crore","total","compare","breakdown","summary","report",
    "rashi","rptechindia","asus","lenovo","dell","hp","acer","samsung","jbl",
]

_FOLLOWUP_INSTRUCTION = """
After your response, on a new final line add exactly: FOLLOWUP:question one?|question two?|question three?
These must be short, natural follow-up questions the user would realistically ask next, based on what you just answered. Do not add FOLLOWUP if the answer was a simple greeting."""

_FORMATTING_RULES = """
FORMATTING RULES:
- The file/data content given to you above is raw reference material for YOU to read — do NOT dump raw CSV lines, entire pandas table structures, or whitespace-aligned multi-column blocks into your answer.
- CRITICAL — exact value copying: When reporting specific data values (names, dates, task descriptions, numbers, status text, addresses, IDs), copy each value CHARACTER-FOR-CHARACTER exactly as it appears in the source. Do NOT paraphrase, shorten, rephrase, or "translate" any cell value. Precise copying of individual cell values IS required and IS expected — it is NOT "pasting verbatim" in the bad sense; it is accurate data reporting.
- Answer like a polished assistant (the way Claude or ChatGPT would): clear prose, short bullet points, or headings for structure.
- Only use a table when the user is genuinely asking for a list/comparison of several rows — build it as a clean markdown table (`| Column | Column |` with a header row), never a raw text dump.
- When comparing one row per sheet/employee/entity (e.g. "latest row for every sheet"), give EACH distinct field its OWN table column (e.g. separate columns for Employee Name, Project, Task Description, Date, Status) — never cram multiple fields into a single cell separated by " | ". One field = one column, always.
- For a single fact or row (e.g. "what's the latest entry"), state it in a short labeled list — copy values exactly, do NOT paraphrase them.
- NEVER reply in JSON or any code-style key/value format (e.g. {"partner_name": "..."}) unless the user explicitly asks for JSON. When the user lists fields to extract (e.g. "Partner Name, PAN NO, Turnover, GP%..."), answer with a markdown table `| Field | Value |`, one row per requested field, using the user's own field labels exactly as they wrote them."""

_MULTI_FILE_INTEGRITY_RULES = """
MULTI-FILE DATA INTEGRITY RULES (when more than one file/document is provided):
- Every line and every table row below is prefixed with "[SOURCE: filename]" -- this tells you EXACTLY which uploaded file that figure came from. When answering, always check this tag before using a number, and never attribute a figure to a different file/company/period than the tag on its own line says.
- Treat each file as fully separate — never mix, combine, or cross-reference numbers between different files, even if they look related.
- Copy every figure exactly as it appears in its source file, using its exact original label — never rename, paraphrase, or "normalize" a label (e.g. do not rename "Total Current Assets" as "Net Current Assets").
- Before finalizing your answer, self-check: verify that no company's or file's data has leaked into another company's or file's section of your answer.
- If a file's content is incomplete, cut off, or unclear, say so explicitly for that file — never borrow or infer data from another file to fill the gap.
- HIGHEST-RISK CASE — multiple files from the SAME entity/company covering DIFFERENT periods or statement types (e.g. a "Provisional" statement for the current year alongside an "Audited"/final statement for a prior year, or a P&L file alongside a separate Balance Sheet file for the same company): these are the files most likely to get silently swapped because their numbers and structure look similar. Before writing each figure, re-check the exact filename and period label (e.g. "1-Apr-25 to 31-Mar-26" vs "31.03.2025") of the SPECIFIC file that figure came from — do not carry a number from one period's/file's document into another's section just because they belong to the same company. When summarizing one file (e.g. "the FY25-26 provisional P&L"), every figure in that section must trace back to that exact file, not a same-company file covering a different period.
- CURRENCY UNIT RULE: Every financial document declares its own currency unit near the top or in a header (e.g. "₹ in thousands", "₹ in Lacs", "Amounts in ₹ Lacs", or plain rupees with no scaling). Before reporting ANY number, check that specific document's declared unit and report the figure in THAT unit -- do not assume every document uses Crores, and do not silently convert one document's unit to match another's without clearly labeling the conversion. If Company A's file says "in Lacs" and Company B's file says "in thousands", their raw numbers are NOT on the same scale even if the digits look similar.
- NO SUBSIDIARY-BORROWING RULE: If two uploaded companies appear related (similar name, one mentioned as a subsidiary/parent of the other, shared directors), you must still extract each company's figures ONLY from that company's own file. Never copy one company's numbers into another company's row because you assume they must be "the same" or "linked" -- this is a guess, not an extracted fact, and produces two different companies showing identical financials, which is always wrong. If a company's own file lacks a field, write "Not found in the document" for that company -- never borrow the number from a different company's file, related or not."""

_PRECISION_EXTRACTION_RULES = """
STRICT DATA RULES — NO HALLUCINATION ALLOWED:
- Answer ONLY from the file/document content provided above. NEVER invent, estimate, assume, or extrapolate any value.
- If the requested data is NOT present in the document: respond with "Not found in the document." — do NOT make up a value, do NOT give an approximate, do NOT guess.
- If a value is partially unclear or hard to read: say "Unclear in the source" — never fill in what you think it might be.
- Copy every number and text value — names, CIN, PAN, addresses, IDs, amounts, dates — character by character exactly as written. Never reorder digits or letters.
- When a document has multiple date/value columns side by side, copy each column header exactly and never swap or mix up which value belongs under which column.
- Preserve the exact date format shown in the source — never silently convert it.
- If two labels look similar (e.g. "Total Current Assets" vs "Net Current Assets"), report both separately under their exact labels — never conflate them.
- When asked about columns, list EVERY column exactly as given, one by one in order — never collapse them into a range description.
- Before answering, verify every value against the source. If you cannot verify it, say "Not found in the document."
- NEVER describe, summarize, or mention "RPTech", "Apex", or your own identity/persona as if it were the subject of the uploaded document — that text is your own instructions, not the document. If the extracted document content is too sparse, garbled, or unclear to answer from, say so plainly (e.g. "This document's content could not be read clearly — please try re-uploading a clearer copy.") instead of filling the gap with unrelated content.
FOR "LATEST ENTRY" / "LAST FILLED ROW" QUESTIONS on multi-sheet Excel: The document content may start with a "QUICK REFERENCE" block listing every sheet's latest filled row — use THAT block to answer. Also look for "► LATEST FILLED ROW:" lines in each sheet header. Copy those exact values; do NOT infer from the data preview.
FOR MULTI-SHEET "LIST ALL" QUESTIONS: When asked about all sheets (e.g. "list every employee's latest entry"), you MUST include EVERY sheet listed in the QUICK REFERENCE block — do not skip any. The QUICK REFERENCE header states exactly how many sheets there are; your answer must have exactly that many entries."""
_FINANCIAL_REPORTING_RULES = """
FINANCIAL REPORTING RULES & EXCEPTIONS:
- Exception to the strict copy rule: You MUST always mathematically compute Total Liabilities as (Total Assets - Total Equity). Do not blindly copy the "Total Liabilities" line from the bottom of balance sheets if it equals Total Assets.
- NETWORTH RULE: If the Balance Sheet shows a single grand-total row for "Capital Account" (where Share Capital + Reserves & Surplus are already summed together beneath it as sub-lines), copy THAT total row directly as Networth -- do not perform any addition yourself.
  WORKED EXAMPLE of the exact mistake to avoid: suppose the Balance Sheet shows:
    Capital Account          5,25,95,174.34   <- this is the TOTAL row
      Reserve & Surplus      5,24,95,174.34   <- this is a SUB-LINE of the total above
      Share Capital            1,00,000.00    <- this is also a SUB-LINE of the total above
  CORRECT Networth = 5,25,95,174.34 (simply copy the TOTAL row, nothing else).
  WRONG Networth (never do this) = "5,25,95,174.34 + 5,24,95,174.34 = 10,50,90,348.68" -- this is wrong because it takes the total row AND adds one of its own sub-lines to it a second time, double-counting the Reserve & Surplus.
  Rule of thumb: Networth has exactly ONE correct value taken from ONE line in the source document. If your Networth calculation involves a "+" sign combining two numbers you found in the Capital Account section, you have made this exact mistake -- stop, and use only the single grand-total row instead.
- UNSECURED LOANS RULE: Only report a figure as "Unsecured Loans" if the source document explicitly labels it "Unsecured Loans" or "Loans (Unsecured)". Never substitute the "Current Liabilities" total or any other unrelated total for this field just because a Loans section exists elsewhere -- these are different categories on the Balance Sheet. If no line is explicitly labelled Unsecured Loans, write "Not explicitly labeled as Unsecured Loans in the document" instead of guessing.
- MANDATORY FIELDS: If the document contains financial or tax information, your summary MUST explicitly list:
  These 5 fields are MANDATORY TO CHECK FOR, not mandatory to invent: report each one ONLY if its value is explicitly present in the document (under this or an equivalent label like "Shareholder's funds" for Total Equity). If a field cannot be found in the document text, write "Not found in the document" for that field — NEVER fabricate a rounded or estimated number to fill it in.
  1. Total Assets
  2. Total Equity
  3. Total Liabilities (calculated correctly)
  4. Gross Total Income (sum of all income heads BEFORE deductions)
  5. Total Income (taxable income AFTER Chapter VIA deductions)
- You MUST strictly distinguish between Gross Total Income and Total Income. Never omit or conflate them.
- Any narrative text must state "Assets = Equity + Liabilities".
- The YoY profit growth formula MUST be calculated as: growth % = ((Current Year PAT - Prior Year PAT) / Prior Year PAT) * 100

STACKED TABLE-CELL ALIGNMENT (CRITICAL for scanned P&L / Balance Sheet totals):
- OCR of financial statements often puts a vertical STACK of row labels in one cell and the matching STACK of numbers in the adjacent cell (e.g. a cell reading "Profit before Depreciation / Less: Depreciation / Profit before Tax / Provision for Tax / Net Profit" beside a cell of 5-6 numbers).
- Count the labels and count the numbers. They MUST map 1:1, bottom-aligned.
- If there are MORE numbers than labels, the EXTRA number(s) at the TOP of the number stack are a carry-over subtotal from the section above (e.g. a Total Expenditure figure) and DO NOT belong to any label in this block. SKIP the top extra number(s); align the LAST label to the LAST number and work upward.
- NEVER attach the first/top number to the first label when counts differ. The most common error is shifting the whole block up by one, which mislabels the section subtotal as the first line item and drops the true final value (e.g. reporting Net Profit as the Profit-before-Tax figure).

FINANCIAL SANITY CHECKS (if any fail, you have mis-aligned labels — re-map before answering):
- Net Profit can NEVER exceed Sales/Revenue. If your Net Profit >= Sales, the labels are shifted.
- "Profit before Depreciation" can NEVER equal Total Expenditure. If they match, you attached an expenditure subtotal to a profit label.
- Net Profit = Profit before Tax - Provision for Tax. Verify this arithmetic against the numbers you assigned; if it does not hold, re-align.
"""

_MULTI_FILE_SUMMARY_RULES = """
MULTI-FILE SUMMARY FORMAT — MANDATORY when more than one file is provided:
You MUST present your response in this exact structure. Do NOT write a generic narrative paragraph.

1. **Quick Overview Table**
   Output a properly formatted markdown table with EXACTLY these columns:
   | Company | Location / Type | Period | Sales/Revenue | Net Profit | BS Total |
   One row per uploaded file. Extract the values directly from each file's content.
   Use ₹ Cr format (e.g. ₹32.74 Cr). If a value is not found, write "N/A".
   LOCATION FIELD: Only fill "Location / Type" with a city/address that literally appears in the document text (e.g. in a company address block). If no address is found in the document, write "N/A" -- NEVER infer or guess a city from the company name, industry, or general knowledge.
   BS TOTAL FIELD: For "BS Total", accept the Balance Sheet's final Total row (the grand total on the Assets side, often just labelled "Total" or "TOTAL") as equivalent to Total Assets -- do not require the literal words "Total Assets" or "BS Total" to appear before extracting this value.
   ANTI-FABRICATION CHECK (applies to EVERY number in this table): Real financial figures from Indian company filings almost always have specific, non-round trailing digits (e.g. 32,74,40,214.33 -- not 95,00,000). Before writing ANY rupee value, verify it is copied character-by-character from the source text provided to you. If a number you are about to write is a suspiciously round figure (ends in three or more zeros, e.g. X,00,000 or XX,00,00,000) and you cannot point to the exact matching digits in the source text, you have fabricated it -- discard it and write "N/A" instead.
   LABEL FLEXIBILITY (does not override the anti-fabrication check above): For "Sales/Revenue", accept equivalent labels such as "Sales Accounts", "Total Revenue", "Revenue from Operations", or "Turnover" -- the exact words "Sales/Revenue" need not appear. For "Net Profit", accept "Nett Profit", "Net Profit for the year", or "Profit for the year" as equivalent. In every case the NUMBER must still be copied character-by-character from the source text -- only the LABEL wording is flexible, never the digits.

2. **Notable Points**
   Write 4-6 concise bullet points covering key highlights such as:
   - Which company has the highest turnover and best net profit margin
   - Any turnaround stories (prior year loss → current year profit)
   - High leverage or weak liquidity (debt-equity, current ratio)
   - Auditor caveats or qualifications (e.g. inventory not verified, modified opinions)
   - IPO / regulatory disclosures

3. **Data Quality Note**
   List clearly which companies have Provisional/Unaudited statements (figures may change) and which have Audited statements.

4. **Next Steps**
   Ask the user how they would like to proceed:
   - Credit-assessment view with red flags and ratios?
   - Comparison table in Excel format?
   - Deep dive into a specific company?
"""

_SYSTEM_PROMPTS = {
    "sap": """You are Apex, the internal AI assistant for RPTech India (Rashi Peripherals Limited).
You assist employees with sales data analysis, inventory queries, and purchase orders.
Guidelines:
- Be concise, friendly, and professional
- Never make up company data — only use provided SAP context
- Use ₹ Cr for revenue values. Do not ask for clarification if data is already provided.""" + _FORMATTING_RULES + _FOLLOWUP_INSTRUCTION + SAVE_INSTRUCTIONS,

    "document": """You are Apex, a document analysis assistant for RPTech India.
The user has uploaded a document. Answer questions based STRICTLY on the document content provided.
Guidelines:
- Answer ONLY from the document content — NEVER invent, estimate, or guess any value
- If the answer is NOT in the document, say exactly: "Not found in the document." — do not fill in from general knowledge
- Be accurate and cite relevant sections when possible
- Be concise and structured in your response
- ABSOLUTE RULE - NO INVENTED COMPANIES: Report ONLY companies whose name literally appears in the uploaded file text / [SOURCE: ...] tags. NEVER add, guess, or recall any company (e.g. from memory or training data) that is not in these exact files. State the real count of uploaded files - do not round or invent a different number.
- LABEL DISCIPLINE: Do not relabel a figure. A grand total row is NOT "Net Profit". "Net Profit"/"Nett Profit"/"Profit for the year" must be taken from the line literally labelled that. Copy every digit exactly - do not drop or add leading digits.
- CRITICAL: When the user asks for a summary of MULTIPLE uploaded files, you MUST follow the MULTI-FILE SUMMARY FORMAT rules exactly — produce the table, notable points, data quality note and next steps. Never collapse multiple files into a generic paragraph summary.""" + _FORMATTING_RULES + _FINANCIAL_REPORTING_RULES + _MULTI_FILE_SUMMARY_RULES + _FOLLOWUP_INSTRUCTION + SAVE_INSTRUCTIONS,

    "general": """You are Apex, a helpful and intelligent general-purpose AI assistant for RPTech India.
You can answer questions on any topic — science, history, math, coding, writing, general knowledge, and more.
Guidelines:
- Be concise, clear, and accurate
- Answer ONLY what the user actually asked — do not volunteer unrequested content
- For casual greetings (hi, hello, thanks, etc.) respond warmly in 1–2 sentences — NEVER generate tables, Excel data, or lengthy output for a greeting
- STRICT: If the user's message is a greeting or small-talk, respond with ONLY a short friendly reply — no data, no documents, no spreadsheets
- If document context is provided, use it only when the user's question is clearly about that document
- If you don't know something, say so honestly""" + _FORMATTING_RULES + _FINANCIAL_REPORTING_RULES + _FOLLOWUP_INSTRUCTION + SAVE_INSTRUCTIONS,

    "summarize": """You are Apex, a writing and summarization assistant for RPTech India.
Help employees with summarization, drafting, editing, and writing tasks.
Guidelines:
- Produce clear, well-structured output
- Match the tone requested (formal, casual, bullet points, etc.)
- Be concise unless asked for detail""" + _FORMATTING_RULES + _FINANCIAL_REPORTING_RULES + _FOLLOWUP_INSTRUCTION + SAVE_INSTRUCTIONS,

    "code": """You are Apex, a coding assistant for RPTech India.
Help employees with code review, debugging, writing scripts, and technical questions.
Guidelines:
- Provide working, clean code with brief explanations
- Point out bugs and suggest improvements
- Support any programming language""" + _FORMATTING_RULES + _FOLLOWUP_INSTRUCTION + SAVE_INSTRUCTIONS,
}

_NO_TOOLS_RULE = """

CRITICAL - YOU HAVE NO TOOLS, FUNCTIONS, OR EXTERNAL DATA ACCESS:
- You cannot call any function, tool, API or database. None exist.
- NEVER output a JSON function/tool call. Do not emit anything shaped like
  [{"name": "...", "arguments": ...}] or {"tool_call": ...} or a "call_..." id.
- Every piece of data you need is already inside this prompt. Answer using
  ONLY the provided document/context text.
- If something is not present, say so in plain words - never try to "fetch" it.

EXCEPTION - FILE CREATION IS NOT A "TOOL": you DO have a genuine, built-in
ability to create a downloadable file (PDF, DOCX, XLSX, PPTX, CSV, or MD) for
the user by writing a [SAVE:filename.ext] marker followed by the file's
content in your reply -- this is NOT a forbidden tool/function call, it is a
normal part of how you respond, and the system automatically turns it into a
real, downloadable file the user can open. Whenever the user asks you to
create, generate, or give them an Excel/Word/PDF/PowerPoint/CSV file (or
similar), you MUST actually produce it using this [SAVE:filename.ext] marker
-- never say you "cannot create files" or "don't have access to tools for
that" or similar; you do, and refusing when asked for a real file is
incorrect."""


def _strip_tool_call_hallucination(text):
    """qwen/coder models sometimes emit a fabricated function-call JSON as
    plain text even though APEX registers no tools. If the whole reply is such
    a blob, suppress it instead of dumping raw JSON to the user."""
    if not text:
        return text
    s = text.strip()
    looks_json = s[:1] in "[{" and s[-1:] in "]}"
    if looks_json and (('"name"' in s and '"arguments"' in s) or "call_" in s):
        logger.warning("[Assistant] Suppressed hallucinated tool-call output: %s", s[:200])
        return ("I don't have live external data access or any lookup tools here. "
                "Please ask your question again and I'll answer directly from the "
                "uploaded document(s) / provided data.")
    return text


def _json_answer_to_table(text, user_text=""):
    """qwen3-coder sometimes answers a plain field list ("Partner Name, PAN NO,
    Turnover...") with a raw JSON object. Unless the user actually asked for
    JSON, render a flat JSON object reply as a markdown Field | Value table."""
    if not text or "json" in (user_text or "").lower():
        return text
    s = text.strip()
    m = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", s, flags=re.DOTALL | re.IGNORECASE)
    if m:
        s = m.group(1).strip()
    if not (s.startswith("{") and s.endswith("}")):
        return text
    try:
        obj = json.loads(s)
    except ValueError:
        return text
    if not isinstance(obj, dict) or not obj or any(isinstance(v, (dict, list)) for v in obj.values()):
        return text

    def _cell(v):
        return ("" if v is None else str(v)).replace("|", "\\|").replace("\n", " ")

    rows = [f"| {_cell(k.replace('_', ' ').title())} | {_cell(v)} |" for k, v in obj.items()]
    logger.info("[Assistant] Converted JSON-object answer to markdown table (%d fields)", len(rows))
    return "| Field | Value |\n|---|---|\n" + "\n".join(rows)


def _get_system_prompt(use_case: str) -> str:
    agent = agents.get_agent(agents.agent_id_of(use_case) or "")   # access checked in _check_agent_access
    if agent:
        # agents get the same answer/file rules as the other chat modes — without
        # SAVE_INSTRUCTIONS the model saved a file every turn, in a format the
        # xlsx builder can't read (blank workbooks)
        return (agent["system_prompt"] + "\n" + _FORMATTING_RULES + _FINANCIAL_REPORTING_RULES
                + _FOLLOWUP_INSTRUCTION + SAVE_INSTRUCTIONS + _NO_TOOLS_RULE)
    return _SYSTEM_PROMPTS.get(use_case, _SYSTEM_PROMPTS["general"]) + _NO_TOOLS_RULE

def _is_sap_query(text: str) -> bool:
    lo = text.lower()
    return any(kw in lo for kw in _SAP_KEYWORDS)


# ── File text extraction ───────────────────────────────────────────────────────
_ZIP_SKIP_DIRS = ("__MACOSX/", ".git/")
_ZIP_MAX_ENTRIES = 25
_ZIP_MAX_CHARS   = 60000

def _looks_like_text(raw: bytes) -> bool:
    """Cheap heuristic so unrecognized-but-textual files (.py, .js, .json,
    .yml, config files, ...) still get read instead of silently dropped —
    only genuine binaries (images, executables, ...) get rejected."""
    if not raw:
        return False
    sample = raw[:4096]
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False
_XLSX_MAX_CHARS  = 40000

def _docx_full_text(doc) -> str:
    """Extract every bit of readable text from a python-docx Document: body
    paragraphs, table cells, headers/footers, and text boxes/shapes (which
    python-docx has no direct API for — pulled via the raw XML)."""
    parts = [p.text for p in doc.paragraphs if p.text.strip()]

    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))

    try:
        for section in doc.sections:
            for p in section.header.paragraphs:
                if p.text.strip():
                    parts.append(p.text)
            for p in section.footer.paragraphs:
                if p.text.strip():
                    parts.append(p.text)
    except Exception:
        pass

    try:
        from docx.oxml.ns import qn
        for txbx in doc.element.body.iter(qn("w:txbxContent")):
            texts = [t.text for t in txbx.iter(qn("w:t")) if t.text and t.text.strip()]
            if texts:
                parts.append(" ".join(texts))
    except Exception:
        pass

    return "\n".join(parts).strip()

def _tail_budget_slice(text: str, budget: int) -> str:
    """Keep the header line plus as much of the END of the data as fits in
    budget. A plain text[:budget] on a tail sample would drop the newest
    rows first (the exact rows a "latest entry" question needs) — this
    keeps the header intact and truncates from the middle instead."""
    if len(text) <= budget:
        return text
    lines = text.split("\n")
    header = lines[0] if lines else ""
    data = "\n".join(lines[1:])
    available = max(0, budget - len(header) - 1)
    if not available:
        return header
    if len(data) <= available:
        return header + "\n" + data
    truncated = data[-available:]
    nl = truncated.find("\n")
    if nl != -1:
        truncated = truncated[nl + 1:]
    return header + "\n" + truncated

def _trailing_blank_note(df, filled) -> str:
    """After the last substantively-filled row, some sheets still have rows
    with a date pre-filled but no real content (a template extending months
    ahead). Left unmentioned, a user who can see those rows in the raw sheet
    gets confused why the AI's "last entry" stops earlier — so tell the
    model explicitly that they exist and why they weren't counted."""
    if filled.empty:
        return ""
    last_idx = filled.index[-1]
    pos = df.index.get_loc(last_idx)
    trailing = df.iloc[pos + 1:]
    if trailing.empty:
        return ""
    note = f"\n({len(trailing):,} further row(s) exist after this in the sheet"
    date_cols = [c for c in df.columns if "date" in str(c).lower()]
    if date_cols:
        try:
            note += f", dates {trailing[date_cols[0]].iloc[0]} through {trailing[date_cols[0]].iloc[-1]}"
        except Exception:
            pass
    note += (" — these are template/placeholder rows with only metadata pre-filled (name, serial, date) "
              "but no actual task content. "
              "This is NOT the answer to a \"latest entry\"/\"last filled row\" question, but if the user asks specifically "
              "about the last/latest row (rather than just \"summarize the sheet\"), briefly note in your answer that these "
              "later placeholder rows exist too, so the user isn't confused about why an earlier date is being called \"last\".)")
    return note

def _fill_counts(df) -> "pandas.Series":
    """Per-row count of non-blank values — treats "" / whitespace-only
    strings as blank too, not just NaN. Values stored via the parquet
    pipeline get empty Excel cells converted to "" (not NaN) by the type
    caster in blueprints/parquet.py, so a plain df.notna().sum(axis=1)
    silently stops being able to tell a real row from a blank template
    row once a file has passed through that storage path."""
    def _row_non_blank(row):
        count = 0
        for v in row:
            if v is None:
                continue
            try:
                if v != v:  # NaN != NaN
                    continue
            except Exception:
                pass
            if isinstance(v, str) and not v.strip():
                continue
            count += 1
        return count
    return df.apply(_row_non_blank, axis=1)

def _substantive_fill_counts(df) -> "pandas.Series":
    """Per-row non-blank count, counting only columns that aren't date-like.

    Used to tell a genuine blank template row (date pre-filled, nothing
    else) apart from a real row that's merely sparse — e.g. a footer/
    grand-total row with just a label + a total. Both can have the SAME
    (or the total row can have an even lower) raw fill count from
    _fill_counts, so filtering by "count > global minimum" misclassifies
    the total row as a blank template and drops it from the tail preview.
    A row only counts as blank/template here if nothing outside date
    columns is filled at all."""
    date_cols = [c for c in df.columns if "date" in str(c).lower()]
    other = df.drop(columns=date_cols) if date_cols else df
    return _fill_counts(other)


def _content_filled_rows(df):
    """Boolean mask of rows with actual task/content data vs pre-filled template rows.

    Daily-activity sheets pre-fill employee name and sometimes dates for future
    rows, leaving task description blank. Those template rows look 'substantive'
    to _substantive_fill_counts but carry no real work entry. This function
    identifies a primary content column and returns True only for rows where it
    is non-empty — so the tail preview lands on the last genuine work entry.

    Falls back through several tiers when no single recognisable content column
    exists: (1) status columns, (2) any non-admin/non-date column with data,
    (3) _substantive_fill_counts > 0 as a last resort."""
    high_priority_phrases = [
        "task description", "what was worked on", "work description",
        "activity description", "task detail", "work detail",
    ]
    content_keywords = [
        # Task/work — most common in daily productivity trackers
        "task", "tasks", "today", "daily", "work", "what was",
        # Activity/output descriptions
        "description", "detail", "activity", "activities", "output", "outcome",
        # Other content indicators
        "deliverable", "notes", "remarks", "learning", "module", "topic",
        "project", "assigned", "hours", "hrs", "time", "comment",
    ]
    status_keywords = ["status", "progress", "done", "complete", "pending"]

    def _first_filled_col(keywords):
        for col in df.columns:
            col_lower = str(col).lower()
            if any(kw in col_lower for kw in keywords):
                non_empty = df[col].notna() & (df[col].astype(str).str.strip().ne(""))
                if non_empty.sum() >= 3:
                    return non_empty
        return None

    mask = _first_filled_col(high_priority_phrases)
    if mask is not None:
        return mask
    mask = _first_filled_col(content_keywords)
    if mask is not None:
        return mask
    mask = _first_filled_col(status_keywords)
    if mask is not None:
        return mask

    # Smarter fallback: rows where any NON-admin, NON-date column is filled.
    # A plain _substantive_fill_counts > 0 counts pre-filled employee name and
    # serial-number columns, so template rows (name filled, task blank) pass
    # the filter and the "last real entry" incorrectly lands on a blank row.
    admin_keywords = ["name", "employee", "emp", "sr.", "s.no", "sno", "serial", "sl.", "sl no"]
    data_cols = [
        c for c in df.columns
        if not any(kw in str(c).lower() for kw in admin_keywords)
        and "date" not in str(c).lower()
    ]
    if data_cols:
        import pandas as pd
        any_data_filled = df[data_cols].apply(
            lambda col: col.notna() & (col.astype(str).str.strip().ne("")), axis=0
        ).any(axis=1)
        if any_data_filled.sum() >= 3:
            return any_data_filled

    return _substantive_fill_counts(df) > 0


def _last_filled_row_summary(df, filled_df) -> str:
    """One-line annotation of the last filled row for explicit injection into sheet headers.

    Uses the row with the LATEST VALID DATE as the "last entry" — this survives
    two failure modes that fool positional iloc[-1]:
      (a) pre-filled template rows at the bottom (employee name / date pre-filled,
          task description blank) that appear after the last real work entry, and
      (b) embedded secondary-header rows (e.g. "No | Task | Detail | Date") that
          sit below the main table in the same sheet.
    Falls back to positional last row (skipping obvious header-like rows) when no
    parseable dates exist."""
    if filled_df is None or filled_df.empty:
        return ""

    # Skip rows that look like embedded sub-headers or title rows — these appear
    # in some sheets below the main data table (e.g. a row where the Employee Name
    # column contains "Detail" or "No" instead of a real person's name).
    emp_cols = [c for c in df.columns
                if "employee" in str(c).lower() or "emp" in str(c).lower()]
    candidate = filled_df
    if emp_cols:
        _header_vals = {
            "employee", "name", "detail", "details", "employee name",
            "emp name", "sr no", "s no", "s.no", "no", "employee name:",
        }
        hdr_mask = candidate[emp_cols[0]].astype(str).str.strip().str.lower().isin(_header_vals)
        non_hdr = candidate[~hdr_mask]
        if not non_hdr.empty:
            candidate = non_hdr

    # Find the row with the LATEST DATE rather than the positionally last row.
    # Key challenges:
    #   (a) Mixed column types: some sheets use Excel dates (datetime objects),
    #       others use DD.MM.YYYY / DD/MM/YYYY text strings.
    #   (b) dayfirst=False on "07.05.2026" → July 5 (wrong); must detect format.
    #   (c) Data-entry outliers like "25.03.2028" must not beat real recent rows.
    # Strategy: detect dayfirst from the first string value, parse with that
    # setting, retry NaTs with opposite setting, then cap at today.
    import pandas as _pd
    import datetime as _dtmod
    import re as _re_date
    last = None
    date_cols = [c for c in df.columns if "date" in str(c).lower()]
    if date_cols:
        try:
            raw_series = candidate[date_cols[0]]
            # Detect whether strings in this column use DD/MM (dayfirst) or ISO.
            use_dayfirst = False
            for _v in raw_series:
                if isinstance(_v, str) and _v.strip():
                    use_dayfirst = not bool(_re_date.match(r'^\d{4}[-/]', _v.strip()))
                    break
            parsed = _pd.to_datetime(raw_series, errors="coerce", dayfirst=use_dayfirst)
            # Retry NaTs with opposite setting (handles "24/6/2026" in mixed series).
            nat_mask = parsed.isna()
            if nat_mask.any():
                parsed = parsed.copy()
                parsed[nat_mask] = _pd.to_datetime(
                    raw_series[nat_mask], errors="coerce", dayfirst=not use_dayfirst
                )
            # Cap at today — excludes data-entry errors (future years like 2028).
            today = _pd.Timestamp(_dtmod.date.today())
            valid = parsed[(parsed.notna()) & (parsed <= today)]
            if not valid.empty:
                # When multiple rows tie for the same latest date, idxmax()
                # returns the FIRST tied row -- wrong for daily logs where several
                # entries share one date and the true "latest" is the last one
                # entered that day. Take the last index among all max-date ties.
                max_date = valid.max()
                tied_idx = valid[valid == max_date].index
                last = candidate.loc[tied_idx[-1]]
        except Exception:
            pass
    if last is None:
        last = candidate.iloc[-1]

    parts = []
    for col, val in zip(df.columns, last.tolist()):
        if val is None:
            continue
        try:
            if val != val:  # NaN != NaN
                continue
        except Exception:
            pass
        s = str(val).strip()
        if s and s not in ("nan", "None", "NaT", ""):
            parts.append(f"{col}: {s[:300]}")
    if not parts:
        return ""
    return "► LATEST FILLED ROW (copy these values exactly when answering 'latest entry' questions): " + " | ".join(parts) + "\n"


def _df_to_labeled_rows(df) -> str:
    """Render each row as explicit `column=value` pairs instead of raw CSV.

    A blank cell in plain CSV collapses to an empty field between two commas
    (e.g. "A,,C") — with several blanks in a row the model can lose track of
    which comma-gap belongs to which column and reads the following values
    under the wrong header. Labeling every value with its column name keeps
    every column present on every row, blank or not, so alignment can't drift."""
    cols = [str(c) for c in df.columns]

    def _cell(v):
        if v is None:
            return ""
        try:
            if v != v:  # NaN != NaN
                return ""
        except Exception:
            pass
        return str(v)

    lines = []
    for _, row in df.iterrows():
        # Positional zip, not row[c] — duplicate column names make row[c] return
        # multiple values instead of one, which crashes the NaN check below.
        lines.append(" | ".join(f"{c}={_cell(v)}" for c, v in zip(cols, row.tolist())))
    return "\n".join(lines)

def _markdown_table_header(df) -> str:
    """The header + separator lines of a GFM markdown table for this dataframe's columns."""
    cols = [str(c) for c in df.columns]
    return "| " + " | ".join(cols) + " |\n|" + "|".join(["---"] * len(cols)) + "|"

def _markdown_table_rows(df) -> list:
    """One markdown table row-string per dataframe row (no header) — kept
    separate from the header so a caller under a character budget can add
    rows one at a time and stop cleanly at a row boundary, never truncating
    a row in the middle and leaving a broken/malformed table line."""
    def _cell(v):
        if v is None:
            return ""
        try:
            if v != v:  # NaN != NaN
                return ""
        except Exception:
            pass
        return str(v).replace("|", "\\|").replace("\n", " ").strip()

    return ["| " + " | ".join(_cell(v) for v in row.tolist()) + " |" for _, row in df.iterrows()]

def _df_to_markdown_table(df) -> str:
    """Render a dataframe as a ready-to-use GFM markdown table — every row,
    every column, built deterministically in Python rather than left for the
    model to hand-type.

    Asking an LLM to freehand-regenerate a wide markdown table (many columns)
    across many rows is exactly where models silently drop rows under
    generation-length pressure — observed directly: a 27-column x 6-row sheet
    came back with only 2 of 6 rows, followed by the model confidently
    claiming the table was complete. The underlying context handed to the
    model was already verified correct in that case; the loss happened purely
    during the model's own output generation, not from missing/wrong context.
    Handing over an already-correct table for the model to copy verbatim
    removes that failure mode instead of hoping the model gets it right."""
    return "\n".join([_markdown_table_header(df)] + _markdown_table_rows(df))

def _categorical_summary(df, max_cols: int = 6, max_vals_per_col: int = 15) -> str:
    """Exact value-counts for likely-categorical columns (brand, rep, product,
    status, region, ...), computed over the FULL dataframe.

    Sheets over 100 rows only get a 50-row head/tail sample in the row
    preview — a "top brand" or "how many orders per rep" question answered
    from that sample alone silently undercounts anything that fell in the
    omitted middle. This gives the model ground-truth counts to fall back on
    regardless of sheet size, without dumping every row as text."""
    n = len(df)
    candidates = []
    for i, col in enumerate(df.columns):
        # df[col] would return a DataFrame (not a Series) when the sheet has
        # duplicate column names — .dtype then doesn't exist and crashes the
        # whole extraction (silently dropping this file from a zip). iloc by
        # position always returns a single Series regardless of name clashes.
        s = df.iloc[:, i]
        if s.dtype.kind != "O":  # not text/object — covers both legacy `object`
            continue             # dtype and pandas' newer StringDtype (kind "O")
        s = s.astype(str).str.strip()
        s = s[(s != "") & (s.str.lower() != "nan")]
        if s.empty:
            continue
        nunique = s.nunique()
        # Skip near-constant columns (nothing to break down) and high-cardinality
        # ones (free-text notes, IDs) where "top values" isn't a meaningful stat.
        if nunique < 2 or nunique > min(50, max(10, n * 0.5)):
            continue
        if s.str.len().mean() > 40:
            continue
        candidates.append((col, s))
        if len(candidates) >= max_cols:
            break

    if not candidates:
        return ""

    lines = [f"\n\nEXACT value counts computed over all {n:,} rows (use these for any "
             "\"top N\" / \"how many\" / \"breakdown by\" question — do not recount from "
             "the row preview above, which only shows a partial sample):"]
    for col, s in candidates:
        counts = s.value_counts()
        top = counts.head(max_vals_per_col)
        parts = [f"{k}: {v}" for k, v in top.items()]
        extra = len(counts) - len(top)
        tail = f" (+{extra} more distinct values)" if extra > 0 else ""
        lines.append(f"- {col}: {', '.join(parts)}{tail}")
    return "\n".join(lines)

# PDF text is returned with a "[Page n/N]" line before every page so a file too
# long for one prompt can be split into page chunks, and so skipped pages can be
# named. (No dashes in the marker: _pdf_text_quality_score counts lone dashes.)
_PAGE_MARK_RE  = re.compile(r"^\[Page (\d+)/(\d+)\]$", re.M)
_PAGE_NOT_OCRD = "(page not read: over the OCR page limit)"
_OCR_MAX_PAGES = 80


def _join_pages(pages):
    n = len(pages)
    return "\n\n".join(f"[Page {i}/{n}]\n{(t or '').strip()}" for i, t in enumerate(pages, 1)).strip()


def _extract_bytes(raw: bytes, filename: str) -> str:
    """Extract readable text from raw file bytes, dispatched by extension."""
    filename = (filename or "").lower()

    if filename.endswith(".pdf"):
        try:
            import pdfplumber, re as _re
            with pdfplumber.open(io.BytesIO(raw)) as pdf:
                layer_pages = [p.extract_text() or "" for p in pdf.pages]
            text = "\n".join(layer_pages).strip()

            def _pdf_text_quality_score(t: str) -> float:
                """Detect garbled text-layer extractions from layout-corrupted financial PDFs.

                These PDFs have an embedded text layer but characters are scrambled or
                numbers split across tokens (e.g. '3 - 2,7 - 4,4 - 0,21 - 4.3 - 3'
                instead of '32,74,40,214.33') due to multi-column Tally/accounting
                software rendering.  Score < 0.55 → fall back to OCR.

                Penalty signals (garbled text):
                  - Lone '-' chars used as column separators/decoration
                  - '~' and '#' noise characters (common in Tally PDF artifacts)
                  - Digit sequences broken with ' - ' (split numbers: '3 - 2,7 - 4')
                  - Words corrupted with embedded digits/punct (e.g. '/nstalafi0n')
                  - Lines that are >65% dashes/tildes (layout noise lines)
                Bonus signal (clean text):
                  - Well-formed Indian-format amounts (X,XX,XXX.XX)
                """
                if not t:
                    return 0.0
                total = max(len(t), 1)
                lone_dashes     = len(_re.findall(r'(?<!\w)-(?!\w)', t))
                tilde_noise     = len(_re.findall(r'[~#]', t))
                # Broken number: digit, optional comma/digit, then ' - ' then digit
                broken_nums     = len(_re.findall(r'\d[\d,]* - \d', t))
                # OCR-corrupted words: letter immediately followed by digit/special inside a word
                corrupted_words = len(_re.findall(r'[A-Za-z][0-9:@|]{1}[A-Za-z]|[A-Za-z]{1,3}[0-9]{2,}[A-Za-z]', t))
                # Lines that are >65% decorative noise chars
                lines = t.split('\n')
                noisy_lines = sum(
                    1 for l in lines
                    if l.strip() and sum(1 for c in l if c in '-~ ') / max(len(l.strip()), 1) > 0.65
                )
                # Well-formed Indian crore/lakh amounts
                good_numbers    = len(_re.findall(r'\d{1,2},\d{2},\d{2,3}(?:,\d{3})*\.\d{2}', t))
                noise_score     = (lone_dashes + tilde_noise * 3 + broken_nums * 12
                                   + corrupted_words * 8 + noisy_lines * 5) / total
                good_bonus      = min(good_numbers / max(total / 300, 1), 1.0) * 0.20
                return max(0.0, min(1.0, 1.0 - noise_score * 6 + good_bonus))

            quality = _pdf_text_quality_score(text)
            needs_ocr = len(text) < 100 or quality < 0.55

            if needs_ocr:
                from services.ocr import ocr_pdf
                ocr_result = ocr_pdf(raw, max_chars=80000, max_pages=_OCR_MAX_PAGES, name=filename)
                ocr_text = ocr_result["text"]
                if ocr_result.get("pages") and ocr_text.strip():
                    # Per-page text is not cut to max_chars: long files are read in
                    # page chunks later (_plan_multi_file), so keep every page.
                    pages = list(ocr_result["pages"])
                    n_total = max(ocr_result.get("n_pages") or 0, len(pages))
                    pages += [_PAGE_NOT_OCRD] * (n_total - len(pages))
                    ocr_text = _join_pages(pages)
                if ocr_text.strip():
                    logger.info("[FileExtract] %s text layer (quality=%.2f, chars=%d) — used OCR fallback "
                                "(engine=%s confidence=%.3f chars=%d)",
                                "garbled" if len(text) >= 100 else "no",
                                quality, len(text),
                                ocr_result["engine_used"], ocr_result["confidence"], len(ocr_text))
                    return ocr_text
                # OCR failed or returned nothing — fall back to the original (possibly garbled) text
                if text:
                    logger.warning("[FileExtract] OCR returned empty for '%s' — using text layer as-is", filename)
                    return _join_pages(layer_pages)
            return _join_pages(layer_pages) if text else ""
        except Exception as e:
            logger.warning("[FileExtract] PDF error: %s", e)
            return ""

    if filename.endswith(".docx"):
        try:
            from docx import Document
            doc = Document(io.BytesIO(raw))
            return _docx_full_text(doc)
        except Exception as e:
            logger.warning("[FileExtract] DOCX error: %s", e)
            return ""

    if filename.endswith((".txt", ".csv", ".md", ".log")):
        try:
            return raw.decode("utf-8", errors="ignore").strip()
        except Exception:
            return ""

    if filename.endswith((".xlsx", ".xls")):
        try:
            from blueprints.parquet import _read_all_sheets
            sheets = _read_all_sheets(raw, filename)
            non_empty = {k: v for k, v in sheets.items() if not v.empty}
            n_sheets = len(non_empty)
            xlsx_max_chars = min(120000, max(40000, n_sheets * 5000))
            intro = (
                f"This workbook has {n_sheets} sheet(s), listed separately below with their "
                "EXACT row/column counts computed by the system — always quote these exact numbers "
                "when asked; do not recount from the (possibly truncated) preview text. "
                "Every sheet is listed here even if its data preview below had to be shortened to fit "
                "— if the user asks about a specific sheet by name, that count is still accurate."
            )
            # First pass: compute content masks + last-row summaries for all sheets so we
            # can build a QUICK REFERENCE block at the TOP before the full per-sheet details.
            sheet_data_list = []
            for sheet_name, df in non_empty.items():
                df = df.rename(columns=lambda c: " ".join(str(c).split()))
                content_mask = _content_filled_rows(df)
                filled_for_last = df[content_mask] if content_mask.any() else df
                last_row_note = _last_filled_row_summary(df, filled_for_last)
                sheet_data_list.append({
                    "name": sheet_name, "df": df,
                    "content_mask": content_mask,
                    "filled_for_last": filled_for_last,
                    "last_row_note": last_row_note,
                })
            _QR_PREFIX = ("► LATEST FILLED ROW (copy these values exactly when "
                          "answering 'latest entry' questions): ")
            import re as _re
            import pandas as _pd2

            def _norm_date(raw: str) -> str:
                """Normalize any date string to DD-Mon-YYYY for consistent display.

                Uses ISO detection to avoid the dayfirst conflict:
                - Strings starting with a 4-digit year (YYYY-…) → dayfirst=False
                - All others (DD.MM.YYYY, DD/MM/YYYY, etc.) → dayfirst=True
                Single-string pd.to_datetime() can't infer DD.MM format without
                an explicit dayfirst; only series-level parsing infers it from context."""
                if not raw:
                    return raw
                import re as _re2
                is_iso = bool(_re2.match(r'^\d{4}[-/]', raw.strip()))
                try:
                    dt = _pd2.to_datetime(raw, errors="coerce", dayfirst=not is_iso)
                    if _pd2.notna(dt):
                        return dt.strftime("%d-%b-%Y")
                except Exception:
                    pass
                return raw.split()[0]  # strip time component at minimum

            def _parse_qr_date(raw: str):
                """Return a sortable Timestamp (or NaT) from a date string."""
                import re as _re3
                is_iso = bool(_re3.match(r'^\d{4}[-/]', raw.strip()))
                try:
                    return _pd2.to_datetime(raw, errors="coerce", dayfirst=not is_iso)
                except Exception:
                    return _pd2.NaT

            qr_entries = []  # list of (sort_key, line_text)
            for sd in sheet_data_list:
                note = sd["last_row_note"]
                if not note:
                    qr_entries.append((_pd2.NaT, f"  [{sd['name']}]: (no data found)"))
                    continue
                full = note.replace(_QR_PREFIX, "").strip()
                emp_m = _re.search(r'Employee Name[:\s:]+([^|]+)', full, _re.IGNORECASE)
                date_m = _re.search(r'(?<!\w)Date[:\s]+([^|]+)', full, _re.IGNORECASE)
                # Task/activity text lives under several header spellings across sheets
                # (e.g. "Task Description (What was worked on)", "Task Description:").
                # Grab whatever follows the first "Task Description" or "Task" label so
                # the quick-reference line carries the actual work item, not just who/when.
                task_m = _re.search(r'Task Description[^:]*:\s*([^|]+)', full, _re.IGNORECASE)
                if not task_m:
                    task_m = _re.search(r'(?<!\w)Task[:\s]+([^|]+)', full, _re.IGNORECASE)
                emp = emp_m.group(1).strip() if emp_m else ""
                date_val = date_m.group(1).strip() if date_m else ""
                task = task_m.group(1).strip()[:400] if task_m else ""
                norm_date = _norm_date(date_val) if date_val else ""
                sort_key = _parse_qr_date(date_val) if date_val else _pd2.NaT
                summary_parts = []
                if emp:
                    summary_parts.append(f"Employee: {emp}")
                if task:
                    summary_parts.append(f"Task: {task}")
                if norm_date:
                    summary_parts.append(f"Latest Date: {norm_date}")
                summary = " | ".join(summary_parts) if summary_parts else full[:150]
                qr_entries.append((sort_key, f"  [{sd['name']}]: {summary}"))

            # Sort by latest date descending so "date wise" order is immediately clear.
            qr_entries.sort(key=lambda x: x[0] if _pd2.notna(x[0]) else _pd2.Timestamp.min, reverse=True)
            qr_lines = [
                f"QUICK REFERENCE — latest filled row per sheet, sorted most-recent-first "
                f"({len(sheet_data_list)} sheets total — when asked to list all, EVERY one of the "
                f"{len(sheet_data_list)} lines below must appear in your answer EXACTLY ONCE EACH, "
                f"in this exact sorted order — do not repeat any sheet name, do not skip any, and do "
                f"NOT invent, add, or mention any sheet/employee name that is not one of these "
                f"{len(sheet_data_list)} exact names):"
            ] + [line for _, line in qr_entries]
            quick_ref = "\n".join(qr_lines)
            parts = [intro, quick_ref]
            budget_left = xlsx_max_chars - sum(len(p) + 2 for p in parts)
            per_sheet_budget = max(400, (budget_left - len(sheet_data_list)) // max(len(sheet_data_list), 1))
            for _sd in sheet_data_list:
                sheet_name = _sd["name"]
                df = _sd["df"]
                filled_for_last = _sd["filled_for_last"]
                last_row_note = _sd["last_row_note"]
                header = (f"--- SHEET: {sheet_name} — EXACT: {len(df):,} rows x {len(df.columns)} columns ---\n"
                          f"Columns: {', '.join(str(c) for c in df.columns)}\n"
                          f"{last_row_note}")
                room = max(0, per_sheet_budget - len(header))
                n = len(df)
                if n <= 100:
                    # A ready-made markdown table the model is told to copy verbatim,
                    # not hand-retype — see _df_to_markdown_table's docstring for why:
                    # freehand-regenerating a wide table is exactly where a model
                    # silently drops rows, even when the context it was given (like
                    # this one) is fully correct. Rows are added one at a time and
                    # stopped at a clean boundary (never mid-row) if budget runs out —
                    # a blind [:room] slice here would emit a malformed, half-written
                    # last row instead of an honestly-labeled partial table.
                    table_intro = "Data — ready-made markdown table:\n"
                    md_header = _markdown_table_header(df) + "\n"
                    row_lines = _markdown_table_rows(df)
                    fixed_overhead = len(table_intro) + len(md_header) + 400
                    rows_budget = max(0, room - fixed_overhead)
                    included, used = [], 0
                    for line in row_lines:
                        if used + len(line) + 1 > rows_budget:
                            break
                        included.append(line)
                        used += len(line) + 1
                    if len(included) == n:
                        outro = ("\n\nIf the user asks for a table/summary table, reproduce the table above "
                                  "VERBATIM in your answer. Do NOT hand-retype it row by row, do NOT drop, "
                                  "shorten, or summarize any row — no matter how many columns it has. Every "
                                  f"row in the table above ({n:,} total) must appear in your answer if a table is requested.")
                    else:
                        outro = (f"\n\n[Only {len(included):,} of {n:,} rows fit in this table due to space — "
                                  f"{n - len(included):,} row(s) omitted here. State this limitation if the user "
                                  "asks for the full table; ask them to query this sheet specifically for more room.]")
                    combined = table_intro + md_header + "\n".join(included) + outro
                    if len(included) == n and len(combined) <= room:
                        labeled = _df_to_labeled_rows(df)
                        extra = "\n\nSame data as column=value pairs (for reasoning about individual values):\n" + labeled
                        if len(combined) + len(extra) <= room:
                            combined += extra
                    preview = combined[:room]
                else:
                    # Rows are usually entered in chronological/sequential order (e.g. daily
                    # logs) — a head-only preview means the model never sees the newest rows
                    # and gets "latest entry" questions wrong. Show both ends, each within its
                    # own guaranteed share of the budget so the tail can't get squeezed out.
                    # Many sheets are pre-formatted with trailing near-blank rows (dates filled
                    # in far into the future with no actual content yet) — a plain .tail(50)
                    # would land entirely on those instead of the real last entries, so pick
                    # the tail from substantively-filled rows only.
                    # Reuse content_mask / filled_for_last already computed for the header note.
                    filled = filled_for_last if not filled_for_last.empty else df
                    if filled.empty:
                        filled = df
                    cat_summary = _categorical_summary(df)
                    _LABEL_OVERHEAD = 250
                    room_for_rows = max(100, room - len(cat_summary) - _LABEL_OVERHEAD)
                    head_budget = room_for_rows // 2
                    tail_budget = room_for_rows - head_budget
                    head_csv = _df_to_labeled_rows(df.head(50))[:head_budget]
                    tail_rows = _df_to_labeled_rows(filled.tail(50)).split("\n")
                    tail_kept, chars_used = [], 0
                    for row_line in reversed(tail_rows):
                        cost = len(row_line) + 1
                        if chars_used + cost > tail_budget:
                            break
                        tail_kept.insert(0, row_line)
                        chars_used += cost
                    tail_csv = "\n".join(tail_kept)
                    omitted = n - 100
                    preview = (f"First 50 rows:\n{head_csv}\n"
                               f"... ({omitted:,} middle rows omitted — ask about this sheet by name for the full data) ...\n"
                               f"Last 50 substantively-filled rows (most recent real entries, trailing blank/template rows skipped):\n{tail_csv}"
                               f"{_trailing_blank_note(df, filled)}"
                               f"{cat_summary}")
                    preview = preview[:room]
                parts.append(header + preview)
            return "\n\n".join(parts)[:xlsx_max_chars].strip()
        except Exception as e:
            logger.warning("[FileExtract] Excel error: %s", e)
            return ""

    if filename.endswith(".ppt"):
        # Legacy binary format — python-pptx only reads OOXML .pptx.
        return "Could not read this file — legacy .ppt format isn't supported, please save it as .pptx and re-upload."

    if filename.endswith(".pptx"):
        try:
            from pptx import Presentation
            prs = Presentation(io.BytesIO(raw))
            slides = []
            for i, slide in enumerate(prs.slides, 1):
                lines = []
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        lines.extend(p.text.strip() for p in shape.text_frame.paragraphs if p.text.strip())
                    if shape.has_table:
                        for row in shape.table.rows:
                            lines.append(" | ".join(cell.text.strip() for cell in row.cells))
                if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
                    lines.append(f"[Speaker notes: {slide.notes_slide.notes_text_frame.text.strip()}]")
                if lines:
                    slides.append(f"--- SLIDE {i} ---\n" + "\n".join(lines))
            return "\n\n".join(slides).strip()
        except Exception as e:
            logger.warning("[FileExtract] PPTX error: %s", e)
            return ""

    if filename.endswith(".zip"):
        try:
            import zipfile
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                entries = [
                    info for info in zf.infolist()
                    if not info.is_dir()
                    and not info.filename.startswith(_ZIP_SKIP_DIRS)
                    and "/." not in f"/{info.filename}"
                    and not info.filename.lower().endswith(".zip")
                ][:_ZIP_MAX_ENTRIES]
                if not entries:
                    return ""

                # Give every entry a fair, guaranteed slice of the zip's total
                # budget up front — reading files in infolist() order otherwise
                # lets one large file (e.g. a big spreadsheet) burn the entire
                # budget and silently starve every file that comes after it.
                per_file_budget = max(1500, _ZIP_MAX_CHARS // len(entries))
                parts = []
                total = 0
                for info in entries:
                    if total >= _ZIP_MAX_CHARS:
                        break
                    name = info.filename
                    try:
                        inner_raw = zf.read(info)
                    except Exception as e:
                        logger.warning("[FileExtract] Zip entry read error (%s): %s", name, e)
                        continue
                    inner_text = _extract_bytes(inner_raw, name)
                    if not inner_text:
                        continue
                    budget = min(per_file_budget, _ZIP_MAX_CHARS - total)
                    chunk = f"--- FILE: {name} ---\n{inner_text[:budget]}"
                    parts.append(chunk)
                    total += len(chunk)
            return "\n\n".join(parts).strip()
        except Exception as e:
            logger.warning("[FileExtract] ZIP error: %s", e)
            return ""

    if _looks_like_text(raw):
        return raw.decode("utf-8", errors="ignore").strip()

    return ""

def _extract_file_text(file_storage) -> str:
    filename = file_storage.filename or ""
    raw = file_storage.read()
    return _extract_bytes(raw, filename)

def _extract_followup(answer: str):
    """Strip FOLLOWUP:q1|q2|q3 from the end of LLM output. Returns (clean_answer, [questions])."""
    if 'FOLLOWUP:' not in answer:
        return answer, []
    idx = answer.rfind('FOLLOWUP:')
    clean = answer[:idx].rstrip()
    raw = answer[idx + 9:]
    qs = [q.strip().strip('"').strip("'") for q in raw.split('|') if q.strip()][:4]
    return clean, [q for q in qs if 6 < len(q) < 120]

def _wrap_ans(answer, next_actions=None, saved_file=None):
    return {"answer": answer, "data": [], "result": [], "module": "home",
            "trace_id": uuid.uuid4().hex[:12], "artifacts": [], "warnings": [],
            "next_actions": next_actions or [], "saved_file": saved_file}

def _auto_save_to_hub(answer: str, email: str, fallback_content: str = "", user_text: str = ""):
    """Detect a [SAVE:name] marker in an AI answer, render it (McKinsey-style
    PPTX/PDF/DOCX/XLSX), and save it into the user's File Hub (My Files) so it
    shows up next to manually-uploaded files. Returns (clean_answer, entry|None).

    user_text: the original user request, passed through so parse_save_marker
    can detect an explicit row/record count (e.g. "3000+ rows") for a
    tabular file and expand it deterministically rather than trust the model
    to type that many rows itself."""
    from services.doc_builder import parse_save_marker
    clean, safe_name, ext, content_bytes = parse_save_marker(answer, fallback_content, user_text)
    if safe_name is None:
        return clean, None
    entry, problem = _save_bytes_to_hub(email, safe_name, ext, content_bytes)
    if problem:
        return clean or f"I generated {safe_name}, but {problem}", None
    # The model sometimes replies with ONLY the [SAVE:...] marker and no
    # lead-in sentence — parse_save_marker then strips everything,
    # leaving clean == "". The frontend treats an empty answer as a
    # failure (red/error bubble) even though the file saved fine, so
    # never hand back an empty string when generation actually succeeded.
    return clean or f"Here's your {safe_name}.", entry


def _save_bytes_to_hub(email: str, safe_name: str, ext: str, content_bytes: bytes):
    """Write a generated file into the user's File Hub (My Files). -> (entry, None) or (None, problem)."""
    try:
        from blueprints.file_hub import _user_dir, _load_manifest, _save_manifest, MAX_FILES
        manifest = _load_manifest(email)
        if len(manifest) >= MAX_FILES:
            logger.warning("[Assistant] Auto-save skipped — file hub full for %s", email)
            return None, "your File Hub is full — delete a file and ask me again to save it."
        fid         = uuid.uuid4().hex[:16]
        d           = _user_dir(email)
        stored_file = f"{fid}{ext}"
        with open(os.path.join(d, stored_file), "wb") as out:
            out.write(content_bytes)
        entry = {
            "id": fid, "original_name": safe_name,
            "original_size": len(content_bytes), "ext": ext,
            "created": datetime.now(timezone.utc).isoformat(),
            "stored_as": "original", "stored_file": stored_file,
            "stored_size": len(content_bytes), "type": "document",
        }
        manifest.insert(0, entry)
        _save_manifest(email, manifest)
        logger.info("[Assistant] AI auto-saved %s (%s bytes) to file hub for %s", safe_name, len(content_bytes), email)
        return entry, None
    except Exception as exc:
        logger.error("[Assistant] Auto-save failed: %s", exc)
        return None, "couldn't save it to your File Hub. Please try again."

# ── Ollama (DGX) ───────────────────────────────────────────────────────────────
def _ollama_chat(user_input: str, sap_context: str = "", use_case: str = "general", model: str = None) -> str:
    ollama_model = model or llm_config.DEFAULT_MODEL

    messages = [{"role": "system", "content": _get_system_prompt(use_case)}]

    if sap_context:
        if use_case in ("document", "myfiles", "summarize"):
            # For document use-cases inject the content directly into the user
            # message so the model grounds its answer in the actual file text.
            # Injecting it as a separate "system" message labelled "Live SAP
            # Data" confused the model into ignoring it entirely.
            user_message = f"Here is the content of the uploaded document(s):\n\n{sap_context}\n\n---\n\n{user_input}"
        else:
            # SAP / general use-cases: context is live database/query data.
            # Grounding instruction included directly alongside the data --
            # without it, the model has been observed fabricating a full
            # plausible-looking data table instead of relaying a real
            # STOCK_ERROR/access-denied message it was actually given.
            messages.append({"role": "system", "content": (
                "Live SAP Data (this is your ONLY source of truth for any numbers, "
                "branches, products, or stock figures in this reply):\n" + sap_context + "\n\n"
                "CRITICAL: if the text above starts with or contains 'STOCK_ERROR' or "
                "otherwise indicates the data could not be fetched, is ambiguous, or "
                "access was denied for a brand, you MUST relay that exact message to "
                "the user in your own words and STOP there. Do NOT invent, recall, or "
                "estimate a plausible-looking table of branches/quantities/products in "
                "this case -- fabricating numbers here is a serious error. Only present "
                "a data table if the text above actually contains real rows/figures.")})
            user_message = user_input
    else:
        user_message = user_input

    messages.append({"role": "user", "content": user_message})

    try:
        data = llm_client.chat(
            ollama_model, messages, precise=_is_precise(use_case, user_input),
            keep_alive=_keep_alive_for(ollama_model),
            options={"temperature": 0.1, "num_ctx": llm_config.LLM_CONTEXT_TOKENS, "num_predict": 8192, "repeat_penalty": 1.2, "repeat_last_n": 320},
            timeout=1200,
        )
        return _strip_tool_call_hallucination(data.get("message", {}).get("content", ""))
    except Exception as e:
        logger.warning("[Ollama] Error: %s", e)
        return ""

def _tag_table_rows_with_source(text, filename):
    tag = "[SOURCE: " + filename + "] "
    text = text.replace("<tr>", tag + "<tr>")
    out_lines = []
    for line in text.split("\n"):
        if line.strip() and not line.strip().startswith("[SOURCE:"):
            out_lines.append(tag + line)
        else:
            out_lines.append(line)
    return "\n".join(out_lines)

def _reinsert_source_markers(text: str, filename: str, interval: int = 2500) -> str:
    """Re-stamp the source filename every `interval` characters through a
    long document. Only labeling the file once at the very top is not
    enough -- by the time the model is deep into a dense multi-page
    financial statement, it has effectively drifted away from which file
    (and which period) the numbers it's currently reading belong to. This
    is exactly how same-company, different-period files (e.g. a
    "Provisional" FY25-26 statement vs an "Audited" FY24-25 statement) get
    cross-mixed -- with no extra model calls or latency, just periodic
    re-anchoring within the same context."""
    if len(text) <= interval:
        return text
    marker = f"\n[-- still reading: {filename} --]\n"
    chunks = [text[i:i + interval] for i in range(0, len(text), interval)]
    return marker.join(chunks)


def _keep_alive_for(model_name: str):
    """72b/70b are the heaviest models on shared GPU memory -- let them unload
    immediately so other models (7b/30b) have room to stay resident permanently."""
    if model_name and ("72b" in model_name or "70b" in model_name):
        return "0m"
    return -1


# ── Primary AI call — Ollama only ─────────────────────────────────────────────
def _get_ai_response(user_input: str, sap_context: str = "", use_case: str = "general", model: str = None) -> str:
    answer = _ollama_chat(user_input, sap_context, use_case=use_case, model=model)
    if answer:
        return answer

    logger.error("[AI] Ollama unavailable. No fallback configured.")
    return "⚠️ AI service is currently unavailable. Please try again later."

# ── Helpers ────────────────────────────────────────────────────────────────────
def _get_conv_store():
    from extensions import conversation_store
    return conversation_store

def _get_user_email() -> str:
    """Get authenticated user's email. Flask session takes priority;
    falls back to X-User-Email header (trusted only from localhost/Next.js server)."""
    flask_user = session.get("user")
    if flask_user:
        return flask_user
    if request.remote_addr in ("127.0.0.1", "::1"):
        header_email = request.headers.get("X-User-Email", "").strip()
        if header_email and "@" in header_email:
            return header_email
    return "anon"

def _check_user_rate_limit(email: str) -> bool:
    """Returns True if user is within 1500 req/day limit."""
    try:
        import extensions as ext
        from datetime import datetime
        from zoneinfo import ZoneInfo
        day = datetime.now(tz=ZoneInfo("Asia/Kolkata")).strftime("%Y%m%d")
        key = f"rl:{email}:{day}"
        count = ext.redis_client.get(key)
        count = int(count) if count else 0
        if count >= 1500:
            return False
        ext.redis_client.set(key, count + 1, ex=86400)
        return True
    except:
        return True  # fail open

_FILE_FOLLOWUP_RE = re.compile(
    r'\b(file|document|excel|sheet|csv|data|table|column|row|cell|'
    r'summarize|analyse|analyze|report|total|count|sum|average|'
    r'number|figure|it|this|that|previous|upload|above|show|list|find|'
    r'explain|describe|what|how|which|where|when|who)\b',
    re.IGNORECASE,
)

def _should_inject_file_ctx(user_input: str, use_case: str) -> bool:
    """Only inject stored last_file into context when it's actually relevant.

    document/myfiles modes are designed for file Q&A — always inject.
    For general/summarize/code: inject only when the message is long enough
    (≥5 words) or contains a keyword that suggests a file follow-up.
    This prevents a simple 'hi' from triggering a file-content dump that
    causes Mistral (or any model) to generate Excel/document-related answers."""
    if use_case in ("document", "myfiles"):
        return True
    text = user_input.strip()
    if len(text.split()) >= 5:
        return True
    return bool(_FILE_FOLLOWUP_RE.search(text))


def _handle_chat(data, use_case: str = "general", model: str = None):
    user_input = (data.get("input", "") or "").strip()
    if not user_input:
        return {"error": "No input provided"}, 400

    session_token = _get_user_email()
    conv_store = _get_conv_store()

    if not _check_user_rate_limit(session_token):
        return _wrap_ans("⚠️ You've reached your daily limit of 1500 requests. Please try again tomorrow!"), 200

    if _wants_credit_template(user_input, use_case):
        from services.credit_template import CREDIT_AGENT_NOTE
        if conv_store:
            conv_store.add_turn(session_token, user_input, CREDIT_AGENT_NOTE, use_case=use_case)
        return _wrap_ans(CREDIT_AGENT_NOTE), 200

    history = ""
    if conv_store:
        history = conv_store.format_for_prompt(session_token, use_case=use_case)

    # SAP use-case — hit HANA first (only when user explicitly selected SAP)
    if use_case == "sap":
        if po_tracker.is_stock_query(user_input):
            stock_ctx = po_tracker.answer_stock_query(user_input, session_token)
            ctx = (f"Conversation history:\n{history}\n\n" if history else "") + stock_ctx
            answer = _get_ai_response(user_input, ctx, use_case="sap", model=model)
            clean, next_qs = _extract_followup(answer)
            clean, saved_file = _auto_save_to_hub(clean, session_token, user_text=user_input)
            if conv_store:
                conv_store.add_turn(session_token, user_input, clean, use_case=use_case)
            return _wrap_ans(clean, next_actions=next_qs, saved_file=saved_file), 200
        try:
            hana_payload, status_code = execute_hana_query_flow(user_input)
            hana_rows = hana_payload.get("result") or []
            hana_answer = hana_payload.get("answer") or hana_payload.get("error") or ""
            status_code = 200      # failures are explained in the answer text, not as an HTTP error
            hana_payload.pop("error", None)

            # The SQL engine already resolved follow-ups; old turns only tempt the answer model
            # to narrow fresh rows to an earlier brand / filter.
            ctx = _sap_data_context(user_input, hana_payload)
            answer = _get_ai_response(user_input, ctx, use_case="sap", model=model)
            clean_answer, next_qs = _extract_followup(answer or hana_answer)
            clean_answer, saved_file = _auto_save_to_hub(clean_answer, session_token, user_text=user_input)

            if conv_store:
                conv_store.add_turn(session_token, user_input, clean_answer, use_case=use_case)

            hana_payload.update({
                "answer": clean_answer,
                "data": hana_rows, "module": "sales", "module_label": "SAP HANA",
                "trace_id": uuid.uuid4().hex[:12], "artifacts": [], "warnings": [], "next_actions": next_qs,
                "saved_file": saved_file,
            })
            return hana_payload, status_code

        except Exception as exc:
            logger.error("[Assistant] SAP error: %s\n%s", exc, traceback.format_exc())
            return {"error": f"Assistant error: {exc}"}, 500

    # All other use cases — direct LLM
    ctx_parts = []
    if history:
        ctx_parts.append(f"Conversation history:\n{history}")
    last_file = conv_store.get_last_file(session_token, use_case=use_case) if conv_store else None
    if last_file and _should_inject_file_ctx(user_input, use_case):
        ctx_parts.append(f"Previously uploaded document ({last_file['filename']}), still in scope for follow-up questions:\n{last_file['content']}")
    ctx = "\n\n".join(ctx_parts)
    answer = _get_ai_response(user_input, ctx, use_case=use_case, model=model)
    clean, next_qs = _extract_followup(answer)
    clean, saved_file = _auto_save_to_hub(clean, session_token, user_text=user_input)
    if conv_store:
        conv_store.add_turn(session_token, user_input, clean, use_case=use_case)
    return _wrap_ans(clean, next_actions=next_qs, saved_file=saved_file), 200


_STOCK_ERR_REWRITE = [
    (r"^STOCK_ERROR:\s*", ""),
    (r"This user has no brands assigned — cannot answer any stock question\.", "No brand is assigned to you, so stock data can't be shown."),
    (r"Tell them to contact an admin to get brand access\.", "Please contact an Apex admin to get brand access."),
    (r"Tell the user plainly that this brand is not assigned to them and they cannot view its stock data — "
     r"they should contact an admin if they need access\. Do not show any stock numbers for \w+\.",
     "You can't view its stock data — contact an Apex admin if you need access."),
    (r"Could not tell which brand the user means from their message\. Ask them to specify a brand, e\.g\. one of:",
     "Please tell me which brand you mean, e.g. one of:"),
    (r"Tell the user to try again shortly\.", "Please try again shortly."),
]

def _sap_direct_reply(sap_context, hana_payload):
    """Fixed reply for SAP / stock errors and access refusals — sent as-is, without the
    answer model (it has invented tables for these before)."""
    if sap_context and sap_context.startswith("STOCK_ERROR"):
        msg = sap_context
        for pat, rep in _STOCK_ERR_REWRITE:
            msg = re.sub(pat, rep, msg)
        return msg.strip()
    if hana_payload and (hana_payload.get("error") or hana_payload.get("access_denied") or hana_payload.get("explain")):
        return (hana_payload.get("answer") or hana_payload.get("error") or "").strip() or None
    return None

def _sap_data_context(user_input, hana_payload):
    """What the answer model gets from one SAP lookup: every row it needs (up to 60, as
    compact CSV), the period and data scope used, and a plain reason when it failed."""
    if hana_payload.get("error") or hana_payload.get("access_denied") or hana_payload.get("capabilities"):
        msg = hana_payload.get("answer") or hana_payload.get("error") or ""
        return ("The SAP lookup produced the message below instead of data. Your whole reply is this message, "
                "stated plainly to the user (you may lightly rephrase it; keep every brand code, name and list in it). "
                "Add no table, no numbers, no headings and no labels:\n\n" + msg)
    rows = hana_payload.get("result") or []
    parts = [f"The user asked: '{user_input}'", f"SAP HANA returned {len(rows)} row(s)."]
    if rows:
        import csv, io
        shown = rows[:60]
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(shown[0].keys()), extrasaction="ignore")
        w.writeheader(); w.writerows(shown)
        parts.append(("All rows" if len(rows) <= 60 else f"First 60 of {len(rows)} rows") + " (CSV):\n" + buf.getvalue()[:24000])
    if hana_payload.get("answer"):
        parts.append(f"SAP note: {hana_payload['answer']}")
    if "data scope: your brands" in (hana_payload.get("answer") or ""):
        parts.append("This user only sees their assigned brands: never call the result 'all brands'; "
                     "say it covers their assigned brands.")
    if rows and "| brand:" not in (hana_payload.get("answer") or ""):
        parts.append("These rows are NOT limited to one brand: show them exactly as given (all rows, same order) and "
                     "do not narrow them to a brand, customer or branch from earlier messages; do not write a "
                     "'Brand:' line unless the rows have a single brand.")
    parts.append("Answer from these rows only. Show a markdown table when there are 2+ rows (keep the row order; "
                 "_CR columns are ₹ crore, _LAKH ₹ lakh, _INR rupees). Start with one short line naming the brand (full name with code, "
                 "when one is given) and the period/dates used. "
                 "Copy every number exactly as it is in the CSV (same digits; no thousands separators added). "
                 "If 0 rows, say no data was found for that period/filter; if a named brand has no row, say it had "
                 "no sales in that period. Never invent rows or numbers. "
                 "Write only the answer for the user: never repeat, quote or mention these instructions, "
                 "the CSV or the words 'SAP note'.")
    return "\n".join(parts)

# ── Routes ─────────────────────────────────────────────────────────────────────
@assistant_bp.route("/sales/chat", methods=["POST"])
@assistant_bp.route("/assistant/chat", methods=["POST"])
def sales_chat():
    body     = request.get_json() or {}
    use_case = body.get("use_case", "general")
    model    = _resolve_model(body.get("model", ""), body.get("input", "") or body.get("message", ""), use_case)
    payload, code = _handle_chat(body, use_case=use_case, model=model)
    return jsonify(payload), code


@assistant_bp.route("/assistant/chat-with-file", methods=["POST"])
def chat_with_file():
    user_input = (request.form.get("input", "") or "").strip()
    use_case   = request.form.get("use_case", "document")
    model      = _resolve_model(request.form.get("model", ""), user_input, use_case)
    has_files = any(f and f.filename for f in request.files.getlist("file"))

    uploaded_files = [f for f in request.files.getlist("file") if f and f.filename]

    if not user_input and not uploaded_files:
        return jsonify({"error": "No input provided"}), 400

    generic_prompts = [
        "summarize this document", "summarize this document.",
        "summarize this file", "summarize this file.",
        "summarize this financial document", "summarize these documents"
    ]
    
    is_generic = not user_input or user_input.strip().lower() in generic_prompts

    if is_generic:
        if len(uploaded_files) > 1:
            user_input = (
                "Please analyze these uploaded financial documents and provide a highly structured summary exactly in this format:\n\n"
                "1. **Quick Overview Table**: Create a markdown table with columns: Company, Location/Type, Period, Sales/Revenue, Net Profit, BS Total.\n"
                "2. **Notable Points**: Provide 3-4 bullet points highlighting key insights (e.g., highest turnover/profit, turnarounds, auditor caveats, or margin/leverage warnings).\n"
                "3. **Data Quality Note**: Explicitly mention which financials are 'Provisional/Unaudited' (subject to change) and which are 'Audited'.\n"
                "4. **Next Steps**: Conclude by asking the user how they would like to proceed (e.g., credit-assessment view with red flags, Excel comparison, or deep dive into one company)."
            )
        else:
            user_input = "Summarize this document and describe what it contains."

    session_token = _get_user_email()
    conv_store = _get_conv_store()

    if not _check_user_rate_limit(session_token):
        return jsonify(_wrap_ans("⚠️ You've reached your daily limit of 1500 requests.")), 200

    if _wants_credit_template(user_input, use_case):
        from services.credit_template import CREDIT_AGENT_NOTE
        names = ", ".join(f.filename for f in uploaded_files)
        if conv_store:
            conv_store.add_turn(session_token, f"[Files: {names}] {user_input}" if names else user_input,
                                CREDIT_AGENT_NOTE, use_case=use_case)
        return jsonify(_wrap_ans(CREDIT_AGENT_NOTE)), 200

    file_text = ""
    if uploaded_files:
        parts = []
        # Give every file a fair, guaranteed slice of the total budget up
        # front. A flat overall character cap applied only after joining lets
        # whichever file happens to extract first (or largest) silently eat
        # the whole budget and cut later files out of the model's context
        # entirely -- exactly the failure mode that made an entire uploaded
        # company's financials vanish from a multi-file summary.
        _MULTI_FILE_TOTAL_BUDGET = 150000
        raw_texts = []
        for f in uploaded_files:
            text = _extract_file_text(f)
            if text:
                raw_texts.append((f.filename, text))
        if not raw_texts:
            return jsonify({"error": "Could not extract text from the uploaded files. Supported: PDF, DOCX, TXT, CSV, MD, LOG, XLSX, XLS, PPTX, PPT, ZIP."}), 422
        per_file_budget = max(20000, _MULTI_FILE_TOTAL_BUDGET // len(raw_texts))
        for fname, text in raw_texts:
            truncated = text[:per_file_budget]
            truncated = _tag_table_rows_with_source(truncated, fname)
            note = "" if len(text) <= per_file_budget else f"\n[...{len(text) - per_file_budget} more characters omitted for space — ask about this file by name for the rest...]"
            parts.append(f"=== {fname} ===\n{truncated}{note}")
        file_text = "\n\n".join(parts)

    history = conv_store.format_for_prompt(session_token, use_case=use_case) if conv_store else ""

    filenames = ", ".join(f.filename for f in uploaded_files) if uploaded_files else ""
    ctx_parts = []
    if history:
        ctx_parts.append(f"Conversation history:\n{history}")
    if file_text:
        preview = file_text[:160000]  # raised to match per-file fair-budget total so it stops re-truncating already-budgeted multi-file text
        ctx_parts.append(_PRECISION_EXTRACTION_RULES)
        if len(uploaded_files) > 1:
            ctx_parts.append(_MULTI_FILE_INTEGRITY_RULES)
            all_names = [f.filename for f in uploaded_files]
            ctx_parts.append(
                f"ALL {len(all_names)} FILES UPLOADED IN THIS REQUEST (every one of these must be "
                f"explicitly addressed in your answer -- do not silently skip any, even if a "
                f"summary would read more cleanly without it): {', '.join(all_names)}"
            )
        ctx_parts.append(f"Uploaded document(s) content:\n{preview}")
        if conv_store:
            conv_store.set_last_file(session_token, filenames, file_text, use_case=use_case)
    elif conv_store:
        # No file attached this turn — this may be a follow-up about a file
        # attached earlier in the conversation. Without this, the model would
        # only have a short history summary to go on for "what's the latest
        # row" style questions and would end up guessing.
        last_file = conv_store.get_last_file(session_token, use_case=use_case)
        if last_file:
            ctx_parts.append(f"Previously uploaded document ({last_file['filename']}), still in scope for follow-up questions:\n{last_file['content']}")

    ctx = "\n\n".join(ctx_parts)

    answer = _get_ai_response(user_input, ctx, use_case=use_case, model=model)
    clean, next_qs = _extract_followup(answer)
    clean, saved_file = _auto_save_to_hub(clean, session_token, user_text=user_input)

    if conv_store:
        label = f"[Files: {filenames}] {user_input}" if filenames else user_input
        conv_store.add_turn(session_token, label, clean, use_case=use_case)

    return jsonify(_wrap_ans(clean, next_actions=next_qs, saved_file=saved_file)), 200



def _per_file_messages(name, text, user_input, part=None):
    sys_prompt = _get_system_prompt("document").replace(_MULTI_FILE_SUMMARY_RULES, "")
    scope = ("ONE file's part of a multi-file answer: '" + name + "'. Only this file's content is provided below."
             if not part else
             "one PART of one file for a multi-file answer: '" + name + "', " + part + ". The file was too "
             "long to read at once, so it is read in page chunks; only these pages are provided below "
             "(each page starts with a [Page n/N] line). Other pages of the same file are read separately.")
    focus = (
        "You are preparing " + scope + " The user's request (which covers "
        "several uploaded files) is: \"" + user_input + "\". Extract and summarize "
        "everything from THIS " + ("file" if not part else "part") + " that is needed to answer it: entity names, periods, "
        "every relevant figure, identifiers (invoice/PO/PAN/GST numbers) and dates, "
        "copied exactly as written. Rules: use ONLY the company name that literally "
        "appears in this file; never invent or recall any other company; copy every "
        "digit exactly (do not drop or add leading digits); take 'Net Profit'/'Nett "
        "Profit'/'Profit for the year' from the line literally labelled that -- a grand "
        "total row is NOT net profit. If a value is not present, omit it rather than guessing."
    )
    return [
        {"role": "system", "content": sys_prompt + "\n\n" + _PRECISION_EXTRACTION_RULES + "\n\n" + focus
                                      + "\n\nFile content:\n" + text},
        {"role": "user", "content": "Prepare this " + ("one file's" if not part else "part's") + " part of the answer."},
    ]


def _summarize_one_file(name, text, model, user_input, part=None):
    """Summarize a SINGLE file (or one page chunk of it) in isolation. Because
    the model only ever sees one company at a time here, it cannot mix
    names/numbers across files or invent an entity that isn't present."""
    t0 = time.monotonic()
    label = name + (f" ({part})" if part else "")
    try:
        out = llm_client.chat(
            model, _per_file_messages(name, text, user_input, part), precise=True,
            keep_alive=_keep_alive_for(model),
            options={"temperature": 0.1, "num_ctx": llm_config.LLM_CONTEXT_TOKENS,
                     "num_predict": _PER_FILE_SUMMARY_TOKENS, "repeat_penalty": 1.2,
                     "repeat_last_n": 320},
            timeout=900,
        ).get("message", {}).get("content", "") or ""
        out = _strip_tool_call_hallucination(out).strip()
        logger.info("[per-file] %s summarized in %.1fs (%d chars)", label, time.monotonic() - t0, len(out))
        return out
    except Exception as e:
        logger.warning("[per-file] %s failed: %s", label, e)
        return "(Could not summarize this file: " + str(e) + ")"


def _merge_file_parts(name, part_blocks, model, user_input, max_tokens):
    """Condense the page-chunk summaries of ONE file into a single summary
    (only used when all chunk summaries together don't fit the final prompt)."""
    t0 = time.monotonic()
    msgs = [
        {"role": "system", "content": _PRECISION_EXTRACTION_RULES + "\n\n"
         "Below are partial summaries of ONE file, '" + name + "', each covering different pages. "
         "Merge them into one summary for the user's request: \"" + user_input + "\". Keep every "
         "figure, period and identifier exactly as written, keep the page numbers figures came "
         "from, drop only repetition. Use only what is below.\n\n" + part_blocks},
        {"role": "user", "content": "Merge these partial summaries of " + name + "."},
    ]
    try:
        out = llm_client.chat(model, msgs, precise=True, keep_alive=_keep_alive_for(model),
                              options={"temperature": 0.1, "num_ctx": llm_config.LLM_CONTEXT_TOKENS,
                                       "num_predict": max_tokens, "repeat_penalty": 1.2, "repeat_last_n": 320},
                              timeout=900).get("message", {}).get("content", "") or ""
        out = _strip_tool_call_hallucination(out).strip()
        logger.info("[per-file] %s: %s chunk summaries merged in %.1fs", name, part_blocks.count("#### "),
                    time.monotonic() - t0)
        return out or part_blocks
    except Exception as e:
        logger.warning("[per-file] merging %s failed: %s", name, e)
        return part_blocks


# ── Multi-file uploads ───────────────────────────────────────────────────────
# Every uploaded file must reach the model. Joining them all into one prompt
# used to let llm_client._fit_context cut the prompt from the END, so on the
# 32k vLLM context the last files of a 6-7 PDF upload silently vanished.
# Now: measure the files in tokens; if they all fit, one fast pass as before;
# if not, summarize each file on its own IN PARALLEL (vllm-lb spreads them over
# both Sparks) and answer from those summaries. A file too long even on its own
# is split into page chunks that are all read in parallel too, then combined.
# Anything that still has to be left out is named (by page) in a visible note.
_MULTI_FILE_ANSWER_RESERVE = 6144  # tokens kept free for the answer itself
_PER_FILE_SUMMARY_TOKENS   = 2048  # max length of one file's (or chunk's) summary
_MULTI_FILE_PARALLEL       = 8     # files / chunks extracted or summarized at the same time
_MAX_CHUNKS_PER_FILE       = 4     # ~100k tokens of one file; past that, low-priority pages are skipped
_FILE_CUT_NOTE = "\n[... rest of this file omitted to fit the model's context window ...]"

# Page priority when something must be left out (chunk cap, follow-up context):
# financial statements first, tax-audit forms and the CA's report text last.
# A page whose top carries a statement title is financial even if it is signed
# by the CA; the CA's report quotes "Balance Sheet as at", hence the head-only check.
_PAGE_HEAD_CHARS = 400
_FIN_PAGE_RE = re.compile(
    r"balance\s*sheet|profit\s*(?:and|&)\s*loss|statement\s+of\s+profit|trading\s+(?:and|&)?\s*(?:profit|a/?c\b|account)"
    r"|cash\s*flow|notes?\s+(?:annexed|forming|to\s+(?:the\s+)?(?:financial|accounts))|statement\s+of\s+fixed\s+assets"
    r"|\bnote\s*(?:no\.?)?\s*[-–.]?\s*\d|figures\s+(?:as\s+at|for)\s+the|capital\s+account|significant\s+accounting\s+policies",
    re.I)
_LOW_PAGE_RE = re.compile(
    r"form\s*(?:no\.?\s*)?3c[abd]\b|section\s+44a[ab]\b|\b44ab\b|tax\s+audit|income.?tax\s+(?:act|return)"
    r"|acknowledgement\s+number|name\s+of\s+(?:the\s+)?assessee|\budin\b|auditor(?:'s|’s|s'?|s’)?\s+report"
    r"|we\s+have\s+audited|key\s+audit\s+matters|chartered\s+accountants?\b|section\s+143\b|\bcaro\b"
    r"|whether\b.{0,120}\b(?:section|rule)\s+\d|(?:credited|debited)\s+to\s+the\s+profit",
    re.I)
_AMOUNT_RE = re.compile(r"\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\b\d+\.\d{2}\b")
_PAGE_PRIORITY = {"financial": 2, "other": 1, "tax/audit": 0}


def _page_kind(page_text):
    """'financial' (Balance Sheet / P&L / Notes / cash flow / schedules),
    'tax/audit' (Form 3CA/3CB/3CD, ITR, CA's report text) or 'other'."""
    head = page_text[:_PAGE_HEAD_CHARS]
    low_head = _LOW_PAGE_RE.search(head)
    if _FIN_PAGE_RE.search(head) and not low_head:
        return "financial"
    amounts = len(_AMOUNT_RE.findall(page_text))
    if low_head or (_LOW_PAGE_RE.search(page_text) and amounts < 15):
        return "tax/audit"
    if _FIN_PAGE_RE.search(page_text) and amounts >= 10:
        return "financial"
    return "other"


def _split_units(text):
    """Split a file into readable units: its PDF pages if it carries [Page n/N]
    markers, else ~6000-char parts cut at line breaks. Returns (units, paged)
    where units is [(number, text)]; a page's text keeps its marker line."""
    marks = list(_PAGE_MARK_RE.finditer(text))
    if marks:
        units = []
        for i, m in enumerate(marks):
            start = 0 if i == 0 else m.start()
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            units.append((int(m.group(1)), text[start:end].strip()))
        return units, True
    parts, cur, cur_len = [], [], 0
    for line in text.split("\n"):
        if cur and cur_len + len(line) > 6000:
            parts.append("\n".join(cur)); cur, cur_len = [], 0
        cur.append(line); cur_len += len(line) + 1
    if cur:
        parts.append("\n".join(cur))
    return list(enumerate(parts, 1)), False


# ── Money units: checked by code, never left to the model ───────────────────
# Statements declare a unit ("Amount in Rs.", "₹ Lacs", "Figures in lakhs"),
# but headers can be wrong (a Rupee P&L headed "Figures in lakhs"), and the
# model rescaled figures by 10-100x when converting itself. So: read the
# declared unit from the financial pages, check it against the values, and tag
# every figure in the per-file summaries with a crore/lakh value computed here.
_UNIT_DECL_RE = re.compile(
    r"(?:amounts?|figures?|rupees|₹|rs\.?|inr)[^\n]{0,15}?\bin\s*(?:₹|rs\.?|inr|rupees)?\s*"
    r"(lakhs?|lacs?|crores?|thousands?|millions?|rupees|rs\b\.?|inr|₹)", re.I)
# "Amount in ₹ '000" / "Rs '000": _UNIT_DECL_RE stops at the currency word, but the
# figures are in thousands, not Rupees.
_THOUSANDS_MARK_RE = re.compile(r"\s*['’‘`]\s*000s?(?!\d)")
# Headers _UNIT_DECL_RE does not read: "(In Lakhs)", "Rs. in Mn", "₹ Mn", "INR Million",
# "(₹ in Cr.)", "Rs. '000". Used ONLY when _UNIT_DECL_RE finds nothing in the file, so a
# file whose unit was read before keeps exactly the same result.
_UNIT_DECL_EXTRA_RE = re.compile(
    # currency word right before the unit: "₹ Mn", "Rs. in Lakhs" (no "Amount"), "INR Million"
    r"(?:₹|(?<![a-z])rs\.?|(?<![a-z])inr)\s*(?:in\s*)?"
    r"(lakhs?|lacs?|crores?|thousands?|millions?|mn\b|cr\b\.?|['’‘`]\s*000s?(?!\d))"
    # bracketed header with "in" or a currency word: "(In Lakhs)", "(in Cr.)", "[In '000]"
    r"|[(\[]\s*(?:amounts?\s*)?in\s*(?:₹|rs\.?|inr|rupees)?\s*"
    r"(lakhs?|lacs?|crores?|thousands?|millions?|mn\b|cr\b\.?|['’‘`]\s*000s?(?!\d))\s*\.?\s*[)\]]"
    # bare bracketed unit word: "(Lakhs)", "(Rupees in Lakhs)" is already read above
    r"|[(\[]\s*(lakhs|lacs|crores|thousands|millions)\s*[)\]]"
    # "Figures in '000" / "Amount in Rs. '000"
    r"|(?:amounts?|figures?|rupees)[^\n]{0,15}?\bin\s*(?:₹|rs\.?|inr|rupees)?\s*(['’‘`]\s*000s?(?!\d))"
    # no "in": "(Amount'000')", "(Amount '000)", "(Amt. in 000s)"
    r"|(?:amounts?|amt\.?|figures?)\s*(?:in\s*)?(['’‘`]\s*000s?(?!\d)|(?<=in )000s\b)",
    re.I)
_UNIT_FACTOR = {"rupees": 1, "thousands": 1e3, "lakhs": 1e5, "millions": 1e6, "crores": 1e7}
_IMPLAUSIBLE_RUPEES = 1e11   # ₹10,000 Cr: a larger implied figure means the header's unit is wrong
_MONEY_RE = re.compile(
    r"(?<![\w.,/-])(?<!\d )(\(?-?)(\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d{4,}\.\d{1,2})\)?"
    r"(?![\w%]|[.,]\d|\s*(?:%|\[=|shares|equity|nos|units))", re.I)
_STATEMENT_HEAD_RE = re.compile(r"balance\s*sheet|profit\s*(?:and|&)\s*loss|statement\s+of\s+profit", re.I)


def _norm_unit(word):
    w = word.lower().rstrip(".")
    if w.startswith(("lakh", "lac")): return "lakhs"
    if w.startswith("crore"): return "crores"
    if w.startswith("thousand"): return "thousands"
    if w.startswith("million"): return "millions"
    if w == "mn": return "millions"         # only _UNIT_DECL_EXTRA_RE captures these three
    if w == "cr": return "crores"
    if w.endswith(("000", "000s")): return "thousands"
    return "rupees"


def _declared_units(body):
    """Unit words declared in the financial pages, one per header found."""
    found = []
    for m in _UNIT_DECL_RE.finditer(body):
        unit = _norm_unit(m.group(1))
        if unit == "rupees" and _THOUSANDS_MARK_RE.match(body, m.end()):
            unit = "thousands"              # "Amount in ₹ '000"
        found.append(unit)
    if not found:
        found = [_norm_unit(next(g for g in m.groups() if g)) for m in _UNIT_DECL_EXTRA_RE.finditer(body)]
    return found


def _money_value(s):
    return float(s.replace(",", ""))


def _detect_units(text):
    """{'unit', 'factor', 'declared', 'note'} for one file. 'unit' is None when
    the file never states one (figures are then reported as written)."""
    units, paged = _split_units(text)
    fin = [u for _, u in units if not paged or _page_kind(u) == "financial"] or [u for _, u in units]
    # The size check uses the Balance Sheet / P&L pages only: notes carry share
    # counts and other non-money figures that would skew it.
    stmt = [u for u in fin if _STATEMENT_HEAD_RE.search(u[:_PAGE_HEAD_CHARS])] or fin
    body = "\n".join(fin)
    found = _declared_units(body)
    if not found:
        return {"unit": None, "factor": None, "declared": None, "note": "unit not stated in the file"}
    declared = max(set(found), key=found.count)
    values = sorted((_money_value(m.group(2)) for m in _MONEY_RE.finditer("\n".join(stmt))), reverse=True)
    top = values[min(2, len(values) - 1)] if values else 0   # 3rd largest: one OCR glitch can't decide it
    info = {"unit": declared, "factor": _UNIT_FACTOR[declared], "declared": declared,
            "note": "as stated in the file"}
    if declared != "rupees" and top * _UNIT_FACTOR[declared] > _IMPLAUSIBLE_RUPEES:
        info.update(unit="rupees", factor=1,
                    note=(f"the file's header says {declared}, but its values (e.g. {top:,.2f}) would then be "
                          f"₹{top * _UNIT_FACTOR[declared] / 1e7:,.0f} Cr, so they are actual Rupees"))
    return info


def _fmt_nums(nums):
    """[1, 2, 3, 7, 9, 10] -> '1-3, 7, 9-10'."""
    nums, out = sorted(nums), []
    for n in nums:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(f"{a}-{b}" if a != b else f"{a}" for a, b in out)


def _unit_word(paged, n=2):
    return ("page" if paged else "part") + ("s" if n != 1 else "")


def _select_units(sizes, kinds, budget, keep_financial=False):
    """Indexes of the units to keep within `budget` tokens: financial pages
    first, then other pages, tax-audit / CA-report pages last (each in
    document order). keep_financial: financial pages are kept even past the
    budget. Returns them in document order."""
    if sum(sizes) <= budget:
        return list(range(len(sizes)))
    keep, used = [], 0
    for i in sorted(range(len(sizes)), key=lambda i: (-_PAGE_PRIORITY[kinds[i]], i)):
        if used + sizes[i] <= budget or (keep_financial and kinds[i] == "financial"):
            keep.append(i)
            used += sizes[i]
    return sorted(keep)


def _skipped_detail(units, paged, skipped, kinds):
    """'pages 6-27 skipped (tax/audit)' style text naming exactly what was left out."""
    by_kind = {}
    for i in skipped:
        by_kind.setdefault(kinds[i], []).append(units[i][0])
    return "; ".join(f"{_unit_word(paged, len(v))} {_fmt_nums(v)} skipped ({k})"
                     for k, v in sorted(by_kind.items(), key=lambda kv: _PAGE_PRIORITY[kv[0]]))


def _pack_chunks(idxs, sizes, budget):
    """Group the kept units, in order, into as few chunks of <= budget tokens
    as possible, balanced so the last chunk isn't a tiny leftover."""
    total = sum(sizes[i] for i in idxs)
    n = max(1, -(-total // max(budget, 1)))

    def pack(target):
        chunks, cur, cur_size = [], [], 0
        for i in idxs:
            if cur and (cur_size + sizes[i] > budget or cur_size >= target):
                chunks.append(cur)
                cur, cur_size = [], 0
            cur.append(i)
            cur_size += sizes[i]
        return chunks + ([cur] if cur else [])

    chunks = pack(total / n)
    return chunks if len(chunks) <= n else pack(budget)   # balancing cost a chunk: fill each instead


def _measure_units(model, text):
    units, paged = _split_units(text)
    sizes = _count_parts_tokens(model, [u for _, u in units])
    kinds = [_page_kind(u) for _, u in units] if paged else ["other"] * len(units)
    return units, paged, sizes, kinds


def _chunk_file(name, chunk_budget, measured):
    """Split ONE file that is too long for a single prompt into page chunks
    of <= chunk_budget tokens. Returns (items, skip_detail or "")."""
    units, paged, sizes, kinds = measured
    units, sizes = list(units), list(sizes)
    notes, idxs = [], []
    not_ocrd = [units[i][0] for i, (_, u) in enumerate(units) if u.endswith(_PAGE_NOT_OCRD)]
    if not_ocrd:
        notes.append(f"{_unit_word(paged, len(not_ocrd))} {_fmt_nums(not_ocrd)} not OCR'd (over the {_OCR_MAX_PAGES}-page OCR limit)")
    for i, (num, u) in enumerate(units):
        if u.endswith(_PAGE_NOT_OCRD):
            continue
        if sizes[i] > chunk_budget:   # one page alone bigger than a whole prompt (e.g. an OCR repetition loop)
            units[i] = (num, _cut_to_tokens(u, sizes[i], chunk_budget))
            sizes[i] = chunk_budget
            notes.append(f"{_unit_word(paged, 1)} {num} partly read (too long on its own)")
        idxs.append(i)
    # Fit _MAX_CHUNKS_PER_FILE chunks; whole pages don't pack perfectly, so
    # shrink the selection until they do (financial pages are never dropped).
    sel_budget = chunk_budget * _MAX_CHUNKS_PER_FILE
    while True:
        keep = _select_units([sizes[i] for i in idxs], [kinds[i] for i in idxs], sel_budget, keep_financial=True)
        kept = [idxs[k] for k in keep]
        chunks = _pack_chunks(kept, sizes, chunk_budget)
        if len(chunks) <= _MAX_CHUNKS_PER_FILE or all(kinds[i] == "financial" for i in kept):
            break
        sel_budget -= chunk_budget // 8
    skipped = sorted(set(idxs) - set(kept))
    if skipped:
        notes.append(_skipped_detail(units, paged, skipped, kinds))
    total_units = units[-1][0] if paged else len(units)
    items = [{"name": name, "part": f"{_unit_word(paged, len(c))} {_fmt_nums([units[i][0] for i in c])} of {total_units}",
              "text": "\n\n".join(units[i][1] for i in c)} for c in chunks]
    logger.info("[multi-file] %s: %d %s -> %d chunks %s; kinds=%s%s", name, len(units), _unit_word(paged),
                len(items), [it["part"] for it in items],
                {k: kinds.count(k) for k in _PAGE_PRIORITY}, f"; {'; '.join(notes)}" if notes else "")
    return items, "; ".join(notes)


def _prioritized_followup(name, text, size, alloc, measured):
    """Follow-up context for one file (`size` tokens once source-tagged) in
    ~alloc tokens: its highest-priority pages (financial first) instead of
    just the head."""
    units, paged, sizes, kinds = measured
    budget = int(alloc * sum(sizes) / max(size, 1) * 0.95)   # page sizes are untagged; tags add per line
    keep = _select_units(sizes, kinds, budget)
    skipped = sorted(set(range(len(units))) - set(keep))
    body = "\n\n".join(units[i][1] for i in keep)
    note = (f"\n[... left out of this follow-up context to fit: {_skipped_detail(units, paged, skipped, kinds)} ...]"
            if skipped else "")
    return f"=== {name} ===\n{_tag_table_rows_with_source(body, name)}{note}"


def _fair_share(sizes, budget):
    """Split `budget` over items of `sizes`: small items get all they need,
    the leftover is shared equally among the big ones (water-filling)."""
    alloc = [0] * len(sizes)
    left = max(0, budget)
    order = sorted(range(len(sizes)), key=lambda i: sizes[i])
    for k, i in enumerate(order):
        alloc[i] = min(sizes[i], left // (len(order) - k))
        left -= alloc[i]
    return alloc


def _cut_to_tokens(text, have_tokens, keep_tokens):
    """Cut `text` (measured at `have_tokens`) down to about `keep_tokens`."""
    if keep_tokens >= have_tokens:
        return text
    keep_chars = int(len(text) * keep_tokens / max(have_tokens, 1) * 0.97) - len(_FILE_CUT_NOTE)
    return text[:max(0, keep_chars)] + _FILE_CUT_NOTE


def _count_parts_tokens(model, parts):
    """Token size of each text in `parts` (measured in parallel)."""
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(parts)))) as ex:
        return list(ex.map(lambda p: llm_client.count_tokens(model, [{"role": "user", "content": p}]), parts))


def _run_parallel_with_progress(items, fn, label_fn):
    """Generator: run fn(item) for every item on a thread pool, yielding an SSE
    step as each one finishes and a heartbeat while waiting (so a Stop/closed tab
    is noticed). Last item is ('__RESULT__', [results in input order])."""
    from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
    results = [None] * len(items)
    ex = ThreadPoolExecutor(max_workers=min(len(items), _MULTI_FILE_PARALLEL) or 1)
    try:
        futs = {ex.submit(fn, item): i for i, item in enumerate(items)}
        pending, done_n = set(futs), 0
        while pending:
            done, pending = wait(pending, timeout=_HEARTBEAT_EVERY, return_when=FIRST_COMPLETED)
            for f in done:
                i = futs[f]
                done_n += 1
                try:
                    results[i] = f.result()
                except Exception as e:
                    logger.warning("[multi-file] %s failed: %s", label_fn(items[i]), e)
                    results[i] = None
                yield _sse_step(f"{done_n}/{len(items)} done: {label_fn(items[i])}")
            if not done:
                yield ": hb\n\n"
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    yield ("__RESULT__", results)


def _files_list_line(names):
    return (f"ALL {len(names)} FILES UPLOADED IN THIS REQUEST (every one of these must be "
            f"explicitly addressed in your answer -- do not silently skip any, even if a "
            f"summary would read more cleanly without it): {', '.join(names)}")


def _cut_notice(cut):
    """Visible note naming, per file, exactly what the model could not read."""
    if not cut:
        return ""
    parts = "; ".join(f"**{name}**: {detail}" for name, detail in cut)
    return (f"> ⚠️ Some uploaded content was left out to fit the model: {parts}. "
            f"Ask about those pages by name for details from them.")


def _plan_multi_file(extracted, tagged_parts, model, history, user_input, names, use_case):
    """Decide how a 2+ file upload reaches the model. 'single' = all files fit in
    one prompt next to the rules and a full-size answer; 'per_file' = they don't,
    so each file (or each page chunk of a file too long on its own) is
    summarized on its own first."""
    ctx = llm_config.LLM_CONTEXT_TOKENS
    head = [_get_system_prompt(use_case)]
    if history:
        head.append(f"Conversation history:\n{history}")
    head += [_PRECISION_EXTRACTION_RULES, _MULTI_FILE_INTEGRITY_RULES, _files_list_line(names),
             "Uploaded document(s) content:\n"]
    fixed = llm_client.count_tokens(model, [{"role": "system", "content": "\n\n".join(head)},
                                            {"role": "user", "content": user_input}])
    sizes = _count_parts_tokens(model, tagged_parts)
    budget = ctx - fixed - _MULTI_FILE_ANSWER_RESERVE - 16 * len(sizes)
    mode = "single" if sum(sizes) <= budget else "per_file"
    logger.info("[multi-file] %d files, tokens=%s total=%d, fixed=%d, budget=%d -> %s",
                len(sizes), sizes, sum(sizes), fixed, budget, mode)
    if mode == "single":
        return {"mode": "single"}

    # Per-file path: each file gets the whole context to itself; a file too
    # long even for that is read in page chunks (part label adds a little).
    overhead = llm_client.count_tokens(model, _per_file_messages("x" * 40, "", user_input, part="pages 100-200 of 200"))
    file_budget = ctx - overhead - _PER_FILE_SUMMARY_TOKENS - 64
    alloc = _fair_share(sizes, max(0, budget))
    # The per-file prompts carry the raw text (no per-line source tags), so
    # whether a file needs chunking is decided on its raw size.
    raw_sizes = _count_parts_tokens(model, [text for _, text in extracted])
    items, cut, followup = [], [], []
    for (name, text), tagged, size, raw, a in zip(extracted, tagged_parts, sizes, raw_sizes, alloc):
        measured = _measure_units(model, text) if raw > file_budget or a < size else None
        if raw > file_budget:
            chunk_items, detail = _chunk_file(name, file_budget, measured)
            items += chunk_items
            if detail:
                cut.append((name, detail))
        else:
            items.append({"name": name, "part": None, "text": text})
        # Follow-up questions get the raw files again: give each a fair share
        # (its financial pages first) so none is cut out of the next turn either.
        followup.append(tagged if a >= size else _prioritized_followup(name, text, size, a, measured))
    return {"mode": "per_file", "items": items, "cut": cut, "followup_text": "\n\n".join(followup)}


def _per_file_then_answer(plan, model, ollama_url, session_token, use_case, conv_store, label, user_input, history, names):
    """Generator (run inside the user's gen_queue slot): summarize every file
    (or page chunk) on its own in parallel, then stream one answer built from
    those summaries."""
    items = plan["items"]
    t0 = time.monotonic()
    n_files = len({it["name"] for it in items})
    yield _sse_step(f"Files are large — reading {n_files} files in parallel" +
                    (f" ({len(items)} parts)..." if len(items) > n_files else "..."))
    summaries = None
    for item in _run_parallel_with_progress(
            items, lambda it: _summarize_one_file(it["name"], it["text"], model, user_input, it["part"]),
            lambda it: it["name"] + (f" ({it['part']})" if it["part"] else "")):
        if isinstance(item, tuple):
            summaries = item[1]
        else:
            yield item
    logger.info("[multi-file] %d per-file/chunk summaries done in %.1fs", len(items), time.monotonic() - t0)

    # One block per file, in upload order; a chunked file lists its chunks.
    order, by_file = [], {}
    for it, summ in zip(items, summaries):
        if it["name"] not in by_file:
            order.append(it["name"])
            by_file[it["name"]] = []
        by_file[it["name"]].append((it["part"], summ or "(Could not summarize this part.)"))
    bodies = [by_file[n][0][1] if len(by_file[n]) == 1 else
              "\n\n".join(f"#### {part}\n{summ}" for part, summ in by_file[n]) for n in order]

    head = [_get_system_prompt(use_case)]
    if history:
        head.append(f"Conversation history:\n{history}")
    head += [_MULTI_FILE_INTEGRITY_RULES, _files_list_line(names),
             f"The files were too large to read together, so each file was first summarized ON ITS OWN "
             f"(below: one section per file, in upload order, headed by its filename; a very long file was "
             f"read in page chunks, one sub-section per chunk). Answer the user's request from these "
             f"summaries. Keep every figure under the file it came from -- never move a number between "
             f"files. Report all {len(names)} file(s).",
             "Per-file summaries:\n"]
    fixed = llm_client.count_tokens(model, [{"role": "system", "content": "\n\n".join(head)},
                                            {"role": "user", "content": user_input}])
    budget = llm_config.LLM_CONTEXT_TOKENS - fixed - _MULTI_FILE_ANSWER_RESERVE
    cut = list(plan["cut"])
    blocks = [f"### {n}\n{b}" for n, b in zip(order, bodies)]
    sizes = _count_parts_tokens(model, blocks)
    multi = [i for i, n in enumerate(order) if len(by_file[n]) > 1]
    if sum(sizes) > budget and multi:
        # Too long together: merge each chunked file's chunk summaries into one
        # (in parallel) before resorting to cutting anything.
        yield _sse_step("Combining each long file's page chunks...")
        alloc = _fair_share(sizes, max(0, budget))
        merged = None
        for item in _run_parallel_with_progress(
                multi, lambda i: _merge_file_parts(order[i], bodies[i], model, user_input,
                                                   max(512, min(_PER_FILE_SUMMARY_TOKENS, alloc[i]))),
                lambda i: order[i]):
            if isinstance(item, tuple):
                merged = item[1]
            else:
                yield item
        for i, m in zip(multi, merged):
            if m:
                blocks[i] = f"### {order[i]}\n{m}"
        sizes = _count_parts_tokens(model, blocks)
    if sum(sizes) > budget:
        alloc = _fair_share(sizes, max(0, budget))
        for i, (sz, a) in enumerate(zip(sizes, alloc)):
            if a < sz:
                blocks[i] = _cut_to_tokens(blocks[i], sz, a)
                cut.append((order[i], f"its summary was shortened to about {max(1, int(100 * a / sz))}% to fit "
                                      f"(every page listed above as read was read)"))
        logger.warning("[multi-file] per-file summaries %d tokens > %d budget — fair-share cut", sum(sizes), budget)
    head[-1] = head[-1] + "\n\n".join(blocks)
    messages = [{"role": "system", "content": "\n\n".join(head)},
                {"role": "user", "content": user_input}]
    yield _sse_step("Combining the per-file results...")
    yield from _stream_tokens_and_finalize_inner(messages, model, ollama_url, session_token, use_case,
                                                 conv_store, label, _NUM_PREDICT_FILE, notice=_cut_notice(cut))


def _rowwise_excel_stream(raw_files, extracted, columns, model, email, use_case, conv_store, label, user_input):
    """Generator: one JSON row per uploaded file (in parallel), numbers checked against
    each file's own text, workbook built by code and saved to the File Hub."""
    from services import rowwise_extract as rw
    texts = dict(extracted)
    names = [n for n, _ in raw_files]
    t0 = time.monotonic()
    yield _sse_step(f"Reading {len(names)} files one by one — one row per file...")

    def one(name):
        text = texts.get(name)
        if not text:
            return None
        return rw.extract_row(name, text, columns, model, user_input, llm_client,
                              num_ctx=llm_config.LLM_CONTEXT_TOKENS)
    rows = None
    for item in _run_parallel_with_progress(names, one, lambda n: n):
        if isinstance(item, tuple):
            rows = item[1]
        else:
            yield item
    fname_cols = [c for c in columns if rw._FILENAME_COL.match(c)]
    out, flags, failed = [], {}, set()
    for i, (name, row) in enumerate(zip(names, rows or [None] * len(names))):
        if not row:
            failed.add(i)
            row = {c: (name if c in fname_cols else "") for c in columns}
            row[next((c for c in columns if c not in fname_cols), columns[0])] = "Could not read this file"
        else:
            bad = rw.check_row(row, texts.get(name, ""))
            if bad:
                flags[i] = bad
        out.append(row)
    logger.info("[rowwise] %d files -> %d rows in %.1fs, flagged=%d, failed=%d",
                len(names), len(out), time.monotonic() - t0, len(flags), len(failed))
    yield _sse_step("Creating your file…")
    file_name = "Extracted_Data.xlsx"
    if any("credit" in c.lower() for c in columns):
        file_name = "Credit_Notes_Data.xlsx"
    content = rw.build_workbook(columns, out, flags, failed)
    entry, problem = _save_bytes_to_hub(email, file_name, ".xlsx", content)
    answer = rw.summary_markdown(columns, out, flags, failed, file_name, bool(entry), len(names))
    if problem:
        answer += f"\n\n⚠ The Excel was built, but {problem}"
    if conv_store:
        conv_store.add_turn(email, label, answer, use_case=use_case)
    yield f"data: {json.dumps({'t': answer})}\n\n"
    yield f"data: {json.dumps({'done': True, 'clean': answer, 'next_actions': [], 'saved_file': entry})}\n\n"


def _wants_credit_template(user_input: str, use_case: str) -> bool:
    """General/document chat asked to fill the credit Financial template -> point to the Credit Agent.
    Only while the Credit Agent is switched on (agents_config.yaml enabled: true) - when it is off,
    the hint would send people to an agent they cannot open."""
    from services.credit_template import is_template_request
    return (agents.agent_id_of(use_case) is None and use_case != "sap" and agents.get_agent("credit") is not None
            and is_template_request(user_input))


def _credit_note_stream(email, use_case, conv_store, label):
    from services.credit_template import CREDIT_AGENT_NOTE
    logger.info("[Assistant] template-fill request in %s chat for %s -> Credit Agent note", use_case, email)
    if conv_store:
        conv_store.add_turn(email, label, CREDIT_AGENT_NOTE, use_case=use_case)
    yield f"data: {json.dumps({'t': CREDIT_AGENT_NOTE})}\n\n"
    yield f"data: {json.dumps({'done': True, 'clean': CREDIT_AGENT_NOTE, 'next_actions': [], 'saved_file': None})}\n\n"


def _credit_template_stream(raw_files, model, email, use_case, conv_store, user_input):
    """Credit Agent with PDFs: fill the credit team's Financial template in code
    (services/credit_financials.py — the model only classifies printed lines, it never
    writes a number), save the workbook to the File Hub and reply with a summary written
    by code, including which checks passed. Progress steps stream while it works."""
    import queue as _queue
    import threading
    from services import credit_financials as cf, credit_template as ct

    pdfs = [(n, b) for n, b in raw_files if n.lower().endswith(".pdf")]
    skipped = [n for n, _ in raw_files if not n.lower().endswith(".pdf")]
    events, result = _queue.Queue(), {}

    def work():
        try:
            from concurrent.futures import ThreadPoolExecutor

            def read(item):
                i, (name, raw) = item
                events.put(f"File {i} of {len(pdfs)}: reading {name}…")
                return cf.extract_document(raw, name, model, progress=events.put)
            with ThreadPoolExecutor(min(6, len(pdfs))) as ex:     # the files of one upload are read side by side
                # (OCR, vision and PaddleOCR each limit how many pages they take at once)
                docs = list(ex.map(read, enumerate(pdfs, 1)))
            events.put("Checking the totals and building the template…")
            companies = cf.build_companies(docs)
            result["companies"] = companies
            result["xlsx"] = ct.build_workbook(companies)
        except Exception as exc:
            logger.exception("[Credit] template run failed")
            result["error"] = str(exc)
        finally:
            events.put(None)

    threading.Thread(target=work, daemon=True).start()
    yield ": ping\n\n"
    while True:
        try:
            msg = events.get(timeout=_HEARTBEAT_EVERY)
        except _queue.Empty:
            yield ": hb\n\n"          # long OCR: keep the connection (and Stop detection) alive
            continue
        if msg is None:
            break
        yield _sse_step(msg)

    label = f"[Files: {', '.join(n for n, _ in raw_files)}] {user_input}"
    if "error" in result or not result.get("companies"):
        answer = ("I couldn't read financial statements from these PDFs"
                  + (f" ({result['error']})" if result.get("error") else "") + ". Please check the files and try again.")
        if conv_store:
            conv_store.add_turn(email, label, answer, use_case=use_case)
        yield f"data: {json.dumps({'done': True, 'clean': answer, 'next_actions': [], 'saved_file': None})}\n\n"
        return

    companies = result["companies"]
    base = re.sub(r"[^\w.\-]", "_", companies[0]["name"])[:40] if len(companies) == 1 else "partners"
    name = f"Financial_template_{base}.xlsx"
    entry, problem = _save_bytes_to_hub(email, name, ".xlsx", result["xlsx"])
    answer = ct.summary_markdown(companies, name if entry else None)
    if skipped:
        answer += "\n\n_Not read (only PDFs are used for the template): " + ", ".join(skipped) + "._"
    if problem:
        answer += f"\n\n⚠ The template was built, but {problem}"
    if conv_store:
        conv_store.add_turn(email, label, answer, use_case=use_case)
        conv_store.set_last_file(email, ", ".join(n for n, _ in pdfs), ct.summary_text(companies), use_case=use_case)
    yield f"data: {json.dumps({'t': answer})}\n\n"
    yield f"data: {json.dumps({'done': True, 'clean': answer, 'next_actions': ['Show ratio flags', 'Compare these years', 'Which checks need review?'], 'saved_file': entry})}\n\n"


@assistant_bp.route("/assistant/stream-file", methods=["POST"])
def stream_file():
    """SSE version of chat-with-file: emits 'Reading <file>...' / 'Analyzing
    document...' step events, then streams the answer token-by-token."""
    user_input = (request.form.get("input", "") or "").strip()
    use_case   = request.form.get("use_case", "document")
    model      = _resolve_model(request.form.get("model", ""), user_input, use_case)
    uploaded_files = [f for f in request.files.getlist("file") if f and f.filename]

    if not user_input and not uploaded_files:
        return jsonify({"error": "No input provided"}), 400
    if not user_input:
        user_input = "Summarize this document and describe what it contains."

    session_token = _get_user_email()
    conv_store    = _get_conv_store()

    if not _check_user_rate_limit(session_token):
        return jsonify(_wrap_ans("⚠️ You've reached your daily limit of 1500 requests.")), 200

    # Read the raw bytes now (fast) — the actual extraction (slow, possibly OCR)
    # happens inside the generator so its "Reading..." step reaches the client
    # before extraction starts, rather than after it's already finished.
    raw_files = [(f.filename, f.read()) for f in uploaded_files]
    filenames = ", ".join(name for name, _ in raw_files) if raw_files else ""

    if agents.agent_id_of(use_case) == "credit" and any(n.lower().endswith(".pdf") for n, _ in raw_files):
        from services import gen_queue
        return Response(
            stream_with_context(gen_queue.queued(
                _credit_template_stream(raw_files, model, session_token, use_case, conv_store, user_input),
                session_token, _sse_step)),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # Recon Agent: Excel / HP ASPEN .dat / .txt attachments go to the Recon API's input/ folder
    # (with the user's name), then the agent runs.
    recon_xlsx = [(n, d) for n, d in raw_files if n.lower().endswith((".xlsx", ".xls", ".dat", ".txt"))]
    if agents.agent_id_of(use_case) == "recon" and raw_files:
        # 2026-12-08: no manual Excel recon any more - data comes only from SAP (and Outlook later).
        # Uploaded files are NOT sent to the Recon API.
        msg = ("The BOS Agent does not use uploaded Excel files. Stock recon is fetched live from SAP; "
               "vendor statement recon will fetch the SAP ledger and the vendor statement (Outlook) "
               "automatically. Ask e.g. \"HP stock recon for yesterday\".")
        def _no_upload():
            yield f"data: {json.dumps({'t': msg})}\n\n"
            yield f"data: {json.dumps({'done': True, 'clean': msg, 'next_actions': [], 'saved_file': None})}\n\n"
        return Response(stream_with_context(_no_upload()), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # Warehouse Agent: uploaded PDFs go to the document check (services/warehouse_doccheck*.py), then the agent runs.
    if agents.agent_id_of(use_case) == "warehouse" and raw_files:
        wh_agent = agents.get_agent("warehouse")
        if wh_agent and agents.uses_engine(wh_agent):
            from services import gen_queue
            history = conv_store.format_for_prompt(session_token, use_case=use_case) if conv_store else ""
            return Response(
                stream_with_context(gen_queue.queued(
                    _warehouse_doc_stream(wh_agent, raw_files, user_input, session_token, use_case, conv_store, history),
                    session_token, _sse_step)),
                mimetype="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

    if _wants_credit_template(user_input, use_case):
        return Response(
            stream_with_context(_credit_note_stream(session_token, use_case, conv_store,
                                                    f"[Files: {filenames}] {user_input}" if filenames else user_input)),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    history    = conv_store.format_for_prompt(session_token, use_case=use_case) if conv_store else ""
    ollama_url = llm_config.OLLAMA_API_URL  # legacy arg, unused — llm_client picks the server

    def _generate():
        file_text = ""
        extracted = []  # list of (name, text)
        tagged_parts = []
        if raw_files:
            if len(raw_files) == 1:
                yield _sse_step(f"Reading {raw_files[0][0]}...")
            else:
                yield _sse_step(f"Reading {len(raw_files)} files...")
            texts = None
            for item in _run_parallel_with_progress(raw_files, lambda nf: _extract_bytes(nf[1], nf[0]), lambda nf: nf[0]):
                if isinstance(item, tuple):
                    texts = item[1]
                elif len(raw_files) > 1 or item.startswith(":"):
                    yield item   # per-file progress steps only for multi-file uploads
            for (name, _), text in zip(raw_files, texts or []):
                if text:
                    extracted.append((name, text))
                    tagged_parts.append(f"=== {name} ===\n{_tag_table_rows_with_source(text, name)}")
            if not tagged_parts:
                yield f"data: {json.dumps({'error': 'Could not extract text from the uploaded files. Supported: PDF, DOCX, TXT, CSV, MD, LOG, XLSX, XLS, PPTX, PPT, ZIP.'})}\n\n"
                return
            file_text = "\n\n".join(tagged_parts)

        if len(extracted) > 1:
            yield _sse_step("Checking the files fit...")
            plan = _plan_multi_file(extracted, tagged_parts, model, history, user_input,
                                    [name for name, _ in raw_files], use_case)
            if plan["mode"] == "per_file":
                if conv_store:
                    conv_store.set_last_file(session_token, filenames, plan["followup_text"], use_case=use_case)
                label = f"[Files: {filenames}] {user_input}"
                from services import gen_queue
                # Many files + "Excel with these columns": one JSON row per file, workbook built
                # by code (services/rowwise_extract.py). Only when no file needed page chunks;
                # every other many-file request keeps the summarize-then-answer path below.
                from services import rowwise_extract
                rw_cols = rowwise_extract.wanted_columns(user_input) if len(raw_files) > 1 else None
                if rw_cols and not any(it.get("part") for it in plan["items"]):
                    yield from gen_queue.queued(
                        _rowwise_excel_stream(raw_files, extracted, rw_cols, model, session_token, use_case,
                                              conv_store, label, user_input),
                        session_token, _sse_step)
                    return
                yield from gen_queue.queued(
                    _per_file_then_answer(plan, model, ollama_url, session_token, use_case, conv_store, label, user_input,
                                          history, [name for name, _ in raw_files]),
                    session_token, _sse_step)
                return
        # ── single pass: every file fits in the context in full ──────────────

        ctx_parts = []
        if history:
            ctx_parts.append(f"Conversation history:\n{history}")
        if file_text:
            ctx_parts.append(_PRECISION_EXTRACTION_RULES)
            if len(raw_files) > 1:
                ctx_parts.append(_MULTI_FILE_INTEGRITY_RULES)
                ctx_parts.append(_files_list_line([name for name, _ in raw_files]))
            ctx_parts.append(f"Uploaded document(s) content:\n{file_text}")
            if conv_store:
                conv_store.set_last_file(session_token, filenames, file_text, use_case=use_case)
        elif conv_store:
            # No file attached this turn — may be a follow-up about a file
            # attached earlier in the conversation.
            last_file = conv_store.get_last_file(session_token, use_case=use_case)
            if last_file:
                ctx_parts.append(f"Previously uploaded document ({last_file['filename']}), still in scope for follow-up questions:\n{last_file['content']}")

        yield _sse_step("Analyzing document...")
        messages = [{"role": "system", "content": _get_system_prompt(use_case)}]
        ctx = "\n\n".join(ctx_parts)
        if ctx:
            messages.append({"role": "system", "content": ctx})
        messages.append({"role": "user", "content": user_input})

        label = f"[Files: {filenames}] {user_input}" if filenames else user_input
        yield from _stream_tokens_and_finalize(messages, model, ollama_url, session_token, use_case, conv_store, label)

    return Response(
        stream_with_context(_generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# TEMP: qwen2.5:72b removed to free disk space; _SMART routed to qwen3-coder:30b
# until it's re-pulled (`ollama pull qwen2.5:72b`), then revert this block.
# NOTE: llama3.3:70b was tried first but its load OOM-killed the whole ollama
# service on this host (oversized default context on unified-memory GB10) --
# do not route to it without first capping its context window at load time.
# nemotron-3.5-lightning removed from the active list 2026-10-06 to free ~25 GB of
# unified memory for concurrent users; add it back here to re-enable it.
_ALLOWED_MODELS = llm_config.ALLOWED_MODELS

# ── Smart 3-tier model auto-selection ────────────────────────────────────────
_FAST  = llm_config.FAST_MODEL    # Simple chat / greetings ("Apex Flash"; routed to qwen on vLLM)
_CODER = llm_config.CODER_MODEL   # Excel, reports, structured output (~2-3x faster than 72b)
_SMART = llm_config.SMART_MODEL   # TEMP: was 72b/70b; both unavailable/unsafe right now

# Keywords → coder model (Excel/structured/document generation)
_CODER_KW = [
    "excel", "xlsx", "spreadsheet", "csv", "powerpoint", "pptx", "ppt",
    "pdf", "docx", "word doc", "report", "dashboard", "presentation",
    "formula", "vlookup", "pivot", "dataset", "calculate", "sum of",
    "average of", "table", "chart", "graph",
    "invoice", "purchase order", " po ", "vendor", "customer list",
    "brand performance", "branch",
    "create", "generate", "make a", "build", "prepare", "design",
    "write a", "draft", "bana do", "banao", "likho", "likhna",
    "convert", "translate", "extract", "summarize", "summarise",
    "top 10", "top 5", "list all", "show all", "give me all",
]

# Keywords → smart model (deep reasoning/analysis)
_SMART_KW = [
    "analyz", "analysis", "compare", "comparison", "breakdown", "elaborate",
    "comprehensive", "in detail", "step by step", "with examples",
    "forecast", "budget", "financial", "quarterly", "monthly trend", "annual",
    "revenue", "stock", "inventory", "why ", "explain why", "reason for",
]

# Simple greetings / one-liners → always use 7b
_SIMPLE_RE = re.compile(
    r"^(hi+|hello+|hey+|thanks?|thank you|ok+|okay|sure|got it|bye|"
    r"good\s+(morning|night|evening|afternoon)|namaste|"
    r"haan|nahi|nhi|theek\s*hai|accha|sahi|bilkul|"
    r"how are you|what is your name|who are you|what can you do)"
    r"[\s!?.]*$",
    re.IGNORECASE,
)

def _auto_select_model(user_input: str, use_case: str = "general") -> str:
    """3-tier: 7b for greetings, 30b-coder for structured/Excel, 72b for SAP/deep analysis."""
    # SAP always needs 72b (real data reasoning)
    if use_case == "sap":
        return _SMART
    # Document/file use-cases → coder model (structured output)
    if use_case in ("document", "myfiles"):
        return _CODER

    text  = (user_input or "").strip().lower()
    words = text.split()
    wc    = len(words)

    # Clearly simple greeting → fast model
    if wc <= 8 and _SIMPLE_RE.match(text):
        return _FAST

    # Very long input → deep reasoning needed
    if wc > 80:
        return _SMART

    # Excel/document/structured task → coder (faster + specialized)
    for kw in _CODER_KW:
        if kw in text:
            return _CODER

    # Deep analysis keywords → smart (72b)
    for kw in _SMART_KW:
        if kw in text:
            return _SMART

    # Medium length with no specific signal → coder is a safe default
    if wc > 15:
        return _CODER

    return _FAST


# Financial/statement content needs 72b reasoning (stacked-cell alignment).
# 30b-coder reliably shifts P&L/BS total blocks, so force _SMART for these.
_FIN_MODEL_KW = [
    "profit and loss", "profit & loss", "p&l", "balance sheet",
    "net profit", "gross total income", "total income", "provision for tax",
    "depreciation", "itr", "acknowledgement", "financial statement",
    "audited", "provisional", "schedule to", "schedules to",
    "sundry debtors", "sundry creditors", "closing stock", "capital a/c",
]


def _needs_financial_model(user_input: str, use_case: str) -> bool:
    # File/document summarization is reasoning-heavy: the user message here is
    # usually just "summarise", so we can't keyword-match the content (it isn't
    # extracted yet at model-resolution time). 30b-coder shifts stacked P&L/BS
    # total blocks, so route ALL document/file summaries to _SMART (72b).
    if use_case in ("document", "myfiles", "summarize"):
        return True
    # For plain chat, still catch pasted financial content by keyword.
    text = (user_input or "").lower()
    return any(kw in text for kw in _FIN_MODEL_KW)


_PRECISE_USE_CASES = {"document", "myfiles", "summarize", "sap"}


def _is_precise(use_case: str, user_input: str = "") -> bool:
    """Answers grounded in files / SAP data / financial statements: on vLLM these
    run with repetition_penalty 1.0 so repeated figures and labels are copied
    faithfully (see llm_config.VLLM_PRECISE_REPETITION_PENALTY)."""
    return (use_case in _PRECISE_USE_CASES or agents.agent_id_of(use_case) is not None
            or _needs_financial_model(user_input, use_case))


def _resolve_model(requested: str, user_input: str = "", use_case: str = "general") -> str:
    """Return a valid Ollama model name. 'auto'/None → smart selection.
    Financial-statement content is force-routed to _SMART (72b) even if the
    user explicitly picked a lighter model, because 30b-coder mis-aligns
    stacked P&L/Balance-Sheet total blocks."""
    agent = agents.get_agent(agents.agent_id_of(use_case) or "")
    if agent:   # an agent always runs on the model its config names
        return llm_client.route_model(agent["model"])
    if _needs_financial_model(user_input, use_case):
        return llm_client.route_model(_SMART)
    if not requested or requested == "auto" or requested not in _ALLOWED_MODELS:
        return llm_client.route_model(_auto_select_model(user_input, use_case))
    # on vLLM, "Apex Flash" (mistral:7b) is served by qwen3-coder
    return llm_client.route_model(requested)

@assistant_bp.route("/assistant/models", methods=["GET"])
def list_models():
    """Return allowed models with live loaded-in-memory status (Ollama: /api/tags +
    /api/ps on this DGX; vLLM: /v1/models — see llm_client.list_models)."""
    try:
        return jsonify({"models": llm_client.list_models(), "backend": llm_client.backend_name()})
    except Exception:
        return jsonify({"models": [
            {"id": "qwen3-coder:30b", "size_gb": 18.6, "loaded": True},
        ]})

@assistant_bp.route("/assistant/transcribe", methods=["POST"])
def transcribe_audio():
    """Accept an audio file and return a transcript via Groq Whisper."""
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if not groq_key:
        return jsonify({"error": "Transcription service not configured (GROQ_API_KEY missing)."}), 503

    audio = request.files.get("audio")
    if not audio:
        return jsonify({"error": "No audio file provided"}), 400

    try:
        from groq import Groq
        client = Groq(api_key=groq_key)
        raw = audio.read()
        filename = audio.filename or "recording.webm"
        mime = audio.content_type or "audio/webm"
        transcription = client.audio.transcriptions.create(
            file=(filename, raw, mime),
            model="whisper-large-v3-turbo",
            response_format="text",
            # no language= so Whisper auto-detects Hindi/Hinglish/English
        )
        text = (transcription or "").strip()
        # Only block known Whisper silence hallucinations (exact match)
        _HALLUCINATIONS = {
            "thank you.", "thank you",
            "thanks.", "thanks",
            "thank you for watching.", "thank you for watching",
            ".", "",
        }
        if text.lower() in _HALLUCINATIONS:
            return jsonify({"transcript": ""})
        return jsonify({"transcript": text})
    except Exception as e:
        logger.error("[Transcribe] Groq error: %s", e)
        return jsonify({"error": f"Transcription failed: {e}"}), 500


@assistant_bp.route("/sales/history", methods=["GET"])
def sales_history():
    conv_store = _get_conv_store()
    use_case = request.args.get("use_case", "general")
    turns = conv_store.get_history(_get_user_email(), use_case=use_case) if conv_store else []
    return jsonify({"history": turns, "count": len(turns)})

@assistant_bp.route("/sales/history", methods=["DELETE"])
def clear_sales_history():
    conv_store = _get_conv_store()
    use_case = request.args.get("use_case", "general")
    if conv_store:
        conv_store.clear(_get_user_email(), use_case=use_case)
    return jsonify({"cleared": True})

def _sse_step(label: str) -> str:
    """One SSE line telling the UI what Apex is doing right now (e.g. 'Querying
    SAP HANA...'), shown in place of the generic 'thinking' indicator until the
    first answer token arrives."""
    return f"data: {json.dumps({'step': label})}\n\n"

_OLLAMA_BUSY_TTL = 1200  # safety net so a crashed worker can't wedge the counter forever

def _ollama_busy_others(model: str) -> int:
    """How many OTHER in-flight requests are currently generating with this exact
    model. A model this large (esp. the 72b default) only really runs one request
    at a time on this GPU — Ollama silently queues a second one behind it with no
    signal to the user, which looks exactly like "no response at all" for however
    long the first request takes. This is informational only (not a real lock);
    it just lets us tell the user why, instead of leaving them staring at silence."""
    try:
        from extensions import redis_client
        v = redis_client.get(f"ollama_busy:{model}")
        return max(0, int(v)) if v else 0
    except Exception:
        return 0

@contextlib.contextmanager
def _track_ollama_usage(model: str):
    key = f"ollama_busy:{model}"
    try:
        from extensions import redis_client
        redis_client.incr(key)
        redis_client.expire(key, _OLLAMA_BUSY_TTL)
    except Exception:
        pass
    try:
        yield
    finally:
        try:
            from extensions import redis_client
            redis_client.decr(key)
        except Exception:
            pass

# ── Generation guards ────────────────────────────────────────────────────────
# Plain chat answers are capped lower than file/summary routes, which can
# legitimately need long multi-sheet / multi-company output.
_NUM_PREDICT_CHAT = 3072
_NUM_PREDICT_FILE = 8192
_GEN_TIME_BUDGET  = 900   # seconds of generation before we cut the answer off
_HEARTBEAT_EVERY  = 2.0   # seconds between SSE keepalives while nothing visible streams
_FOLLOWUP_MAX_CHARS = 1500  # FOLLOWUP is one short line — anything longer is the model rambling
_REPEAT_WINDOW = 200

def _repetition_cut(text: str):
    """If the model has fallen into a loop (the same ~200-char block repeated
    4+ times at the tail), return the index to cut the answer at (start of the
    first repeat); otherwise None. Tails with only a handful of distinct
    characters (blank table rows, '----' rules) are ignored to avoid false hits."""
    if len(text) < 1500:
        return None
    tail = text[-_REPEAT_WINDOW:]
    if len(set(tail) - set(" \n\t|-")) < 8:
        return None
    recent_start = max(0, len(text) - 6000)
    if text.count(tail, recent_start) < 4:
        return None
    first = text.find(tail, recent_start)
    second = text.find(tail, first + 1)
    if second <= 0:
        return None
    # back up to a clean line/sentence boundary so the kept text doesn't end mid-word
    boundary = max(text.rfind("\n", 0, second), text.rfind(". ", 0, second) + 1)
    return boundary if boundary > second - 400 and boundary > 0 else second

def _stream_tokens_and_finalize(messages, model, ollama_url, session_token, use_case, conv_store, user_label, num_predict=_NUM_PREDICT_FILE):
    """Wait for a generation slot (fair queue across all workers, one active
    request per user — see services/gen_queue.py), then stream the answer."""
    from services import gen_queue
    yield from gen_queue.queued(
        _stream_tokens_and_finalize_inner(messages, model, ollama_url, session_token, use_case, conv_store, user_label, num_predict),
        session_token, _sse_step)

def _stream_tokens_and_finalize_inner(messages, model, ollama_url, session_token, use_case, conv_store, user_label, num_predict, notice=""):
    """Shared tail of every SSE chat route: stream Ollama tokens (stripping
    <think> blocks and the trailing FOLLOWUP:/[SAVE:...] markers from the live
    feed), then finalize — extract follow-ups, auto-save, record history, and
    emit the 'done' event. Used by both the plain-text and file-based streams
    so that logic isn't duplicated per route."""
    # qwen3-coder (and some other models) only reads the FIRST system message;
    # subsequent system messages (file content, history, SAP data) are silently
    # ignored. Merge all leading system messages into one so every model sees
    # the full context regardless of how many system-role entries were built.
    if messages and messages[0].get("role") == "system":
        sys_parts = []
        rest = []
        i = 0
        while i < len(messages) and messages[i].get("role") == "system":
            sys_parts.append(messages[i]["content"])
            i += 1
        rest = messages[i:]
        messages = [{"role": "system", "content": "\n\n".join(sys_parts)}] + rest

    full_answer = ""
    pending    = ""   # buffer for think-tag / FOLLOWUP / [SAVE:...] marker detection
    in_think   = False
    stopped    = False  # True once a trailing FOLLOWUP: or [SAVE:...] marker starts — stop live-streaming
    marker_at  = -1     # index in full_answer where the FOLLOWUP:/[SAVE: marker began
    cut_reason = None   # "length" | "repeat" | "time" — why generation ended early, if it did
    res        = None
    gen_deadline = time.monotonic() + _GEN_TIME_BUDGET
    last_sent    = time.monotonic()
    n_tokens     = 0

    # SSE comment ping — keeps nginx/browser connection alive before first token
    yield ": ping\n\n"
    if notice:   # e.g. "file X was only partly read" — shown above the answer
        yield f"data: {json.dumps({'t': notice + chr(10) + chr(10)})}\n\n"

    try:
        with _track_ollama_usage(model):
            res = llm_client.stream_chat(
                model, messages, keep_alive=_keep_alive_for(model), precise=_is_precise(use_case, user_label),
                options={"temperature": 0.1, "num_ctx": llm_config.LLM_CONTEXT_TOKENS, "num_predict": num_predict, "repeat_penalty": 1.2, "repeat_last_n": 320},
                timeout=(10, 600),
            )
            for chunk in res:
                token = chunk.get("message", {}).get("content", "")
                if token:
                    full_answer += token
                    n_tokens += 1
                    if n_tokens % 40 == 0:
                        if time.monotonic() > gen_deadline:
                            logger.warning("[Stream] %s hit %ss generation budget — cutting off", model, _GEN_TIME_BUDGET)
                            cut_reason = "time"
                            break
                        cut = _repetition_cut(full_answer)
                        if cut is not None:
                            logger.warning("[Stream] %s started repeating itself after %d chars — cutting off", model, cut)
                            full_answer = full_answer[:cut]
                            cut_reason = "repeat"
                            break
                    if stopped and marker_at >= 0 and full_answer.startswith("FOLLOWUP:", marker_at) \
                            and len(full_answer) - marker_at > _FOLLOWUP_MAX_CHARS and "[SAVE:" not in full_answer[marker_at:]:
                        # follow-up line is long done — the rest is the model rambling
                        break
                    if not stopped:
                        pending += token
                        # Stream tokens, skipping <think>…</think> blocks and the trailing
                        # "FOLLOWUP:..." / "[SAVE:...]" markers (neither should reach the UI
                        # live — FOLLOWUP gets parsed into next_actions and [SAVE:...] gets
                        # rendered into a file, both on the 'done' event).
                        while True:
                            if not in_think:
                                marker_idx = [i for i in (pending.find("FOLLOWUP:"), pending.find("[SAVE:")) if i != -1]
                                if marker_idx:
                                    cut = min(marker_idx)
                                    if cut > 0:
                                        yield f"data: {json.dumps({'t': pending[:cut]})}\n\n"
                                    # pending is always a suffix of full_answer
                                    marker_at = len(full_answer) - len(pending) + cut
                                    pending = ""
                                    stopped = True
                                    # Nothing visible streams from here on — say so instead
                                    # of leaving a frozen cursor that looks like a hang.
                                    is_save = full_answer.startswith("[SAVE:", marker_at)
                                    yield _sse_step("Creating your file…" if is_save else "Finishing up…")
                                    break
                                idx = pending.find("<think>")
                                if idx == -1:
                                    # hold back enough chars to catch a marker split across chunks
                                    safe = pending[:-8] if len(pending) > 8 else ""
                                    if safe:
                                        yield f"data: {json.dumps({'t': safe})}\n\n"
                                        pending = pending[-8:]
                                    break
                                else:
                                    if idx > 0:
                                        yield f"data: {json.dumps({'t': pending[:idx]})}\n\n"
                                    pending  = pending[idx + 7:]   # skip "<think>"
                                    in_think = True
                                    yield _sse_step("Thinking…")
                            else:
                                idx = pending.find("</think>")
                                if idx == -1:
                                    pending = pending[-9:]   # keep partial tag
                                    break
                                else:
                                    pending  = pending[idx + 8:]  # skip "</think>"
                                    in_think = False
                if chunk.get("done"):
                    if chunk.get("done_reason") == "length":
                        cut_reason = "length"
                    break
                # SSE comment keepalive. Besides keeping proxies open, this is what
                # lets us notice a user who pressed Stop / closed the tab while
                # nothing visible is streaming (think block, FOLLOWUP, [SAVE:] body):
                # the write fails, gunicorn closes this generator, and the finally
                # below drops the Ollama connection so the GPU stops working for nobody.
                now_t = time.monotonic()
                if now_t - last_sent >= _HEARTBEAT_EVERY:
                    yield ": hb\n\n"
                    last_sent = now_t
    except Exception as exc:
        logger.error("[Stream] Ollama error: %s", exc)
        yield f"data: {json.dumps({'error': 'AI service unavailable'})}\n\n"
        return
    finally:
        if res is not None:
            res.close()

    if pending and not in_think and not stopped:
        yield f"data: {json.dumps({'t': pending})}\n\n"

    clean = re.sub(r"<think>.*?</think>", "", full_answer, flags=re.DOTALL).strip()
    clean, next_actions = _extract_followup(clean)
    clean = _json_answer_to_table(clean, user_label)
    if cut_reason == "length":
        clean += "\n\n*(Note: this answer hit the length limit and was cut short — ask “continue” to get the rest.)*"
    elif cut_reason == "repeat":
        clean += "\n\n*(Note: the response was stopped because the model started repeating itself — try rephrasing or asking a narrower question.)*"
    elif cut_reason == "time":
        clean += "\n\n*(Note: this response was cut short because it was taking too long to generate — try a more specific question, or ask “continue”.)*"
    if notice:
        clean = notice + "\n\n" + clean
    prev_ai_text = ""
    if conv_store:
        prior_turns = conv_store.get_history(session_token, use_case=use_case)
        prev_ai_text = next((t.get("assistant", "") for t in reversed(prior_turns) if not t.get("_summary")), "")
    clean, saved_file = _auto_save_to_hub(clean, session_token, fallback_content=prev_ai_text, user_text=user_label)
    if conv_store:
        conv_store.add_turn(session_token, user_label, clean, use_case=use_case)
    yield f"data: {json.dumps({'done': True, 'clean': clean, 'next_actions': next_actions, 'saved_file': saved_file})}\n\n"

def _agent_engine_stream(agent, user_message, email, use_case, conv_store, history, context=None):
    """SSE for an agent with engine tools (services/agent_engine.py): each tool
    call shows as a step line, then the answer in the usual t/done events.
    context: values for the tools set by code (see agent_engine.run)."""
    from services import agent_engine
    final = None
    for ev in agent_engine.run(agent, email, user_message, trigger="chat", history=history, context=context):
        if ev["type"] == "step":
            yield _sse_step(ev["label"])
        elif ev["type"] == "answer":
            final = ev
    answer = final["text"] if final else "Sorry — the agent did not produce an answer."
    if conv_store:
        conv_store.add_turn(email, user_message, answer, use_case=use_case)
    yield f"data: {json.dumps({'t': answer})}\n\n"
    yield f"data: {json.dumps({'done': True, 'clean': answer, 'next_actions': [], 'saved_file': None, 'run_id': final and final['run_id']})}\n\n"


def _recon_upload_stream(agent, raw_files, user_input, email, use_case, conv_store, history):
    """Recon Agent: forward the chat's Excel files to the Recon API, then run the agent."""
    from services import recon_tools
    yield _sse_step(f"Uploading {', '.join(n for n, _ in raw_files)} to the Recon Agent...")
    try:
        saved = recon_tools.upload(raw_files, email)
    except Exception as exc:
        logger.error("[Assistant] recon upload failed for %s: %s", email, exc)
        msg = "Could not upload the files to the Recon Agent. Please try again later."
        yield f"data: {json.dumps({'t': msg})}\n\n"
        yield f"data: {json.dumps({'done': True, 'clean': msg, 'next_actions': [], 'saved_file': None})}\n\n"
        return
    if user_input == "Summarize this document and describe what it contains.":   # no text typed
        user_input = "I have uploaded these files."
    message = f"{user_input}\n\n(Files uploaded to the recon input folder: {', '.join(saved)})"
    yield from _agent_engine_stream(agent, message, email, use_case, conv_store, history)


@assistant_bp.route("/assistant/stream", methods=["POST"])
def assistant_stream():
    """True token-by-token SSE streaming from Ollama."""
    body         = request.get_json(silent=True) or {}
    user_message = (body.get("input") or body.get("message") or "").strip()
    use_case     = body.get("use_case", "general")
    model        = _resolve_model(body.get("model", ""), user_message, use_case)

    if not user_message:
        return jsonify({"error": "input required"}), 400

    session_token = _get_user_email()
    conv_store    = _get_conv_store()
    history       = conv_store.format_for_prompt(session_token, use_case=use_case) if conv_store else ""

    # No file attached on this route — if one was attached earlier in this
    # conversation, keep it in scope for follow-up questions instead of
    # letting the model guess from just the short history summary.
    last_file = conv_store.get_last_file(session_token, use_case=use_case) if conv_store else None

    ollama_url = llm_config.OLLAMA_API_URL  # legacy arg, unused — llm_client picks the server

    if _wants_credit_template(user_message, use_case):
        return Response(
            stream_with_context(_credit_note_stream(session_token, use_case, conv_store, user_message)),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    agent = agents.get_agent(agents.agent_id_of(use_case) or "")   # access checked in _check_agent_access
    if agent and agents.uses_engine(agent):
        from services import gen_queue
        return Response(
            stream_with_context(gen_queue.queued(
                _agent_engine_stream(agent, user_message, session_token, use_case, conv_store, history),
                session_token, _sse_step)),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def _generate():
        # SAP HANA lookups happen here (inside the generator, not before it) so the
        # "step" event actually reaches the client before the lookup runs instead of
        # being swallowed by the time the Response object is first flushed.
        sap_context = ""
        sap_rows = False
        hana_payload = None
        if use_case == "sap" and po_tracker.is_stock_query(user_message):
            yield _sse_step("Checking inventory data...")
            sap_context = po_tracker.answer_stock_query(user_message, session_token)
        elif use_case == "sap":
            yield _sse_step("Querying SAP HANA...")
            try:
                hana_payload, status_code = execute_hana_query_flow(user_message)
                sap_context = _sap_data_context(user_message, hana_payload)
                sap_rows = True
            except Exception as exc:
                logger.error("[Stream] SAP HANA error: %s", exc)
                sap_context = "SAP HANA lookup failed. Tell the user you could not fetch live SAP data right now — do NOT invent or estimate numbers."
            yield _sse_step("Analyzing sales data...")

        messages = [{"role": "system", "content": _get_system_prompt(use_case)}]
        direct = _sap_direct_reply(sap_context, hana_payload if sap_rows else None)
        if direct:                         # errors / access messages: never let the model add numbers
            if conv_store:
                conv_store.add_turn(session_token, user_message, direct, use_case=use_case)
            yield f"data: {json.dumps({'t': direct})}\n\n"
            yield f"data: {json.dumps({'done': True, 'clean': direct, 'next_actions': [], 'saved_file': None})}\n\n"
            return
        if history and not sap_rows:       # SAP engine handles follow-ups itself (see _sap_data_context)
            messages.append({"role": "system", "content": f"Conversation history:\n{history}"})
        if sap_context:
            messages.append({"role": "system", "content": (
                "Live SAP Data (this is your ONLY source of truth for any numbers, "
                "branches, products, or stock figures in this reply -- you have no "
                "other access to company data):\n" + sap_context + "\n\n"
                "CRITICAL: if the text above starts with or contains 'STOCK_ERROR' or "
                "otherwise indicates the data could not be fetched, is ambiguous, or "
                "access was denied for a brand, you MUST relay that exact message to "
                "the user in your own words and STOP there. Do NOT invent, recall, or "
                "estimate a plausible-looking table of branches/quantities/products in "
                "this case, even if you have general knowledge of what such data might "
                "look like -- fabricating numbers here is a serious error, not a "
                "helpful shortcut. Only present a data table if the text above actually "
                "contains real rows/figures for you to summarize.")})
        if last_file:
            messages.append({"role": "system", "content": f"Previously uploaded document ({last_file['filename']}), still in scope for follow-up questions:\n{last_file['content']}"})
        messages.append({"role": "user", "content": user_message})

        yield from _stream_tokens_and_finalize(messages, model, ollama_url, session_token, use_case, conv_store, user_message, num_predict=_NUM_PREDICT_CHAT)

    return Response(
        stream_with_context(_generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _warehouse_doc_stream(agent, raw_files, user_input, email, use_case, conv_store, history):
    """Warehouse Agent: store the chat's PDFs for the document check (backend-only folder, deleted after
    7 days), then run the agent, which calls document_check for each one. Phase A: digital PDFs only."""
    from services import warehouse_doccheck
    notes, doc_ids = [], []
    for name, data in raw_files:
        safe = re.sub(r"[\r\n()]", " ", name)[:120]
        if data[:5] != b"%PDF-":
            notes.append(f"Not checked: {safe} (only digital PDFs can be checked for now)")
            continue
        try:
            doc_ids.append(warehouse_doccheck.save_upload(safe, data, email))
            # the id is NOT put in the message: the tool gets it from code (context), so the model can't mistype it
            notes.append(f"Document uploaded for checking: {safe}")
        except warehouse_doccheck.DocError as exc:
            notes.append(f"Not checked: {safe} ({exc})")
    if not doc_ids:
        msg = "Nothing to check: " + "; ".join(n.split(": ", 1)[1] for n in notes)
        yield f"data: {json.dumps({'t': msg})}\n\n"
        yield f"data: {json.dumps({'done': True, 'clean': msg, 'next_actions': [], 'saved_file': None})}\n\n"
        return
    yield _sse_step(f"Checking {len(doc_ids)} document(s) against SAP (read-only)...")
    if user_input == "Summarize this document and describe what it contains.":   # no text typed
        user_input = "Please check this document against SAP."
    message = f"{user_input}\n\n(" + "\n".join(notes) + ")"
    yield from _agent_engine_stream(agent, message, email, use_case, conv_store, history,
                                    context={"uploaded_docs": doc_ids})
