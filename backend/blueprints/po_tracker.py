"""PO Tracker blueprint — API-based brand report + Excel download."""
import io, json, logging, os, re, warnings
from datetime import date, timedelta

import pandas as pd
import requests
from flask import Blueprint, jsonify, request, send_file, session

warnings.filterwarnings("ignore", message="Unverified HTTPS")
logger = logging.getLogger("apex.po_tracker")
po_tracker_bp = Blueprint("po_tracker", __name__, url_prefix="/po-tracker")


def _get_email() -> str:
    flask_user = session.get("user")
    if flask_user:
        return flask_user
    if request.remote_addr in ("127.0.0.1", "::1"):
        h = request.headers.get("X-User-Email", "").strip()
        if h and "@" in h:
            return h
    return ""

API_BASE        = "https://wbdrpl.rptechindia.co"
COMPANY         = "RPPL"
SALES_DAYS      = 90
PREDICT_MONTHS  = 3
DOH_CRITICAL, DOH_LOW, DOH_SURPLUS = 15, 30, 45
PO_EXPIRY_ALERT = 5
BOS_PORT        = "3223"
STOCK_PORT      = "3223"
CACHE_TTL       = 300  # 5 minutes

def _get(url):
    """Fetch URL with Redis cache."""
    try:
        import extensions as ext
        cache_key = f"po:{hash(url) & 0xffffffff}"
        cached = ext.redis_client.get(cache_key)
        if cached:
            logger.info("[PO Tracker] Cache HIT")
            return json.loads(cached)
    except: pass
    r = requests.get(url, timeout=(6, 300), verify=False)     # fail fast when the host is unreachable
    r.raise_for_status()
    data = r.json()
    try:
        import extensions as ext
        ext.redis_client.set(cache_key, json.dumps(data), ex=CACHE_TTL)
    except: pass
    return data

def _unwrap(raw):
    if isinstance(raw, list): return raw
    if isinstance(raw, dict) and "value" in raw: return raw["value"]
    if isinstance(raw, dict) and "Data" in raw:
        inner = raw["Data"]
        return json.loads(inner) if isinstance(inner, str) and inner.strip() else inner or []
    return raw

def _norm(s):   return s.astype(str).str.strip()
def _plant(s):  return s.fillna("").str.strip().str.split(".").str[0]
def _so_api(s): return s.astype(str).str.strip().str.lstrip("0")
def _fmt_cr(v):
    cr = v / 1e7
    return f"₹{cr:.2f} Cr" if cr >= 0.01 else f"₹{v:,.0f}"

def _default_from():
    """Default: 7 days ago — fast API response."""
    return (date.today() - timedelta(days=7)).strftime("%Y%m%d")

def fetch_bos(brand, from_dt, to_dt):
    """Fetch in 15-day chunks in parallel."""
    import concurrent.futures
    from datetime import datetime as dt
    start = dt.strptime(from_dt, "%Y%m%d")
    end   = dt.strptime(to_dt, "%Y%m%d")
    # Build 15-day chunks
    chunks = []
    cur = start
    while cur <= end:
        chunk_end = min(cur + timedelta(days=14), end)
        chunks.append((cur.strftime("%Y%m%d"), chunk_end.strftime("%Y%m%d")))
        cur = chunk_end + timedelta(days=1)

    def fetch_chunk(from_c, to_c):
        url = (f"{API_BASE}:{BOS_PORT}/reporting/lfrshales"
               f"?sap-client=900"
               f'&company=[{{"company":"{COMPANY}"}}]'
               f'&date=[{{"date":"{from_c}","{to_c}"}}]'
               f'&plant=[{{"plant":"1100","4404"}}]'
               f'&Distributionchannel=[{{"Distributionchannel":"ZC"}}]'
               f'&Division=[{{"Division":"ZR"}}]'
               f'&sdoctyp=[{{"sdoctyp":"ZRRA"}}]')
        logger.info("[PO Tracker] Chunk %s→%s", from_c, to_c)
        raw = _unwrap(_get(url))
        return pd.DataFrame(raw) if raw else pd.DataFrame()

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futures = [ex.submit(fetch_chunk, f, t) for f, t in chunks]
        results = [f.result() for f in futures]

    df = pd.concat([r for r in results if not r.empty], ignore_index=True) if any(not r.empty for r in results) else pd.DataFrame()
    if not df.empty:
        df = df.drop_duplicates()
    logger.info("[PO Tracker] BOS total rows: %d", len(df))
    return df

def _stock_url(brand, today):
    return (f"{API_BASE}:{STOCK_PORT}/reporting/stock?sap-client=900"
            f'&date=[{{date:{today},{today}}}]'
            f'&brand=[{{brand:{brand}}}]'
            f'&material=[{{material:}}]'
            f'&company=[{{company:{COMPANY}}}]&zerostk=Y&inrma=1')

def fetch_stock(brand, today):
    raw = _unwrap(_get(_stock_url(brand, today)))
    if not raw: return pd.DataFrame()
    df = pd.DataFrame(raw)
    return df[[c for c in ["MATNR","WERKS","BRANCH_NAM","ARP","QUANTITY_END_OF_PERIOD"] if c in df.columns]]

def fetch_stock_with_desc(brand, today):
    """Same stock data as fetch_stock, but keeps MAKTX (material description)
    for product-name search — used only by the AI stock-query feature."""
    import extensions as ext
    down = False
    try:
        down = bool(ext.redis_client.get("stock_rest_down"))
    except Exception:
        pass
    if not down:
        try:
            raw = _unwrap(_get(_stock_url(brand, today)))
            if not raw: return pd.DataFrame()
            df = pd.DataFrame(raw)
            return df[[c for c in ["MATNR", "MAKTX", "WERKS", "BRANCH_NAM", "ARP", "QUANTITY_END_OF_PERIOD"] if c in df.columns]]
        except Exception as exc:
            logger.warning("[Stock] REST stock API failed for %s (%s) — using SAP HANA stock", brand, exc)
            try:
                ext.redis_client.set("stock_rest_down", "1", ex=300)
            except Exception:
                pass
    return _hana_stock_df(brand)

def _hana_stock_df(brand):
    """Same columns as the REST stock report, read straight from SAP HANA (MARD/MARC,
    company / storage-location rules in services/warehouse_data.hana_settings)."""
    from services.warehouse_data import _hana_stock_many
    st = _hana_stock_many([brand])
    if st.empty:
        return pd.DataFrame()
    return pd.DataFrame({"MATNR": st["material"], "MAKTX": st["description"], "WERKS": st["plant"],
                         "BRANCH_NAM": st["branch"], "QUANTITY_END_OF_PERIOD": st["stock"]})

_STOCK_KEYWORDS = [
    "stock", "inventory", "quantity", "qty", "available", "on hand",
    "godown", "warehouse", "kitna maal", "kitna stock", "stock hai",
]

_STOCK_STRONG = ("stock", "inventory", "on hand", "godown", "warehouse", "kitna maal")
_SALES_WORDS = re.compile(r"\b(sales?|sold|revenue|turnover|billing|billed|invoices?|customers?|dealers?|partners?|"
                          r"bika|bikri|becha|bechi|credit notes?|returns?)\b")

# 'top 5 SKUs by quantity last month' is a sales question even without the word 'sales'.
_SALES_HINTS = re.compile(r"\b(top\s*\d*|sku|skus|selling|seller|last|previous|this|month|week|year|quarter|fy|"
                          r"q[1-4]|ytd|mtd|today|yesterday|jan\w*|feb\w*|mar\w*|apr\w*|may|jun\w*|jul\w*|aug\w*|"
                          r"sep\w*|oct\w*|nov\w*|dec\w*|wise|trend|growth|compare|vs)\b")

def is_stock_query(text: str) -> bool:
    """Stock report question? 'quantity' / 'qty' / 'available' alone are not enough when the
    question is clearly about sales ('category wise sales and quantity last month')."""
    lo = (text or "").lower()
    from services.sap_receivables import is_receivables_query
    if is_receivables_query(text):          # customer outstanding / overdue -> SAP receivables
        return False
    if any(kw in lo for kw in _STOCK_STRONG):
        return True
    return any(kw in lo for kw in _STOCK_KEYWORDS) and not _SALES_WORDS.search(lo) \
        and not _SALES_HINTS.search(lo)

def _match_brand(text: str, candidates):
    """Fuzzy-match a brand code/name mentioned in text against the given
    (code, name) candidate list. Returns the PGR code or None."""
    lo = (text or "").lower()
    for code, _name in candidates:
        if re.search(rf'\b{re.escape(code.lower())}\b', lo):
            return code

    best = None
    for code, name in candidates:
        n = name.lower()
        # \b...\b (not plain "in") -- otherwise a short code/name that's a
        # substring of an ordinary word gives false positives, e.g. brand
        # "LES" matching inside the word "sales".
        if len(n) >= 3 and re.search(rf'\b{re.escape(n)}\b', lo) and (best is None or len(n) > len(best[1])):
            best = (code, n)
    return best[0] if best else None

def _resolve_brand(text: str, allowed_codes):
    """Fuzzy-match a brand name/code mentioned in text against PURCHASING_GROUPS,
    optionally restricted to allowed_codes (RBAC). Returns the PGR code or None."""
    from data.master_data import PURCHASING_GROUPS
    from services.sap_sales_query import mentioned_brands
    named = [b for b in mentioned_brands(text) if allowed_codes is None or b in allowed_codes]
    if named:                         # full names / spellings ('lenovo', 'tp link', 'view sonic')
        return named[0]
    candidates = list(PURCHASING_GROUPS.items())
    if allowed_codes is not None:
        candidates = [(k, v) for k, v in candidates if k in allowed_codes]
    return _match_brand(text, candidates)

def _resolve_any_brand(text: str):
    """Match a brand mentioned in text against the FULL brand universe,
    ignoring RBAC -- used only to tell "user named a real brand that just
    isn't theirs" apart from "no recognizable brand mentioned at all"."""
    from data.master_data import PURCHASING_GROUPS
    from services.sap_sales_query import mentioned_brands
    named = mentioned_brands(text)
    return named[0] if named else _match_brand(text, list(PURCHASING_GROUPS.items()))

_STOCK_STOPWORDS = set("""
the a an is are was were do does did how much many what which stock inventory
quantity qty available on hand godown warehouse hai hain kitna kitni kitne ka
ki ke mein me batao bolo please total brand branch bhi and for of in at
""".split())

def _extract_product_terms(text: str, extra_stop: set) -> list:
    """Pull out likely product-description words from the user's query,
    stripping stock-jargon, filler words, and the brand name/code itself."""
    words = re.findall(r"[A-Za-z0-9]+", (text or "").lower())
    stop = _STOCK_STOPWORDS | {w.lower() for w in extra_stop}
    return [w for w in words if w not in stop and len(w) >= 3]

def answer_stock_query(user_input: str, email: str) -> str:
    """Build a factual stock-data context string for the LLM, using the same
    live REST stock API as the Inventory Hub page. All numbers are computed
    here in Python — the LLM only explains/phrases, it never counts."""
    import services.rbac_service as rbac
    from data.master_data import PURCHASING_GROUPS

    user = rbac.get_user(email)
    allowed = None
    if not (user and user.role in ("admin", "manager", "MD", "developer", "tester")):
        allowed = set(rbac.get_user_brands_by_email(email))
        if not allowed:
            return "STOCK_ERROR: This user has no brands assigned — cannot answer any stock question. Tell them to contact an admin to get brand access."

    brand = _resolve_brand(user_input, allowed)
    if not brand:
        # Distinguish "named a real brand that just isn't theirs" from
        # "didn't name a recognizable brand at all" -- the former needs an
        # explicit access-denied message, not a vague "couldn't tell" one.
        if allowed is not None:
            other_brand = _resolve_any_brand(user_input)
            if other_brand and other_brand not in allowed:
                from services.sap_sales_query import brand_label
                return (f"STOCK_ERROR: Brand {brand_label(other_brand)} "
                        f"is not assigned to you. Tell the user plainly that this brand is not assigned to "
                        f"them and they cannot view its stock data — they should contact an admin if they "
                        f"need access. Do not show any stock numbers for {other_brand}.")
        candidates = allowed if allowed is not None else set(PURCHASING_GROUPS.keys())
        names = ", ".join(sorted(f"{k} ({PURCHASING_GROUPS.get(k, k)})" for k in candidates))[:600]
        return f"STOCK_ERROR: Could not tell which brand the user means from their message. Ask them to specify a brand, e.g. one of: {names}"

    today = date.today().strftime("%Y%m%d")
    try:
        df = fetch_stock_with_desc(brand, today)
    except Exception as e:
        logger.error("[Stock] fetch_stock failed for %s: %s", brand, e)
        return f"STOCK_ERROR: Could not reach the stock system right now for brand {brand}. Tell the user to try again shortly."

    if df.empty:
        return f"STOCK_DATA: No stock records found for brand {brand} ({PURCHASING_GROUPS.get(brand, brand)}) as of {today}."

    df = df.copy()
    df["QUANTITY_END_OF_PERIOD"] = pd.to_numeric(df.get("QUANTITY_END_OF_PERIOD"), errors="coerce").fillna(0)
    total_qty = float(df["QUANTITY_END_OF_PERIOD"].sum())
    total_materials = df["MATNR"].nunique() if "MATNR" in df else 0
    total_branches = df["BRANCH_NAM"].nunique() if "BRANCH_NAM" in df else 0

    branch_match = None
    if "BRANCH_NAM" in df:
        lo = (user_input or "").lower()
        for b in df["BRANCH_NAM"].dropna().unique():
            if str(b).lower() in lo:
                branch_match = b
                break

    brand_label = f"{brand} ({PURCHASING_GROUPS.get(brand, brand)})"
    lines = [
        f"STOCK_DATA for brand {brand_label}, as of {today}:",
        f"EXACT total stock quantity across all branches: {total_qty:,.0f} units, "
        f"across {total_materials} materials and {total_branches} branches.",
    ]

    # ── Product-name search (via MAKTX material description) ────────────────
    product_df = None
    if "MAKTX" in df.columns:
        stop_extra = {brand, PURCHASING_GROUPS.get(brand, "")}
        if branch_match:
            stop_extra.add(str(branch_match))
        terms = _extract_product_terms(user_input, stop_extra)
        if terms:
            maktx_lower = df["MAKTX"].astype(str).str.lower()
            mask = maktx_lower.apply(lambda t: any(term in t for term in terms))
            if mask.any():
                product_df = df[mask]

    if product_df is not None:
        scope_df = product_df[product_df["BRANCH_NAM"] == branch_match] if branch_match and "BRANCH_NAM" in product_df else product_df
        matched_names = sorted(scope_df["MAKTX"].dropna().unique().tolist())[:20]
        scope_note = f" in {branch_match}" if branch_match else " across all branches"
        lines.append(f"\nProduct-name match for the term(s) in the user's message{scope_note}:")
        if scope_df.empty:
            lines.append("  No matching product found with that name in the requested branch (it may exist in other branches).")
        else:
            by_prod = scope_df.groupby(["MATNR", "MAKTX"])["QUANTITY_END_OF_PERIOD"].sum().sort_values(ascending=False).head(20)
            for (matnr, maktx), qty in by_prod.items():
                lines.append(f"  {maktx} (code {matnr}): EXACT {qty:,.0f} units")
            lines.append(f"EXACT total for these matched products{scope_note}: {scope_df['QUANTITY_END_OF_PERIOD'].sum():,.0f} units.")
        lines.append("These numbers are EXACT and computed by the system — quote them as-is, do not recompute, estimate, or round differently.")
        return "\n".join(lines)

    # ── No specific product mentioned — branch / overall summary ────────────
    if "BRANCH_NAM" in df:
        by_branch = df.groupby("BRANCH_NAM")["QUANTITY_END_OF_PERIOD"].sum().sort_values(ascending=False)
        if branch_match:
            qty = by_branch.get(branch_match, 0)
            lines.append(f"EXACT stock quantity in {branch_match}: {qty:,.0f} units.")
            sub = df[df["BRANCH_NAM"] == branch_match]
            if "MATNR" in sub:
                cols = ["MATNR", "MAKTX"] if "MAKTX" in sub else ["MATNR"]
                top_mat = sub.groupby(cols)["QUANTITY_END_OF_PERIOD"].sum().sort_values(ascending=False).head(15)
                lines.append("Top materials in this branch (product: exact quantity):")
                for key, qty in top_mat.items():
                    label = " — ".join(key) if isinstance(key, tuple) else key
                    lines.append(f"  {label}: {qty:,.0f}")
        else:
            lines.append("Top branches by stock quantity (branch: exact quantity):")
            for b, qty in by_branch.head(15).items():
                lines.append(f"  {b}: {qty:,.0f}")
            if "MATNR" in df:
                cols = ["MATNR", "MAKTX"] if "MAKTX" in df else ["MATNR"]
                top_mat = df.groupby(cols)["QUANTITY_END_OF_PERIOD"].sum().sort_values(ascending=False).head(15)
                lines.append("Top materials by stock quantity across all branches (product: exact quantity):")
                for key, qty in top_mat.items():
                    label = " — ".join(key) if isinstance(key, tuple) else key
                    lines.append(f"  {label}: {qty:,.0f}")

    lines.append("These numbers are EXACT and computed by the system — quote them as-is, do not recompute, estimate, or round differently.")
    return "\n".join(lines)

def fetch_sales(brand, today):
    from_dt = (date.fromisoformat(f"{today[:4]}-{today[4:6]}-{today[6:]}") - timedelta(days=SALES_DAYS)).strftime("%Y%m%d")
    url = (f"{API_BASE}:{STOCK_PORT}/reporting/sales?sap-client=900"
           f'&date=[{{date:{from_dt},{today}}}]'
           f'&brand=[{{brand:{brand}}}]'
           f'&company=[{{company:{COMPANY}}}]&nocndn=')
    raw = _unwrap(_get(url))
    if not raw: return pd.DataFrame()
    df = pd.DataFrame(raw)
    return df[[c for c in ["AUBEL","MATNR","WERKS","VBELN","FKDAT","FKIMG","CHAMPNAME"] if c in df.columns]]

def fetch_transit(brand, today):
    url = (f"{API_BASE}:{STOCK_PORT}/reporting/transit?sap-client=900"
           f'&date=[{{date:{today},{today}}}]'
           f'&brand=[{{brand:{brand}}}]'
           f'&material=[{{material:}}]'
           f'&company=[{{company:{COMPANY}}}]&inrma=')
    raw = _unwrap(_get(url))
    if not raw: return pd.DataFrame()
    df = pd.DataFrame(raw)
    return df[[c for c in ["MATNR","BUYINGPLANT","BWERKSNAME","FKIMG","FKDAT","VBELN","NETWR"] if c in df.columns]]

_RAW_BOS_COLS = [
    "WERKS","NAME1","KUNNR","PONO","BSTDK","BSTDK_E","EKGRP","MATNR","ARKTX",
    "SOVBELN","SOAUDAT","SOKWMENG","SOUNITPR","TO_SO_UNIT_PRIC","INVBELN","FKDAT",
    "INVKWMENG","V_UNIT","NETWR","PENDING","TOT_PENDING_VAL","STATUS","MCOD1",
    "SIGNI","DTDIS","DATEN","SHPCITY",
]

# Reverse map: friendly display name (lowercase) → SAP code
# Lets parse_uploaded_bos recognise a re-uploaded Apex report or any
# display-name export (e.g. "Material" instead of "MATNR").
_DISPLAY_TO_SAP = {v.lower(): k for k, v in {
    "WERKS":"Plant","NAME1":"Customer Name","KUNNR":"Customer Code",
    "PONO":"PO No.","BSTDK":"PO Date","BSTDK_E":"PO Expiry",
    "EKGRP":"Pur.Grp.","MATNR":"Material","ARKTX":"Desc.",
    "SOVBELN":"Sales Order","SOAUDAT":"SO Date",
    "SOKWMENG":"SO Qty","SOUNITPR":"SO unit Price","TO_SO_UNIT_PRIC":"Total SO Value",
    "INVBELN":"Invoice No.","FKDAT":"Invoice date",
    "INVKWMENG":"Invoice Qty.","V_UNIT":"Inv Unit Price","NETWR":"Total Inv Value",
    "PENDING":"Pending Qty.","TOT_PENDING_VAL":"Total Pending Value",
    "STATUS":"Status","MCOD1":"Courier Partner",
    "SIGNI":"Docket Number","DTDIS":"POD Start Date","DATEN":"POD End Date",
    "SHPCITY":"Ship City",
}.items()}

def parse_uploaded_bos(file_storage):
    """Parse a manually-uploaded PO/BOS Excel export.
    Accepts both raw SAP column codes (WERKS, MATNR …) and friendly display
    names (Plant, Material …) so that a previously-downloaded Apex report can
    be re-uploaded without causing duplicate-column errors in enrich().
    Always returns a DataFrame with exactly _RAW_BOS_COLS columns."""
    df = pd.read_excel(file_storage)
    df.columns = [str(c).strip() for c in df.columns]
    lower_map = {c.lower(): c for c in df.columns}

    # Pass 1: case-insensitive match against SAP codes (WERKS, MATNR, …)
    rename: dict = {lower_map[exp.lower()]: exp
                    for exp in _RAW_BOS_COLS if exp.lower() in lower_map}

    # Pass 2: match against friendly display names for any SAP col not yet found
    already_mapped = set(rename.values())
    for friendly_lower, sap_code in _DISPLAY_TO_SAP.items():
        if sap_code not in already_mapped and friendly_lower in lower_map:
            rename[lower_map[friendly_lower]] = sap_code
            already_mapped.add(sap_code)

    df = df.rename(columns=rename)
    for exp in _RAW_BOS_COLS:
        if exp not in df.columns:
            df[exp] = pd.NA

    # Return ONLY the expected SAP columns — prevents duplicate-column errors
    # when the uploaded file already has friendly-name columns that map_bos_cols
    # would rename to the same names.
    return df[_RAW_BOS_COLS]

def map_bos_cols(df):
    col_map = {
        "WERKS":"Plant","NAME1":"Customer Name","KUNNR":"Customer Code",
        "PONO":"PO No.","BSTDK":"PO Date","BSTDK_E":"PO Expiry",
        "EKGRP":"Pur.Grp.","MATNR":"Material","ARKTX":"Desc.",
        "SOVBELN":"Sales Order","SOAUDAT":"SO Date",
        "SOKWMENG":"SO Qty","SOUNITPR":"SO unit Price","TO_SO_UNIT_PRIC":"Total SO Value",
        "INVBELN":"Invoice No.","FKDAT":"Invoice date",
        "INVKWMENG":"Invoice Qty.","V_UNIT":"Inv Unit Price","NETWR":"Total Inv Value",
        "PENDING":"Pending Qty.","TOT_PENDING_VAL":"Total Pending Value",
        "STATUS":"Status","MCOD1":"Courier Partner",
        "SIGNI":"Docket Number","DTDIS":"POD Start Date","DATEN":"POD End Date",
        "SHPCITY":"Ship City",
    }
    return df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})

def enrich(bos, stk_raw, sal_raw):
    df = bos.copy()
    df = df[~df["Status"].astype(str).str.strip().str.upper().isin(["CLOSED","CANCELLED","CANCEL","COMPLETE","COMPLETED",""])].copy().reset_index(drop=True)
    if df.empty: return df

    df["_mat"]  = _norm(df["Material"].astype(str))
    df["_plant"]= _plant(df["Plant"].astype(str))
    df["_so"]   = df.get("Sales Order", pd.Series(dtype=str)).fillna("").astype(str).str.strip().str.split(".").str[0]

    if len(stk_raw):
        s = stk_raw.copy()
        s["_mat"] = _norm(s["MATNR"]); s["_plant"] = _plant(s["WERKS"].astype(str))
        sc = ["_mat","_plant"] + [c for c in ["BRANCH_NAM","ARP","QUANTITY_END_OF_PERIOD"] if c in s.columns]
        df = df.merge(s[sc].drop_duplicates(["_mat","_plant"]), on=["_mat","_plant"], how="left")
        df.rename(columns={"BRANCH_NAM":"Branch Name","ARP":"ARP Price","QUANTITY_END_OF_PERIOD":"Stock"}, inplace=True)
        if "Branch Name" in df.columns: df["Branch Name"] = df["Branch Name"].fillna(df["_plant"])
    else:
        df["Branch Name"] = df["_plant"]; df["ARP Price"] = df["Stock"] = None

    if len(sal_raw) and "AUBEL" in sal_raw.columns:
        sv = sal_raw.copy()
        sv["_so"] = _so_api(sv["AUBEL"]); sv["_mat"] = _norm(sv["MATNR"]); sv["_plant"] = _plant(sv["WERKS"].astype(str))
        sm = sv.drop(columns=["AUBEL","MATNR","WERKS"], errors="ignore").drop_duplicates(["_so","_mat","_plant"])
        df = df.merge(sm, on=["_so","_mat","_plant"], how="left")
        if "CHAMPNAME" in df.columns: df.rename(columns={"CHAMPNAME":"Champion Name"}, inplace=True)

    T = pd.Timestamp(date.today())
    df["SO Date"]   = pd.to_datetime(df.get("SO Date"),   errors="coerce")
    df["PO Expiry"] = pd.to_datetime(df.get("PO Expiry"), errors="coerce")
    df["Days Open"] = (T - df["SO Date"]).dt.days.clip(lower=0)
    df["Days to PO Expiry"] = (df["PO Expiry"] - T).dt.days

    def aging(d):
        if pd.isna(d): return "Unknown"
        d = int(d)
        return "0-15 Days" if d<=15 else "16-30 Days" if d<=30 else "31-45 Days" if d<=45 else "46-60 Days" if d<=60 else "60+ Days (Critical)"
    df["Aging Bucket"] = df["Days Open"].apply(aging)

    pq  = pd.to_numeric(df["Pending Qty."],  errors="coerce").fillna(0)
    sk  = pd.to_numeric(df.get("Stock", pd.Series([0]*len(df))), errors="coerce").fillna(0)
    ed  = pd.to_numeric(df.get("Days to PO Expiry", pd.Series(dtype=float)), errors="coerce")
    soq = pd.to_numeric(df["SO Qty"], errors="coerce").fillna(0)
    ivq = pd.to_numeric(df["Invoice Qty."], errors="coerce").fillna(0)
    pv  = pd.to_numeric(df["Total Pending Value"], errors="coerce").fillna(0)

    df["Stock Status"] = ["No Pending Qty" if p==0 else "Yet to Bill" if p<=s else "Stock Not Available" for p,s in zip(pq,sk)]

    def act(i):
        p,s,e,iv,sq = pq.iloc[i],sk.iloc[i],(ed.iloc[i] if i<len(ed) else None),(ivq.iloc[i] if i<len(ivq) else 0),(soq.iloc[i] if i<len(soq) else 0)
        if p==0: return "✅ No Action"
        if pd.notna(e) and e<=PO_EXPIRY_ALERT and iv==0 and s>0: return "🔴 URGENT — PO EXPIRING, BILL NOW"
        if pd.notna(e) and e<0 and iv==0: return "🔴 PO EXPIRED — CONTACT CUSTOMER"
        if s>=p and iv==0: return "🟢 BILL NOW — STOCK AVAILABLE"
        if s>0 and iv>0 and iv<sq: return "🟡 COMPLETE BILLING — PARTIAL DONE"
        if s==0: return "🔴 ARRANGE STOCK FIRST"
        if s<p: return "🟠 PARTIAL STOCK — BILL AVAILABLE QTY"
        return "⚪ REVIEW"
    df["Action Required"] = [act(i) for i in range(len(df))]
    df["Invoiced %"] = (ivq / soq.replace(0, None) * 100).round(1)

    def priority(i):
        e = ed.iloc[i] if i<len(ed) else None
        d, pv_v, ss_v = df["Days Open"].iloc[i], pv.iloc[i], df["Stock Status"].iloc[i]
        if pd.notna(e) and e<0:                return "P1 — PO Expired"
        if pd.notna(e) and e<=PO_EXPIRY_ALERT: return "P1 — Expiring Soon"
        if pd.notna(d) and d>60:               return "P1 — Overdue 60+ Days"
        if ss_v=="Yet to Bill":                return "P1 — Bill Now"
        if pv_v>=100000:                       return "P1 — High Value"
        if pd.notna(e) and e<=30:              return "P2 — Expiring in 30d"
        if pd.notna(d) and d>30:               return "P2 — Aging 31-60 Days"
        if ss_v=="Stock Not Available":        return "P2 — Arrange Stock"
        if pv_v>=25000:                        return "P2 — Medium Value"
        return "P3 — Monitor"
    df["Priority"] = [priority(i) for i in range(len(df))]
    df.drop(columns=["_mat","_plant","_so"], inplace=True, errors="ignore")
    return df

def build_branch_transfer(stk_raw, sal_raw, tr_raw):
    if not len(stk_raw): return {}
    stk = stk_raw.copy()
    stk["_p"] = _plant(stk["WERKS"].astype(str)); stk["_m"] = _norm(stk["MATNR"])
    stk["Stock"] = pd.to_numeric(stk.get("QUANTITY_END_OF_PERIOD", 0), errors="coerce").fillna(0)
    stk["Branch Name"] = stk.get("BRANCH_NAM", stk["_p"]).fillna(stk["_p"]) if "BRANCH_NAM" in stk.columns else stk["_p"]
    sg = stk.groupby(["_p","_m"]).agg(Stock=("Stock","sum"), Branch_Name=("Branch Name","first"), Material=("MATNR","first")).reset_index()

    tg = pd.DataFrame()
    if len(tr_raw) and "BUYINGPLANT" in tr_raw.columns:
        tr = tr_raw.copy(); tr["_p"] = _plant(tr["BUYINGPLANT"].astype(str)); tr["_m"] = _norm(tr["MATNR"])
        tr["_f"] = pd.to_numeric(tr["FKIMG"], errors="coerce").fillna(0)
        tg = tr.groupby(["_p","_m"]).agg(In_Transit=("_f","sum")).reset_index()

    vg = pd.DataFrame()
    if len(sal_raw) and "FKIMG" in sal_raw.columns:
        sv = sal_raw.copy(); sv["_p"] = _plant(sv["WERKS"].astype(str)); sv["_m"] = _norm(sv["MATNR"])
        sv["_f"] = pd.to_numeric(sv["FKIMG"], errors="coerce").fillna(0); sv = sv[sv["_f"]>0]
        vg = sv.groupby(["_p","_m"]).agg(Total_Sold=("_f","sum")).reset_index()
        vg["Avg Monthly Sales"] = (vg["Total_Sold"] / (SALES_DAYS/30)).round(1)

    m = sg.merge(tg[["_p","_m","In_Transit"]].rename(columns={"In_Transit":"In Transit"}), on=["_p","_m"], how="left") if len(tg) else sg.assign(**{"In Transit":0})
    m["In Transit"] = m["In Transit"].fillna(0)
    m["Total Available"] = m["Stock"] + m["In Transit"]
    m = m.merge(vg[["_p","_m","Total_Sold","Avg Monthly Sales"]], on=["_p","_m"], how="left") if len(vg) else m.assign(**{"Total_Sold":0,"Avg Monthly Sales":0})
    m[["Total_Sold","Avg Monthly Sales"]] = m[["Total_Sold","Avg Monthly Sales"]].fillna(0)
    m["Branch Name"] = m["Branch_Name"]; m.drop(columns=["Branch_Name"], inplace=True, errors="ignore")
    m["Predicted Demand (3M)"] = (m["Avg Monthly Sales"] * PREDICT_MONTHS).round(0)
    m["Stock Gap"] = (m["Total Available"] - m["Predicted Demand (3M)"]).round(0)
    m["DOH (days)"] = m.apply(lambda x: round(x["Stock"]/(x["Avg Monthly Sales"]/30),1) if x["Avg Monthly Sales"]>0 else 999, axis=1)

    def doh_l(d): return "NO DATA" if d==999 else "CRITICAL" if d<DOH_CRITICAL else "LOW" if d<DOH_LOW else "HEALTHY" if d<DOH_SURPLUS else "SURPLUS"
    m["DOH Status"] = m["DOH (days)"].apply(doh_l)

    def tf(row):
        pred,avail,stk,tr = row["Predicted Demand (3M)"],row["Total Available"],row["Stock"],row["In Transit"]
        if pred==0: return "No Sales Data"
        if avail>=pred: return "Transit Covering Gap" if stk<pred and tr>0 else "Sufficient"
        return "Short Even with Transit" if stk<pred and tr>0 else "Transfer Needed"
    m["Transfer Flag"] = m.apply(tf, axis=1)

    surplus = m[m["DOH Status"]=="SURPLUS"].copy()
    needy   = m[m["Transfer Flag"].isin(["Transfer Needed","Short Even with Transit"])].copy()
    suggestions = []
    for _, nr in needy.iterrows():
        donors = surplus[(surplus["_m"]==nr["_m"]) & (surplus["_p"]!=nr["_p"])].sort_values("Stock", ascending=False)
        if len(donors):
            donor = donors.iloc[0]; gap = abs(nr["Stock Gap"]); xfer = min(gap, donor["Stock"]*0.5)
            suggestions.append({"material":nr["Material"],"needy_branch":nr["Branch Name"],"needy_stock":int(nr["Stock"]),"needy_transit":int(nr["In Transit"]),"needy_gap":int(gap),"donor_branch":donor["Branch Name"],"donor_stock":int(donor["Stock"]),"donor_doh":donor["DOH (days)"],"suggest_xfer_qty":int(xfer),"after_xfer":int(nr["Total Available"]+xfer),"flag":nr["Transfer Flag"]})

    branch_summary = m.groupby(["_p","Branch Name"]).agg(
        total_skus=("_m","count"), need_transfer=("Transfer Flag",lambda x:(x=="Transfer Needed").sum()),
        short_transit=("Transfer Flag",lambda x:(x=="Short Even with Transit").sum()),
        transit_ok=("Transfer Flag",lambda x:(x=="Transit Covering Gap").sum()),
        sufficient=("Transfer Flag",lambda x:(x=="Sufficient").sum()),
        stock=("Stock","sum"), in_transit=("In Transit","sum"),
        total_available=("Total Available","sum"), predicted_3m=("Predicted Demand (3M)","sum"), stock_gap=("Stock Gap","sum"),
    ).reset_index().drop(columns=["_p"], errors="ignore").sort_values("need_transfer", ascending=False)

    m.drop(columns=["_p","_m"], inplace=True, errors="ignore")
    return {"detail":m.to_dict(orient="records"),"suggestions":suggestions,"branch_summary":branch_summary.fillna(0).to_dict(orient="records")}

def build_summary(df, bt):
    if df.empty: return {}
    pv  = pd.to_numeric(df["Total Pending Value"], errors="coerce").fillna(0)
    pq  = pd.to_numeric(df["Pending Qty."], errors="coerce").fillna(0)
    soq = pd.to_numeric(df["SO Qty"], errors="coerce").fillna(0)
    ivq = pd.to_numeric(df["Invoice Qty."], errors="coerce").fillna(0)
    sv  = pd.to_numeric(df["Total SO Value"], errors="coerce").fillna(0)
    ed  = pd.to_numeric(df.get("Days to PO Expiry", pd.Series(dtype=float)), errors="coerce")
    ss  = df.get("Stock Status", pd.Series(dtype=str))
    bill_mask = df["Action Required"].isin(["🟢 BILL NOW — STOCK AVAILABLE","🔴 URGENT — PO EXPIRING, BILL NOW"])

    ytb = df[ss=="Yet to Bill"].copy()
    ytb_pv = pd.to_numeric(ytb["Total Pending Value"], errors="coerce").fillna(0)
    ytb_pq = pd.to_numeric(ytb["Pending Qty."], errors="coerce").fillna(0)
    top_customers = []
    if len(ytb):
        ytb["_pv"]=ytb_pv; ytb["_pq"]=ytb_pq; ytb["_do"]=pd.to_numeric(ytb["Days Open"],errors="coerce").fillna(0)
        cg = ytb.groupby("Customer Name").agg(orders=("PO No.","count"),materials=("Material","nunique"),pending_qty=("_pq","sum"),value=("_pv","sum"),max_days=("_do","max")).reset_index().sort_values("value",ascending=False).head(15)
        for _,r in cg.iterrows():
            top_customers.append({"customer":r["Customer Name"],"orders":int(r["orders"]),"materials":int(r["materials"]),"pending_qty":int(r["pending_qty"]),"value":float(r["value"]),"value_fmt":_fmt_cr(r["value"]),"max_days":int(r["max_days"]),"is_total":False})
        top_customers.append({"customer":"TOTAL","orders":int(cg["orders"].sum()),"materials":int(cg["materials"].sum()),"pending_qty":int(cg["pending_qty"].sum()),"value":float(cg["value"].sum()),"value_fmt":_fmt_cr(cg["value"].sum()),"max_days":int(cg["max_days"].max()),"is_total":True})

    expiry_groups = []
    def eg(d):
        if pd.isna(d): return "No Expiry Date"
        if d<0: return "Already Expired"
        if d<=PO_EXPIRY_ALERT: return f"Expiring in ≤{PO_EXPIRY_ALERT} Days"
        if d<=30: return "Expiring in 6-30 Days"
        return "Safe (>30 Days)"
    df2=df.copy(); df2["_eg"]=ed.apply(eg); df2["_pv"]=pv
    epvt=df2.groupby("_eg").agg(Count=("_eg","count"),PV=("_pv","sum")).reset_index()
    for o in ["Already Expired",f"Expiring in ≤{PO_EXPIRY_ALERT} Days","Expiring in 6-30 Days","Safe (>30 Days)","No Expiry Date"]:
        row=epvt[epvt["_eg"]==o]
        if len(row): expiry_groups.append({"label":o,"count":int(row.iloc[0]["Count"]),"value_fmt":_fmt_cr(row.iloc[0]["PV"])})

    branch_col = "Branch Name" if "Branch Name" in df.columns else "Plant"
    branch_agg = df.groupby(branch_col).agg(
        total_pos=("PO No.","count"),
        pending_qty=("Pending Qty.",lambda x:pd.to_numeric(x,errors="coerce").fillna(0).sum()),
        pending_value=("Total Pending Value",lambda x:pd.to_numeric(x,errors="coerce").fillna(0).sum()),
        p1_count=("Priority",lambda x:x.str.startswith("P1").sum()),
    ).reset_index().rename(columns={branch_col:"branch"}).sort_values("pending_value",ascending=False).head(15)

    bt_summary = {}
    if bt and "branch_summary" in bt:
        bt_summary = {"need_transfer":sum(b.get("need_transfer",0) for b in bt["branch_summary"]),"suggestions_count":len(bt.get("suggestions",[]))}

    return {
        "total_pos":int(len(df)), "p1_count":int(df["Priority"].str.startswith("P1").sum()),
        "p2_count":int(df["Priority"].str.startswith("P2").sum()), "p3_count":int(df["Priority"].str.startswith("P3").sum()),
        "expiring_soon":int((pd.notna(ed)&(ed>=0)&(ed<=PO_EXPIRY_ALERT)).sum()), "expired":int((pd.notna(ed)&(ed<0)).sum()),
        "pending_qty":int(pq.sum()), "pending_value":_fmt_cr(pv.sum()),
        "total_so_value":_fmt_cr(sv.sum()), "overall_invoiced_pct":round(ivq.sum()/soq.sum()*100,1) if soq.sum()>0 else 0,
        "bill_today_value":_fmt_cr(pv[bill_mask].sum()), "bill_today_qty":int(pq[bill_mask].sum()),
        "stock_not_avail":int((ss=="Stock Not Available").sum()), "yet_to_bill":int((ss=="Yet to Bill").sum()),
        "yet_to_bill_value":_fmt_cr(ytb_pv.sum()), "yet_to_bill_qty":int(ytb_pq.sum()),
        "aging_counts":df["Aging Bucket"].value_counts().to_dict(),
        "priority_counts":df["Priority"].value_counts().to_dict(),
        "action_counts":df["Action Required"].value_counts().to_dict(),
        "expiry_groups":expiry_groups, "top_customers":top_customers,
        "branch_transfer":bt_summary, "branch_summary":branch_agg.to_dict(orient="records"),
        "top_p1":df[df["Priority"].str.startswith("P1")].head(10)[[
            "Plant","Customer Name","PO No.","Material","Desc.",
            "Pending Qty.","Total Pending Value","Days to PO Expiry",
            "Aging Bucket","Priority","Action Required","Stock Status"
        ]].fillna("").to_dict(orient="records"),
    }

def generate_excel(df, bt, brand):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.utils.dataframe import dataframe_to_rows

    def _thin(c="CCCCCC"):
        s=Side(style="thin",color=c); return Border(left=s,right=s,top=s,bottom=s)
    def _hdr(ws,r,c,v,bg,fg="FFFFFF",size=9):
        cell=ws.cell(row=r,column=c,value=v); cell.fill=PatternFill("solid",start_color=bg)
        cell.font=Font(bold=True,color=fg,name="Calibri",size=size)
        cell.alignment=Alignment(horizontal="center",vertical="center",wrap_text=True); cell.border=_thin(); return cell
    def _cell(ws,r,c,v,bg="FFFFFF",fg="000000",bold=False,fmt=None,align="left"):
        cell=ws.cell(row=r,column=c,value=v); cell.fill=PatternFill("solid",start_color=bg)
        cell.font=Font(bold=bold,color=fg,name="Calibri",size=9)
        cell.alignment=Alignment(horizontal=align,vertical="center"); cell.border=_thin()
        if fmt: cell.number_format=fmt; return cell

    AGING_C={"0-15 Days":("FFFFFF","000000"),"16-30 Days":("FFFFFF","000000"),"31-45 Days":("FFF3CD","856404"),"46-60 Days":("FFE0B2","7B3F00"),"60+ Days (Critical)":("FFCDD2","B71C1C"),"Unknown":("F5F5F5","888888")}
    SS_C={"Yet to Bill":("E8F5E9","000000"),"Stock Not Available":("FFCDD2","000000"),"No Pending Qty":("F5F5F5","000000")}
    ACT_C={"🟢 BILL NOW — STOCK AVAILABLE":("E8F5E9","000000"),"🔴 URGENT — PO EXPIRING, BILL NOW":("FFCDD2","000000"),"🔴 PO EXPIRED — CONTACT CUSTOMER":("FFCDD2","000000"),"🟡 COMPLETE BILLING — PARTIAL DONE":("FFF9C4","000000"),"🔴 ARRANGE STOCK FIRST":("FFCDD2","000000"),"🟠 PARTIAL STOCK — BILL AVAILABLE QTY":("FFE0B2","000000"),"✅ No Action":("F5F5F5","000000"),"⚪ REVIEW":("F5F5F5","000000")}
    PRI_C={"P1 — PO Expired":("FFCDD2","000000"),"P1 — Expiring Soon":("FFCDD2","000000"),"P1 — Overdue 60+ Days":("FFCDD2","000000"),"P1 — Bill Now":("FFCDD2","000000"),"P1 — High Value":("FFCDD2","000000"),"P2 — Expiring in 30d":("FFE0B2","000000"),"P2 — Aging 31-60 Days":("FFE0B2","000000"),"P2 — Arrange Stock":("FFE0B2","000000"),"P2 — Medium Value":("FFF9C4","000000"),"P3 — Monitor":("FFFFFF","000000")}
    TF_C={"Transfer Needed":("FFCDD2","000000"),"Short Even with Transit":("FFE0B2","000000"),"Transit Covering Gap":("FFF9C4","000000"),"Sufficient":("FFFFFF","000000"),"No Sales Data":("F5F5F5","000000")}

    wb = Workbook()
    ws1=wb.active; ws1.title="PO Tracker"; ws1.sheet_properties.tabColor="1F4E79"
    DATE_C={"PO Date","PO Expiry","SO Date","Invoice date"}
    INT_C={"SO Qty","Invoice Qty.","Pending Qty.","Days Open","Stock","Days to PO Expiry"}
    FLOAT_C={"SO unit Price","Total SO Value","Inv Unit Price","Total Inv Value","Total Pending Value","ARP Price"}
    KEEP_COLS = ["Plant","Customer Name","Customer Code","PO No.","PO Date","PO Expiry","Pur.Grp.","Material","Desc.","Sales Order","SO Date","SO Qty","SO unit Price","Total SO Value","Invoice No.","Invoice date","Invoice Qty.","Inv Unit Price","Total Inv Value","Pending Qty.","Total Pending Value","Status","Branch Name","ARP Price","Stock","Champion Name","Courier Partner","Docket Number","POD Start Date","POD End Date","Ship City","Days Open","Days to PO Expiry","Aging Bucket","Stock Status","Priority","Action Required","Invoiced %"]
    export_df = df[[c for c in KEEP_COLS if c in df.columns]].copy()
    for col in DATE_C:
        if col in export_df.columns: export_df[col]=pd.to_datetime(export_df[col],errors="coerce").dt.strftime("%d-%b-%Y")
    cols=list(export_df.columns)
    for ri,rd in enumerate(dataframe_to_rows(export_df,index=False,header=True),1):
        for ci,v in enumerate(rd,1): ws1.cell(row=ri,column=ci,value=v)
    HC={"Priority":"B71C1C","Action Required":"B71C1C","Stock Status":"4E342E","Aging Bucket":"4E342E","Days to PO Expiry":"4E342E","Days Open":"4E342E","Branch Name":"2E7D32","ARP Price":"2E7D32","Stock":"2E7D32"}
    for cell in ws1[1]:
        bg=HC.get(cell.value,"1F4E79"); cell.fill=PatternFill("solid",start_color=bg)
        cell.font=Font(bold=True,color="FFFFFF",name="Calibri",size=9)
        cell.alignment=Alignment(horizontal="center",vertical="center",wrap_text=True); cell.border=_thin()
    ws1.row_dimensions[1].height=40
    def ci(n,c=cols): return c.index(n)+1 if n in c else None
    ss_c=ci("Stock Status");ar_c=ci("Action Required");ag_c=ci("Aging Bucket");ex_c=ci("Days to PO Expiry");pr_c=ci("Priority")
    int_ci=[ci(c) for c in INT_C if c in cols]; float_ci=[ci(c) for c in FLOAT_C if c in cols]
    for row in ws1.iter_rows(min_row=2,max_row=ws1.max_row):
        pr_v=str(row[pr_c-1].value) if pr_c else ""; rbg="FFF5F5" if pr_v.startswith("P1") else "FFFFFF"
        for cell in row:
            cell.font=Font(name="Calibri",size=9,color="000000"); cell.border=_thin()
            cell.alignment=Alignment(vertical="center"); cell.fill=PatternFill("solid",start_color=rbg)
            if cell.column in int_ci and cell.value is not None:
                try: cell.value=int(float(str(cell.value)))
                except: pass
                cell.number_format="#,##0"
            if cell.column in float_ci and cell.value is not None: cell.number_format="₹#,##0.00"
            if ss_c and cell.column==ss_c and cell.value:
                bg,fg=SS_C.get(str(cell.value),("FFFFFF","000000")); cell.fill=PatternFill("solid",start_color=bg); cell.font=Font(name="Calibri",size=9,bold=True,color=fg); cell.alignment=Alignment(horizontal="center",vertical="center")
            if ar_c and cell.column==ar_c and cell.value:
                bg,fg=ACT_C.get(str(cell.value),("FFFFFF","000000")); cell.fill=PatternFill("solid",start_color=bg); cell.font=Font(name="Calibri",size=9,bold=True,color=fg); cell.alignment=Alignment(horizontal="center",vertical="center")
            if ag_c and cell.column==ag_c and cell.value:
                bg,fg=AGING_C.get(str(cell.value),("FFFFFF","000000")); cell.fill=PatternFill("solid",start_color=bg); cell.font=Font(name="Calibri",size=9,color=fg); cell.alignment=Alignment(horizontal="center",vertical="center")
            if pr_c and cell.column==pr_c and cell.value:
                bg,fg=PRI_C.get(str(cell.value),("FFFFFF","000000")); cell.fill=PatternFill("solid",start_color=bg); cell.font=Font(name="Calibri",size=9,bold=True,color=fg); cell.alignment=Alignment(horizontal="center",vertical="center")
            if ex_c and cell.column==ex_c and cell.value is not None:
                try:
                    d=int(cell.value)
                    if d<0: cell.fill=PatternFill("solid",start_color="FFCDD2"); cell.font=Font(name="Calibri",size=9,bold=True,color="000000")
                    elif d<=PO_EXPIRY_ALERT: cell.fill=PatternFill("solid",start_color="FFE0B2"); cell.font=Font(name="Calibri",size=9,bold=True,color="000000")
                except: pass
    WD={"Plant":8,"Customer Name":22,"PO No.":14,"Pur.Grp.":8,"Material":20,"Desc.":28,"SO Qty":9,"Invoice Qty.":11,"Pending Qty.":11,"Total Pending Value":17,"Branch Name":16,"Stock":10,"Days Open":10,"Days to PO Expiry":15,"Aging Bucket":18,"Stock Status":17,"Priority":20,"Action Required":30,"Invoiced %":11,"Champion Name":18,"Courier Partner":18,"Docket Number":20}
    for i,c in enumerate(cols,1): ws1.column_dimensions[get_column_letter(i)].width=WD.get(c,13)
    ws1.freeze_panes="A2"; ws1.auto_filter.ref=ws1.dimensions

    ws2=wb.create_sheet("Branch Transfer Planner"); ws2.sheet_properties.tabColor="2E7D32"
    if bt and "branch_summary" in bt and bt["branch_summary"]:
        ws2.cell(row=1,column=1,value="BRANCH TRANSFER PLANNER").font=Font(bold=True,size=13,color="2E7D32",name="Calibri")
        ws2.cell(row=2,column=1,value=f"As of {date.today().strftime('%d %b %Y')} | Brand:{brand} | Sales:last {SALES_DAYS}d | Predict:{PREDICT_MONTHS}M").font=Font(size=9,italic=True,color="595959",name="Calibri")
        ws2.cell(row=4,column=1,value="SECTION 1 — BRANCH SUMMARY").font=Font(bold=True,size=11,color="2E7D32",name="Calibri")
        bs_hdrs=["Branch","Total SKUs","Need Transfer ⚠","Short+Transit","Transit OK","Sufficient","Stock (Units)","In Transit","Total Available","Predicted 3M Demand","Stock Gap"]
        for ci2,h in enumerate(bs_hdrs,1): _hdr(ws2,6,ci2,h,"2E7D32"); ws2.row_dimensions[6].height=30
        for ri2,row in enumerate(bt["branch_summary"],7):
            nt=int(row.get("need_transfer",0)); gap=float(row.get("stock_gap",0))
            vals=[row.get("Branch Name",""),int(row.get("total_skus",0)),nt,int(row.get("short_transit",0)),int(row.get("transit_ok",0)),int(row.get("sufficient",0)),int(row.get("stock",0)),int(row.get("in_transit",0)),int(row.get("total_available",0)),int(row.get("predicted_3m",0)),int(gap)]
            for ci2,v in enumerate(vals,1):
                if ci2==3 and nt>0: _cell(ws2,ri2,ci2,v,bg="FFCDD2",bold=True,fmt="#,##0" if ci2>1 else None,align="center" if ci2>1 else "left")
                elif ci2==3: _cell(ws2,ri2,ci2,v,bg="E8F5E9",fmt="#,##0" if ci2>1 else None,align="center" if ci2>1 else "left")
                elif ci2==11 and gap<0: _cell(ws2,ri2,ci2,v,bg="FFCDD2",bold=True,fmt="#,##0",align="center")
                elif ci2==11: _cell(ws2,ri2,ci2,v,bg="E8F5E9",fmt="#,##0",align="center")
                else: _cell(ws2,ri2,ci2,v,fmt="#,##0" if ci2>1 else None,align="left" if ci2==1 else "center")
            ws2.row_dimensions[ri2].height=20
        if bt.get("suggestions"):
            sec2=7+len(bt["branch_summary"])+2
            ws2.cell(row=sec2,column=1,value="SECTION 2 — TRANSFER SUGGESTIONS").font=Font(bold=True,size=11,color="B71C1C",name="Calibri")
            sug_hdrs=["Material","Needy Branch","Needy Stock","In Transit","Gap","Donor Branch","Donor Stock","Donor DOH","Suggest Xfer","After Xfer","Flag"]
            for ci2,h in enumerate(sug_hdrs,1): _hdr(ws2,sec2+2,ci2,h,"B71C1C"); ws2.row_dimensions[sec2+2].height=26
            for ri2,sug in enumerate(bt["suggestions"],sec2+3):
                vals=[sug.get("material",""),sug.get("needy_branch",""),int(sug.get("needy_stock",0)),int(sug.get("needy_transit",0)),int(sug.get("needy_gap",0)),sug.get("donor_branch",""),int(sug.get("donor_stock",0)),sug.get("donor_doh",0),int(sug.get("suggest_xfer_qty",0)),int(sug.get("after_xfer",0)),sug.get("flag","")]
                for ci2,v in enumerate(vals,1):
                    if ci2==11:
                        bg,fg=TF_C.get(str(v),("FFFFFF","000000")); _cell(ws2,ri2,ci2,v,bg=bg,fg=fg,bold=True,align="center")
                    else: _cell(ws2,ri2,ci2,v,fmt="#,##0" if ci2 in[3,4,5,7,9,10] else None,align="left" if ci2<=2 else "center")
                ws2.row_dimensions[ri2].height=18
        for c,w in [(1,22),(2,22),(3,14),(4,12),(5,12),(6,22),(7,14),(8,12),(9,14),(10,14),(11,22)]:
            ws2.column_dimensions[get_column_letter(c)].width=w
        ws2.freeze_panes="A7"

    ws3=wb.create_sheet("Summary Dashboard"); ws3.sheet_properties.tabColor="4E342E"
    pv=pd.to_numeric(df["Total Pending Value"],errors="coerce").fillna(0)
    pq2=pd.to_numeric(df["Pending Qty."],errors="coerce").fillna(0)
    sv2=pd.to_numeric(df["Total SO Value"],errors="coerce").fillna(0)
    iq=pd.to_numeric(df["Invoice Qty."],errors="coerce").fillna(0)
    soq2=pd.to_numeric(df["SO Qty"],errors="coerce").fillna(0)
    exp=pd.to_numeric(df.get("Days to PO Expiry",pd.Series(dtype=float)),errors="coerce")
    ss2=df.get("Stock Status",pd.Series(dtype=str))
    ws3["A1"]="PO TRACKER — EXECUTIVE SUMMARY"; ws3["A1"].font=Font(bold=True,size=15,color="1F4E79",name="Calibri")
    ws3["A2"]=f"As of {date.today().strftime('%d %b %Y')} | Brand:{brand} | Showing OPEN + PENDING orders only"
    ws3["A2"].font=Font(size=9,italic=True,color="888888",name="Calibri")
    kpis=[
        ("Total Open/Pending Orders",len(df),"orders","1F4E79"),
        ("Total Pending Value",pv.sum(),"₹","B71C1C"),
        ("Total Pending Qty",int(pq2.sum()),"units","2E7D32"),
        ("Total SO Value",sv2.sum(),"₹","1B5E20"),
        ("Overall Invoiced %",f"{iq.sum()/soq2.sum()*100:.1f}%" if soq2.sum() else "N/A","","4A148C"),
        ("─── BILLING STATUS ───","","","888888"),
        ("🟢 Yet to Bill (Stock Ready)",int((ss2=="Yet to Bill").sum()),"orders","1B5E20"),
        ("🟢 Value Can Bill TODAY",pv[ss2=="Yet to Bill"].sum(),"₹","1B5E20"),
        ("🟢 Qty Can Bill TODAY",int(pq2[ss2=="Yet to Bill"].sum()),"units","1B5E20"),
        ("🔴 Stock Not Available",int((ss2=="Stock Not Available").sum()),"orders","B71C1C"),
        ("─── PO EXPIRY ───","","","888888"),
        ("🔴 POs Already Expired",int((exp<0).sum()),"POs","B71C1C"),
        (f"🔴 Expiring ≤{PO_EXPIRY_ALERT} Days",int(((exp>=0)&(exp<=PO_EXPIRY_ALERT)).sum()),"POs","C62828"),
        ("🟡 Expiring in 6-30 Days",int(((exp>PO_EXPIRY_ALERT)&(exp<=30)).sum()),"POs","827717"),
        ("─── AGING ───","","","888888"),
        ("⚠ Critical 60+ Days Open",int((pd.to_numeric(df["Days Open"],errors="coerce").fillna(0)>60).sum()),"orders","B71C1C"),
        ("─── BRANCH TRANSFER ───","","","888888"),
        ("Branches Needing Transfer",sum(b.get("need_transfer",0) for b in bt.get("branch_summary",[])) if bt else 0,"branches","B71C1C"),
    ]
    for i,(label,value,unit,color) in enumerate(kpis,4):
        if label.startswith("───"):
            cell=ws3.cell(row=i,column=1,value=label); cell.font=Font(name="Calibri",size=9,bold=True,color=color,italic=True)
            cell.fill=PatternFill("solid",start_color="F5F5F5"); cell.border=_thin()
            ws3.merge_cells(start_row=i,start_column=1,end_row=i,end_column=3); ws3.row_dimensions[i].height=16; continue
        vs=f"₹{value:,.0f}" if unit=="₹" and isinstance(value,float) else str(value)
        _cell(ws3,i,1,label,bg="FAFAFA",fg="444444"); _cell(ws3,i,2,vs,bg="FFFFFF",fg="000000",bold=True,align="center"); _cell(ws3,i,3,unit if unit not in["₹",""] else "",bg="FAFAFA",fg="888888")
        ws3.cell(row=i,column=1).font=Font(name="Calibri",size=10,color="444444")
        ws3.cell(row=i,column=2).font=Font(name="Calibri",size=13,bold=True,color=color); ws3.row_dimensions[i].height=24
    ws3.column_dimensions["A"].width=32; ws3.column_dimensions["B"].width=18; ws3.column_dimensions["C"].width=12

    buf=io.BytesIO(); wb.save(buf); buf.seek(0)
    return buf

def _fetch_all(brand, today, from_dt):
    """Fetch BOS + Stock + Sales + Transit in parallel."""
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        f_bos = ex.submit(fetch_bos, brand, from_dt, today)
        f_stk = ex.submit(fetch_stock, brand, today)
        f_sal = ex.submit(fetch_sales, brand, today)
        f_tr  = ex.submit(fetch_transit, brand, today)
        bos_raw = f_bos.result()
        stk     = f_stk.result()
        sal     = f_sal.result()
        tr      = f_tr.result()
    return bos_raw, stk, sal, tr

@po_tracker_bp.route("/report", methods=["GET"])
def get_report():
    brand   = request.args.get("brand","JBL").upper()
    today   = request.args.get("date", date.today().strftime("%Y%m%d"))
    from_dt = request.args.get("from", _default_from())
    try:
        logger.info("[PO Tracker] brand=%s from=%s to=%s", brand, from_dt, today)
        bos_raw, stk, sal, tr = _fetch_all(brand, today, from_dt)
        if bos_raw.empty: return jsonify({"error": f"No data for brand {brand}"}), 404
        bos = map_bos_cols(bos_raw)
        df  = enrich(bos, stk, sal)
        if brand.upper() != "ALL" and "Pur.Grp." in df.columns:
            df = df[df["Pur.Grp."].astype(str).str.strip().str.upper() == brand.upper()]
        if df.empty: return jsonify({"error": "No OPEN/PENDING POs found for selected date range"}), 404
        bt  = build_branch_transfer(stk, sal, tr)
        summary = build_summary(df, bt)
        summary["brand"] = brand; summary["as_of"] = date.today().strftime("%d %b %Y")
        return jsonify({"status":"success","summary":summary,"branch_transfer":bt if bt else {}})
    except Exception as e:
        logger.error("[PO Tracker] Error: %s", e, exc_info=True)
        return jsonify({"error": str(e)}), 500

@po_tracker_bp.route("/download", methods=["GET"])
def download_excel():
    brand   = request.args.get("brand","JBL").upper()
    today   = request.args.get("date", date.today().strftime("%Y%m%d"))
    from_dt = request.args.get("from", _default_from())
    try:
        bos_raw, stk, sal, tr = _fetch_all(brand, today, from_dt)
        if bos_raw.empty: return jsonify({"error": f"No data for {brand}"}), 404
        bos = map_bos_cols(bos_raw)
        df  = enrich(bos, stk, sal)
        if brand.upper() != "ALL" and "Pur.Grp." in df.columns:
            df = df[df["Pur.Grp."].astype(str).str.strip().str.upper() == brand.upper()]
        bt  = build_branch_transfer(stk, sal, tr)
        buf = generate_excel(df, bt, brand)
        fname = f"PO_Tracker_{brand}_{date.today().strftime('%d%b%Y')}.xlsx"
        return send_file(buf, as_attachment=True, download_name=fname,
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except Exception as e:
        logger.error("[PO Tracker] Download error: %s", e, exc_info=True)
        return jsonify({"error": str(e)}), 500

def _fetch_context(brand, today):
    """Fetch Stock + Sales + Transit in parallel (used to enrich an uploaded PO file)."""
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        f_stk = ex.submit(fetch_stock, brand, today)
        f_sal = ex.submit(fetch_sales, brand, today)
        f_tr  = ex.submit(fetch_transit, brand, today)
        return f_stk.result(), f_sal.result(), f_tr.result()

def _process_upload(brand):
    """Shared by /upload-report and /upload-download: parse the uploaded Excel,
    enrich with live Stock/Sales/Transit, return (df, bt) or raise ValueError."""
    f = request.files.get("file")
    if not f:
        raise ValueError("No file uploaded")
    bos_raw = parse_uploaded_bos(f)
    if bos_raw.empty:
        raise ValueError("Uploaded file has no rows")
    today = date.today().strftime("%Y%m%d")
    stk, sal, tr = _fetch_context(brand, today)
    bos = map_bos_cols(bos_raw)
    df = enrich(bos, stk, sal)
    if brand.upper() != "ALL" and "Pur.Grp." in df.columns:
        df = df[df["Pur.Grp."].astype(str).str.strip().str.upper() == brand.upper()]
    if df.empty:
        raise ValueError("No OPEN/PENDING POs found in uploaded file")
    bt = build_branch_transfer(stk, sal, tr)
    return df, bt

@po_tracker_bp.route("/upload-report", methods=["POST"])
def upload_report():
    brand = request.form.get("brand", "JBL").upper()
    try:
        df, bt = _process_upload(brand)
        summary = build_summary(df, bt)
        summary["brand"] = brand; summary["as_of"] = date.today().strftime("%d %b %Y")
        return jsonify({"status": "success", "summary": summary, "branch_transfer": bt if bt else {}})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("[PO Tracker] Upload error: %s", e, exc_info=True)
        return jsonify({"error": str(e)}), 500

@po_tracker_bp.route("/upload-download", methods=["POST"])
def upload_download():
    brand = request.form.get("brand", "JBL").upper()
    try:
        df, bt = _process_upload(brand)
        buf = generate_excel(df, bt, brand)
        fname = f"PO_Tracker_{brand}_{date.today().strftime('%d%b%Y')}.xlsx"
        return send_file(buf, as_attachment=True, download_name=fname,
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("[PO Tracker] Upload-download error: %s", e, exc_info=True)
        return jsonify({"error": str(e)}), 500

@po_tracker_bp.route("/brands", methods=["GET"])
def get_brands():
    """Same access rule as the Profile page's Data Access card:
    admin/manager see everything, everyone else only their assigned brands."""
    from data.master_data import PURCHASING_GROUPS
    import services.rbac_service as rbac
    user = rbac.get_user(_get_email())
    if user and user.role in ("admin", "manager", "MD", "developer", "tester"):
        items = [{"value":k,"label":f"{k} — {v}"} for k,v in sorted(PURCHASING_GROUPS.items())]
    else:
        assigned = set(rbac.get_user_brands_by_email(_get_email()))
        items = [{"value":k,"label":f"{k} — {v}"} for k,v in sorted(PURCHASING_GROUPS.items()) if k in assigned]
    return jsonify(items)


# ── Flexible (AI column-detection) upload — any column layout, no fixed
# PO/BOS schema. Kept entirely separate from the fixed flow above so none of
# the existing rigid-schema routes are touched. ─────────────────────────────

_NUMERIC_COMPUTED_COLS = {
    "Live_Stock", "In_Transit", "Recent_Sales", "Total_Available",
    "Requested_Qty", "Stock_Gap",
}


@po_tracker_bp.route("/detect-columns", methods=["POST"])
def detect_columns_route():
    """Step 1 of the flexible flow: upload any Excel, get back the model's
    best guess at what each column means, for the user to review/correct
    before anything is computed."""
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "No file uploaded"}), 400
    try:
        df = pd.read_excel(f)
        if df.empty:
            return jsonify({"error": "Uploaded file has no rows"}), 400
        from services.inventory_ai import detect_column_roles, ROLES
        roles = detect_column_roles(df)
        preview = df.head(5).fillna("").astype(str).to_dict("records")
        return jsonify({
            "columns": list(df.columns), "roles": roles, "available_roles": ROLES,
            "preview": preview, "row_count": len(df),
        })
    except Exception as e:
        logger.error("[PO Tracker] detect-columns error: %s", e, exc_info=True)
        return jsonify({"error": str(e)}), 500


def _flexible_build(request):
    f = request.files.get("file")
    roles_json = request.form.get("roles")
    brand = (request.form.get("brand") or "").upper()
    if not f or not roles_json:
        raise ValueError("file and roles are required")
    df = pd.read_excel(f)
    if df.empty:
        raise ValueError("Uploaded file has no rows")
    role_map = json.loads(roles_json)
    from services.inventory_ai import build_flexible_report
    return build_flexible_report(df, role_map, brand)


@po_tracker_bp.route("/flexible-report", methods=["POST"])
def flexible_report_route():
    """Step 2: same file + the (possibly user-corrected) role map -> a
    computed JSON summary plus a short AI narrative over those numbers."""
    try:
        result = _flexible_build(request)
        from services.inventory_ai import summarize_report
        ai_summary = summarize_report(result["summary"])
        return jsonify({"status": "success", "summary": result["summary"],
                         "ai_summary": ai_summary, "row_count": len(result["rows"])})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("[PO Tracker] flexible-report error: %s", e, exc_info=True)
        return jsonify({"error": str(e)}), 500


@po_tracker_bp.route("/flexible-download", methods=["POST"])
def flexible_download_route():
    """Same computation as /flexible-report, returned as an Excel file."""
    try:
        result = _flexible_build(request)
        brand = (request.form.get("brand") or "ALL").upper()
        from services.pdf_extractor.excel_builder import build_excel_custom
        columns = [
            {"key": c, "label": c.replace("_", " "),
             "type": "number" if c in _NUMERIC_COMPUTED_COLS else "text"}
            for c in result["columns"]
        ]
        buf = build_excel_custom({"Flexible Report": result["rows"]}, columns)
        return send_file(buf, as_attachment=True,
                         download_name=f"Flexible_Inventory_Report_{brand}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error("[PO Tracker] flexible-download error: %s", e, exc_info=True)
        return jsonify({"error": str(e)}), 500