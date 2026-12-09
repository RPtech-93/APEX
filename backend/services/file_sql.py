"""Ask questions about a big table file (Parquet in My Files) — answers are COMPUTED, not read by the model.

The chat model only ever sees a ~40k-character preview of a file, so on a 16-lakh-row sales export
any total it gives is a guess from a few hundred rows. Here the model only WRITES one DuckDB SELECT;
code checks it, runs it over every row of the file and shows the result table + the query used.

Safety: the query runs on an in-memory DuckDB whose only table is a view `data` over this one file.
File system access is switched off (only this file is allowed) and the configuration is locked, so
a model-written query cannot read other files, write files, attach databases or install extensions.
On top of that guard_sql() accepts only a single SELECT / WITH that reads `data` (or its own CTEs).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import date, datetime
from decimal import Decimal

from services import llm_client
import llm_config

logger = logging.getLogger("apex")

TABLE = "data"
ROW_LIMIT = 500                  # rows fetched for one answer
SHOW_ROWS = 50                   # rows shown in the chat table
EXPORT_LIMIT = 200_000           # rows written to an Excel export
QUERY_TIMEOUT = int(os.environ.get("FILE_SQL_TIMEOUT", "90"))
MEMORY_LIMIT = os.environ.get("FILE_SQL_MEMORY", "1GB")
THREADS = int(os.environ.get("FILE_SQL_THREADS", "4"))
MIN_ROWS = int(os.environ.get("FILE_SQL_MIN_ROWS", "1"))   # every Parquet: a text preview made the model guess totals (1,500 rows → wrong sums)
PROFILE_VERSION = 6

# Common SAP field names → meaning, so cryptic export headers (VBELN, FKDAT, NETWR …) can be used.
SAP_GLOSSARY = {
    "MANDT": "SAP client", "BUKRS": "company code", "VKORG": "sales organisation", "VTWEG": "distribution channel",
    "SPART": "division", "WERKS": "plant / branch code", "VBELN": "document number (billing / sales doc)",
    "POSNR": "item / line number", "FKART": "billing document type", "VBTYP": "document category "
    "(M invoice, N invoice cancellation, O credit note / return, P debit note, S credit-note cancellation)",
    "FKDAT": "billing (invoice) date", "ERDAT": "created on date", "ERZET": "created time",
    "KUNAG": "sold-to customer code", "KUNRG": "payer customer code", "KUNNR": "customer code",
    "NAME1": "name (customer / plant)", "ORT01": "city", "PSTLZ": "PIN code", "REGIO": "region / state code",
    "LAND1": "country", "MATNR": "material / SKU / part number", "MAKTX": "material description",
    "ARKTX": "item description", "MATKL": "material group", "EKGRP": "purchasing group = brand code",
    "PRODH": "product hierarchy", "FKIMG": "billed quantity", "VRKME": "sales unit", "MEINS": "unit",
    "NETWR": "net value (before tax)", "MWSBP": "tax amount", "WAERK": "document currency",
    "KURRF": "exchange rate", "AUBEL": "sales order number", "AUPOS": "sales order item",
    "BSTNK": "customer PO number / reference", "BSTKD": "customer PO number", "VGBEL": "reference document",
    "PERNR": "sales employee code", "VKBUR": "sales office", "VKGRP": "sales group", "KDGRP": "customer group",
    "GSTIN": "GST number", "STCD3": "GST number", "BRAND": "brand", "BRANDCODE": "brand code (PGR)",
    "BRANDNAME": "brand name", "BILLINGDOCUMENT": "invoice number", "BILLINGDATE": "invoice date",
    "NETVALUE": "net amount before tax", "TAXAMOUNT": "GST amount", "INVOICEAMT": "amount incl. tax",
    "BILLINGQUANTITY": "quantity", "PARTNERCODE": "customer code", "PARTNERNAME": "customer name",
    "DOCUMENTTYPE": "document type", "MAT_GRP_NAME": "product category", "MATERIALGROUP": "material group",
    "PLANTNAME": "branch name", "BRANCHNAME": "branch name", "STATENAME": "state name",
    "EMPLOYEECODE": "sales employee code", "COMPANY_CODE": "company code",
}

_DICT_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "sales_columns.json")


def _dataset_dict(col_names) -> dict | None:
    """Known export layout (data/sales_columns.json: display names + business rules) when the file matches it."""
    try:
        with open(_DICT_PATH) as f:
            d = json.load(f)
    except Exception:
        return None
    known = {k.upper() for k in d.get("columns", {})}
    names = {c.upper() for c in col_names}
    if known and len(names & known) >= d.get("match_min", 0.6) * len(known):
        return d
    return None


def mapping_from_table(path: str) -> dict:
    """A 'technical name → display name' sheet (e.g. technicalNames.xlsx) → {tech: display}; {} if it isn't one."""
    import pyarrow.parquet as pq
    try:
        t = pq.read_table(path)
    except Exception:
        return {}
    if t.num_rows > 5000:
        return {}
    cols = t.column_names
    tech = next((c for c in cols if re.search(r"col(o)?umn.?name|field.?name|technical", c, re.I)), None)
    disp = next((c for c in cols if re.search(r"display|description|meaning|label", c, re.I)), None)
    if not tech or not disp:
        return {}
    out = {}
    for a, b in zip(t.column(tech).to_pylist(), t.column(disp).to_pylist()):
        if a and b and str(a).strip():
            out[str(a).strip()] = str(b).strip()
    return out


_EXPORT_RE = re.compile(r"\b(excel|xlsx|export|download|spreadsheet|csv)\b", re.I)


class SqlRefused(Exception):
    pass


# ═══════════════════════════════ CONNECTION ═══════════════════════════════════
def _connect(path: str):
    """In-memory DuckDB with one view `data` over this file and nothing else reachable."""
    import duckdb
    con = duckdb.connect(":memory:")
    con.execute(f"SET memory_limit='{MEMORY_LIMIT}'")
    con.execute(f"SET threads={THREADS}")
    lit = path.replace("'", "''")
    # text values are trimmed (SAP exports pad names: ' Pune'), so = 'Pune' matches
    text_cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{lit}')").fetchall()
                 if r[1] == "VARCHAR"]
    repl = ", ".join(f"TRIM({_q(c)}) AS {_q(c)}" for c in text_cols)
    con.execute(f"CREATE VIEW {TABLE} AS SELECT * {'REPLACE (' + repl + ')' if repl else ''} "
                f"FROM read_parquet('{lit}')")
    con.execute(f"SET allowed_paths=['{lit}']")
    con.execute("SET enable_external_access=false")
    con.execute("SET lock_configuration=true")
    return con


def _run(con, sql: str, limit: int):
    """Run with a time limit. -> (columns, rows, more_rows_exist)"""
    timer = threading.Timer(QUERY_TIMEOUT, con.interrupt)
    timer.start()
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchmany(limit + 1)
    except Exception as exc:
        if "INTERRUPT" in str(exc).upper():
            raise TimeoutError(f"the query took longer than {QUERY_TIMEOUT} s") from exc
        raise
    finally:
        timer.cancel()
    return cols, rows[:limit], len(rows) > limit


def _clean(v):
    if isinstance(v, Decimal):
        f = float(v)
        return int(f) if f.is_integer() and abs(f) < 1e15 else round(f, 4)
    if isinstance(v, float):
        if v != v:
            return None
        return round(v, 4)
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d") if (v.hour, v.minute, v.second) == (0, 0, 0) else v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    return v


# ═══════════════════════════════ PROFILE ══════════════════════════════════════
def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def profile(path: str) -> dict:
    """Columns, types, ranges and common values of the file — cached next to it."""
    cache = path + ".profile.json"
    st = os.stat(path)
    key = f"{PROFILE_VERSION}:{st.st_size}:{int(st.st_mtime)}"
    try:
        with open(cache) as f:
            p = json.load(f)
        if p.get("key") == key:
            return p
    except Exception:
        pass

    t0 = time.time()
    con = _connect(path)
    try:
        desc = con.execute(f"DESCRIBE {TABLE}").fetchall()
        cols = [{"name": r[0], "type": r[1]} for r in desc]
        total = con.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0]
        aggs = []
        for c in cols:
            q = _q(c["name"])
            aggs += [f"COUNT({q})", f"approx_count_distinct({q})"]
            if not c["type"].startswith(("STRUCT", "LIST", "MAP", "BLOB")) and not c["type"].endswith("[]"):
                aggs += [f"MIN({q})", f"MAX({q})"]
            else:
                aggs += ["NULL", "NULL"]
        stats = []
        for i in range(0, len(aggs), 160):        # one scan per 40 columns keeps the SQL a sane size
            stats += list(con.execute(f"SELECT {', '.join(aggs[i:i + 160])} FROM {TABLE}").fetchone())
        for i, c in enumerate(cols):
            filled, distinct, lo, hi = stats[4 * i: 4 * i + 4]
            c["filled"] = int(filled or 0)
            c["distinct"] = int(distinct or 0)
            if c["type"] != "VARCHAR":
                c["min"], c["max"] = _clean(lo), _clean(hi)
            if c["filled"] == 0:
                continue
            if c["type"] == "VARCHAR":
                q = _q(c["name"])
                vals = None
                if c["distinct"] <= 330:
                    vals = con.execute(f"SELECT {q}, COUNT(*) n FROM {TABLE} WHERE {q} IS NOT NULL "
                                       f"GROUP BY 1 ORDER BY n DESC LIMIT 400").fetchall()
                    # short codes / names (brands, branches …) are listed in full so the model can match them;
                    # a few long one-off values are broken export rows, not real codes — leave them out
                    vals = [v for v in vals if len(str(v[0])) <= 24 or v[1] >= 20]
                    longest = max((len(str(v[0])) for v in vals), default=0)
                    if len(vals) > 40 and not ((len(vals) <= 160 and longest <= 32) or (len(vals) <= 300 and longest <= 8)):
                        vals = None
                if vals is not None:
                    c["values"] = [str(v[0])[:40] for v in vals]
                else:
                    vals = con.execute(f"SELECT {q} FROM {TABLE} WHERE {q} IS NOT NULL AND TRIM({q}) <> '' "
                                       f"GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 4").fetchall()
                    c["examples"] = [str(v[0])[:40] for v in vals]
                    num = con.execute(f"SELECT COUNT(*) FILTER (WHERE TRY_CAST(REPLACE({q}, ',', '') AS DOUBLE) "
                                      f"IS NOT NULL) FROM (SELECT {q} FROM {TABLE} WHERE {q} IS NOT NULL LIMIT 2000)"
                                      ).fetchone()[0]
                    if num and num >= 0.95 * min(2000, c["filled"]):
                        c["numeric_text"] = True
    finally:
        con.close()
    p = {"key": key, "rows": int(total), "columns": cols, "built_s": round(time.time() - t0, 1)}
    try:
        with open(cache + ".tmp", "w") as f:
            json.dump(p, f, default=str)
        os.replace(cache + ".tmp", cache)
    except OSError as exc:
        logger.warning("[FileSQL] could not cache profile: %s", exc)
    logger.info("[FileSQL] profiled %s: %d rows x %d cols in %.1fs", os.path.basename(path), total, len(cols),
                time.time() - t0)
    return p


def _schema_text(p: dict, glossary: dict | None = None, max_values: int | None = None) -> str:
    lines = []
    ds = _dataset_dict([c["name"] for c in p["columns"]])
    known = {k.upper(): v for k, v in ((ds or {}).get("columns") or {}).items()}
    known.update({k.upper(): v for k, v in (glossary or {}).items()})
    for c in p["columns"]:
        name = c["name"]
        meaning = known.get(name.upper().strip()) or SAP_GLOSSARY.get(name.upper().strip())
        if meaning and meaning.upper() == name.upper():
            meaning = SAP_GLOSSARY.get(name.upper().strip())
        s = f"  {_q(name)} {c['type']}"
        if meaning:
            s += f" — {meaning}"
        if c.get("filled", 0) == 0:
            s += " — always empty"
            lines.append(s)
            continue
        if c["filled"] < p["rows"]:
            s += f" — filled in {c['filled']:,} rows"
        if "min" in c and c.get("min") is not None:
            s += f" — range {c['min']} … {c['max']}"
        if c.get("values"):
            vals = c["values"] if not max_values else c["values"][:max_values]
            s += f" — {len(c['values'])} different values: " + ", ".join(repr(v) for v in vals) \
                + (" …" if len(vals) < len(c["values"]) else "")
        elif c.get("examples"):
            s += f" — ~{c['distinct']:,} distinct, e.g. " + ", ".join(repr(v) for v in c["examples"])
        if c.get("numeric_text"):
            s += " — numbers stored as text: use TRY_CAST(REPLACE(col, ',', '') AS DOUBLE)"
        lines.append(s)
    return "\n".join(lines)


def _domain_notes(p: dict) -> str:
    names = {c["name"].upper() for c in p["columns"]}
    ds = _dataset_dict(names)
    if ds:
        return "\n".join("- " + n for n in ds.get("notes", []))
    notes = []
    if "VBTYP" in names:
        notes.append("Sales / revenue / turnover must be NET of returns and cancellations: amounts of rows with "
                     "VBTYP IN ('N','O') are subtracted (CASE WHEN VBTYP IN ('N','O') THEN -amount ELSE amount END); "
                     "VBTYP 'S' (credit-note cancellation) and 'P' (debit note) count as positive. Same for quantity. "
                     "Returns / credit notes alone (when asked for them): plain SUM(amount) WHERE \"VBTYP\" = 'O' — a "
                     "POSITIVE value, no CASE / minus sign.")
    if names & {"VBELN", "BILLINGDOCUMENT"}:
        notes.append("Invoice / document counts: COUNT(DISTINCT <document number column>) — never COUNT(*), "
                     "one document has many item rows.")
    return "\n".join("- " + n for n in notes)


# ═══════════════════════════════ SQL ══════════════════════════════════════════
RULES = f"""Rules:
- Output ONE DuckDB SQL SELECT (or WITH ... SELECT) and nothing else: no markdown, no explanation, no semicolon.
- The ONLY table is {TABLE}. Never use any other table, file or table function (no read_csv, read_parquet …).
- Always wrap column names in double quotes exactly as listed (they are case-sensitive).
- Use the columns' listed types: date / timestamp columns compare with DATE 'YYYY-MM-DD'; for text dates use
  TRY_STRPTIME. Month bucket of a date column: strftime(col, '%Y-%m').
- Names: when the name is in a column's "values" list use that exact value; otherwise search with
  col ILIKE '%name%' (never guess a code or abbreviation that is not listed).
- Group by the code / name column the question is about; when there is both a code and a name column, group by
  the code and add ANY_VALUE(name).
- Round money totals with ROUND(x, 2). Give each computed column a short readable alias in snake_case.
- Lists: ORDER BY the main value DESC unless lowest / bottom is asked, and LIMIT N for "top N". Detail lists
  (rows / invoices) without a number: LIMIT 200.
- If the question names no period, use ALL rows (do not invent a date filter).
- A total TOGETHER WITH a breakdown ("total sales and brand wise sales"): GROUP BY ROLLUP(<group col>) with
  COALESCE(<group col>, 'TOTAL') as the label, ordered so the TOTAL row comes last
  (ORDER BY GROUPING(<group col>), value DESC).
- Answer exactly what is asked — no extra columns (quantity, counts …) or filters the question did not ask for.
- If the question cannot be answered from these columns, or is about the file itself rather than its data
  (e.g. "what is this file about", "which columns have customer details", "explain the columns",
  "what does VBTYP mean"), output exactly: NOSQL"""


def _periods_text(today: date) -> str:
    """Exact dates for the period words people use — models get 'this FY' wrong without them."""
    def mstart(y, m):
        return date(y + (m - 1) // 12, (m - 1) % 12 + 1, 1)

    def mend(y, m):
        n = mstart(y, m + 1)
        return date.fromordinal(n.toordinal() - 1)

    y, m = today.year, today.month
    lm_y, lm_m = (y, m - 1) if m > 1 else (y - 1, 12)
    q0 = ((m - 4) % 12) // 3                     # Indian FY quarters: Q1 = Apr-Jun
    fy = y if m >= 4 else y - 1
    q_start = mstart(fy, 4 + 3 * q0)
    lq_start = mstart(fy, 4 + 3 * (q0 - 1)) if q0 else mstart(fy - 1, 13)
    rows = [
        ("today", today, today),
        ("yesterday", date.fromordinal(today.toordinal() - 1), date.fromordinal(today.toordinal() - 1)),
        ("this month", mstart(y, m), today),
        ("last month", mstart(lm_y, lm_m), mend(lm_y, lm_m)),
        (f"this quarter (Q{q0 + 1} of FY)", q_start, today),
        ("last quarter", lq_start, date.fromordinal(q_start.toordinal() - 1)),
        (f"this FY = FY {fy}-{str(fy + 1)[2:]}", date(fy, 4, 1), today),
        (f"last FY = FY {fy - 1}-{str(fy)[2:]}", date(fy - 1, 4, 1), date(fy, 3, 31)),
        ("this year (calendar)", date(y, 1, 1), today),
        ("last year (calendar)", date(y - 1, 1, 1), date(y - 1, 12, 31)),
    ]
    lines = [f"Today is {today:%Y-%m-%d}. Indian financial year (FY) runs 1 April - 31 March. "
             "Use EXACTLY these dates for these words (inclusive):"]
    lines += [f"  {w}: {a:%Y-%m-%d} to {b:%Y-%m-%d}" for w, a, b in rows]
    lines.append("Any other month / FY / quarter the question names: work it out the same way (e.g. 'FY 2024-25' = "
                 "2024-04-01 to 2025-03-31, 'March 2026' = 2026-03-01 to 2026-03-31). Filter dates with "
                 "col >= DATE 'from' AND col < DATE 'day after to'.")
    return "\n".join(lines)


def _brand_hint(p: dict, ui: str) -> str:
    """Brand names / typos in the question → codes, via the SAP brand catalogue (only when the file has EKGRP)."""
    if not any(c["name"].upper() == "EKGRP" for c in p["columns"]):
        return ""
    try:
        from services import sap_sales_query as ssq
        codes = ssq.mentioned_brands(ui)
    except Exception as exc:
        logger.info("[FileSQL] brand lookup unavailable: %s", exc)
        return ""
    if not codes:
        return ("No known brand was recognised in the question; if it still names a brand, match "
                "\"EKGRP\" against the listed codes (e.g. ASUS = 'ASN', Lenovo = 'LEN').")
    return ("Brands named in the question: " + ", ".join(ssq.brand_label(b) for b in codes)
            + " -> filter \"EKGRP\" IN (" + ",".join(f"'{b}'" for b in codes) + ").")


def _build_prompt(p: dict, file_name: str, ui: str, previous: dict | None, glossary: dict | None = None) -> str:
    today = date.today()
    parts = [f"Table {TABLE} = the file \"{file_name}\" ({p['rows']:,} rows). Columns:\n{_schema_text(p, glossary)}"]
    notes = _domain_notes(p)
    if notes:
        parts.append("Business rules for this data (follow exactly):\n" + notes)
    bh = _brand_hint(p, ui)
    if bh:
        parts.append(bh)
    parts.append(RULES)
    parts.append(_periods_text(today))
    if previous and previous.get("sql"):
        parts.append(f"The previous question about this file was: \"{previous.get('q', '')}\"\n"
                     f"Its SQL was: {previous['sql']}\n"
                     "If the new question is a follow-up (e.g. 'now branch wise', 'only HP', 'same for March', "
                     "'top 5 only'), start from that SQL: keep its filters and change only what the new question "
                     "asks. If it is a new, unrelated question, ignore the previous SQL.")
    parts.append(f"Question: {ui}\nSQL:")
    return "\n\n".join(parts)


def _ask_model(prompt: str) -> str | None:
    try:
        raw = llm_client.chat_text(
            llm_config.SAP_SQL_MODEL, [{"role": "user", "content": prompt}], precise=True,
            options={"temperature": 0.0, "num_ctx": llm_config.LLM_CONTEXT_TOKENS, "num_predict": 900},
            timeout=180)
    except Exception as exc:
        logger.warning("[FileSQL] SQL generation failed: %s", exc)
        return None
    raw = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S)
    raw = re.sub(r"```(?:sql)?", "", raw, flags=re.I).strip()
    if re.match(r"^\W*NOSQL\b", raw, re.I):
        return "NOSQL"
    m = re.search(r"\b(WITH|SELECT)\b", raw, re.I)
    if not m:
        return None
    sql = raw[m.start():].strip()
    bare = _blank_literals(sql)
    if ";" in bare:
        sql = sql[:bare.index(";")]
    return sql.strip() or None


def _blank_literals(s: str) -> str:
    s = re.sub(r"'(?:[^']|'')*'", lambda m: "'" + " " * (len(m.group(0)) - 2) + "'", s)
    return s


_FORBIDDEN = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|CALL|PRAGMA|"
                        r"ATTACH|DETACH|COPY|EXPORT|IMPORT|INSTALL|LOAD|SET|RESET|CHECKPOINT|VACUUM|USE)\b", re.I)


def guard_sql(con, sql: str, columns: list | None = None) -> str:
    """Model SQL -> SQL that is safe to run, or SqlRefused."""
    s = re.sub(r"--[^\n]*", " ", sql or "")
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.S).strip().rstrip(";").strip()
    bare = _blank_literals(s)
    bare_nq = re.sub(r'"(?:[^"]|"")*"', '""', bare)          # quoted column names may be any word
    if ";" in bare:
        raise SqlRefused("only one statement is allowed")
    if not re.match(r"^\(?\s*(SELECT|WITH)\b", bare, re.I):
        raise SqlRefused("only SELECT / WITH statements are allowed")
    m = _FORBIDDEN.search(bare_nq)
    if m:
        raise SqlRefused(f"keyword not allowed: {m.group(1).upper()}")
    if re.search(r"\b(read_\w+|parquet_\w+|glob|sniff_csv|query_table|query|duckdb_\w+|pragma_\w+|"
                 r"current_setting|which_secret)\s*\(", bare_nq, re.I):
        raise SqlRefused("table / system functions are not allowed")
    try:
        tables = {t.lower() for t in con.get_table_names(s)}
    except Exception as exc:
        raise SqlRefused(f"could not parse the query: {str(exc)[:200]}")
    if tables - {TABLE}:
        raise SqlRefused(f"only the table {TABLE} may be used (got {', '.join(sorted(tables - {TABLE}))})")
    if not re.search(rf'(\b{TABLE}\b|"{TABLE}")', bare, re.I):
        raise SqlRefused(f"the query does not read {TABLE}")
    if columns is not None and not re.search(r"\bCOUNT\s*\(\s*\*\s*\)|(\bSELECT|\bDISTINCT|,)\s*(\w+\.)?\*", bare, re.I):
        used = any(re.search(r'"' + re.escape(c.replace('"', '""')) + r'"', bare, re.I)
                   or re.search(r"(?<![\w.])" + re.escape(c) + r"(?!\w)", bare_nq, re.I) for c in columns)
        if not used:
            raise SqlRefused("the query uses no column of the file — if the question is about the file itself "
                             "(its columns / meaning), answer NOSQL")
    return s


# ═══════════════════════════════ RUN ══════════════════════════════════════════
_FOLLOW = re.compile(r"^\s*(now|same|only|and|also|then|what about|how about|instead|ab|sirf|aur|wahi|vahi|isme|usme|"
                     r"isko|usko|in that|for that|break( it)?|split|show (it|this|that)|by|group|top \d+ only)\b", re.I)


def is_follow_up(ui: str) -> bool:
    """'now brand wise', 'only HP', 'same for March', 'month wise' → builds on the previous question."""
    ui = (ui or "").strip()
    if _FOLLOW.search(ui):
        return True
    words = ui.split()
    return len(words) <= 3 and bool(re.search(r"\b(wise|only|bhi|instead|same)\b", ui, re.I)) \
        and not re.search(r"\b(sales|revenue|turnover|invoices?|customers?|quantity|qty)\b", ui, re.I)


def _add_brand_names(res: dict, p: dict):
    """Files with only brand codes (EKGRP): add the brand name from the SAP brand list next to the code."""
    if not res.get("rows") or not any(c["name"].upper() == "EKGRP" for c in p["columns"]):
        return
    try:
        from services import sap_sales_query as ssq
        cat = ssq.brand_catalog()
    except Exception:
        return
    cols, rows = res["columns"], res["rows"]
    for i, c in enumerate(cols):
        vals = [r[i] for r in rows if isinstance(r[i], str) and r[i] != "TOTAL"]
        if not vals or not re.search(r"brand|ekgrp|pgr", c, re.I):
            continue
        if sum(v in cat for v in vals) < 0.8 * len(vals):
            continue
        names = [cat.get(r[i], "") if isinstance(r[i], str) else "" for r in rows]
        real = [r for r in rows if r[i] != "TOTAL"]
        dup = next((j for j, c2 in enumerate(cols) if j != i and re.search(r"name", c2, re.I)
                    and all(r[j] == r[i] for r in real)), None)
        if dup is not None:
            for r in rows:
                if r[i] == "TOTAL":
                    r[dup] = ""
        if dup is not None:
            for r, n in zip(rows, names):
                r[dup] = n or r[dup]
        else:
            cols.insert(i + 1, "brand_name")
            for r, n in zip(rows, names):
                r.insert(i + 1, n)
        return


def wants_export(ui: str) -> bool:
    return bool(_EXPORT_RE.search(ui or ""))


def export_note(res: dict, n: int, where: str, fname: str) -> str:
    """Chat line after an Excel export (n = rows written)."""
    total = (res.get("totals") or {}).get("Invoice lines") if res.get("report") else len(res["rows"])
    msg = f"\n\n📎 {'Full ' + res['report'] if res.get('report') else 'All result rows'} — {n:,} rows saved to {where} as **{fname}**."
    if (total and n < total) or (not res.get("report") and res.get("more")):
        msg += f" (Excel export is capped at {EXPORT_LIMIT:,} rows — narrow the question, e.g. by branch or month.)"
    return msg


_DATE_LIT = re.compile(r"(DATE\s*'\d{4}-\d{2}-\d{2}'|'(19|20)\d\d-\d\d(-\d\d)?'|strftime\s*\([^)]*\)\s*(=|IN|>|<|BETWEEN)|"
                       r"\b(year|month)\s*\([^)]*\)\s*(=|IN|>|<|BETWEEN))", re.I)


def _where_columns(sql: str) -> set:
    """Quoted column names used in the WHERE part of a query (top level, good enough for model SQL)."""
    bare = _blank_literals(sql or "")
    m = re.search(r"\bWHERE\b(.*?)(\bGROUP\s+BY\b|\bORDER\s+BY\b|\bLIMIT\b|\bHAVING\b|$)", bare, re.I | re.S)
    if not m:
        return set()
    return {c.upper() for c in re.findall(r'"([^"]+)"', m.group(1))}


def _guard_violation(p: dict, ui: str, sql: str) -> str:
    """Dataset rules from data/sales_columns.json 'guards': a column that may only be filtered for some questions."""
    ds = _dataset_dict([c["name"] for c in p["columns"]])
    for g in (ds or {}).get("guards", []):
        col = g["column"].upper()
        where = _blank_literals(sql)
        m = re.search(r"\bWHERE\b(.*?)(\bGROUP\s+BY\b|\bORDER\s+BY\b|\bLIMIT\b|$)", where, re.I | re.S)
        clause = m.group(1) if m else ""
        clause = re.sub(rf'"{col}"\s+IS\s+NOT\s+NULL', "", clause, flags=re.I)
        if re.search(rf'"{col}"', clause, re.I) and not re.search(g["allowed_when"], ui, re.I):
            return g["message"]
    return ""


def _arbitrary_any_value(con, sql: str) -> str:
    """ANY_VALUE("X") next to GROUP BY "G" is only right when X has ONE value per G (code → its name). When X varies
    inside a group (a brand sells many categories) the shown value is random → refuse, with the reason."""
    bare = _blank_literals(sql)
    av = re.findall(r'ANY_VALUE\s*\(\s*"([^"]+)"\s*\)', bare, re.I)
    m = re.search(r"\bGROUP\s+BY\s+(?:ROLLUP\s*\()?\s*\"([^\"]+)\"", bare, re.I)
    if not av or not m:
        return ""
    g = m.group(1)
    for x in dict.fromkeys(av):
        if x == g:
            continue
        try:
            multi, groups = con.execute(
                f"SELECT COUNT(*) FILTER (WHERE c > 1), COUNT(*) FROM (SELECT {_q(g)}, COUNT(DISTINCT {_q(x)}) c "
                f"FROM {TABLE} GROUP BY 1)").fetchone()
        except Exception:
            continue
        if groups and multi > 0.02 * groups:
            return (f'ANY_VALUE("{x}") is wrong: "{x}" has several different values inside one "{g}" '
                    f"({multi:,} of {groups:,} groups), so it would show a random one. Remove that column — the "
                    f"question did not ask for it — or, only if the question asks for it, GROUP BY it too")
    return ""


def _drops_month_end(sql: str) -> str:
    """'col < DATE '2026-10-31'' silently leaves out the last day of the month (Oct 31). -> fix hint or ''."""
    import calendar
    for y, m, d in re.findall(r"<\s*DATE\s*'(\d{4})-(\d{2})-(\d{2})'", sql, re.I):
        y, m, d = int(y), int(m), int(d)
        if 1 <= m <= 12 and d == calendar.monthrange(y, m)[1]:
            nxt = f"{y + (m == 12)}-{(m % 12) + 1:02d}-01"
            return (f"< DATE '{y}-{m:02d}-{d:02d}' leaves out the last day of that month — use < DATE '{nxt}' "
                    f"(the exact ranges in the period table are start <= date < next start)")
    return ""


def _no_period_named(ui: str) -> bool:
    try:
        from services import sap_sales_query as ssq
        return bool(ssq.question_period(ui)[3]) and not ssq.has_document_number(ui)
    except Exception:
        return False


# ═══════════════════════════════ FIXED REPORT FORMATS ═════════════════════════
# data/sales_columns.json "reports": a report is a fixed column list (display name + expression over the raw
# columns, in the user's order). The model only writes the row filter (SELECT * FROM data WHERE ...); code adds
# the columns, the order and the totals, so the layout never depends on the model.
REPORT_PREVIEW_ROWS = 20


def match_report(p: dict, ui: str, previous: dict | None = None) -> dict | None:
    ds = _dataset_dict([c["name"] for c in p["columns"]])
    names = {c["name"].upper() for c in p["columns"]}
    for r in (ds or {}).get("reports", []):
        needed = {c.upper() for c in re.findall(r'"([^"]+)"', " ".join(c["expr"] for c in r["columns"]))}
        if not needed <= names:
            continue
        if re.search(r["match"], ui, re.I) and not re.search(r.get("not_if", "(?!)"), ui, re.I):
            return r
        # "only HP" / "same for March" after a report → the same report again
        if previous and previous.get("report") == r["name"] and is_follow_up(ui) \
                and not re.search(r"\bwise\b|\btotal\b|\bsum\b|\bcount\b|\bhow many\b", ui, re.I):
            return r
    return None


def _report_prompt(report: dict) -> str:
    return (f"This question asks for the {report['name']}: a LIST of individual invoice lines, not a total.\n"
            f"Output exactly: SELECT * FROM {TABLE} WHERE <only the filters the question asks for (branch, brand, "
            "customer, period, invoice no …)>\nUse SELECT * (all columns) — no column list, no GROUP BY, no "
            f"aggregates, no ORDER BY, no LIMIT. If the question names no filter at all: SELECT * FROM {TABLE}")


def _report_sql(report: dict, inner: str) -> str:
    proj = ", ".join(f"{c['expr']} AS {_q(c['name'])}" for c in report["columns"])
    return f"SELECT {proj}\nFROM ({inner}) r\nORDER BY {report['order_by']}"


def _report_totals(con, report: dict, inner: str) -> dict:
    expr = {c["name"]: c["expr"] for c in report["columns"]}
    parts = ["COUNT(*)", f"COUNT(DISTINCT {expr['Invoice No']})"]
    parts += [f"ROUND(SUM({expr[t]}), 2)" for t in report.get("totals", [])]
    if report.get("net_sales_expr"):
        parts.append(f"ROUND(SUM({report['net_sales_expr']}), 2)")
    cols, rows, _ = _run(con, f"SELECT {', '.join(parts)} FROM ({inner}) r", 1)
    v = [_clean(x) for x in rows[0]]
    out = {"Invoice lines": v[0], "Invoices": v[1]}
    for i, t in enumerate(report.get("totals", [])):
        out[t] = v[2 + i]
    if report.get("net_sales_expr"):
        out["Net sales (same figure as Apex's sales answers)"] = v[-1]
    return out


def write_report_excel(path: str, res: dict, out_path: str) -> int:
    """Streams the whole report from DuckDB into a formatted xlsx (never holds all rows in memory)."""
    import xlsxwriter
    report_cols = res["columns"]
    num_cols = {c for c in report_cols if c in set(res.get("numeric_cols", []))}
    date_cols = {c for c in report_cols if c in set(res.get("date_cols", []))}
    wb = xlsxwriter.Workbook(out_path, {"constant_memory": True, "strings_to_numbers": False,
                                        "strings_to_urls": False, "strings_to_formulas": False})
    hdr = wb.add_format({"bold": True, "bg_color": "#1F4E78", "font_color": "#FFFFFF", "border": 1})
    f_num = wb.add_format({"num_format": "#,##0.00"})
    f_date = wb.add_format({"num_format": "dd-mm-yyyy"})
    ws = wb.add_worksheet(res.get("report", "Report")[:31])
    for j, c in enumerate(report_cols):
        ws.write(0, j, c, hdr)
        ws.set_column(j, j, 14 if c not in ("Mat Desc", "Partner", "END Customer Name", "Payment Term") else 32)
    ws.freeze_panes(1, 0)
    con = _connect(path)
    n = 0
    timer = threading.Timer(QUERY_TIMEOUT * 3, con.interrupt)
    timer.start()
    try:
        cur = con.execute(res["sql"])
        while n < EXPORT_LIMIT:
            batch = cur.fetchmany(min(5000, EXPORT_LIMIT - n))
            if not batch:
                break
            for r in batch:
                n += 1
                for j, (c, v) in enumerate(zip(report_cols, r)):
                    if v is None:
                        continue
                    if c in date_cols and isinstance(v, (date, datetime)):
                        ws.write_datetime(n, j, datetime(v.year, v.month, v.day), f_date)
                    elif c in num_cols and isinstance(v, (int, float, Decimal)):
                        ws.write_number(n, j, float(v), f_num)
                    elif isinstance(v, (int, float, Decimal)):
                        ws.write_number(n, j, float(v))
                    else:
                        ws.write_string(n, j, str(v))
    finally:
        timer.cancel()
        con.close()
    if n:
        ws.autofilter(0, 0, n, len(report_cols) - 1)
    ws2 = wb.add_worksheet("Summary")
    ws2.set_column(0, 0, 44)
    ws2.set_column(1, 1, 22)
    for i, (k, v) in enumerate((res.get("totals") or {}).items()):
        ws2.write_string(i, 0, k)
        ws2.write_number(i, 1, v, f_num) if isinstance(v, (int, float)) else ws2.write(i, 1, v)
    k = len(res.get("totals") or {}) + 1
    ws2.write_string(k, 0, "Row filter used (SQL)")
    ws2.write_string(k, 1, res.get("base_sql", ""))
    wb.close()
    return n


def run_question(path: str, file_name: str, ui: str, previous: dict | None = None, step=None,
                 glossary: dict | None = None) -> dict:
    """-> {'ok', 'nosql', 'columns', 'rows', 'more', 'sql', 'error', 'rows_total', 'secs'}
    Fixed-format reports also return 'report', 'base_sql' (the row filter, used for follow-ups), 'totals'."""
    step = step or (lambda _l: None)
    p = profile(path)
    report = match_report(p, ui, previous)
    prompt = _build_prompt(p, file_name, ui, previous, glossary)
    if report:
        prompt = prompt.replace(f"\n\nQuestion: {ui}\nSQL:", f"\n\n{_report_prompt(report)}\n\nQuestion: {ui}\nSQL:")
        step(f"Building the {report['name']} (your format, {len(report['columns'])} columns)...")
    con = _connect(path)
    limit = REPORT_PREVIEW_ROWS if report else (EXPORT_LIMIT if wants_export(ui) else ROW_LIMIT)
    no_period = _no_period_named(ui) and not (previous and previous.get("sql") and _DATE_LIT.search(previous["sql"]))
    feedback, last_err, model_sql = "", "", None
    try:
        for attempt in range(3):
            step("Writing the query..." if attempt == 0 else f"Fixing the query (try {attempt + 1})...")
            model_sql = _ask_model(prompt + feedback)
            if model_sql == "NOSQL":
                return {"ok": False, "nosql": True, "profile": p}
            if not model_sql:
                last_err = "the query writer gave no query"
                continue
            try:
                sql = guard_sql(con, model_sql, [c["name"] for c in p["columns"]])
            except SqlRefused as exc:
                last_err = f"refused: {exc}"
                logger.warning("[FileSQL] refused (%s): %s", exc, model_sql)
                feedback = (f"\n\nYour previous answer was refused ({exc}):\n{model_sql}\n"
                            "Write a corrected query that follows every rule.\nSQL:")
                continue
            if no_period and _DATE_LIT.search(model_sql) and attempt < 2:
                last_err = "date filter the question did not ask for"
                logger.info("[FileSQL] dropping unasked date filter: %s", model_sql)
                feedback = (f"\n\nYour previous SQL filtered dates, but the question names NO period:\n{model_sql}\n"
                            "Use ALL rows of the file — remove every date filter.\nSQL:")
                continue
            if previous and previous.get("sql") and attempt < 2:
                kept = {c.upper() for c in re.findall(r'"([^"]+)"', _blank_literals(model_sql))}
                dropped = sorted(_where_columns(previous["sql"]) - kept)
                if dropped:
                    last_err = "previous filters dropped"
                    logger.info("[FileSQL] follow-up dropped filters %s: %s", dropped, model_sql)
                    feedback = (f"\n\nThis is a follow-up, but your SQL dropped the previous question's filter(s) on "
                                f"{', '.join(dropped)}:\n{model_sql}\nKeep every filter of the previous SQL (change only "
                                "what the new question asks) and write the query again.\nSQL:")
                    continue
            bad = _guard_violation(p, ui, model_sql) or _drops_month_end(model_sql) or _arbitrary_any_value(con, sql)
            if bad and attempt < 2:
                last_err = bad
                logger.info("[FileSQL] dataset rule (%s): %s", bad, model_sql)
                feedback = (f"\n\nYour previous SQL broke a business rule ({bad}):\n{model_sql}\n"
                            "Write it again following every rule.\nSQL:")
                continue
            inner = sql
            if report:
                if not re.match(r"^\(?\s*SELECT\s+\*\s+FROM\b", _blank_literals(sql), re.I) and attempt < 2:
                    last_err = "report needs SELECT *"
                    feedback = (f"\n\nFor the {report['name']} the query must be SELECT * FROM {TABLE} WHERE <filters> "
                                f"(all columns, no column list, no GROUP BY). You wrote:\n{model_sql}\nWrite it again.\nSQL:")
                    continue
                sql = _report_sql(report, inner)
            step(f"Running it on all {p['rows']:,} rows...")
            t0 = time.time()
            try:
                cols, rows, more = _run(con, sql, limit)
            except TimeoutError as exc:
                return {"ok": False, "sql": sql, "error": f"The query was stopped: {exc}. Try a narrower question."}
            except Exception as exc:
                msg = str(exc).split("\n")[0][:400]
                last_err = msg
                logger.warning("[FileSQL] failed (try %d): %s | %s", attempt + 1, msg, sql)
                feedback = (f"\n\nYour previous SQL failed in DuckDB with this error:\n{msg}\n"
                            f"Failed SQL: {sql}\nFix it (valid DuckDB syntax, same rules).\nSQL:")
                continue
            secs = round(time.time() - t0, 2)
            logger.info("[FileSQL] ok %d rows in %.2fs (try %d): %s", len(rows), secs, attempt + 1, sql)
            res = {"ok": True, "sql": sql, "columns": list(cols),
                   "rows": [[_clean(v) for v in r] for r in rows], "more": more,
                   "rows_total": p["rows"], "secs": secs}
            if report:
                try:
                    res["totals"] = _report_totals(con, report, inner)
                except Exception as exc:
                    logger.warning("[FileSQL] report totals failed: %s", exc)
                    res["totals"] = {}
                res["secs"] = round(time.time() - t0, 2)
                res.update(report=report["name"], base_sql=inner, source_path=path,
                           numeric_cols=[c["name"] for c in report["columns"] if c["expr"].startswith("TRY_CAST")
                                         and "AS DOUBLE" in c["expr"]],
                           date_cols=[c["name"] for c in report["columns"] if "AS DATE" in c["expr"]])
                return res
            _add_brand_names(res, p)
            return res
    finally:
        con.close()
    return {"ok": False, "sql": model_sql if model_sql != "NOSQL" else None,
            "error": f"I could not build a working query for this question ({last_err}). Try rephrasing it, "
                     "e.g. naming the column you mean, or ask 'what columns does this file have?'."}


# ═══════════════════════════════ PRESENT ═══════════════════════════════════════
def _indian(x: float, decimals: int) -> str:
    """12345678.5 -> '1,23,45,678.50' (Indian digit grouping)."""
    neg, x = x < 0, abs(x)
    whole, frac = f"{x:.{decimals}f}".split(".") if decimals else (f"{x:.0f}", "")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    out = ",".join(groups + [tail]) if groups else tail
    return ("-" if neg else "") + out + ("." + frac if frac else "")


def _crore_hint(v) -> str:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        a = abs(v)
        if a >= 1e7:
            return f" (≈ {v / 1e7:,.2f} Cr)"
        if a >= 1e5:
            return f" (≈ {v / 1e5:,.2f} Lakh)"
    return ""


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, int):
        return _indian(v, 0) if abs(v) >= 10000 else str(v)
    if isinstance(v, float):
        return _indian(v, 2)
    s = str(v).replace("|", "\\|").replace("\n", " ")
    return s[:80]


def _looks_like_code(col: str) -> bool:
    return bool(re.search(r"(year|yr|month|code|no|num|number|id|date|pin|item|posnr|vbeln|matnr)$", col, re.I))


def _report_markdown(res: dict, file_name: str) -> str:
    cols, rows, tot = res["columns"], res["rows"], res.get("totals") or {}
    head = f"**{res['report']} — computed on all {res['rows_total']:,} rows of {file_name}** ({res['secs']} s)"
    if not rows:
        body = ("_No invoice lines in the file match this question's filters. "
                "Check the spelling of the name / code used in the query below._")
    else:
        t = ["| Summary | Value |", "|---|---|"]
        for k, v in tot.items():
            t.append(f"| {k} | {_fmt(v) if isinstance(v, float) else (_indian(v, 0) if isinstance(v, int) else v)}"
                     f"{_crore_hint(v) if isinstance(v, float) else ''} |")
        prev = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
        num = set(res.get("numeric_cols", []))
        for r in rows:
            prev.append("| " + " | ".join(
                "" if v is None else (_fmt(v) if c in num else str(v).replace("|", "/").replace("\n", " ")[:60])
                for c, v in zip(cols, r)) + " |")
        lines = tot.get("Invoice lines") or len(rows)
        shown = (f"First {len(rows)} of {_indian(lines, 0)} invoice lines (your Sales Report column order):"
                 if lines > len(rows) else (f"All {len(rows)} invoice lines:" if len(rows) > 1 else "The invoice line:"))
        body = "\n".join(t) + "\n\n" + shown + "\n\n" + "\n".join(prev)
    how = (f"**How I got this** — rows picked with:\n\n```sql\n{res.get('base_sql', '')}\n```\n"
           f"_Columns, order and totals are the fixed {res['report']} format (not written by the AI)._")
    return f"{head}\n\n{body}\n\n{how}"


def to_markdown(res: dict, file_name: str) -> str:
    if res.get("report"):
        return _report_markdown(res, file_name)
    cols, rows = res["columns"], res["rows"]
    head = f"**Computed on all {res['rows_total']:,} rows of {file_name}** ({res['secs']} s)"
    if not rows or all(v is None for r in rows for v in r):
        body = ("_No rows in the file match this question's filters — nothing to add up. "
                "Check the spelling of the name / code used in the query below._")
    elif len(rows) == 1 and len(cols) == 1:
        body = f"### {cols[0].replace('_', ' ')}: {_fmt(rows[0][0])}{_crore_hint(rows[0][0])}"
    else:
        shown = rows[:SHOW_ROWS]
        total_rows = [r for r in rows[SHOW_ROWS:] if r and r[0] == "TOTAL"]
        if total_rows:
            shown = rows[:SHOW_ROWS - len(total_rows)] + total_rows
        lines = ["| " + " | ".join(c.replace("|", "/") for c in cols) + " |",
                 "|" + "|".join("---" for _ in cols) + "|"]
        for r in shown:
            lines.append("| " + " | ".join(
                (str(v) if _looks_like_code(c) and v is not None and not isinstance(v, float) else _fmt(v))
                for c, v in zip(cols, r)) + " |")
        body = "\n".join(lines)
        if len(rows) > SHOW_ROWS or res.get("more"):
            n = f"{len(rows):,}{'+' if res.get('more') else ''}"
            body += (f"\n\n_Showing the first {len(shown) - len(total_rows)} of {n} result rows{' (+ the TOTAL row)' if total_rows else ''} — ask the same question with "
                     "“export to Excel” to get all of them in My Files._")
    how = f"**How I got this:**\n\n```sql\n{res['sql']}\n```"
    return f"{head}\n\n{body}\n\n{how}"


_NUM_TYPES = ("DOUBLE", "FLOAT", "REAL", "DECIMAL", "BIGINT", "INTEGER", "HUGEINT", "SMALLINT", "UBIGINT")
_ID_NAME = re.compile(r"(^|[^a-z])(id|no|num|number|code|doc|invoice|vbeln|posnr|matnr|kunnr|pin|pincode|phone|"
                      r"mobile|year|yr|month|day|gstin|zip)([^a-z]|$)", re.I)
_MEASURE_NAME = re.compile(r"(amount|amt|sales|revenue|value|net|total|turnover|price|cost|profit|margin|qty|"
                           r"quantity|gst|tax|balance|discount|freight|weight|units?|pcs|count|salary|budget|"
                           r"spend|expense|income|commission|incentive|outstanding|due|paid|stock|inventory)", re.I)
# group-by columns people actually ask about (name or glossary meaning)
_DIM_GOOD = re.compile(r"(brand|branch|category|region|zone|state|city|segment|channel|customer group|company|"
                       r"status|type|department|division|product|vendor|supplier|location|warehouse|manager|"
                       r"salesman|sales ?person|employee|team|grade|level|payment term)", re.I)
FACTS_VERSION = 3


def _meanings(p: dict) -> dict:
    ds = _dataset_dict([c["name"] for c in p["columns"]])
    known = {k.upper(): v for k, v in ((ds or {}).get("columns") or {}).items()}
    out = {}
    for c in p["columns"]:
        m = known.get(c["name"].upper().strip()) or SAP_GLOSSARY.get(c["name"].upper().strip()) or ""
        out[c["name"]] = "" if m.strip().upper() == c["name"].strip().upper() else m
    return out


def _readable(name: str, meaning: str) -> bool:
    """'Branch', 'Payment Status', 'cust_type' read as words; SAP codes like 'KTOKD' only with a known meaning."""
    return bool(meaning) or bool(re.search(r"[a-z]", name)) or len(name) > 8 or bool(re.search(r"[ _]", name))


def _is_measure(c: dict, rows: int, meaning: str = "") -> bool:
    if not c["type"].startswith(_NUM_TYPES) or not c.get("filled") or c.get("distinct", 0) <= 1:
        return False
    if c.get("min") == c.get("max"):
        return False
    words = f"{c['name']} {meaning}"
    if _ID_NAME.search(c["name"]) and not re.search(r"(qty|quantity|amount|amt)", c["name"], re.I):
        return False
    if _MEASURE_NAME.search(words):
        return True
    # unnamed numbers: decimals can be money; integers are codes / IDs (plant 1100, MANDT 900) unless named
    return c["type"].startswith(("DOUBLE", "FLOAT", "REAL", "DECIMAL")) and not meaning and _readable(c["name"], "")


def _main_measure(p: dict, measures: list) -> str | None:
    names = {c["name"].upper(): c["name"] for c in p["columns"]}
    if "POWERBISALESAMT" in names:                         # RPTech SAP sales export: sales = POWERBISALESAMT
        return names["POWERBISALESAMT"]
    for pat in (r"net.?(amount|amt|sales|value)", r"sales|revenue|turnover", r"amount|amt|value|total"):
        hit = [m for m in measures if re.search(pat, m, re.I) and not re.search(r"price|rate|gst|tax", m, re.I)]
        if hit:
            return hit[0]
    return measures[0] if measures else None


def key_facts(path: str) -> dict:
    """Exact headline numbers over ALL rows (totals, group breakdowns, month trend) for general / insight
    questions — so a 'theory' answer can quote real figures instead of guessing. Cached next to the file."""
    p = profile(path)
    cache = path + ".facts.json"
    key = f"{FACTS_VERSION}:{p['key']}"
    try:
        with open(cache) as f:
            facts = json.load(f)
        if facts.get("key") == key:
            return facts
    except Exception:
        pass
    rows = p["rows"]
    mean = _meanings(p)
    measures = [c["name"] for c in p["columns"] if _is_measure(c, rows, mean.get(c["name"], ""))]
    main = _main_measure(p, measures)
    if main in measures:                                    # main measure first, then the rest
        measures = [main] + [m for m in measures if m != main]
    measures = measures[:10]

    prio = [r"brand", r"branch", r"categor|product", r"customer group|segment", r"region|zone|state|city",
            r"status", r"channel", r"company|sales org", r"salesman|sales ?person|manager|employee|team"]

    def dim_rank(c):
        words = f"{c['name']} {mean.get(c['name'], '')}"
        hit = next((i for i, pat in enumerate(prio) if re.search(pat, words, re.I)), None)
        if hit is None:
            hit = len(prio) if _DIM_GOOD.search(words) else len(prio) + 1
        return (hit, len(c["values"]))
    dims = [c for c in p["columns"] if c["type"] == "VARCHAR" and c.get("values")
            and 2 <= len(c["values"]) <= (200 if re.search(r"brand", mean.get(c["name"], "") + c["name"], re.I) else 60)
            and _readable(c["name"], mean.get(c["name"], ""))
            and not (_ID_NAME.search(c["name"]) and not _DIM_GOOD.search(mean.get(c["name"], "")))]
    dims = sorted(dims, key=dim_rank)[:9]
    dates = [c["name"] for c in p["columns"] if c["type"].startswith(("TIMESTAMP", "DATE")) and c.get("filled")]
    facts = {"key": key, "rows": rows, "main_measure": main, "totals": [], "groups": [], "months": None}
    con = _connect(path)
    try:
        if measures:
            sel = ", ".join(f"SUM({_q(m)}), AVG({_q(m)}), MIN({_q(m)}), MAX({_q(m)})" for m in measures)
            r = _run(con, f"SELECT {sel} FROM {TABLE}", 1)[1][0]
            for i, m in enumerate(measures):
                facts["totals"].append({"col": m, "sum": _clean(r[4 * i]), "avg": _clean(r[4 * i + 1]),
                                        "min": _clean(r[4 * i + 2]), "max": _clean(r[4 * i + 3])})
        agg = f"ROUND(SUM({_q(main)}), 2)" if main else "NULL"
        for d in dims:
            if len(facts["groups"]) >= 6:
                break
            q = _q(d["name"])
            _, rs, _ = _run(con, f"SELECT {q}, COUNT(*), {agg} FROM {TABLE} GROUP BY 1 "
                                 f"ORDER BY {3 if main else 2} DESC NULLS LAST LIMIT 12", 12)
            top = [[_clean(v) for v in x] for x in rs]
            if not top or max(x[1] for x in top) > 0.97 * max(rows, 1):    # one value everywhere: says nothing
                continue
            g = {"col": d["name"], "meaning": mean.get(d["name"], ""), "distinct": len(d["values"]), "top": top}
            res = {"columns": [d["name"], "rows", "total"], "rows": [list(x) for x in top]}
            _add_brand_names(res, p)                        # EKGRP codes → 'ASN (ASUS)'
            if len(res["columns"]) == 4:
                g["top"] = [[f"{r[0]} ({r[1]})" if r[1] else r[0], r[2], r[3]] for r in res["rows"]]
            facts["groups"].append(g)
        if dates:
            dq = _q(dates[0])
            _, rs, _ = _run(con, f"SELECT strftime({dq}, '%Y-%m') m, COUNT(*), {agg} FROM {TABLE} "
                                 f"WHERE {dq} IS NOT NULL GROUP BY 1 ORDER BY 1 DESC LIMIT 24", 24)
            facts["months"] = {"col": dates[0], "rows": [[_clean(v) for v in x] for x in reversed(rs)]}
    except Exception as exc:                      # facts are a bonus — the overview still works without them
        logger.warning("[FileSQL] key facts failed for %s: %s", os.path.basename(path), exc)
        facts["error"] = str(exc)[:200]
    finally:
        con.close()
    try:
        with open(cache + ".tmp", "w") as f:
            json.dump(facts, f, default=str)
        os.replace(cache + ".tmp", cache)
    except OSError:
        pass
    return facts


def _amt(v) -> str:
    """Amount in Cr / Lakh only ('1,346.02 Cr', '78.05 Lakh'): a second, full Indian-format figure next to it made
    the model copy the wrong digits (1,346.02 Cr read as '13.46 Cr' from 13,46,02,…)."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        a = abs(v)
        if a >= 1e7:
            return f"{v / 1e7:,.2f} Cr"
        if a >= 1e5:
            return f"{v / 1e5:,.2f} Lakh"
        return _fmt(v)
    return "" if v is None else str(v)


def _annotate_amounts(md: str) -> str:
    """'1,00,02,741.26' in a computed table → '1,00,02,741.26 (= 1.00 Cr)' for the explanation model."""
    def one(m):
        try:
            v = float(m.group(0).replace(",", ""))
        except ValueError:
            return m.group(0)
        if abs(v) >= 1e7:
            return f"{m.group(0)} (= {v / 1e7:,.2f} Cr)"
        if abs(v) >= 1e5:
            return f"{m.group(0)} (= {v / 1e5:,.2f} Lakh)"
        return m.group(0)
    return re.sub(r"(?<![\d,.])-?\d{1,3}(?:,\d{2})*,\d{3}(?:\.\d+)?(?![\d,])", one, md)


def _facts_text(f: dict) -> str:
    n = lambda v: _fmt(v) if isinstance(v, (int, float)) else str(v)
    main = f.get("main_measure")
    out = []
    if f.get("totals"):
        out.append("Totals over all rows:")
        out += [f"  {t['col']}: " + ("" if re.search(r"price|rate|percent|pct|%|ratio|margin|kurrf", t["col"], re.I)
                                     else f"total {_amt(t['sum'])}, ") + f"average {_amt(t['avg'])}, "
                f"min {_amt(t['min'])}, max {_amt(t['max'])}" for t in f["totals"]]
    tot = next((t["sum"] for t in f.get("totals", []) if t["col"] == main), None)
    for g in f.get("groups", []):
        out.append(f"\nBy {g['col']}" + (f" = {g['meaning'][:60]}" if g.get("meaning") else "")
                   + f" ({g['distinct']} different values, highest first"
                   + (f"; rows, {main} total, share of total" if main else "; rows") + "):")
        for v, cnt, amt in g["top"]:
            share = f", {amt / tot * 100:.1f}%" if main and tot and isinstance(amt, (int, float)) else ""
            out.append(f"  {v if v not in (None, '') else '(blank)'}: {n(cnt)} rows"
                       + (f", {_amt(amt)}{share}" if main else ""))
        amts = [a for _, _, a in g["top"] if isinstance(a, (int, float))]
        if main and tot and g["distinct"] <= len(g["top"]) and amts:
            out.append(f"  (average per {g['col']}: {_amt(round(tot / g['distinct'], 2))}, "
                       f"{100 / g['distinct']:.1f}% each if equal)")
        if len(amts) >= 2 and amts[0] > 0 and amts[1] >= 0:
            gap, rel = amts[0] - amts[1], (amts[0] - amts[1]) / amts[0] * 100
            out.append(f"  (no.1 vs no.2: difference {_amt(round(gap, 2))} = {rel:.1f}% of no.1"
                       + (" — practically tied)" if rel < 2 else " — a real lead)"))
        if main and tot and tot > 0 and len(amts) >= 3 and min(amts) >= 0 and g["distinct"] <= len(g["top"]):
            out.append(f"  (top 2 together: {(amts[0] + amts[1]) / tot * 100:.1f}%; all except the top one: "
                       f"{(tot - amts[0]) / tot * 100:.1f}%; highest vs lowest gap: {_amt(round(amts[0] - amts[-1], 2))})")
    if f.get("months"):
        out.append(f"\nMonth-wise by {f['months']['col']} (month, rows" + (f", {main} total)" if main else ")") + ":")
        mr = f["months"]["rows"]
        out += [f"  {m}: {n(c)} rows" + (f", {_amt(a)}" if main else "") for m, c, a in mr]
        if main and len(mr) >= 3:
            ranked = sorted([r for r in mr if isinstance(r[2], (int, float))], key=lambda r: r[2], reverse=True)
            fm = lambda r: f"{r[0]} ({_amt(r[2])})"
            out.append("  Ranking: highest " + ", ".join(fm(r) for r in ranked[:3])
                       + "; lowest " + ", ".join(fm(r) for r in ranked[::-1][:3])
                       + (" — the latest month may be incomplete" if len(mr) > 1 else ""))
    return "\n".join(out)


_EXPLAIN_RE = re.compile(r"\b(why|kyu|kyun|kyon|kiu|insights?|explain|analy[sz]e|analysis|recommend\w*|suggest\w*|"
                         r"advice|advise|sujhav|observations?|reasons?|interpret\w*|summar\w*|performing|"
                         r"performance|conclusions?|takeaways?|meaning|matlab|samjh\w*|trends?|patterns?|"
                         r"weak\w*|strong\w*)\b", re.I)


def wants_explanation(ui: str) -> bool:
    """'which brand is doing best and why', 'insights', 'recommendations' → exact table + written explanation."""
    return bool(_EXPLAIN_RE.search(ui or ""))


def focus_facts(path: str, res: dict | None, max_values: int = 2) -> str:
    """The answer is about specific groups (Branch = Chennai, Brand = LENOVO) → that group's OWN month trend and
    its top values in the other group columns, so a 'why' explanation has real figures for that group."""
    if not res or not res.get("rows") or len(res["rows"]) > 12:
        return ""
    p = profile(path)
    f = key_facts(path)
    main = f.get("main_measure")
    if not main:
        return ""
    by_upper = {c["name"].upper(): c for c in p["columns"]}
    picked = []
    dim_cols = [c for c in p["columns"] if c["type"] == "VARCHAR" and c.get("values")]
    for i, col in enumerate(res["columns"]):
        vals = [r[i] for r in res["rows"] if isinstance(r[i], str) and r[i] not in ("TOTAL", "")]
        if not vals:
            continue
        c = by_upper.get(str(col).upper())
        if not (c and c in dim_cols):
            # aliased column (brand_code, branch …): the file column whose value list holds these values
            c = next((d for d in dim_cols if all(v in d["values"] for v in vals[:max_values])), None)
        if not c:
            continue
        picked = [(c["name"], v) for v in vals[:max_values]]
        break
    if not picked:
        return ""
    dims = [g["col"] for g in f.get("groups", [])]
    date_col = (f.get("months") or {}).get("col")
    # same rows as the answer: its WHERE (period, branch …) — so 'this FY' focus is this FY only
    base_where, scope = "", "all rows"
    sql = res.get("base_sql") or res.get("sql") or ""
    bare = _blank_literals(sql)
    if not re.search(r"\b(WITH|UNION|JOIN)\b", bare, re.I) and len(re.findall(r"\bSELECT\b", bare, re.I)) == 1:
        m = re.search(r"\bWHERE\b(.*?)(\bGROUP\s+BY\b|\bORDER\s+BY\b|\bLIMIT\b|\bHAVING\b|$)", bare, re.I | re.S)
        if m and m.group(1).strip():
            base_where = sql[m.start(1):m.end(1)].strip()
            scope = "only the rows of the answer (same filters: " + re.sub(r"\s+", " ", base_where)[:160] + ")"
    out = []
    try:
        from services import sap_sales_query as ssq
        brand_names = ssq.brand_catalog() if any(c["name"].upper() == "EKGRP" for c in p["columns"]) else {}
    except Exception:
        brand_names = {}
    label = lambda d, v: f"{v} ({brand_names[v]})" if d.upper() == "EKGRP" and v in brand_names else v
    con = _connect(path)
    try:
        for col, val in picked:
            lit = str(val).replace("'", "''")
            w = f"{_q(col)} = '{lit}'" + (f" AND ({base_where})" if base_where else "")
            out.append(f"FOCUS: {col} = {label(col, val)} — computed over {scope}")
            if date_col:
                _, rs, _ = _run(con, f"SELECT strftime({_q(date_col)}, '%Y-%m'), ROUND(SUM({_q(main)}), 2) FROM {TABLE} "
                                     f"WHERE {w} AND {_q(date_col)} IS NOT NULL GROUP BY 1 ORDER BY 1 DESC LIMIT 24", 24)
                rs = list(reversed(rs))
                if rs:
                    out.append(f"  Month-wise {main} for {val} ONLY: " + "; ".join(
                        f"{m} {_amt(_clean(a))}" for m, a in rs))
                    ranked = sorted(rs, key=lambda r: r[1] or 0, reverse=True)
                    out.append(f"  {val}'s best month {ranked[0][0]}, weakest month {ranked[-1][0]}")
            gtot = _clean(con.execute(f"SELECT SUM({_q(main)}) FROM {TABLE} WHERE {w}").fetchone()[0])
            out.append(f"  {label(col, val)} total {main}: {_amt(gtot)}")
            for d in dims:
                if d == col:
                    continue
                _, rs, _ = _run(con, f"SELECT {_q(d)}, ROUND(SUM({_q(main)}), 2) FROM {TABLE} WHERE {w} "
                                     f"GROUP BY 1 ORDER BY 2 DESC NULLS LAST LIMIT 4", 4)
                pct = lambda a: (f" = {a / gtot * 100:.1f}% of {val}'s total" if isinstance(a, (int, float))
                                 and isinstance(gtot, (int, float)) and gtot > 0 and a >= 0 else "")
                if rs:
                    out.append(f"  {val} by {d} (top): " + "; ".join(
                        f"{'(blank)' if v in (None, '') else label(d, v)} {_amt(_clean(a))}{pct(_clean(a))}"
                        for v, a in rs))
    except Exception as exc:
        logger.warning("[FileSQL] focus facts failed: %s", exc)
    finally:
        con.close()
    return "\n".join(out)


def explain_messages(path: str, file_name: str, ui: str, answer_md: str, glossary: dict | None = None,
                     res: dict | None = None) -> list:
    """Chat messages for the explanation written under an exact computed answer."""
    answer_md = _annotate_amounts(answer_md.split("**How I got this:**")[0].strip())
    focus = focus_facts(path, res)
    return [
        {"role": "system", "content": OVERVIEW_PROMPT + overview_context(path, file_name, glossary=glossary)
         + (f"\n\nFACTS FOR THE GROUP(S) IN THE ANSWER (exact, computed for that group only):\n{focus}" if focus else "")
         + "\n\nCOMPUTED ANSWER to the user's question (exact, over all rows; the user already sees this table):\n"
         + answer_md},
        {"role": "user", "content": ui + "\n\n(The exact table is already shown above your reply. Do not repeat "
         "the table. Explain what it means and answer the 'why / insight / recommendation' part using only the "
         "COMPUTED ANSWER and EXACT FACTS — compare with the other groups, shares and months where it helps. "
         "Keep it short: a few bullets.)"},
    ]


_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"], 1)}
_AMT_RE = re.compile(r"₹?\s?(-?\d[\d,]*(?:\.\d+)?)\s?(Cr|Crores?|Lakhs?|Lacs?)\b", re.I)
_MONTH_RE = re.compile(r"\b(?:(20\d\d)-(0[1-9]|1[0-2])|(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?\s+(20\d\d))\b",
                       re.I)


def _norm_amt(num: str, unit: str) -> str:
    v = float(num.replace(",", ""))
    return f"{v:.2f} {'Cr' if unit.lower().startswith('cr') else 'Lakh'}"


def _month_key(m) -> str:
    if m.group(1):
        return f"{m.group(1)}-{m.group(2)}"
    return f"{m.group(4)}-{_MONTHS[m.group(3).lower()[:3]]:02d}"


def check_explanation(text: str, context: str) -> list:
    """Code check of a written explanation against the facts it was given: every Cr / Lakh amount must appear in
    the facts, and an amount written next to a month must be THAT month's figure. -> list of problems."""
    allowed = {_norm_amt(n, u) for n, u in _AMT_RE.findall(context)}
    pairs = set()
    for line in context.splitlines():               # '2025-05: 141 rows, 7.61 Cr' and FOCUS '2025-05 1.90 Cr; …'
        for m in re.finditer(r"(20\d\d-\d\d):?\s+(?:[\d,]+ rows, )?(-?\d[\d,]*(?:\.\d+)?) (Cr|Lakh)\b", line):
            pairs.add((m.group(1), _norm_amt(m.group(2), m.group(3))))
    month_amts = {}
    for mk, a in pairs:
        month_amts.setdefault(a, set()).add(mk)
    problems = []
    for m in _AMT_RE.finditer(text):
        a = _norm_amt(m.group(1), m.group(2))
        if a not in allowed:
            problems.append(f"'{m.group(0).strip()}' is not in the facts (copy amounts exactly, never compute them)")
            continue
        # month named just before this amount (same sentence, within ~40 chars)
        before = text[max(0, m.start() - 45):m.start()]
        mm = list(_MONTH_RE.finditer(before))
        if mm and a in month_amts:
            mk = _month_key(mm[-1])
            if mk not in month_amts[a]:
                problems.append(f"'{m.group(0).strip()}' written next to {mm[-1].group(0)}: that amount belongs to "
                                f"{', '.join(sorted(month_amts[a]))}, not {mk}")
    return list(dict.fromkeys(problems))


def checked_explanation(path: str, file_name: str, ui: str, answer_md: str, model: str,
                        glossary: dict | None = None, res: dict | None = None) -> str:
    """Write the explanation, verify its figures in code, let the model fix them once, then drop any line that is
    still wrong. Returns markdown ('' when nothing usable)."""
    msgs = explain_messages(path, file_name, ui, answer_md, glossary=glossary, res=res)
    context = msgs[0]["content"]
    opts = {"temperature": 0.1, "num_ctx": llm_config.LLM_CONTEXT_TOKENS, "num_predict": 900}

    def ask(m):
        out = llm_client.chat_text(model, m, precise=True, options=opts, timeout=300)
        return re.sub(r"<think>.*?</think>", "", out or "", flags=re.S).strip()

    text = ask(msgs)
    problems = check_explanation(text, context)
    if problems:
        logger.info("[FileSQL] explanation figures wrong (%d), asking for a fix: %s", len(problems), problems[:5])
        text = ask(msgs + [{"role": "assistant", "content": text},
                           {"role": "user", "content": "A code check of your figures found these mistakes:\n- "
                            + "\n- ".join(problems[:12]) + "\nRewrite the whole explanation with every figure copied "
                            "exactly from the facts (same unit, right month). Drop any point you cannot back with a "
                            "figure from the facts."}])
        problems = check_explanation(text, context)
        if problems:
            logger.info("[FileSQL] explanation still wrong after fix, dropping lines: %s", problems[:5])
            bad = [p.split("'")[1] for p in problems]
            keep = [ln for ln in text.splitlines() if not any(b and b in ln for b in bad)]
            text = "\n".join(keep).strip()
    return text


def overview_context(path: str, file_name: str, sample_rows: int = 15, glossary: dict | None = None) -> str:
    """Text the chat model gets for general / theory questions about a table file (what is it, which
    columns, insights, which brand is doing best and why …). Every number in it is exact."""
    p = profile(path)
    small = p["rows"] <= 150 and len(p["columns"]) <= 40        # tiny file: show every row
    wide = len(p["columns"]) > 40
    limit = p["rows"] if small else (5 if wide else sample_rows)
    con = _connect(path)
    try:
        cols, rows, _ = _run(con, f"SELECT * FROM {TABLE} LIMIT {limit}", limit)
    finally:
        con.close()
    sample = [" | ".join(cols)] + [" | ".join("" if v is None else str(_clean(v))[:30] for v in r) for r in rows]
    facts = _facts_text(key_facts(path))
    return (f"File: {file_name}\nTotal rows: {p['rows']:,} (exact)   Columns: {len(p['columns'])}\n\n"
            f"COLUMNS (type, meaning when known, fill count, range / common values — computed over ALL rows):\n"
            f"{_schema_text(p, glossary, max_values=12 if wide else 40)}\n\nRULES FOR THIS DATA:\n{_domain_notes(p) or '-'}\n\n"
            + (f"EXACT FACTS (computed over ALL {p['rows']:,} rows):\n{facts}\n\n" if facts else "")
            + (f"ALL {len(rows)} ROWS:\n" if small else f"FIRST {len(rows)} ROWS (sample only):\n") + "\n".join(sample))


OVERVIEW_PROMPT = """You are Apex, the AI assistant of RPTech India. The user is asking a general / explanatory
question about a table file in their My Files (what it contains, what the columns mean, insights, trends,
which group does best or worst and why, observations, recommendations, a summary …).
Below is an exact profile of the file and EXACT FACTS computed by code over every row.
- Answer in clear plain language (the user may write in Hindi / Hinglish — reply in the same style).
- For any figure, use ONLY numbers that appear in the profile / EXACT FACTS / COMPUTED ANSWER, copied exactly as
  written. Amounts are given as "1,346.02 Cr", "78.05 Lakh" or "1,00,02,741.26 (= 1.00 Cr)": copy the Cr / Lakh
  form WITH its unit exactly (78.05 Lakh is NOT 78.05 Cr; 1,346.02 Cr is NOT 13.46 Cr). Shares inside FOCUS lines
  ("% of X's total") are about that group only; shares in EXACT FACTS are of the whole file — never mix them. Never add, subtract, divide, average, round or convert
  numbers yourself, never compute a percentage yourself; for combined shares,
  rankings and gaps use only the lines given ("top 2 together", "Ranking", "average per"). Do not invent numbers.
- Month-wise figures and group breakdowns in EXACT FACTS are for the WHOLE file. Never present them as one
  group's figures. Say something about one group's months / brands / categories only from a "FOCUS" line for
  that group; if there is none, do not claim it.
- For the top two of a group use the "no.1 vs no.2" line: call them tied only when it says "practically tied".
- "Why" = what the data shows: which months, branches, categories, customer groups drive the result (from FOCUS
  lines), how concentrated it is, how it compares with others. Never give outside-world reasons the data cannot
  show (brand image, "strong portfolio", "better marketing", "market saturation", seasonality guesses). If the data
  cannot explain something, say "the file does not show why" and name the column / question that would help. Do not claim a group leads in something (quantity, growth …) that no line shows.
- You may interpret and explain: rank groups, compare shares, point out the highest / lowest month, gaps,
  concentration, blanks, and suggest sensible business actions. Label opinions as observations.
- If the user needs a figure that is not in the facts (a specific filter, period or combination), say so in one
  line and give the exact question to ask (for example "Pune branch sales in April 2025") — Apex computes
  those over all rows.
- Do not offer to create or save files. Use short headings, bullets and small markdown tables where useful.

"""


def write_excel(res: dict, out_path: str) -> int:
    if res.get("report") and res.get("source_path"):
        return write_report_excel(res["source_path"], res, out_path)
    from openpyxl import Workbook
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Result")
    ws.append(res["columns"])
    for r in res["rows"]:
        ws.append(list(r))
    ws2 = wb.create_sheet("Query")
    ws2.append(["SQL used"])
    ws2.append([res["sql"]])
    wb.save(out_path)
    return len(res["rows"])
