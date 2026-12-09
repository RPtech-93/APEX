"""SAP blueprint — HANA SQL generation, analytics fast-path."""
import calendar, json, logging, os, re, uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

_IST = ZoneInfo("Asia/Kolkata")
import numpy as np
import requests as _requests
from flask import Blueprint, jsonify, request, session
import extensions as ext
from services.user_service import get_user_where_clause
from services.date_context import resolve_period
from services.formatter import format_rows
from services import llm_client
import llm_config

logger = logging.getLogger("apex")
sap_bp = Blueprint("sap", __name__)

_HANA_HOST     = os.getenv("HANA_HOST", "")
_HANA_PORT     = int(os.getenv("HANA_PORT", "30015"))
_HANA_USER     = os.getenv("HANA_USER", "")
_HANA_PASSWORD = os.getenv("HANA_PASSWORD", "")
_REDIS_EXPIRY  = int(os.getenv("REDIS_EXPIRY", "86400"))

# ── HANA ──────────────────────────────────────────────────────────────────────
def get_hana_connection():
    from hdbcli import dbapi
    return dbapi.connect(address=_HANA_HOST, port=_HANA_PORT, user=_HANA_USER, password=_HANA_PASSWORD)

def run_hana_query(query: str):
    conn = None
    try:
        conn = get_hana_connection()
        cur = conn.cursor()
        cur.execute(query)
        if cur.description:
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        return {"affected_rows": cur.rowcount}
    except Exception as exc:
        return {"error": str(exc)}
    finally:
        if conn: conn.close()

# ── helpers ────────────────────────────────────────────────────────────────────
def _amt():
    return "CASE WHEN VBTYP IN ('N','O') THEN NETVALUE * -1 ELSE NETVALUE END * CASE WHEN CURRENCY='USD' THEN KURRF/100 ELSE 1 END"

def _shift_months(base, delta):
    idx = base.month - 1 + delta
    return datetime(base.year + idx // 12, idx % 12 + 1, 1).date()

def _date_window(ui):
    rng = ssq._date_range(ui)            # "01.10.2026 to 15.10.2026"
    if rng:
        return rng
    lo = (ui or "").lower()
    today = datetime.now(tz=_IST).date()
    if "yesterday" in lo:
        c = (today - timedelta(days=1)).strftime("%Y%m%d"); return c, c, "yesterday"
    if "today" in lo:
        c = today.strftime("%Y%m%d"); return c, c, "today"
    if "last month" in lo or "previous month" in lo:
        ms = _shift_months(today, -1)
        me = datetime(ms.year, ms.month, calendar.monthrange(ms.year, ms.month)[1]).date()
        return ms.strftime("%Y%m%d"), me.strftime("%Y%m%d"), "last month"
    # "last year" / "past year" / "last one year" / "last N years" -- these
    # were previously NOT handled at all, so they fell through to "no date
    # filter", aggregating the ENTIRE table history (this data goes back to
    # 2023) instead of a recent rolling window. Rolling N*12-month window,
    # same style as "last N months" below.
    if any(p in lo for p in ("last year", "past year", "previous year")) or re.search(r"last\s+(one|a)\s+years?", lo):
        ms = _shift_months(today.replace(day=1), -11)
        return ms.strftime("%Y%m%d"), today.strftime("%Y%m%d"), "last year"
    m_year = re.search(r"last\s+(\d+)\s+years?", lo)
    if m_year:
        n = max(1, min(int(m_year.group(1)), 5))
        ms = _shift_months(today.replace(day=1), -(n * 12 - 1))
        return ms.strftime("%Y%m%d"), today.strftime("%Y%m%d"), f"last {n} year{'s' if n > 1 else ''}"
    m = re.search(r"last\s+(\d+)\s+months?", lo)
    if m:
        n = max(1, min(int(m.group(1)), 12))
        ms = _shift_months(today.replace(day=1), -(n-1))
        return ms.strftime("%Y%m%d"), today.strftime("%Y%m%d"), f"last {n} months"
    if "this month" in lo or "current month" in lo:
        ms = today.replace(day=1)
        return ms.strftime("%Y%m%d"), today.strftime("%Y%m%d"), "this month"
    if "this year" in lo or "current year" in lo:
        ms = _shift_months(today.replace(day=1), -11)
        return ms.strftime("%Y%m%d"), today.strftime("%Y%m%d"), "this year"
    r = _resolved_period(ui)
    if r:
        return r["from"].replace("-", ""), r["to"].replace("-", ""), r["label"]
    return None, None, "selected period"


# Periods the patterns above don't cover (Q2, this FY, last 7 days, a month name, a date ...):
# exact dates from services/date_context.resolve_period (server clock, India time) — never the model.
_PERIOD_HINT = re.compile(
    r"\b(q[1-4]|quarter|fy|financial year|this week|last week|previous week|last\s+\d+\s+days?|"
    r"day before yesterday|january|february|march|april|june|july|august|september|october|november|"
    r"december|jan|feb|apr|jun|jul|aug|sep|sept|oct|nov|dec|may\s+20\d{2}|\d{1,2}[./-]\d{1,2}[./-]\d{4})\b",
    re.IGNORECASE)


def _resolved_period(ui):
    if not _PERIOD_HINT.search(ui or ""):
        return None
    r = resolve_period(ui)
    return None if r.get("error") else r


def _dates_label(ds, de):
    """'20261001','20261015' -> '01.10.2026 to 15.10.2026' (shown so the user sees the dates used)."""
    f = lambda d: f"{d[6:8]}.{d[4:6]}.{d[:4]}"
    return f(ds) if ds == de else f"{f(ds)} to {f(de)}"

def _extract_limit(ui, default=5, maximum=25):
    lo = (ui or "").lower()
    if any(p in lo for p in ["highest one","top one","best one","single best","top product","best product"]): return 1
    m = re.search(r"\btop\s+(\d+)\b", lo)
    return max(1, min(int(m.group(1)), maximum)) if m else default

def _safe_sess(key, default=None):
    try: return session.get(key, default)
    except RuntimeError: return default

def _ext_where(email):
    if _safe_sess("user_type") != "authenticated" or not email: return ""
    return get_user_where_clause(email)

def _where_sql(ds, de, ew=""):
    if ds and de: return f" WHERE BILLINGDATE BETWEEN '{ds}' AND '{de}'{ew}"
    if ew: return f" WHERE 1=1{ew}"
    return ""

def _norm(result):
    if isinstance(result, dict):
        if result.get("error"): return result
        if "affected_rows" in result: return []
    return result if isinstance(result, list) else []

def _safe(value):
    if value is None or isinstance(value, (str, int, float, bool)): return value
    if isinstance(value, np.generic): return value.item()
    if isinstance(value, dict): return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)): return [_safe(i) for i in value]
    iso = getattr(value, "isoformat", None)
    if callable(iso):
        try: return iso()
        except: pass
    return str(value)

def _ctx_key():
    # Per user, not per Flask session: chats come through the Next.js proxy with
    # X-User-Email and no Flask session cookie, so a session token was new on every
    # request and follow-ups ("same for last month") never saw the previous query.
    email = _safe_sess("user") or request.headers.get("X-User-Email", "")
    if email:
        return f"apex:last_hana:{email.lower()}"
    token = _safe_sess("apex_hana_context_token")
    if not token:
        token = uuid.uuid4().hex
        try: session["apex_hana_context_token"] = token
        except RuntimeError: pass
    return f"apex:last_hana:{token}"

def _store_last(ui, payload):
    safe = {"user_input": ui, "answer": payload.get("answer"),
            "result": _safe(payload.get("result") or []),
            "sql": payload.get("sql"), "title": payload.get("title"), "period": payload.get("period"),
            "data_source": payload.get("data_source") or "sap_hana"}
    try: ext.redis_client.set(_ctx_key(), json.dumps(safe), ex=_REDIS_EXPIRY)
    except Exception as e: logger.warning("[SAP] cache error: %s", e)

def _get_last():
    try:
        raw = ext.redis_client.get(_ctx_key())
        if not raw: return None
        if isinstance(raw, bytes): raw = raw.decode("utf-8", errors="ignore")
        return json.loads(raw)
    except: return None

from services import sap_sales_query as ssq

def _access():
    """Who is asking and which sales rows they may see — see services/sap_sales_query.resolve_access.
    Cached on the request so one question resolves access once."""
    from flask import g
    if getattr(g, "_sap_access", None) is None:
        email = _safe_sess("user") or request.headers.get("X-User-Email", "")
        g._sap_access = (email, ssq.resolve_access(email, request.headers.get("X-User-Role", ""),
                                                   request.headers.get("X-User-Designation", "")))
    return g._sap_access

def _get_email_where():
    """(email, ' AND (<access filter>)') for the hand-written queries below; '' for full access."""
    email, acc = _access()
    return email, ("" if acc["full"] else f" AND ({acc['where']})")

def _check_brand_access(ui):
    """Refuse plainly when the user has no brands, or names a brand that isn't theirs —
    instead of a silently filtered (empty-looking) answer."""
    from data.master_data import PURCHASING_GROUPS
    _, acc = _access()
    if acc["denied"]:
        return {"answer": acc["denied"], "result": [], "access_denied": True}, 200
    if acc["full"]:
        return None
    named = ssq.mentioned_brands(ui)
    other = [b for b in named if b not in acc["brands"]]
    if other:
        cat = ssq.brand_catalog()
        names = ", ".join(f"{b} ({cat.get(b) or PURCHASING_GROUPS.get(b, b)})" for b in other)
        mine = ", ".join(acc["brands"][:30]) + (" …" if len(acc["brands"]) > 30 else "")
        return {"answer": (f"Brand {names} is not assigned to you — you can only view SAP sales data for your "
                           f"own brand(s): {mine}. Contact an Apex admin if you need access."),
                "result": [], "access_denied": True}, 200
    return None

# ── payloads ───────────────────────────────────────────────────────────────────
def _summary_payload(email, ew):
    from cells import fetch_cells_data
    import hashlib
    cache_key = f"kpi:sap:{email}:{hashlib.md5(ew.encode()).hexdigest()[:10]}" if email else None
    summary = None
    if cache_key:
        cached = ext.redis_client.get(cache_key)
        if cached:
            try:
                _c = json.loads(cached)
                if any(isinstance(v, (int, float)) and v != 0 for v in _c.values()): summary = _c
            except: pass
    if not summary:
        summary = fetch_cells_data(email=email, external_where=ew)
        if cache_key and summary:
            try: ext.redis_client.set(cache_key, json.dumps(summary), ex=_REDIS_EXPIRY)
            except: pass
    rows = [{"Metric": k, "Value (Cr)": v} for k, v in summary.items()]
    def _fmt(v):
        try: return f"₹{float(v):,.2f} Cr"
        except: return str(v)
    parts = [f"{k}: {_fmt(summary[k])}" for k in ["Today's Sales","Yesterday's Sales","QTD","YTD"] if k in summary]
    t, y = resolve_period("today"), resolve_period("yesterday")
    dates = f" (dates used: today = {t['from_ddmmyyyy']}, yesterday = {y['from_ddmmyyyy']})"
    return {"sql":"-- KPI summary","result":rows,
            "answer":"Sales snapshot — " + " · ".join(parts) + dates if parts else "Sales data is ready.",
            "data_source":"sap_hana","title":"Sales Summary"}

def _period_payload(ui, ew):
    ds, de, label = _date_window(ui)
    w = _where_sql(ds, de, ew); a = _amt()
    _reg = "CASE WHEN STATENAME IS NULL OR TRIM(STATENAME)='' THEN 'Unknown' ELSE STATENAME END"
    rows_total = _norm(run_hana_query(f"SELECT ROUND(SUM({a})/10000000,2) AS REVENUE_CR FROM sapabap1.ztab_salesv1{w}"))
    if isinstance(rows_total, dict) and rows_total.get("error"): return rows_total, 500
    rev = float((rows_total[0].get("REVENUE_CR", 0) if rows_total else 0) or 0)
    sql_r = f"SELECT TOP 15 {_reg} AS REGION, ROUND(SUM({a})/10000000,2) AS REVENUE_CR FROM sapabap1.ztab_salesv1{w} GROUP BY {_reg} ORDER BY SUM({a}) DESC"
    rows_r = _norm(run_hana_query(sql_r)) or []
    answer = f"{label.title()} total sales: ₹{rev:,.2f} Cr"
    if ds and de:
        answer += f" (dates used: {_dates_label(ds, de)})"
    if rows_r: answer += f" | Top: {rows_r[0].get('REGION')} ₹{rows_r[0].get('REVENUE_CR',0):,.2f} Cr"
    answer += f" | {len(rows_r)} regions."
    return {"sql":sql_r,"result":rows_r,"answer":answer,"data_source":"sap_hana","title":f"{label.title()} Sales"}, 200

def _ranked_payload(ui, ew, dim_label, dim_expr, limit_override=None):
    ds, de, label = _date_window(ui)
    w = _where_sql(ds, de, ew); a = _amt()
    limit = limit_override or _extract_limit(ui)
    sql = (f"SELECT TOP {limit} {dim_expr} AS {dim_label}, "
           f"ROUND(SUM({a})/10000000,2) AS REVENUE_CR "
           f"FROM sapabap1.ztab_salesv1{w} GROUP BY {dim_expr} ORDER BY SUM({a}) DESC")
    rows = _norm(run_hana_query(sql))
    if isinstance(rows, dict) and rows.get("error"): return rows, 500
    readable = dim_label.lower().replace("_"," ")
    if rows:
        top = rows[0]; tv = top.get("REVENUE_CR", 0)
        answer = f"Top {readable} for {label if ds else 'all time'}"
        total = sum(float(r.get("REVENUE_CR",0) or 0) for r in rows)
        answer += f" | Total: ₹{total:,.2f} Cr | #1: {top.get(dim_label)} ₹{float(tv):,.2f} Cr."
    else:
        answer = f"No {readable} records found" + (f" for {label}." if ds else ".")
    return {"sql":sql,"result":rows,"answer":answer,"data_source":"sap_hana","title":dim_label.replace("_"," ").title()}, 200

def _txn_payload(ui, ew, limit=100):
    ds, de, label = _date_window(ui)
    w = _where_sql(ds, de, ew); a = _amt()
    sql = (f"SELECT TOP {limit} BILLINGDATE, PLANTNAME, STATENAME, "
           "CASE WHEN MAT_GRP_NAME IS NULL OR TRIM(MAT_GRP_NAME)='' THEN MATERIALGROUP ELSE MAT_GRP_NAME END AS PRODUCT_GROUP, "
           f"PARTNERNAME, ROUND(({a})/10000000,2) AS REVENUE_CR "
           f"FROM sapabap1.ztab_salesv1{w} ORDER BY {a} DESC")
    rows = _norm(run_hana_query(sql))
    if isinstance(rows, dict) and rows.get("error"): return rows, 500
    return {"sql":sql,"result":rows,"answer":f"Transactions for {label if ds else 'requested scope'}.","data_source":"sap_hana","title":"Transactions"}, 200

def _transit_payload(ew):
    """Daily plant/state activity for the last 7 days -- scoped by the same
    RBAC brand where-clause as everything else, so a user only ever sees
    transit rows for brand(s) actually assigned to them."""
    a = _amt()
    today = datetime.now(tz=_IST).date()
    s7 = (today - timedelta(days=7)).strftime("%Y%m%d")
    td = today.strftime("%Y%m%d")
    sql = (f"SELECT TOP 50 BILLINGDATE, PLANTNAME, STATENAME, "
           f"ROUND(SUM({a})/10000000,2) AS REVENUE_CR, COUNT(*) AS LINES "
           f"FROM sapabap1.ztab_salesv1 WHERE BILLINGDATE BETWEEN '{s7}' AND '{td}'{ew} "
           f"GROUP BY BILLINGDATE, PLANTNAME, STATENAME ORDER BY BILLINGDATE DESC, REVENUE_CR DESC")
    rows = _norm(run_hana_query(sql))
    if isinstance(rows, dict) and rows.get("error"): return rows, 500
    if rows:
        total = sum(float(r.get("REVENUE_CR", 0) or 0) for r in rows)
        answer = f"Transit activity, last 7 days | Total: ₹{total:,.2f} Cr across {len(rows)} plant/date entries."
    else:
        answer = "No transit records found for the last 7 days."
    return {"sql":sql,"result":rows,"answer":answer,"data_source":"sap_hana","title":"Daily Transit — Last 7 Days"}, 200

# ── fast-path & follow-up ──────────────────────────────────────────────────────
_PROD = "CASE WHEN MAT_GRP_NAME IS NULL OR TRIM(MAT_GRP_NAME)='' THEN MATERIALGROUP ELSE MAT_GRP_NAME END"
_REG  = "CASE WHEN STATENAME IS NULL OR TRIM(STATENAME)='' THEN 'Unknown' ELSE STATENAME END"

def _is_show(ui):
    n = re.sub(r"\s+"," ",(ui or "").strip().lower())
    return n in {"show","show more","show all","show data","show table","display","display table","show it",
                 "show the table","show me the table","show me the data","show full table","full table"}

def _is_summary_req(ui):
    n = re.sub(r"\s+"," ",(ui or "").strip().lower())
    return any(m in n for m in ["summary of this","summarize this","summarise this","give insight of this","explain this table","summary of above"])

def _is_analytics(ui):
    lo = (ui or "").lower()
    if any(p in lo for p in ["sales summary","sales overview","today sales","yesterday sales","ytd","qtd"]): return True
    if any(s in lo for s in ["sales","revenue","turnover"]) and any(t in lo for t in ["today","yesterday","month","quarter","ytd","qtd","last","this","trend","summary","performance"]): return True
    if "product" in lo and any(m in lo for m in ["top","best","highest","leading"]): return True
    if any(m in lo for m in ["region","state","zone"]) and any(m in lo for m in ["top","best","compare","performance"]): return True
    return False

_EXPLAIN = re.compile(r"^\s*(how|why|kaise|kaisa|kyu|kyun|kyon|explain|how come|how did you (get|calculate) (this|that|it)|"
                      r"ye kaise|yeh kaise|kaise aaya|kaha se aaya|where did (this|that|it) come from)\s*[?!.]*\s*$", re.I)


def _is_explain_req(ui):
    return bool(_EXPLAIN.match(ui or ""))


def _explain_last(last):
    """'how?' after an answer: say plainly what was queried — period, brands, rows — from the stored SQL."""
    sql = last.get("sql") or ""
    q = last.get("user_input") or "the previous question"
    parts = [f"For \"{q}\" I queried SAP HANA sales (ZTAB_SALESV1, net billing value in ₹ Cr; credit notes subtracted, USD converted at the invoice rate)."]
    p = last.get("period") or {}
    dates = p.get("dates") or (f"{p.get('from')} to {p.get('to')}" if p.get("from") else "")
    if not dates:
        d = re.findall(r"'(\d{8})'", sql)
        if d:
            f = lambda x: f"{x[6:8]}.{x[4:6]}.{x[:4]}"
            dates = f(min(d)) if min(d) == max(d) else f"{f(min(d))} to {f(max(d))}"
    if dates:
        parts.append(f"Period: {p.get('label') + ' — ' if p.get('label') else ''}{dates}.")
    m = re.search(r"BRANDCODE\s*(?:IN\s*\(([^)]*)\)|=\s*('[^']*'))", sql, re.I)
    if m:
        codes = sorted(set(re.findall(r"'([^']+)'", m.group(1) or m.group(2))))
        parts.append("Brand filter: " + ", ".join(ssq.brand_label(c) for c in codes) + ".")
    else:
        parts.append("Brand filter: none (all brands you can see).")
    n = len(last.get("result") or [])
    parts.append(f"Rows returned: {n}." if n else "No rows matched, so there was nothing to show.")
    return " ".join(parts)


def _follow_up(ui):
    last = _get_last()
    if not last: return None
    email, ew = _get_email_where()
    rows = last.get("result") or []
    lo_last = (last.get("user_input") or "").lower()
    if _is_show(ui):
        if len(rows) > 1:
            r = dict(last); r["answer"] = f"Latest result — {len(rows)} row(s)."; return r, 200
        if any(k in lo_last for k in ["product","material"]): return _ranked_payload(lo_last, ew, "PRODUCT_GROUP", _PROD, 10)
        if any(k in lo_last for k in ["region","state","zone"]): return _ranked_payload(lo_last, ew, "REGION", _REG, 10)
        if any(k in lo_last for k in ["sales","revenue","month","today","yesterday"]): return _txn_payload(lo_last, ew)
        r = dict(last); r["answer"] = "Latest SAP HANA result."; return r, 200
    if _is_explain_req(ui):
        r = dict(last); r["answer"] = _explain_last(last); r["explain"] = True; return r, 200
    if _is_summary_req(ui):
        r = dict(last); r["answer"] = _summarize(rows, last.get("title"))
        r["title"] = f"Summary — {last.get('title') or 'Latest'}"; return r, 200
    return None

_DIMENSION_WORDS = re.compile(
    r"\b(brand|pgr|product|material|sku|part|model|category|mgr|group|region|state|zone|branch|plant|city|"
    r"partner|vendor|customer|dealer|party|employee|salesperson|executive|top|best|bottom|lowest|highest|"
    r"wise|by|per|each|compare|vs|versus|growth|trend|invoice|bill|credit|return|cancel|debit|quantity|qty|"
    r"units|count|how many|average|avg|company|channel|tax|gst|po|order)\b", re.I)

_PLAIN_WORDS = re.compile(
    r"\b(sales|sale|revenue|turnover|total|overall|net|gross|company|our|rp|tech|rashi|what|whats|what's|is|was|"
    r"are|the|of|for|in|on|me|show|give|tell|get|please|pls|kindly|how|much|did|we|do|ki|ka|ke|kitni|kitna|"
    r"kya|hai|h|thi|tha|batao|bata|dikhao|do|hui|hua|kar|karo|till|until|upto|up|to|from|date|so|far|"
    r"today|yesterday|day|before|this|last|previous|current|past|week|month|year|quarter|q[1-4]|fy|ytd|qtd|mtd|"
    r"since|between|and|jan\w*|feb\w*|mar\w*|apr\w*|may|jun\w*|jul\w*|aug\w*|sep\w*|oct\w*|nov\w*|"
    r"dec\w*|20\d\d|\d{1,2}(st|nd|rd|th)?|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|all|time|ever|financial|amount|value|figure|number)\b")

def _unknown_words(lo):
    """Words left after removing the plain 'total sales <period>' vocabulary — e.g. an
    unrecognised brand ('viewsonic sales') — so such a question goes to the full engine
    instead of the company-total shortcut."""
    rest = _PLAIN_WORDS.sub(" ", re.sub(r"[^a-z0-9./'-]+", " ", lo))
    return [w for w in rest.split() if len(w) > 1 and not re.fullmatch(r"[\W\d]+", w)]

def _fast_path(ui):
    lo = (ui or "").lower()
    email, ew = _get_email_where()
    if "transit" in lo:
        return _transit_payload(ew)
    if any(k in lo for k in ["sales summary","sales overview","snapshot","kpi"]) or \
            re.fullmatch(r"\s*(today'?s?|yesterday'?s?|ytd|qtd)\s+(sales|revenue)\s*\??\s*", lo) or \
            re.fullmatch(r"\s*(sales|revenue)\s+(today|yesterday|ytd|qtd)\s*\??\s*", lo):
        return _summary_payload(email, ew), 200
    # "sales last month" / "total revenue in Q2" with no breakdown asked -> one fixed total query
    if any(k in lo for k in ["sales","revenue","turnover"]) and not _DIMENSION_WORDS.search(lo) \
            and not ssq.mentioned_brands(ui) and not _unknown_words(lo):
        ds, de, _ = _date_window(ui)
        if ds:
            return _period_payload(ui, ew)
    return None

def _summarize(rows, title=None):
    if not isinstance(rows, list) or not rows: return "No previous result available."
    first = rows[0] if isinstance(rows[0], dict) else None
    if not first: return f"Result has {len(rows)} row(s)."
    cols = list(first.keys())
    def is_num(v):
        try: float(v); return True
        except: return False
    num_cols = [c for c in cols if any(is_num(r.get(c)) for r in rows)]
    txt_cols = [c for c in cols if c not in num_cols]
    parts = [f"{len(rows)} rows"]
    if num_cols:
        pc = num_cols[0]; nums = [float(r.get(pc)) for r in rows if is_num(r.get(pc))]
        if nums:
            parts.append(f"{pc}: {min(nums):,.2f}–{max(nums):,.2f}")
            if txt_cols:
                best = max([r for r in rows if is_num(r.get(pc))], key=lambda r: float(r.get(pc, 0)))
                parts.append(f"top: {best.get(txt_cols[0])} @ {float(best.get(pc,0)):,.2f}")
    if title: parts.append(title)
    return " | ".join(parts) + "."

# ── AI-generated SQL (any other question) ─────────────────────────────────────
# The model writes the SELECT; services/sap_sales_query checks it, forces the access
# filter onto the table, runs it read-only and lets the model fix HANA errors.
def _ai_dynamic_payload(ui, ew=None):
    _, acc = _access()
    res = ssq.run_question(ui, acc, previous=_get_last())
    p = res["period"]
    scope = "all brands" if acc["full"] else "your brands: " + ", ".join(acc["brands"][:20]) + \
        (" …" if len(acc["brands"]) > 20 else "")
    if not res["ok"]:
        return {"error": res["error"], "answer": res["error"], "result": [], "sql": res.get("sql"),
                "data_source": "sap_hana_ai", "title": "SAP query"}, 502
    rows = res["rows"]
    named = res.get("brands") or []
    answer = (f"{len(rows)} row(s) from SAP for: {ui} | period used: {p['label']} ({p['dates']})"
              + (" | brand: " + ", ".join(ssq.brand_label(b) for b in named) if named else "")
              + (" — no period was named, so the current financial year to date was used" if p["defaulted"] else "")
              + f" | data scope: {scope}")
    if len(rows) >= ssq.ROW_LIMIT:
        answer += f" | only the first {ssq.ROW_LIMIT} rows were fetched"
    return {"sql": res["sql"], "result": rows, "answer": answer, "data_source": "sap_hana_ai",
            "title": "SAP query", "period": p}, 200

# ── main flow ──────────────────────────────────────────────────────────────────
def execute_hana_query_flow(ui: str):
    if not ui: return {"error": "Missing input"}, 400
    ui = ssq.english_periods(ui.strip())
    greetings = {"hi","hello","hey","hola","namaste","good morning","good afternoon","good evening"}
    if ui.lower().strip(" !?.") in greetings or re.search(
            r"who are you|what can you do|what (all )?(data|can i ask)|kya kya|which data|help me with sap|sap help",
            ui.lower()):
        _, acc = _access()
        scope = ("You can see all brands." if acc["full"] else
                 acc["denied"] or ("Your brands: " + ", ".join(acc["brands"]) + "."))
        return {"answer": ssq.CAPABILITIES + "\n" + scope, "result": [], "capabilities": True}, 200

    # If they're explicitly asking about a brand that isn't assigned to them,
    # say so plainly -- don't let it silently fall through to an empty/no-data
    # answer via the RBAC BRANDCODE filter in _get_email_where.
    denied = _check_brand_access(ui)
    if denied:
        return denied

    # Customer outstanding / overdue: separate SAP table (open items), answered in code.
    from services import sap_receivables
    if sap_receivables.is_receivables_query(ui):
        _, acc = _access()
        return sap_receivables.answer(ui, acc), 200

    fu = _follow_up(ui)
    if fu:
        payload, code = fu
        if code < 400 and not payload.get("explain"): _store_last(ui, payload)
        return payload, code
    fast = _fast_path(ui)
    if fast:
        payload, code = fast
        if code < 400: _store_last(ui, payload)
        return fast

    # Anything else: the model writes the SQL, code enforces access + read-only (sap_sales_query).
    payload, code = _ai_dynamic_payload(ui)
    if code < 400: _store_last(ui, payload)
    return payload, code

@sap_bp.route("/sales/cells", methods=["GET"])
def sales_cells():
    """Dashboard KPI tiles. Who may open the dashboard, and whether they see every brand or only their
    assigned ones, is set per user in Admin → Access (services/page_access.py) — not by the SAP chat's
    brand rule. "Assigned brands only" reuses that rule (sap_sales_query.resolve_access)."""
    empty = {"Today's Sales": None, "Yesterday's Sales": None, "YTD": None, "QTD": None}
    try:
        from cells import fetch_cells_data
        from services import page_access
        email, acc = _access()
        mode = page_access.for_email(email)["sales"]
        if mode is None:
            return jsonify({**empty, "access_denied": True,
                            "message": "You don't have access to Sales Intelligence. Ask an Apex admin to give it to you (Admin → All Users → Access)."}), 403
        if mode == "all":
            return jsonify(fetch_cells_data(email=email, external_where=""))
        if acc["denied"]:
            return jsonify({**empty, "access_denied": True,
                            "message": "You have Sales Intelligence for your assigned brands, but no brand is assigned to you yet. Ask an Apex admin to assign your brand(s)."}), 403
        return jsonify(fetch_cells_data(email=email, external_where="" if acc["full"] else f" AND ({acc['where']})"))
    except Exception as e:
        logger.warning("[cells] HANA unavailable: %s", e)
        return jsonify(empty), 200
