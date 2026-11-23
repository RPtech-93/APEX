"""Warehouse Agent (demo) tools — read-only. Registered into agent_tools on import.

All figures are computed here with pandas; the model only chooses the tool and
phrases the answer. Data comes from services/warehouse_data.py (one switch).

Low stock rule = the Inventory Hub's "CRITICAL" days-of-holding threshold:
    avg daily sales   = units billed in the last 90 days / 90           (per material + plant)
    minimum stock     = avg daily sales x 15 days   (po_tracker.DOH_CRITICAL)
    low               = sold something in 90 days AND stock < minimum stock
Ranked by days of stock left (fewest first), then by shortfall.

Brand access is the same as the stock chat (po_tracker.answer_stock_query): admin /
manager / MD / developer / tester see every brand, anyone else only the brands
assigned to them on the Admin page (none assigned = no stock access).
"""
from __future__ import annotations

import math
import re
import pandas as pd

from services import warehouse_data as wd
from services.agent_tools import ToolError, tool

MIN_DAYS = 15                 # = blueprints/po_tracker.DOH_CRITICAL
FULL_ACCESS_ROLES = {"admin", "manager", "MD", "developer", "tester"}
_MAX_ROWS = 20


def _brands():
    from data.master_data import PURCHASING_GROUPS
    return PURCHASING_GROUPS


def allowed_brands(email) -> list[str]:
    import services.rbac_service as rbac
    user = rbac.get_user(email)
    if user is None or user.status != "active":
        raise ToolError("unknown or inactive user")
    if user.role in FULL_ACCESS_ROLES:
        return sorted(_brands())
    mine = sorted(set(rbac.get_user_brands_by_email(email)) & set(_brands()))
    if not mine:
        raise ToolError("this user has no brands assigned, so they cannot see stock — an admin can assign brands")
    return mine


def _suggest(text, allowed):
    """Close codes/names to offer the user — the model must ask, not pick one itself
    (many brand codes have no full name in master data, e.g. LEN, so 'Lenovo' can't be matched)."""
    import difflib
    groups, t = _brands(), text.lower()
    near = [c for c in allowed if len(c) >= 2 and (t.startswith(c.lower()) or c.lower().startswith(t[:3]))]
    names = {str(groups[c]).lower(): c for c in allowed}
    near += [names[n] for n in difflib.get_close_matches(t, list(names), n=5, cutoff=0.6)]
    near = list(dict.fromkeys(near))[:8]
    if near:
        return ("Possible matches: " + ", ".join(f"{c} ({groups[c]})" if groups[c] != c else c for c in near)
                + ". Ask the user which code they mean; do not choose one yourself.")
    return "Ask the user for the brand code (as shown on the Inventory Hub page)."


def _resolve_brand(text, allowed):
    """Brand code or name -> code. Refuses brands the user may not see."""
    t = (text or "").strip()
    if not t:
        raise ToolError("say which brand (code or name)")
    groups = _brands()
    code = next((c for c in groups if c.lower() == t.lower()), None) \
        or next((c for c, n in groups.items() if str(n).lower() == t.lower()), None) \
        or next((c for c, n in groups.items() if len(t) >= 3 and re.search(rf"\b{re.escape(t.lower())}\b", str(n).lower())), None)
    if not code:
        raise ToolError(f"no brand code or name '{t}' in Apex's brand list. " + _suggest(t, allowed))
    if code not in allowed:
        raise ToolError(f"brand {code} is not assigned to this user, so its stock cannot be shown")
    return code


def _test_note():
    return {"warning": "TEST DATA — made-up rows, not real stock."} \
        if wd.source() == "fixture" else {}


def _num(x, nd=0):
    v = round(float(x), nd)
    return int(v) if nd == 0 else v


@tool("stock_lookup",
      "Current warehouse stock for ONE brand, optionally narrowed to a product (words from its name "
      "or its material code) and/or a branch. Returns exact totals per product and branch.",
      {"type": "object", "properties": {
          "brand": {"type": "string", "description": "Brand code or name, e.g. ASU or ASUS"},
          "product": {"type": "string", "description": "Words from the product name, or a material code"},
          "branch": {"type": "string", "description": "Branch name, e.g. Mumbai"}},
       "required": ["brand"]})
def stock_lookup(args, ctx):
    allowed = allowed_brands(ctx["email"])
    brand = _resolve_brand(args.get("brand"), allowed)
    try:
        df = wd.stock_frame(brand)
    except wd.DataUnavailable as exc:
        raise ToolError(str(exc))
    out = {"brand": brand, "brand_name": _brands().get(brand, brand), "as_of": wd.as_of(), "source": wd.source(),
           **_test_note()}
    if df.empty:
        return {**out, "note": "no stock records for this brand"}
    branch = (args.get("branch") or "").strip()
    if branch:
        df = df[df["branch"].str.lower().str.contains(re.escape(branch.lower())) | (df["plant"] == branch)]
        if df.empty:
            return {**out, "note": f"no stock records for branch '{branch}'"}
    product = (args.get("product") or "").strip()
    if product:
        words = [w for w in re.findall(r"[a-z0-9\-]+", product.lower()) if len(w) >= 2]
        hay = (df["description"].str.lower() + " " + df["material"].str.lower())
        df = df[hay.apply(lambda h: all(w in h for w in words))] if words else df
        if df.empty:
            return {**out, "note": f"no product matching '{product}'"}
    by_prod = (df.groupby(["material", "description"])["stock"].sum().sort_values(ascending=False))
    by_branch = df.groupby("branch")["stock"].sum().sort_values(ascending=False)
    return {**out,
            "filters": {"product": product or None, "branch": branch or None},
            "total_units": _num(df["stock"].sum()),
            "products_matched": int(len(by_prod)),
            "branches": int(len(by_branch)),
            "by_product": [{"material": m, "description": d, "units": _num(q)}
                           for (m, d), q in by_prod.head(_MAX_ROWS).items()],
            "by_branch": [{"branch": b, "units": _num(q)} for b, q in by_branch.head(15).items()],
            "more_products_not_shown": max(0, int(len(by_prod)) - _MAX_ROWS)}


def low_stock_rows(brands, limit=_MAX_ROWS):
    """Shared by the tool and tests. Returns (rows, brands_checked, brands_failed, low_total)."""
    try:
        stock, sales, failed = wd.frames_many(brands)
    except wd.DataUnavailable as exc:
        raise ToolError(str(exc))
    # Outer join: an item that sold but has NO stock row (sold out — the most urgent
    # case; HANA returns only non-zero stock) still counts, with stock 0.
    st = stock.groupby(["brand", "material", "plant"]).agg(
        description=("description", "first"), branch=("branch", "first"), stock=("stock", "sum")).reset_index() \
        if not stock.empty else pd.DataFrame(columns=["brand", "material", "plant", "description", "branch", "stock"])
    sales = sales if not sales.empty else pd.DataFrame(columns=wd.SALES_COLS)
    agg = {"sold_90d": ("qty", "sum"), "brand_s": ("brand", "first")}
    for c in ("description", "branch"):
        if c in sales.columns:
            agg[c + "_s"] = (c, "first")
    sv = sales.groupby(["material", "plant"]).agg(**agg).reset_index()
    if st.empty and sv.empty:
        return [], len(brands) - len(failed), failed, 0
    m = st.merge(sv, on=["material", "plant"], how="outer")
    m["brand"] = m["brand"].fillna(m["brand_s"])
    m["stock"] = pd.to_numeric(m["stock"], errors="coerce").fillna(0)
    for c in ("description", "branch"):
        alt = m[c + "_s"] if c + "_s" in m.columns else None
        m[c] = m[c].fillna(alt if alt is not None else "")
    m["branch"] = m["branch"].replace("", pd.NA).fillna(m["plant"])
    m["sold_90d"] = pd.to_numeric(m["sold_90d"], errors="coerce").fillna(0)
    m = m[m["sold_90d"] > 0].copy()
    m["avg_daily"] = m["sold_90d"] / wd.SALES_DAYS
    m["min_stock"] = m["avg_daily"] * MIN_DAYS
    m = m[m["stock"] < m["min_stock"]].copy()
    m["days_left"] = m["stock"] / m["avg_daily"]
    m["shortfall"] = (m["min_stock"] - m["stock"]).apply(math.ceil)
    m = m.sort_values(["days_left", "shortfall"], ascending=[True, False])
    rows = [{"brand": r.brand, "material": r.material, "description": r.description, "branch": r.branch, "plant": r.plant,
             "stock": _num(r.stock), "sold_90d": _num(r.sold_90d), "avg_daily_sales": _num(r.avg_daily, 2),
             "min_stock": _num(r.min_stock, 1), "shortfall_units": int(r.shortfall), "days_of_stock_left": _num(r.days_left, 1)}
            for r in m.head(limit).itertuples()]
    return rows, len(brands) - len(failed), failed, int(len(m))


@tool("low_stock_report",
      "Items whose stock is below minimum (less than 15 days of their average sales over the last "
      "90 days), per material and branch, worst first. Leave brand empty for every brand the user "
      "may see. Returns exact figures; present them as given.",
      {"type": "object", "properties": {
          "brand": {"type": "string", "description": "Brand code or name; empty = all brands"},
          "limit": {"type": "integer", "description": "How many items (max 20, default 20)"}}})
def low_stock_report(args, ctx):
    allowed = allowed_brands(ctx["email"])
    brands = [_resolve_brand(args["brand"], allowed)] if (args.get("brand") or "").strip() else allowed
    limit = max(1, min(_MAX_ROWS, int(args.get("limit") or _MAX_ROWS)))
    rows, checked, failed, total = low_stock_rows(brands, limit)
    return {"as_of": wd.as_of(), "source": wd.source(),
            "rule": f"low = stock below {MIN_DAYS} days of average daily sales (last {wd.SALES_DAYS} days); "
                    "items with no sales in that period are not counted",
            "brands_checked": checked, "brands_failed": failed[:10], "brands_failed_count": len(failed),
            "low_items_total": total, "showing": len(rows), "items": rows, **_test_note()}
