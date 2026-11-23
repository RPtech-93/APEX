"""Flexible Inventory report — the user can upload an Excel with ANY column
layout (no fixed PO/BOS schema). An AI pass only classifies what each column
MEANS (material code, plant, quantity, ...); every number in the resulting
report is computed here in Python from that classification, never guessed by
the model — same convention as the rest of this app (see SAP module,
services/pdf_extractor). Enrichment reuses the SAME live Stock/Sales/Transit
APIs the fixed PO Tracker flow already calls (blueprints/po_tracker.py) so
this doesn't duplicate any API integration.
"""
import json
import logging
import os
import re

import pandas as pd
import requests

import llm_config
from services import llm_client

logger = logging.getLogger("apex.inventory_ai")

OLLAMA_URL     = llm_config.OLLAMA_API_URL
DETECT_MODEL   = llm_config.INVENTORY_DETECT_MODEL    # fast — classifying columns, not extracting
SUMMARY_MODEL  = llm_config.INVENTORY_SUMMARY_MODEL   # writing the narrative summary

ROLES = ["material", "plant", "customer", "quantity", "date", "amount", "po_so_number", "brand", "unrecognized"]


def _keep_alive_for(model_name: str):
    return "0m" if model_name and ("72b" in model_name or "30b" in model_name) else -1


def detect_column_roles(df: pd.DataFrame) -> dict:
    """Ask the model what each column MEANS (not what it contains) --
    returns {column_name: role}. Falls back to "unrecognized" for every
    column if the model call fails, so the caller always gets a complete
    map and the report step degrades gracefully instead of crashing."""
    cols = list(df.columns)
    samples = {}
    for c in cols:
        vals = df[c].dropna().astype(str).head(3).tolist()
        samples[c] = vals

    prompt = f"""You are classifying spreadsheet columns by MEANING for an inventory report.
Columns and a few sample values from each:
{json.dumps(samples, indent=2, default=str)}

For EACH column, assign exactly one role from this list:
- "material": a product/SKU/item code or name
- "plant": a plant/branch/warehouse/location code or name
- "customer": a customer/partner/vendor name or code
- "quantity": a numeric quantity/units count (ordered, pending, requested, etc.)
- "date": a date field
- "amount": a monetary value/price/total
- "po_so_number": a purchase order or sales order number/reference
- "brand": a brand/product-group code
- "unrecognized": anything that doesn't clearly fit the above

Return ONLY this JSON, no explanation:
{{"column_roles": {{"<exact column name>": "<role>", ...}}}}"""

    try:
        raw = llm_client.chat_text(
            DETECT_MODEL, [{"role": "user", "content": prompt}], precise=True,
            keep_alive=_keep_alive_for(DETECT_MODEL),
            options={"num_ctx": llm_config.LLM_CONTEXT_TOKENS, "num_predict": 512, "temperature": 0.1},
            timeout=120,
        ).strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.MULTILINE).strip()
        start, end = raw.find("{"), raw.rfind("}")
        data = json.loads(raw[start:end + 1])
        roles = data.get("column_roles", {})
    except Exception as e:
        logger.warning("[InventoryAI] column detection failed, defaulting to unrecognized: %s", e)
        roles = {}

    # Always return a complete, valid map — any column the model skipped or
    # mislabeled with an unknown role falls back to "unrecognized" rather
    # than being silently dropped or crashing downstream.
    return {c: (roles.get(c) if roles.get(c) in ROLES else "unrecognized") for c in cols}


def _first_col(role_map: dict, role: str):
    for col, r in role_map.items():
        if r == role:
            return col
    return None


def build_flexible_report(df: pd.DataFrame, role_map: dict, brand: str) -> dict:
    """Deterministic report build. Every number below comes straight out of
    pandas -- the AI's only job (detect_column_roles, called before this) was
    to say which column is which; it is never asked for a number again."""
    from blueprints.po_tracker import fetch_stock, fetch_sales, fetch_transit, _norm, _plant
    from datetime import date

    mat_col  = _first_col(role_map, "material")
    plant_col = _first_col(role_map, "plant")
    qty_col  = _first_col(role_map, "quantity")
    date_col = _first_col(role_map, "date")
    amt_col  = _first_col(role_map, "amount")
    cust_col = _first_col(role_map, "customer")

    work = df.copy()
    used_roles = [r for r in ("material", "plant", "quantity", "date", "amount", "customer") if _first_col(role_map, r)]
    unrecognized_cols = [c for c, r in role_map.items() if r == "unrecognized"]

    today = date.today().strftime("%Y%m%d")
    enrichment_note = None

    if mat_col:
        work["_mat"] = _norm(work[mat_col].astype(str))
        try:
            stk = fetch_stock(brand, today)
            sal = fetch_sales(brand, today)
            tr  = fetch_transit(brand, today)
        except Exception as e:
            logger.warning("[InventoryAI] live API fetch failed: %s", e)
            stk = sal = tr = pd.DataFrame()

        if len(stk):
            s = stk.copy()
            s["_mat"] = _norm(s["MATNR"])
            stock_by_mat = s.groupby("_mat").agg(Live_Stock=("QUANTITY_END_OF_PERIOD", "sum")).reset_index()
            stock_by_mat["Live_Stock"] = pd.to_numeric(stock_by_mat["Live_Stock"], errors="coerce").fillna(0)
            work = work.merge(stock_by_mat, on="_mat", how="left")
            work["Live_Stock"] = work["Live_Stock"].fillna(0)
        else:
            work["Live_Stock"] = 0
            enrichment_note = f"No live stock data returned for brand {brand} — check brand code or try again."

        if len(tr) and "MATNR" in tr.columns:
            t = tr.copy(); t["_mat"] = _norm(t["MATNR"])
            t["_f"] = pd.to_numeric(t.get("FKIMG", 0), errors="coerce").fillna(0)
            transit_by_mat = t.groupby("_mat").agg(In_Transit=("_f", "sum")).reset_index()
            work = work.merge(transit_by_mat, on="_mat", how="left")
            work["In_Transit"] = work["In_Transit"].fillna(0)
        else:
            work["In_Transit"] = 0

        if len(sal) and "MATNR" in sal.columns:
            sv = sal.copy(); sv["_mat"] = _norm(sv["MATNR"])
            sv["_f"] = pd.to_numeric(sv.get("FKIMG", 0), errors="coerce").fillna(0)
            sold_by_mat = sv.groupby("_mat").agg(Recent_Sales=("_f", "sum")).reset_index()
            work = work.merge(sold_by_mat, on="_mat", how="left")
            work["Recent_Sales"] = work["Recent_Sales"].fillna(0)
        else:
            work["Recent_Sales"] = 0

        work["Total_Available"] = work["Live_Stock"] + work["In_Transit"]

        if qty_col:
            requested = pd.to_numeric(work[qty_col], errors="coerce").fillna(0)
            work["Requested_Qty"] = requested
            work["Stock_Gap"] = work["Total_Available"] - requested
            work["Status"] = [
                "Sufficient" if gap >= 0 else "Short — Transit Covers Gap" if (avail - stock) > 0 and stock < req and (stock + intr) >= req
                else "Short"
                for gap, avail, stock, req, intr in zip(
                    work["Stock_Gap"], work["Total_Available"], work["Live_Stock"], requested, work["In_Transit"])
            ]
        work.drop(columns=["_mat"], inplace=True, errors="ignore")

    # ── Summary stats (all computed, nothing guessed) ──────────────────────
    summary = {
        "row_count": int(len(work)),
        "recognized_columns": used_roles,
        "unrecognized_columns": unrecognized_cols,
        "brand": brand,
        "enrichment_note": enrichment_note,
    }
    if qty_col:
        summary["total_requested_qty"] = float(pd.to_numeric(df[qty_col], errors="coerce").fillna(0).sum())
    if mat_col:
        summary["distinct_materials"] = int(df[mat_col].nunique())
        if "Total_Available" in work.columns:
            summary["total_live_stock"] = float(work["Live_Stock"].sum())
            summary["total_in_transit"] = float(work["In_Transit"].sum())
        if "Status" in work.columns:
            summary["short_rows"] = int((work["Status"] == "Short").sum())
            summary["sufficient_rows"] = int((work["Status"] == "Sufficient").sum())
    if plant_col:
        summary["distinct_plants"] = int(df[plant_col].nunique())
        if "Requested_Qty" in work.columns:
            by_plant = work.groupby(plant_col).agg(
                Requested=("Requested_Qty", "sum"), Available=("Total_Available", "sum")
            ).reset_index()
            summary["by_plant"] = by_plant.to_dict("records")
    if amt_col:
        summary["total_amount"] = float(pd.to_numeric(df[amt_col], errors="coerce").fillna(0).sum())
    if date_col:
        parsed = pd.to_datetime(df[date_col], errors="coerce")
        if parsed.notna().any():
            summary["date_range"] = [str(parsed.min().date()), str(parsed.max().date())]

    return {"summary": summary, "rows": work.to_dict("records"), "columns": list(work.columns)}


def summarize_report(summary: dict) -> str:
    """AI writes ONE short paragraph from the already-computed summary dict
    above -- it only ever sees numbers Python already produced, it does not
    recompute or estimate anything."""
    prompt = (
        "Write a short (3-5 sentence) plain-English summary of this inventory "
        "report for a business user. Use ONLY the numbers given below -- do not "
        "invent, round differently, or add any figure not present here.\n\n"
        f"{json.dumps(summary, indent=2, default=str)}"
    )
    try:
        return llm_client.chat_text(
            SUMMARY_MODEL, [{"role": "user", "content": prompt}], precise=True,
            keep_alive=_keep_alive_for(SUMMARY_MODEL),
            options={"num_ctx": llm_config.LLM_CONTEXT_TOKENS, "num_predict": 400, "temperature": 0.2},
            timeout=150,
        ).strip()
    except Exception as e:
        logger.warning("[InventoryAI] summary generation failed: %s", e)
        return ""
