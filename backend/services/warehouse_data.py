"""Where the Warehouse Agent's stock and sales numbers come from — ONE switch.

WAREHOUSE_DATA_SOURCE (backend/.env):
    none            (default) not decided yet: every tool says so, no numbers are produced
    inventory_api   the live REST API the Inventory Hub page uses (blueprints/po_tracker.py)
    sap_hana        SAP HANA, read-only SELECTs (see "sap_hana" below for its settings)
    fixture         canned rows for tests only (never for real users)

The warehouse team decides which source is correct (open question 2026-10-13: the
Inventory Hub API host is unreachable from this server; SAP HANA has MARD stock but
its storage-location / RMA rules have not been agreed). A SAP HANA source gets added
here once they confirm the rules — the tools do not change.

Every source returns DataFrames with these columns:
    stock_frame(brand)  -> brand, material, description, plant, branch, stock
    sales_frame(brand)  -> brand, material, plant, qty           (billed qty, last SALES_DAYS days)
"""
from __future__ import annotations

import logging
import os
from datetime import date

import pandas as pd

logger = logging.getLogger("apex.warehouse_data")

SALES_DAYS = 90
STOCK_COLS = ["brand", "material", "description", "plant", "branch", "stock"]
SALES_COLS = ["brand", "material", "plant", "qty"]


class DataUnavailable(Exception):
    """The source is not configured or cannot be reached — said plainly to the user."""


def source() -> str:
    return os.getenv("WAREHOUSE_DATA_SOURCE", "none").strip().lower()


def as_of() -> str:
    return date.today().isoformat()


def _plant(s):
    return s.astype(str).str.strip().str.split(".").str[0]


# ── inventory_api: same calls as the Inventory Hub page ─────────────────────
def _api_stock(brand):
    from blueprints import po_tracker as pt
    raw = pt.fetch_stock_with_desc(brand, date.today().strftime("%Y%m%d"))
    if raw.empty:
        return pd.DataFrame(columns=STOCK_COLS)
    df = pd.DataFrame({
        "brand": brand,
        "material": raw["MATNR"].astype(str).str.strip(),
        "description": raw["MAKTX"].astype(str).str.strip() if "MAKTX" in raw else "",
        "plant": _plant(raw["WERKS"]),
        "branch": raw["BRANCH_NAM"].fillna("").astype(str).str.strip() if "BRANCH_NAM" in raw else "",
        "stock": pd.to_numeric(raw["QUANTITY_END_OF_PERIOD"], errors="coerce").fillna(0),
    })
    df.loc[df["branch"] == "", "branch"] = df["plant"]
    return df


def _api_sales(brand):
    from blueprints import po_tracker as pt
    raw = pt.fetch_sales(brand, date.today().strftime("%Y%m%d"))   # last pt.SALES_DAYS days
    if raw.empty or "FKIMG" not in raw:
        return pd.DataFrame(columns=SALES_COLS)
    return pd.DataFrame({
        "brand": brand,
        "material": raw["MATNR"].astype(str).str.strip(),
        "plant": _plant(raw["WERKS"]),
        "qty": pd.to_numeric(raw["FKIMG"], errors="coerce").fillna(0),
    })


# ── sap_hana: read-only SELECTs on the S/4 HANA the SAP chat already uses ───
# Stock: NSDM_V_MARD (S/4 compatibility view = current stock). NOT the MARD table:
# its quantity columns are stale on this system (checked 2026-10-13: MARD showed
# 4 / 15 / 1 units where NSDM_V_MARD shows 0).
# Brand = MARC.EKGRP (same codes as data/master_data.PURCHASING_GROUPS).
# Company = T001W.BWKEY -> T001K.BUKRS. Branch = plant name without the company prefix.
# Sales: sapabap1.ztab_salesv1 by MATERIALNO + PLANT over the last SALES_DAYS days.
# Which companies / storage locations / stock types / billing types count is the
# WAREHOUSE TEAM's decision — settings below, defaults copy the Inventory Hub
# (company RPPL) as closely as known: sales storage locations (S*), unrestricted stock,
# invoices minus invoice cancellations.
_HANA_STOCK_FIELDS = {"LABST", "UMLME", "INSME", "EINME", "SPEME", "RETME"}
_CODE_RE = __import__("re").compile(r"^[A-Z0-9]{1,10}$")


def _env_codes(name, default, allowed=None):
    vals = [v.strip().upper() for v in os.getenv(name, default).split(",") if v.strip()]
    bad = [v for v in vals if not _CODE_RE.match(v) or (allowed is not None and v not in allowed)]
    if bad or not vals:
        raise DataUnavailable(f"setting {name} is invalid ({', '.join(bad) or 'empty'})")
    return vals


def hana_settings():
    return {
        "companies": _env_codes("WAREHOUSE_HANA_COMPANIES", "RPPL"),
        "sloc_prefixes": _env_codes("WAREHOUSE_HANA_SLOC_PREFIXES", "S"),
        "stock_fields": _env_codes("WAREHOUSE_HANA_STOCK_FIELDS", "LABST", _HANA_STOCK_FIELDS),
        "sales_add": _env_codes("WAREHOUSE_HANA_SALES_ADD", "M"),
        "sales_subtract": _env_codes("WAREHOUSE_HANA_SALES_SUBTRACT", "N"),
        # material groups (MARA.MATKL) that are not physical stock, e.g. SOFTW (licences),
        # CARE (care packs / warranties) — they never have stock and would top every list
        "exclude_groups": _env_codes("WAREHOUSE_HANA_EXCLUDE_MATKL", "-") if os.getenv("WAREHOUSE_HANA_EXCLUDE_MATKL") else [],
    }


def _exclude_sql(st, matnr_col):
    if not st["exclude_groups"]:
        return ""
    return (f" AND NOT EXISTS (SELECT 1 FROM SAPABAP1.MARA X WHERE X.MANDT='900' AND X.MATNR={matnr_col} "
            f"AND X.MATKL IN ({_in(st['exclude_groups'])}))")


def _in(vals):
    return ",".join(f"'{v}'" for v in vals)       # values already validated by _CODE_RE


def _hana(sql):
    from blueprints.sap import run_hana_query
    assert sql.lstrip().upper().startswith("SELECT")
    rows = run_hana_query(sql)
    if isinstance(rows, dict):
        raise RuntimeError(rows.get("error") or "HANA query failed")
    return rows


def _hana_brands(brands):
    bad = [b for b in brands if not _CODE_RE.match(str(b).upper())]
    if bad:
        raise DataUnavailable(f"invalid brand code(s): {', '.join(bad)}")
    return [str(b).upper() for b in brands]


def _hana_stock_many(brands):
    st, b = hana_settings(), _hana_brands(brands)
    qty = " + ".join(f"M.{f}" for f in st["stock_fields"])
    prefixes = " OR ".join(f"M.LGORT LIKE '{p}%'" for p in st["sloc_prefixes"])
    rows = _hana(
        f"SELECT M.MATNR, MAX(T.MAKTX) AS MAKTX, C.EKGRP, M.WERKS, MAX(W.NAME1) AS PLANT_NAME, SUM({qty}) AS QTY "
        "FROM SAPABAP1.NSDM_V_MARD M "
        "JOIN SAPABAP1.MARC C ON C.MANDT=M.MANDT AND C.MATNR=M.MATNR AND C.WERKS=M.WERKS "
        "JOIN SAPABAP1.T001W W ON W.MANDT=M.MANDT AND W.WERKS=M.WERKS "
        "JOIN SAPABAP1.T001K K ON K.MANDT=W.MANDT AND K.BWKEY=W.BWKEY "
        "LEFT JOIN SAPABAP1.MAKT T ON T.MANDT=M.MANDT AND T.MATNR=M.MATNR AND T.SPRAS='E' "
        f"WHERE M.MANDT='900' AND K.BUKRS IN ({_in(st['companies'])}) AND ({prefixes}) AND ({qty}) <> 0 "
        f"AND C.EKGRP IN ({_in(b)}){_exclude_sql(st, 'M.MATNR')} GROUP BY M.MATNR, C.EKGRP, M.WERKS")
    if not rows:
        return pd.DataFrame(columns=STOCK_COLS)
    df = pd.DataFrame(rows)
    company = tuple(c + " " for c in st["companies"])
    return pd.DataFrame({
        "brand": df["EKGRP"].astype(str),
        "material": df["MATNR"].astype(str).str.strip(),
        "description": df["MAKTX"].fillna("").astype(str).str.strip(),
        "plant": df["WERKS"].astype(str),
        "branch": df["PLANT_NAME"].fillna(df["WERKS"]).astype(str).apply(
            lambda n: n[len(next((c for c in company if n.startswith(c)), "")):].strip() or n),
        "stock": pd.to_numeric(df["QTY"], errors="coerce").fillna(0).astype(float),
    })


def _hana_sales_many(brands):
    st, b = hana_settings(), _hana_brands(brands)
    rows = _hana(
        "SELECT C.EKGRP, S.MATERIALNO, S.PLANT, MAX(T.MAKTX) AS MAKTX, MAX(W.NAME1) AS PLANT_NAME, "
        f"SUM(CASE WHEN S.VBTYP IN ({_in(st['sales_add'])}) THEN S.BILLINGQUANTITY ELSE -S.BILLINGQUANTITY END) AS QTY "
        "FROM SAPABAP1.ZTAB_SALESV1 S "
        "JOIN SAPABAP1.MARC C ON C.MANDT='900' AND C.MATNR=S.MATERIALNO AND C.WERKS=S.PLANT "
        "LEFT JOIN SAPABAP1.MAKT T ON T.MANDT='900' AND T.MATNR=S.MATERIALNO AND T.SPRAS='E' "
        "LEFT JOIN SAPABAP1.T001W W ON W.MANDT='900' AND W.WERKS=S.PLANT "
        f"WHERE S.COMPANY_CODE IN ({_in(st['companies'])}) "
        f"AND S.VBTYP IN ({_in(st['sales_add'] + st['sales_subtract'])}) "
        f"AND S.BILLINGDATE >= TO_VARCHAR(ADD_DAYS(CURRENT_DATE,-{int(SALES_DAYS)}),'YYYYMMDD') "
        f"AND C.EKGRP IN ({_in(b)}){_exclude_sql(st, 'S.MATERIALNO')} GROUP BY C.EKGRP, S.MATERIALNO, S.PLANT")
    if not rows:
        return pd.DataFrame(columns=SALES_COLS)
    df = pd.DataFrame(rows)
    company = tuple(c + " " for c in st["companies"])
    return pd.DataFrame({"brand": df["EKGRP"].astype(str), "material": df["MATERIALNO"].astype(str).str.strip(),
                         "plant": df["PLANT"].astype(str),
                         "qty": pd.to_numeric(df["QTY"], errors="coerce").fillna(0).astype(float),
                         # optional extras: name the item even when it has no stock row (sold out)
                         "description": df["MAKTX"].fillna("").astype(str).str.strip(),
                         "branch": df["PLANT_NAME"].fillna(df["PLANT"]).astype(str).apply(
                             lambda n: n[len(next((c for c in company if n.startswith(c)), "")):].strip() or n)})


# ── fixture: tests only ──────────────────────────────────────────────────────
FIXTURE_STOCK = [
    # brand, material, description, plant, branch, stock
    ("ASD", "90NB0001", "ASUS Vivobook 15 i5", "1302", "Mumbai", 4),
    ("ASD", "90NB0001", "ASUS Vivobook 15 i5", "1600", "Pune", 60),
    ("ASD", "90NB0002", "ASUS ROG Strix G16", "1302", "Mumbai", 0),
    ("LEN", "82XV0001", "Lenovo IdeaPad Slim 3", "1302", "Mumbai", 25),
    ("LEN", "82XV0002", "Lenovo ThinkPad E14", "4401", "Kolkata", 2),
]
FIXTURE_SALES = [
    # brand, material, plant, qty sold in 90 days
    ("ASD", "90NB0001", "1302", 90),     # 1/day  -> min 15, stock 4  -> short 11
    ("ASD", "90NB0001", "1600", 45),     # 0.5/day -> min 7.5, stock 60 -> fine
    ("ASD", "90NB0002", "1302", 30),     # 0.33/day -> min 5, stock 0 -> short 5
    ("LEN", "82XV0001", "1302", 180),    # 2/day  -> min 30, stock 25 -> short 5
    ("LEN", "82XV0002", "4401", 0),      # no sales -> never "low"
]


def _fixture_stock(brand):
    return pd.DataFrame([r for r in FIXTURE_STOCK if r[0] == brand], columns=STOCK_COLS)


def _fixture_sales(brand):
    return pd.DataFrame([r for r in FIXTURE_SALES if r[0] == brand], columns=SALES_COLS)


_SOURCES = {
    "inventory_api": (_api_stock, _api_sales),
    "sap_hana": (lambda b: _hana_stock_many([b]), lambda b: _hana_sales_many([b])),
    "fixture": (_fixture_stock, _fixture_sales),
}
# Sources that can fetch many brands in one query (otherwise one call per brand).
_BULK = {"sap_hana": (_hana_stock_many, _hana_sales_many)}


def _pick():
    src = source()
    if src not in _SOURCES:
        raise DataUnavailable("the warehouse data source has not been set up yet (the warehouse team is "
                              "choosing between the Inventory Hub API and SAP HANA), so no stock figures "
                              "are available")
    return _SOURCES[src]


def stock_frame(brand) -> pd.DataFrame:
    fn = _pick()[0]
    try:
        return fn(brand)
    except DataUnavailable:
        raise
    except Exception as exc:
        logger.error("[Warehouse] stock for %s failed (%s): %s", brand, source(), exc)
        raise DataUnavailable(f"the stock system could not be reached for brand {brand}")


def sales_frame(brand) -> pd.DataFrame:
    fn = _pick()[1]
    try:
        return fn(brand)
    except DataUnavailable:
        raise
    except Exception as exc:
        logger.error("[Warehouse] sales for %s failed (%s): %s", brand, source(), exc)
        raise DataUnavailable(f"the sales system could not be reached for brand {brand}")


def frames_many(brands):
    """(stock, sales, failed) for many brands — one query when the source supports it,
    else per brand in a small thread pool. failed = [{"brand", "why"}]."""
    _pick()
    bulk = _BULK.get(source())
    if bulk:
        try:
            return bulk[0](brands), bulk[1](brands), []
        except DataUnavailable:
            raise
        except Exception as exc:
            logger.error("[Warehouse] bulk fetch failed (%s): %s", source(), exc)
            raise DataUnavailable("the stock system could not be reached")
    from concurrent.futures import ThreadPoolExecutor

    def one(b):
        try:
            return stock_frame(b), sales_frame(b), None
        except DataUnavailable as exc:
            return None, None, {"brand": b, "why": str(exc)}

    with ThreadPoolExecutor(max_workers=4) as pool:
        res = list(pool.map(one, brands))
    failed = [f for _, _, f in res if f]
    if failed and len(failed) == len(brands):
        raise DataUnavailable(failed[0]["why"])
    stock = pd.concat([s for s, _, _ in res if s is not None] or [pd.DataFrame(columns=STOCK_COLS)], ignore_index=True)
    sales = pd.concat([v for _, v, _ in res if v is not None] or [pd.DataFrame(columns=SALES_COLS)], ignore_index=True)
    return stock, sales, failed


def fixture_brands():
    return sorted({r[0] for r in FIXTURE_STOCK})
