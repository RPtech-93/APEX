"""SAP sales Q&A engine: who may see what, and question -> safe HANA SQL -> rows.

Two jobs, kept apart on purpose:

1. ACCESS (resolve_access) — decided only by code, never by the model.
   * admin / manager / MD / developer / tester, or a senior designation -> every brand.
   * everyone else -> only their brands:
       - brands an admin assigned in Apex (rbac.db user_brands), else
       - the PGR (brand) list from the RP Tech MIS API for their e-mail
         (services/user_service.get_user_company_data, which also gives MGR /
         category / company / plant limits — those are applied too).
   * no brands from either source -> no SAP sales data at all (fail closed).

2. QUERY (run_question) — the model only writes the SELECT. Code then:
   * checks it is one read-only SELECT on SAPABAP1.ZTAB_SALESV1 and nothing else,
   * replaces every reference to that table with
       (SELECT * FROM SAPABAP1.ZTAB_SALESV1 WHERE MANDT='900' AND <access filter>)
     so the brand limit applies to every sub-query, whatever the model wrote,
   * runs it in a READ ONLY transaction (services/hana_readonly),
   * on a HANA error, shows the model the error once and runs the fixed SQL.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date

import extensions as ext
import llm_config
from services import hana_readonly, llm_client
from services.date_context import now as _now, resolve_period

logger = logging.getLogger("apex")

TABLE = "SAPABAP1.ZTAB_SALESV1"
ROW_LIMIT = 500            # rows fetched for one answer (the model sees up to 60 of them)

FULL_ACCESS_ROLES = {"admin", "manager", "MD", "developer", "tester"}
FULL_ACCESS_DESIGNATIONS = {
    "director", "managing director", "md", "ceo", "coo", "cto", "cfo",
    "vice president", "vp", "president", "general manager", "gm",
    "national head", "national manager", "head", "senior vice president",
    "svp", "evp", "executive vice president", "chairman",
}

REVENUE = ("CASE WHEN VBTYP IN ('N','O') THEN NETVALUE * -1 ELSE NETVALUE END "
           "* CASE WHEN CURRENCY='USD' THEN KURRF/100 ELSE 1 END")
NET_QTY = "CASE WHEN VBTYP IN ('N','O') THEN BILLINGQUANTITY * -1 ELSE BILLINGQUANTITY END"


# ═══════════════════════════════ ACCESS ═══════════════════════════════════════
def _sql_list(values) -> str:
    return ",".join("'" + str(v).replace("'", "''") + "'" for v in values)


def _mis_scope(email: str) -> dict:
    """PGR / MGR / company / plant limits from the MIS API, cached per user.
    The API is often unreachable from the DGX, so a failure is cached for 10 min
    instead of making every question wait for its timeouts."""
    key = f"sapscope:{email}"
    try:
        raw = ext.redis_client.get(key)
        if raw:
            return json.loads(raw)
        legacy = ext.redis_client.get(email)        # written at Flask login by user_service
        if legacy:
            data = json.loads(legacy)
            ext.redis_client.set(key, json.dumps(data), ex=3600)
            return data
    except Exception:
        pass
    data = {}
    try:
        from services.user_service import get_jwt_token, get_user_company_data
        data = get_user_company_data(email, jwt_token=get_jwt_token(email)) or {}
    except Exception as exc:
        logger.warning("[SAP access] MIS API failed for %s: %s", email, exc)
    try:
        ext.redis_client.set(key, json.dumps(data), ex=3600 if data.get("BRANDCODE") else 600)
    except Exception:
        pass
    return data


def resolve_access(email: str, role: str = "", designation: str = "") -> dict:
    """{'full', 'brands', 'where', 'source', 'denied'} — 'where' is a boolean SQL
    condition on the sales table ('1=1' for full access)."""
    designation = (designation or "").strip().lower()
    if not email:
        return {"full": False, "brands": [], "where": "1=0", "source": "none",
                "denied": "Could not verify who you are. Please sign out and sign in again."}
    if role in FULL_ACCESS_ROLES or any(d in designation for d in FULL_ACCESS_DESIGNATIONS):
        return {"full": True, "brands": [], "where": "1=1", "source": "role", "denied": None}

    import services.rbac_service as rbac
    brands = [b for b in rbac.get_user_brands_by_email(email) if b]
    source = "apex"
    mis = _mis_scope(email)
    if not brands:
        brands = [b for b in (mis.get("BRANDCODE") or []) if b]
        source = "mis"
    if not brands:
        return {"full": False, "brands": [], "where": "1=0", "source": "none",
                "denied": ("No brand is assigned to you yet, so SAP sales data can't be shown. "
                           "Ask an Apex admin to assign your brand(s) (Admin → Users → Brands).")}

    conds = [f"BRANDCODE IN ({_sql_list(sorted(set(brands)))})"]
    for col in ("COMPANY_CODE", "PLANT", "MAT_GRP_NAME", "MATERIALGROUP"):   # MGR / category limits
        vals = [v for v in (mis.get(col) or []) if v and str(v).strip()]
        if col == "PLANT" and "2000" in vals:       # CO (Vasai) users see every plant
            continue
        if vals:
            conds.append(f"{col} IN ({_sql_list(sorted(set(vals)))})")
    return {"full": False, "brands": sorted(set(brands)), "where": " AND ".join(conds),
            "source": source, "denied": None}


# ═══════════════════════════════ BRANDS ═══════════════════════════════════════
_CODE_STOP = {"TOP", "CAN", "OUR", "WIN", "PRO", "OTH", "EST", "SUP", "LOG", "NEO", "MOU", "HOL",
              "NUM", "ALL", "AT", "IT", "MSI", "IZI", "REA", "SER", "TMS", "CF", "ANY", "DEC", "PCD"}
_NAME_STOP = {"OTHER", "PROMO ITEMS", "GST", "DSC", "ADC", "TEST", "OUR", "TOP"}
# Generic first words that must not stand for a brand on their own ("digital", "american" …).
_WORD_STOP = {"DIGITAL", "AMERICAN", "TRADING", "GLOBAL", "SMART", "MICRO", "NETWORKS", "SOFTWARE",
              "WIND", "OPEN", "SUPER", "VIEW", "WESTERN", "DELL", "LENOVO", "HONEYWELL", "FLUKE"}
# Names that are just the code are matched in lower case only for these real brand names
# ('hp', 'jbl'); others ('dec', 'any', 'fit', 'log', 'int') are ordinary words in a question.
_LOWER_CODE_OK = {"HP", "LG", "JBL", "AMD", "AOC", "APC", "MSI", "IZI", "ECS", "J5", "TT"}
# Spoken names that differ from both lists.
_EXTRA_ALIASES = {"KINGSTON": "KIN", "WD": "WDC", "SAMSUNG MOBILE": "SS", "SUPERMICRO": "SMC",
                  "SUPER MICRO": "SMC", "MICROSTAR": "MSI", "SCHNEIDER APC": "APC", "TPLINK": "TPL",
                  "VIEWSONIC": "VS", "ASUS NETWORKING": "ANT", "MICROSOFT": "TMS", "ESET": "EST"}


def _norm(name: str) -> str:
    """'TP-Link' / 'tp link' / 'TPLINK' -> 'TPLINK'."""
    return re.sub(r"[^A-Z0-9]", "", (name or "").upper())


def brand_catalog() -> dict[str, str]:
    """{BRANDCODE: BRANDNAME} from the sales table (cached 12 h), merged with master_data."""
    from data.master_data import PURCHASING_GROUPS
    cat = {c: n for c, n in PURCHASING_GROUPS.items()}
    try:
        raw = ext.redis_client.get("sap:brand_catalog")
        if raw:
            cat.update(json.loads(raw))
            return cat
        with hana_readonly.session() as q:
            rows = q(f"SELECT BRANDCODE, MAX(BRANDNAME) AS BRANDNAME FROM {TABLE} "
                     "WHERE MANDT='900' AND BILLINGDATE >= '20240401' GROUP BY BRANDCODE")
        live = {r["BRANDCODE"]: (r["BRANDNAME"] or r["BRANDCODE"]) for r in rows if r.get("BRANDCODE")}
        ext.redis_client.set("sap:brand_catalog", json.dumps(live), ex=43200)
        cat.update(live)
    except Exception as exc:
        logger.warning("[SAP] brand catalog fallback to master data: %s", exc)
    return cat


def brand_label(code: str) -> str:
    """'LEN' -> 'LENOVO (LEN)'."""
    name = (brand_catalog().get(code) or code).strip()
    return code if _norm(name) == _norm(code) else f"{name} ({code})"


def _alias_index() -> dict[str, set]:
    """{normalised name: {codes}} from the master list (data/master_data.py), the SAP
    BRANDNAME values and _EXTRA_ALIASES; plus distinctive first words ('ASUS NETWORKING' -> 'ASUS')."""
    from data.master_data import PURCHASING_GROUPS
    full: dict[str, set] = {}
    for src in (PURCHASING_GROUPS, brand_catalog()):
        for code, name in src.items():
            n = re.sub(r"\s*\(.*?\)\s*", " ", (name or "")).strip().upper()   # 'Micro-Star International (MSI)'
            for cand in {n, (name or "").strip().upper()}:
                if not cand or cand in _NAME_STOP or not _norm(cand):
                    continue
                if _norm(cand) == _norm(code) and code not in _LOWER_CODE_OK:
                    continue                      # code-only name: matched via the capitals rule
                full.setdefault(_norm(cand), set()).add(code)
    for name, code in _EXTRA_ALIASES.items():
        full.setdefault(_norm(name), set()).add(code)
    idx = dict(full)
    for src in (PURCHASING_GROUPS, brand_catalog()):
        for code, name in src.items():
            words = re.findall(r"[A-Z0-9]+", (name or "").upper())
            if len(words) > 1 and len(words[0]) >= 4 and words[0] not in _WORD_STOP and words[0] not in full:
                idx.setdefault(words[0], set()).add(code)
    return idx


def mentioned_brands(text: str) -> list[str]:
    """Brand codes named in the question: a brand name in any case and spelling
    ('samsung', 'tp-link', 'tplink', 'view sonic'), or a code written in capitals ('SS', 'TPL').
    Longest names win, so 'western digital' is WDC only."""
    text = text or ""
    cat = brand_catalog()
    found = set()
    for tok in re.findall(r"\b[A-Z0-9]{2,3}\b", text):
        if tok in cat and tok not in _CODE_STOP:
            found.add(tok)
    idx = _alias_index()
    words = re.findall(r"[a-z0-9]+", text.lower())
    used = [False] * len(words)
    for span in (4, 3, 2, 1):
        for i in range(len(words) - span + 1):
            if any(used[i:i + span]):
                continue
            key = "".join(words[i:i + span]).upper()
            codes = idx.get(key)
            if not codes:
                continue
            if len(key) < 3 and key not in cat and key not in _EXTRA_ALIASES:          # 2-char names only when they are the code too (HP, LG)
                continue
            if span == 1 and key in cat and key in _CODE_STOP and key not in _LOWER_CODE_OK:
                continue                                  # lowercase 'top', 'can', 'our' are words, not brands
            found.update(codes)
            for j in range(i, i + span):
                used[j] = True
    for i, w in enumerate(words):                         # typos: 'nvdia' -> NVIDIA, 'lenvo' -> LENOVO
        if not used[i]:
            found.update(_typo_brand(w, idx))
    return sorted(found)


# Ordinary words that are one letter away from a brand name — never treat them as typos.
_TYPO_STOP = {"sales", "total", "month", "today", "brand", "brands", "where", "which", "there", "their",
              "share", "store", "stock", "order", "orders", "price", "value", "group", "state", "zone",
              "india", "since", "until", "after", "about", "above", "below", "daily", "weekly"}


def _edit1(a: str, b: str) -> bool:
    """True when a and b differ by one insert/delete/substitute/adjacent swap."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        d = [i for i in range(len(a)) if a[i] != b[i]]
        return len(d) == 1 or (len(d) == 2 and d[1] == d[0] + 1 and a[d[0]] == b[d[1]] and a[d[1]] == b[d[0]])
    if len(a) > len(b):
        a, b = b, a
    return any(b[:i] + b[i + 1:] == a for i in range(len(b)))


_ENGLISH: set | None = None


def _english_words() -> set:
    """Real English words ('complex', 'mouse', 'tests') are never brand typos."""
    global _ENGLISH
    if _ENGLISH is None:
        _ENGLISH = set()
        for path in ("/usr/share/dict/american-english", "/usr/share/dict/british-english"):
            try:
                with open(path, encoding="utf-8", errors="ignore") as f:
                    _ENGLISH |= {w.strip().lower() for w in f if w.strip()}
            except OSError:
                pass
    return _ENGLISH


def _typo_brand(word: str, idx: dict) -> set:
    """Codes of the single brand name one edit away from `word` (5+ letters); none if ambiguous."""
    if len(word) < 5 or word.isdigit() or word in _TYPO_STOP or word in _english_words():
        return set()
    w = word.upper()
    hits = [codes for key, codes in idx.items() if len(key) >= 5 and key[0] == w[0] and _edit1(w, key)]
    if not hits or any(h != hits[0] for h in hits):
        return set()
    return set(hits[0])


# ═══════════════════════════════ PERIOD ═══════════════════════════════════════
_PERIOD_WORDS = re.compile(
    r"\b(today|yesterday|this|last|previous|current|past|week|month|year|quarter|q[1-4]|fy|ytd|qtd|mtd|"
    r"since|till|until|between|from|jan\w*|feb\w*|mar\w*|apr\w*|may|jun\w*|jul\w*|aug\w*|sep\w*|oct\w*|"
    r"nov\w*|dec\w*|20\d\d|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|all time|overall|ever)\b", re.I)


_HINGLISH_PERIODS = [
    (r"\b(pichhle|pichle|pichla|pichli|piche|last)\s+(mahine|mahina|month)\b", "last month"),
    (r"\b(is|iss|ye|yeh|current)\s+(mahine|mahina)\b", "this month"),
    (r"\b(pichhle|pichle|pichla|pichli)\s+(hafte|hafta|week)\b", "last week"),
    (r"\b(is|iss|ye|yeh)\s+(hafte|hafta)\b", "this week"),
    (r"\b(pichhle|pichle|pichla|pichli)\s+(saal|sal|varsh)\b", "last year"),
    (r"\b(is|iss|ye|yeh)\s+(saal|sal)\b", "this year"),
    (r"\b(aaj|aj)\b", "today"),
    (r"\b(kal)\b", "yesterday"),          # in a sales question "kal" means yesterday
    (r"\bparso\b", "day before yesterday"),
]


_MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep",
                                             "oct", "nov", "dec"])}
_DAY_MONTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
                        r"(?:,?\s+(20\d{2}))?\b", re.I)


def _day_month_to_date(m):
    d, mon, y = int(m.group(1)), _MONTHS[m.group(2).lower()], m.group(3)
    today = _now().date()
    if y:
        year = int(y)
    else:                                   # no year: the latest such date not in the future
        year = today.year if (mon, d) <= (today.month, today.day) else today.year - 1
    try:
        return date(year, mon, d).strftime("%d.%m.%Y")
    except ValueError:
        return m.group(0)


def english_periods(ui: str) -> str:
    """'pichle mahine ka sales' -> 'last month ka sales', '15 Oct' -> '15.10.2026', so the
    date resolver understands it."""
    out = ui or ""
    for pat, rep in _HINGLISH_PERIODS:
        out = re.sub(pat, rep, out, flags=re.I)
    return _DAY_MONTH.sub(_day_month_to_date, out)


_DOC_NUMBER = re.compile(r"\b(?=[A-Z0-9/-]*\d{6})[A-Z0-9][A-Z0-9/-]{5,}\b", re.I)
_COMPARE_SPLIT = re.compile(r"\b(?:vs\.?|versus|compared (?:to|with)|compare(?:d)? with|against)\b", re.I)


_DATE_TOKEN = re.compile(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{1,2}(?:st|nd|rd|th)?\s+[a-z]{3,9}(?:\s+\d{4})?", re.I)


def _date_range(text):
    """'between 1.10.2026 and 15.10.2026' / '1 Oct to 15 Oct' -> (from, to, label)."""
    dates = _DATE_TOKEN.findall(text or "")
    if len(dates) != 2:
        return None
    a, b = resolve_period(dates[0]), resolve_period(dates[1])
    if a.get("error") or b.get("error"):
        return None
    fa, tb = a["from"].replace("-", ""), b["to"].replace("-", "")
    if fa > tb:
        return None
    return fa, tb, f"{a['from_ddmmyyyy']} to {b['to_ddmmyyyy']}"


def _one_period(text):
    rng = _date_range(text)
    if rng:
        return rng
    if _PERIOD_WORDS.search(text or ""):
        r = resolve_period(text)
        if not r.get("error"):
            return r["from"].replace("-", ""), r["to"].replace("-", ""), r["label"]
    return None


def has_document_number(ui: str) -> bool:
    """Invoice / order / PO / part number in the question (6+ digits in one token)."""
    return bool(_DOC_NUMBER.search(ui or ""))


def question_period(ui: str) -> tuple[str, str, str, bool]:
    """(from YYYYMMDD, to YYYYMMDD, label, defaulted). Dates always come from the
    server clock; when the question names no period, the current FY to date
    (or all data when it looks up one invoice / order / PO number)."""
    today = _now().date().strftime("%Y%m%d")
    if re.search(r"\b(all time|since start|ever|lifetime)\b", ui or "", re.I):
        return "20230401", today, "all data (since 01.04.2023)", False
    sides = compare_periods(ui)
    if sides:
        return sides[0][0], sides[0][1], sides[0][2], False
    p = _one_period(ui)
    if p:
        return p[0], p[1], p[2], False
    if has_document_number(ui):
        return "20230401", today, "all data (since 01.04.2023)", False
    r = resolve_period("this financial year")
    return r["from"].replace("-", ""), r["to"].replace("-", ""), r["label"], True


def compare_periods(ui: str) -> list:
    """'this FY vs last FY' -> [(this FY), (last FY)], each side resolved on its own
    (the resolver alone would pick just one of them). [] when not a 2-period comparison."""
    parts = _COMPARE_SPLIT.split(ui or "")
    if len(parts) != 2:
        return []
    found = [_one_period(x) for x in parts]
    if not all(found) or found[0] == found[1]:
        return []
    return found


def fmt_dates(ds: str, de: str) -> str:
    f = lambda d: f"{d[6:8]}.{d[4:6]}.{d[:4]}"
    return f(ds) if ds == de else f"{f(ds)} to {f(de)}"


# ═══════════════════════════════ PROMPT ═══════════════════════════════════════
SCHEMA = f"""Table SAPABAP1.ZTAB_SALESV1 — SAP billing (sales invoice) LINE ITEMS of RP Tech India. One row = one
invoice item. It is the ONLY table you may use. All columns are NVARCHAR unless marked DECIMAL.
  BILLINGDOCUMENT  invoice / billing document number (one invoice has many ITEM rows)
  ITEM             line number inside the invoice
  BILLINGDATE      invoice date 'YYYYMMDD' (string). Use it for every period filter.
  CREATEDON        created date 'YYYYMMDD';  POSTINGTIME 'HHMMSS'
  VBTYP            document category: 'M' invoice, 'N' invoice cancellation, 'O' credit note / sales return,
                   'P' debit note, 'S' credit-note cancellation
  DOCUMENTTYPE     'ZRIN' invoice, 'ZRC1'/'ZRC2' credit note, 'ZRRE' sales return, 'ZRRW' return,
                   'ZRS1'/'ZRS4' invoice cancellation, 'ZRS2'/'ZRS3' credit-note cancellation, 'ZRDM' debit note
  SALESDOCNO       sales order number;  PONUMBER customer's PO reference
  COMPANY_CODE     'RPPL' (RP Tech / Rashi Peripherals), 'STPL', 'PVPL', 'RSPT', 'RSPL', 'RPP1', 'RSPE', 'PVLL'
  DISTRIBUTION_CHANNEL 'ZC', 'ZO', 'ZE' (codes only);  DIVISION always 'ZR';  CGRP customer group code
  PLANT            4-digit plant code;  PLANTNAME / BRANCHNAME branch name, e.g. 'RPPL Pune' (use LIKE '%Pune%')
  REGION           2-digit GST state code;  STATENAME state name, e.g. 'Maharashtra' (may be empty -> 'Unknown')
  PARTNERCODE / PARTNERNAME  customer (dealer / partner) code and name
  BRANDCODE        brand = purchasing group (PGR), 2-3 chars, e.g. 'HP','LEN','ASN','SS','TPL','JBL'
  BRANDNAME        brand name, e.g. 'HP','LENOVO','ASUS','SAMSUNG','TP-Link'
  MATERIALNO       product part number / SKU
  MATERIALGROUP    material group code (MGR), e.g. 'NB','MOB','HST'
  MAT_GRP_NAME     product category, e.g. 'PCD','LIFESTYLE','MOBILE','ENTERPRISE','NETWORKING','COMPONENTS'
  EMPLOYEECODE     sales employee code (no names in this table)
  CURRENCY         'INR' or 'USD';  KURRF DECIMAL exchange rate
  NETVALUE DECIMAL net amount before tax;  TAXAMOUNT DECIMAL GST;  INVOICEAMT DECIMAL amount incl. tax
  BILLINGQUANTITY DECIMAL quantity in units

FIXED FORMULAS (copy exactly):
  sales / revenue (net of returns & cancellations, in INR):  {REVENUE}
  net quantity (returns & cancellations subtracted):          {NET_QTY}
  invoices count:  COUNT(DISTINCT BILLINGDOCUMENT)   (never COUNT(*) for invoices)
  month bucket:    SUBSTRING(BILLINGDATE,1,6) AS YYYYMM
"""

EXAMPLES = f"""Examples (period values here are placeholders — always use the period given below):
Q: brand wise sales
SELECT BRANDCODE, MAX(BRANDNAME) AS BRANDNAME, ROUND(SUM({REVENUE})/10000000,2) AS SALES_CR FROM SAPABAP1.ZTAB_SALESV1 WHERE BILLINGDATE BETWEEN '<from>' AND '<to>' GROUP BY BRANDCODE ORDER BY SALES_CR DESC
Q: top 10 customers for HP
SELECT TOP 10 PARTNERCODE, MAX(PARTNERNAME) AS PARTNERNAME, ROUND(SUM({REVENUE})/10000000,2) AS SALES_CR, COUNT(DISTINCT BILLINGDOCUMENT) AS INVOICES FROM SAPABAP1.ZTAB_SALESV1 WHERE BILLINGDATE BETWEEN '<from>' AND '<to>' AND BRANDCODE IN ('HP') GROUP BY PARTNERCODE ORDER BY SALES_CR DESC
Q: top 5 SKUs by quantity
SELECT TOP 5 MATERIALNO, MAX(BRANDNAME) AS BRANDNAME, SUM({NET_QTY}) AS NET_QTY, ROUND(SUM({REVENUE})/100000,2) AS SALES_LAKH FROM SAPABAP1.ZTAB_SALESV1 WHERE BILLINGDATE BETWEEN '<from>' AND '<to>' GROUP BY MATERIALNO ORDER BY NET_QTY DESC
Q: month wise sales trend
SELECT SUBSTRING(BILLINGDATE,1,6) AS YYYYMM, ROUND(SUM({REVENUE})/10000000,2) AS SALES_CR FROM SAPABAP1.ZTAB_SALESV1 WHERE BILLINGDATE BETWEEN '<from>' AND '<to>' GROUP BY SUBSTRING(BILLINGDATE,1,6) ORDER BY YYYYMM
Q: credit notes and returns
SELECT DOCUMENTTYPE, COUNT(DISTINCT BILLINGDOCUMENT) AS DOCUMENTS, ROUND(SUM(NETVALUE)/100000,2) AS VALUE_LAKH FROM SAPABAP1.ZTAB_SALESV1 WHERE BILLINGDATE BETWEEN '<from>' AND '<to>' AND VBTYP = 'O' GROUP BY DOCUMENTTYPE ORDER BY VALUE_LAKH DESC
Q: invoices of customer redington
SELECT TOP 100 BILLINGDATE, BILLINGDOCUMENT, PARTNERNAME, BRANDNAME, MATERIALNO, {NET_QTY} AS QTY, ROUND({REVENUE},2) AS NET_VALUE_INR, INVOICEAMT, PLANTNAME FROM SAPABAP1.ZTAB_SALESV1 WHERE BILLINGDATE BETWEEN '<from>' AND '<to>' AND UPPER(PARTNERNAME) LIKE '%REDINGTON%' ORDER BY BILLINGDATE DESC, BILLINGDOCUMENT
Q: lenovo vs dell last month
SELECT BRANDCODE, MAX(BRANDNAME) AS BRANDNAME, ROUND(SUM({REVENUE})/10000000,2) AS SALES_CR, SUM({NET_QTY}) AS NET_QTY FROM SAPABAP1.ZTAB_SALESV1 WHERE BILLINGDATE BETWEEN '<from>' AND '<to>' AND BRANDCODE IN ('LEN','DEL') GROUP BY BRANDCODE ORDER BY SALES_CR DESC
Q: compare this month vs last month by category
SELECT CASE WHEN MAT_GRP_NAME IS NULL OR TRIM(MAT_GRP_NAME)='' THEN MATERIALGROUP ELSE MAT_GRP_NAME END AS CATEGORY, ROUND(SUM(CASE WHEN BILLINGDATE BETWEEN '<p1 from>' AND '<p1 to>' THEN {REVENUE} ELSE 0 END)/10000000,2) AS PERIOD1_CR, ROUND(SUM(CASE WHEN BILLINGDATE BETWEEN '<p2 from>' AND '<p2 to>' THEN {REVENUE} ELSE 0 END)/10000000,2) AS PERIOD2_CR FROM SAPABAP1.ZTAB_SALESV1 WHERE BILLINGDATE BETWEEN '<p2 from>' AND '<p1 to>' GROUP BY CASE WHEN MAT_GRP_NAME IS NULL OR TRIM(MAT_GRP_NAME)='' THEN MATERIALGROUP ELSE MAT_GRP_NAME END ORDER BY PERIOD1_CR DESC
"""

RULES = """Rules:
- Output ONE HANA SQL SELECT (or WITH ... SELECT) and nothing else: no markdown, no explanation, no semicolon.
- Use only SAPABAP1.ZTAB_SALESV1. Never another table, view, schema or system table.
- Do NOT add any brand / access filter of your own — access control is added by the system. Filter on
  BRANDCODE only when the question names a brand (the codes are given below).
- Always filter BILLINGDATE with the exact period given below, unless the question asks for one specific
  invoice / order / PO number.
- Group by the code column and take MAX() of its name column (names can differ slightly between rows).
- Totals: crores  ROUND(x/10000000,2) AS ..._CR. Single invoices / lines: rupees ROUND(x,2).
- Text search: UPPER(col) LIKE '%TEXT%'. For "top N" use SELECT TOP N; without N, at most TOP 100 for lists.
- "sales", "revenue", "turnover", "business", "billing" all mean the sales formula above.
- Returns / credit notes: VBTYP = 'O' only, shown as a positive SUM(NETVALUE). Cancellations are VBTYP 'N'
  (invoice cancelled) — include them only when the question asks for cancellations.
- Sort lists by the main value DESC (largest first) unless the question asks for lowest / bottom.
- Valid HANA syntax only: GROUP BY must repeat the full expression (not an alias); no LIMIT together with TOP.
"""


def _build_prompt(ui, ds, de, label, defaulted, brands, previous):
    today = _now().date()
    lines = [SCHEMA, EXAMPLES, RULES,
             f"Today is {today:%d.%m.%Y} (YYYYMMDD {today:%Y%m%d}). Indian financial year runs 1 April - 31 March.",
             f"PERIOD for this question: {label} = BILLINGDATE BETWEEN '{ds}' AND '{de}'"
             + ("  (the user named no period, so this is the default: current financial year to date)" if defaulted else "")
             + ". For comparisons, any extra period must also come from today's date above."]
    sides = compare_periods(ui)
    if sides:
        lines.append("This is a COMPARISON of two periods — use exactly these, one column each:\n"
                     + "\n".join(f"  PERIOD {i + 1}: {l} = BILLINGDATE BETWEEN '{a}' AND '{b}'"
                                  for i, (a, b, l) in enumerate(sides)))
    if has_document_number(ui) and label.startswith("all data"):
        lines.append("The question looks up a specific document / PO / part number: filter on that value "
                     "(exact match, or LIKE when partial) and do NOT filter BILLINGDATE.")
    if brands:
        lines.append("Brands named in the question: " + ", ".join(brand_label(b) for b in brands)
                     + " -> filter BRANDCODE IN (" + ",".join(f"'{b}'" for b in brands) + ")"
                     + " and show BRANDNAME in the result.")
    else:
        lines.append("No known brand was recognised in the question. If it still names a brand / company that "
                     "could be a brand, filter UPPER(BRANDNAME) LIKE '%NAME%' (REPLACE is not allowed) "
                     "and show BRANDCODE and BRANDNAME — never return all-brand totals for a named brand.")
    if previous and previous.get("sql") and (is_follow_up(ui) or len(ui.split()) <= 3 and not brands):
        lines.append(f"The previous question in this chat was: \"{previous.get('user_input', '')}\"\n"
                     f"Its SQL was: {previous['sql']}\n"
                     "If the new question is a follow-up (e.g. 'same for last month', 'now branch wise', 'only JBL'), "
                     "start from that SQL: keep its filters (brand, customer, period unless a new one is given) and "
                     "change only what the new question asks — 'now X wise' means GROUP BY X instead of the previous "
                     "grouping (keep TOP N if there was one). If it is a new, unrelated question, ignore the previous SQL.")
    lines.append(f"Question: {ui}\nSQL:")
    return "\n\n".join(lines)


def _ask_model(prompt):
    try:
        raw = llm_client.chat_text(
            llm_config.SAP_SQL_MODEL, [{"role": "user", "content": prompt}], precise=True,
            options={"temperature": 0.0, "num_ctx": llm_config.LLM_CONTEXT_TOKENS, "num_predict": 700},
            timeout=120)
    except Exception as exc:
        logger.warning("[SAP] SQL generation failed: %s", exc)
        return None
    raw = re.sub(r"```(?:sql)?", "", raw or "", flags=re.I)
    m = re.search(r"\b(WITH|SELECT)\b", raw, re.I)
    if not m:
        return None
    sql = raw[m.start():].strip()
    # keep only the first statement
    bare = re.sub(r"'(?:[^']|'')*'", lambda x: "x" * len(x.group(0)), sql)
    if ";" in bare:
        sql = sql[:bare.index(";")]
    return sql.strip() or None


# ═══════════════════════════════ GUARD ════════════════════════════════════════
class SqlRefused(Exception):
    pass


_TABLE_RE = re.compile(r'(?<![\w."])(?:"?SAPABAP1"?\s*\.\s*)?"?ZTAB_SALESV1"?(?![\w"])(?!\s*\.)', re.I)
_KEYWORDS = {"WHERE", "GROUP", "ORDER", "HAVING", "LIMIT", "UNION", "JOIN", "INNER", "LEFT", "RIGHT",
             "FULL", "CROSS", "ON", "WITH", "SELECT", "EXCEPT", "INTERSECT", "MINUS", "OFFSET", "AS"}
_FROM_FUNCS = {"EXTRACT", "TRIM", "SUBSTRING", "SUBSTR", "SUBSTRING_REGEXPR", "OCCURRENCES_REGEXPR",
               "REPLACE_REGEXPR", "LOCATE_REGEXPR"}


def _blank_literals(s):
    return re.sub(r"'(?:[^']|'')*'", lambda m: "'" + " " * (len(m.group(0)) - 2) + "'", s)


def _inside_function_from(bare, pos):
    """True when the FROM at pos sits inside EXTRACT(... FROM ...), TRIM(... FROM ...) etc."""
    depth = 0
    for i in range(pos - 1, -1, -1):
        c = bare[i]
        if c == ")":
            depth += 1
        elif c == "(":
            if depth == 0:
                m = re.search(r"([A-Za-z_]+)\s*$", bare[:i])
                return bool(m and m.group(1).upper() in _FROM_FUNCS)
            depth -= 1
    return False


def _skip_parens(s, i):
    depth = 0
    while i < len(s):
        if s[i] == "(":
            depth += 1
        elif s[i] == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise SqlRefused("unbalanced brackets")


def _from_targets(bare):
    """Every table-ish name after FROM / JOIN (comma lists included); sub-queries as '('."""
    out = []
    for m in re.finditer(r"\b(FROM|JOIN)\b", bare, re.I):
        if m.group(1).upper() == "FROM" and _inside_function_from(bare, m.start()):
            continue
        i = m.end()
        while True:
            while i < len(bare) and bare[i].isspace():
                i += 1
            if i < len(bare) and bare[i] == "(":
                out.append("(")
                i = _skip_parens(bare, i)
            else:
                t = re.match(r'[A-Za-z0-9_."$#]+', bare[i:])
                if not t:
                    raise SqlRefused("could not read the table name")
                name = t.group(0)
                i += len(name)
                if re.match(r"\s*\(", bare[i:]):
                    raise SqlRefused(f"table functions are not allowed ({name})")
                out.append(name.replace('"', "").upper())
            a = re.match(r'\s+(?:AS\s+)?([A-Za-z_][A-Za-z0-9_]*)', bare[i:], re.I)   # optional alias
            if a and a.group(1).upper() not in _KEYWORDS:
                i += a.end()
            c = re.match(r"\s*,", bare[i:])
            if m.group(1).upper() == "FROM" and c:
                i += c.end()
                continue
            break
    return out


def guard_sql(sql: str, access_where: str) -> str:
    """Model SQL -> SQL that is safe to run, with the access filter forced onto the table."""
    try:
        s = hana_readonly.check_sql(sql)
    except hana_readonly.ReadOnlyViolation as exc:
        raise SqlRefused(str(exc))
    bare = _blank_literals(s)
    ctes = {n.upper() for n in re.findall(r'(?:\bWITH|,)\s*"?([A-Za-z_][A-Za-z0-9_]*)"?\s+AS\s*\(', bare, re.I)}
    targets = _from_targets(bare)
    if not targets:
        raise SqlRefused("no FROM clause")
    for t in targets:
        if t == "(" or t in ctes or t in ("ZTAB_SALESV1", "SAPABAP1.ZTAB_SALESV1"):
            continue
        raise SqlRefused(f"only {TABLE} may be queried (got {t})")
    if re.search(r'\b(SYS|_SYS_[A-Z_]*|PUBLIC)\s*\.', bare, re.I):
        raise SqlRefused("system schemas are not allowed")
    if not _TABLE_RE.search(bare):
        raise SqlRefused(f"the query does not read {TABLE}")

    inner = f"(SELECT * FROM {TABLE} WHERE MANDT='900' AND ({access_where}))"
    out, last = [], 0
    for m in _TABLE_RE.finditer(bare):           # positions in bare == positions in s
        out.append(s[last:m.start()])
        nxt = re.match(r'\s+(?:AS\s+)?([A-Za-z_][A-Za-z0-9_]*)', s[m.end():], re.I)
        has_alias = bool(nxt and nxt.group(1).upper() not in _KEYWORDS)
        out.append(inner if has_alias else inner + " AS ZTAB_SALESV1")
        last = m.end()
    out.append(s[last:])
    final = "".join(out)
    hana_readonly.check_sql(final)
    return final


def _dates_ok(sql, ds, de, ui=""):
    sides = compare_periods(ui)
    if sides:
        ds, de = min(x[0] for x in sides), max(x[1] for x in sides)
    return _dates_in(sql, ds, de)


def _dates_in(sql, ds, de):
    """Every 'YYYYMMDD' literal must be inside the period — or, for comparisons, at
    most ~2 years before it (never a future date, never a made-up year)."""
    lo = str(int(ds[:4]) - 2) + ds[4:]
    today = _now().date().strftime("%Y%m%d")
    return all(lo <= d <= max(de, today) for d in re.findall(r"'(20\d{6})'", sql))


# ═══════════════════════════════ RUN ══════════════════════════════════════════
def _clean(v):
    try:
        from decimal import Decimal
        if isinstance(v, Decimal):
            f = float(v)
            return int(f) if f.is_integer() and abs(f) < 1e15 else round(f, 4)
    except Exception:
        pass
    if isinstance(v, date):
        return v.isoformat()
    return v


def _execute(sql):
    with hana_readonly.session() as q:
        rows = q(sql)
    return [{k: _clean(v) for k, v in r.items()} for r in rows[:ROW_LIMIT]]


_FOLLOW_UP = re.compile(r"^\s*(now|same|only|and|also|what about|how about|instead|ab|sirf|aur|wahi|vahi|isme|"
                        r"usme|in that|for that|break|split|show (it|this|that)|by |group)\b", re.I)


def is_follow_up(ui: str) -> bool:
    """Short question that leans on the previous one ('now branch wise', 'only JBL', 'same for Q2')."""
    ui = ui or ""
    if has_document_number(ui):
        return False
    if re.search(r"\b(brands|brand\s*wise|brandwise|all\s+brands?|sab(hi|i)?\s+brands?|every\s+brand)\b", ui, re.I):
        return False                      # 'top 5 brands this month' is about all brands, not the last one
    if _FOLLOW_UP.search(ui):
        return True
    # short refinements: 'top 3 only', 'branch wise bhi', 'show top 5', 'only for Mumbai'
    return len(ui.split()) <= 5 and bool(re.search(
        r"\b(only|sirf|bas|just|same|instead|also|bhi|wise|top\s+\d+)\b", ui, re.I)) \
        and not re.search(r"\b(sales|revenue|turnover|invoices?|customers?|credit|returns?)\b", ui, re.I)


# ── 2026-12-09 fixes ─────────────────────────────────────────────────────────
# SAP keeps HP part numbers with a region suffix ("5RD66AA#ACJ"), so the model's MATERIALNO = '5RD66AA'
# found nothing. A code without '#' now also matches its '#...' variants.
_MAT_EQ = re.compile(r"\bMATERIALNO\s*=\s*'([A-Za-z0-9][A-Za-z0-9\-/.]*)'", re.I)


def _material_variants(sql: str) -> str:
    return _MAT_EQ.sub(lambda m: f"(MATERIALNO = '{m.group(1)}' OR MATERIALNO LIKE '{m.group(1)}#%')", sql)


def _add_employee_names(rows: list) -> list:
    """ZTAB_SALESV1 has only EMPLOYEECODE; add EMPLOYEENAME from HR master PA0001 (code-built query)."""
    if not rows or "EMPLOYEECODE" not in rows[0] or any("NAME" in k and "EMP" in k for k in rows[0]):
        return rows
    codes = sorted({str(r.get("EMPLOYEECODE") or "").strip() for r in rows} - {""})
    codes = [c.zfill(8) for c in codes if re.fullmatch(r"\d{1,8}", c)][:1000]
    if not codes:
        return rows
    try:
        with hana_readonly.session() as q:
            names = {r["PERNR"]: r["ENAME"] for r in q(
                "SELECT PERNR, MAX(ENAME) AS ENAME FROM SAPABAP1.PA0001 WHERE MANDT='900' AND PERNR IN ("
                + ",".join(f"'{c}'" for c in codes) + ") GROUP BY PERNR")}
    except Exception as exc:
        logger.warning("[SAP] employee names not added: %s", exc)
        return rows
    out = []
    for r in rows:
        n = {}
        for k, v in r.items():
            n[k] = v
            if k == "EMPLOYEECODE":
                c = str(v or "").strip()
                n["EMPLOYEENAME"] = names.get(c.zfill(8)) if re.fullmatch(r"\d{1,8}", c) else None
        out.append(n)
    return out


def run_question(ui: str, access: dict, previous: dict | None = None) -> dict:
    """-> {'ok', 'rows', 'sql', 'period', 'error'}"""
    ds, de, label, defaulted = question_period(ui)
    prev_p = (previous or {}).get("period") or {}
    if defaulted and prev_p.get("from") and is_follow_up(ui):
        ds, de, label, defaulted = prev_p["from"], prev_p["to"], prev_p["label"], False
    brands = mentioned_brands(ui)
    if not brands and previous and previous.get("sql") and is_follow_up(ui):
        m = re.search(r"BRANDCODE\s*(?:IN\s*\(([^)]*)\)|=\s*('[^']*'))", previous["sql"], re.I)
        if m:                                   # 'now branch wise' keeps the previous brand filter
            brands = sorted(set(re.findall(r"'([^']+)'", m.group(1) or m.group(2))))
    period = {"from": ds, "to": de, "label": label, "dates": fmt_dates(ds, de), "defaulted": defaulted}
    prompt = _build_prompt(ui, ds, de, label, defaulted, brands, previous)

    sql, feedback, last_err = None, "", ""
    for attempt in range(3):
        model_sql = _ask_model(prompt + feedback)
        if not model_sql:
            last_err = "the SQL generator gave no query"
            break
        model_sql = _material_variants(model_sql)
        try:
            sql = guard_sql(model_sql, access["where"])
        except SqlRefused as exc:
            last_err = f"refused: {exc}"
            logger.warning("[SAP] AI SQL refused (%s): %s", exc, model_sql)
            feedback = (f"\n\nYour previous answer was refused ({exc}):\n{model_sql}\n"
                        "Write a corrected query that follows every rule.\nSQL:")
            continue
        missing = [b for b in brands if not re.search(rf"'{re.escape(b)}'", model_sql)]
        if missing:
            last_err = "brand codes left out"
            feedback = (f"\n\nYour previous SQL left out brand code(s) {', '.join(missing)}:\n{model_sql}\n"
                        "Use BRANDCODE IN (" + ",".join(f"'{b}'" for b in brands) + ") with every one of them.\nSQL:")
            continue
        if re.search(r"\bGROUP\s+BY\b[^()]*\b(NETVALUE|KURRF|BILLINGQUANTITY|INVOICEAMT)\b", model_sql, re.I) \
                and not re.search(r"\b(invoice|line|detail|document|bill)s?\b", ui, re.I):
            last_err = "amounts grouped instead of summed"
            feedback = (f"\n\nYour previous SQL grouped by amount columns instead of summing them:\n{model_sql}\n"
                        "Aggregate amounts with SUM(...) using the fixed formulas and GROUP BY only the label columns.\nSQL:")
            continue
        if not _dates_ok(model_sql, ds, de, ui):
            last_err = "dates outside the asked period"
            logger.warning("[SAP] AI SQL dates outside %s-%s: %s", ds, de, model_sql)
            feedback = (f"\n\nYour previous SQL used dates outside the period ({ds} to {de}):\n{model_sql}\n"
                        "Use exactly the period given.\nSQL:")
            continue
        try:
            rows = _add_employee_names(_execute(sql))
            logger.info("[SAP] AI SQL ok (%d rows, try %d): %s", len(rows), attempt + 1, model_sql)
            return {"ok": True, "rows": rows, "sql": model_sql, "period": period, "brands": brands}
        except Exception as exc:
            msg = str(exc)
            if re.search(r"connect|socket|timeout|route to host|-10709|-10807", msg, re.I):
                logger.error("[SAP] HANA unreachable: %s", msg)
                return {"ok": False, "rows": [], "sql": model_sql, "period": period,
                        "error": "SAP HANA server is not reachable right now. Please try again in a few minutes."}
            last_err = msg[:300]
            logger.warning("[SAP] AI SQL failed on HANA (try %d): %s | %s", attempt + 1, msg, model_sql)
            feedback = (f"\n\nYour previous SQL failed on SAP HANA with this error:\n{msg[:500]}\n"
                        f"Failed SQL: {model_sql}\nFix it (valid HANA syntax, same rules).\nSQL:")
    return {"ok": False, "rows": [], "sql": sql, "period": period,
            "error": f"Could not build a working SAP query for this question ({last_err}). "
                     "Try rephrasing it, e.g. 'brand wise sales last month' or 'top 10 customers for HP this quarter'."}


CAPABILITIES = """You can ask SAP sales questions in plain English or Hinglish, for example:
• Sales / revenue for any period — today, yesterday, this week, last month, Q2, this FY, "1 Oct to 15 Oct", month-wise trend
• Brand-wise (PGR), category-wise (PCD, Mobile, Networking…), material group (MGR) or SKU / part-number wise sales and quantity
• Customer / partner-wise: top customers, a customer's invoices, new vs repeat buyers
• Branch / plant, state, company code (RPPL, STPL, PVPL…) and distribution-channel wise sales
• Salesperson (employee) wise sales, with employee names
• Invoices: count, invoice-level details, PO number / sales order lookup, tax and invoice amount
• Credit notes, sales returns, cancellations and debit notes
• Comparisons and growth: this month vs last month, this FY vs last FY, brand A vs brand B
• Stock / inventory questions are answered from the stock report
• Customer outstanding / overdue with ageing — e.g. "Bluecom Infotech plant 2200 outstanding and overdue", "top overdue customers Mumbai"
You only see data for the brand(s) assigned to you."""
