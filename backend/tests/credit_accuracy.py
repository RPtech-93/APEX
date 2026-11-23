"""Credit Agent accuracy report against tests/fixtures/credit_golden.json.

    venv/bin/python -m tests.credit_accuracy --after after.json [--before before.json] [--md report.md]

after.json   {company: {"24-25": {"values": {...rupees...}, "checks": [[label, status, detail], ...], "pan": ...}}}
             (what tests/test_credit_financials.py and the run script write)
before.json  the old chat reply ({"clean": "<markdown table>"}) — one column per file, current FY only.
A field matches when it is within ₹100 of the golden value (absent = 0, as the template shows it).
"""
import argparse
import json
import os
import re

from services.credit_financials import ASSET_BUCKETS, LIABILITY_BUCKETS, company_key

GOLDEN = os.path.join(os.path.dirname(__file__), "fixtures", "credit_golden.json")
TOL = 100.0
FIELDS = ["turnover", "gp", "interest_cost", "tax", "depreciation", "pat", "share_capital", "reserves", "loans_total",
          "sundry_creditors", "other_current_liabilities", "closing_stock", "sundry_debtors", "cash",
          "other_current_assets_total", "fixed_assets", "other_noncurrent_assets_total", "total_assets", "total_liabilities",
          "secured_loans_current", "unsecured_loans_noncurrent"]


def metrics(v: dict) -> dict:
    g = lambda k: v.get(k, 0.0) or 0.0
    cogs = (g("purchases") - g("purchase_deductions") + g("opening_stock") - g("closing_stock_pl")
            + g("change_in_inventories") + g("direct_expenses") + g("cost_of_goods_sold"))
    m = {k: g(k) for k in ("turnover", "interest_cost", "tax", "depreciation", "pat", "share_capital", "reserves",
                           "sundry_creditors", "other_current_liabilities", "closing_stock", "sundry_debtors", "cash",
                           "fixed_assets", "secured_loans_current", "unsecured_loans_noncurrent")}
    m["gp"] = g("turnover") - cogs
    m["loans_total"] = sum(g(k) for k in ("secured_loans_current", "unsecured_loans_current",
                                          "secured_loans_noncurrent", "unsecured_loans_noncurrent"))
    m["other_current_assets_total"] = g("current_investments") + g("short_term_loans_advances") + g("other_current_assets")
    m["other_noncurrent_assets_total"] = g("long_term_loans_advances") + g("other_noncurrent_assets")
    m["total_assets"] = sum(g(k) for k in ASSET_BUCKETS)
    m["total_liabilities"] = sum(g(k) for k in LIABILITY_BUCKETS)
    return m


def _match_company(name, golden_keys):
    k = company_key(name)
    return next((gk for gk in golden_keys if k and (company_key(gk) in k or k in company_key(gk))), None)


def score(pred: dict, golden: dict) -> dict:
    """pred: {golden_company: {fy: {"metrics", "verified", "pan", "name"}}}"""
    rows, tot, ok = [], 0, 0
    for gco, ginfo in golden["companies"].items():
        for fy, gv in ginfo["years"].items():
            p = pred.get(gco, {}).get(fy)
            for f in FIELDS:
                if f not in gv:
                    continue
                tot += 1
                got = None if p is None else p["metrics"].get(f)
                good = got is not None and abs(got - gv[f]) <= TOL
                ok += good
                rows.append((gco, fy, f, gv[f], got, good))
            for f, want, got in (("PAN", ginfo["pan"], None if p is None else (p.get("pan") or "")),
                                 ("verified flag", gv["_verified"], None if p is None else p.get("verified"))):
                tot += 1
                good = p is not None and got == want
                ok += good
                rows.append((gco, fy, f, want, got, good))
    return {"rows": rows, "total": tot, "ok": ok}


def after_pred(after: dict, golden: dict) -> dict:
    pred = {}
    for name, years in after.items():
        gco = _match_company(name, golden["companies"])
        if not gco:
            continue
        for fy, d in years.items():
            verified = bool(d["checks"]) and all(c[1].startswith("PASS") for c in d["checks"])
            pred.setdefault(gco, {})[fy] = {"metrics": metrics(d["values"]), "verified": verified, "pan": d.get("pan", "")}
    return pred


_NUM = re.compile(r"-?\(?[\d,]+(?:\.\d+)?\)?")
BEFORE_MAP = {"Turnover": "turnover", "GP": "gp_printed", "Interest Cost": "interest_cost", "Tax": "tax",
              "Depreciation": "depreciation", "PAT": "pat", "Share Capital": "share_capital",
              "Reserves & Surplus": "reserves", "Secured loans": "secured_loans_current",
              "Unsecured loans": "unsecured_loans_current", "Secured loans (Non current)": "secured_loans_noncurrent",
              "Unsecured loans (Non current)": "unsecured_loans_noncurrent", "Sundry Creditors": "sundry_creditors",
              "Other current Liabilities": "other_current_liabilities", "Closing Stock": "closing_stock",
              "Sundry Debtors": "sundry_debtors", "Cash & cash equivalent": "cash", "Current Investments": "current_investments",
              "Short term Loans and Advance": "short_term_loans_advances", "Other current assets": "other_current_assets",
              "Fixed Assets": "fixed_assets", "Long term Loans and Advance": "long_term_loans_advances",
              "other Non current Assets": "other_noncurrent_assets", "Total Asset": "total_asset_printed",
              "Total Liabilities": "total_liab_printed", "PAN NO": "pan", "Partner Name": "name"}
BEFORE_FILES = {"Future IT Zone.pdf": ("future it zone", "24-25"), "Skydews Annual Report FY 25-26.pdf": ("skydews technologies", "24-25"),
                "Zest system FY24-25.pdf": ("zest systems", "24-25"), "Zest system provisional BS FY25-26.pdf": ("zest systems", "25-26"),
                "Zest system provisional P&L FY25-26.pdf": ("zest systems", "25-26")}


def _parse_amount(cell):
    cell = re.sub(r"\[=[^\]]*\]", "", cell or "")
    if re.search(r"not\s+(found|explicitly)", cell, re.I) or "=" in cell:
        return None
    m = _NUM.search(cell.replace(" ", ""))
    if not m:
        return None
    s = m.group(0)
    if not re.fullmatch(r"-?\(?(\d{1,3}(,\d{2})*,\d{3}|\d{1,3}(,\d{3})+|\d+)(\.\d+)?\)?", s):
        return float("nan")            # malformed digit grouping, e.g. "13,71,87,89"
    neg = s.startswith("(") or s.startswith("-")
    v = float(s.strip("()-").replace(",", ""))
    return -v if neg else v


def before_pred(before: dict, golden: dict) -> dict:
    lines = [l for l in before["clean"].splitlines() if l.startswith("|")]
    header = [c.strip() for c in lines[0].strip("|").split("|")]
    files = header[1:]
    raw = {f: {} for f in files}
    for line in lines[2:]:
        cells = [c.strip() for c in line.strip("|").split("|")]
        label = cells[0]
        if label not in BEFORE_MAP:
            continue
        for f, cell in zip(files, cells[1:]):
            raw[f][BEFORE_MAP[label]] = cell
    pred = {}
    for f, cells in raw.items():
        if f not in BEFORE_FILES:
            continue
        gco, fy = BEFORE_FILES[f]
        factor = golden["companies"][gco]["unit_factor"]
        slot = pred.setdefault(gco, {}).setdefault(fy, {"values": {}, "pan": "", "verified": None})
        for k, cell in cells.items():
            if k == "pan":
                m = re.search(r"[A-Z]{5}\d{4}[A-Z]", cell)
                slot["pan"] = slot["pan"] or (m.group(0) if m else "")
                continue
            if k == "name":
                continue
            v = _parse_amount(cell)
            if v is not None and k not in slot["values"]:
                slot["values"][k] = v * factor
    out = {}
    for gco, years in pred.items():
        for fy, slot in years.items():
            v = slot["values"]
            m = metrics(v)
            m["gp"] = v.get("gp_printed")          # the old chat wrote GP directly
            if "total_asset_printed" in v:
                m["total_assets"] = v["total_asset_printed"]
            if "total_liab_printed" in v:
                m["total_liabilities"] = v["total_liab_printed"]
            m = {k: (None if isinstance(x, float) and x != x else x) for k, x in m.items()}
            out.setdefault(gco, {})[fy] = {"metrics": m, "verified": None, "pan": slot["pan"]}
    return out


def xlsx_pred(path: str, golden: dict) -> dict:
    """Score the delivered workbook itself: raw rows + GP workings per FY column (Crores -> rupees),
    PAN from C4, and per-FY verified = every validation line for that FY says PASS."""
    import openpyxl
    from services.credit_template import ROWS, WORKINGS, CHECK_ROWS
    wb = openpyxl.load_workbook(path)
    pred = {}
    for ws in wb.worksheets:
        if ws.title == "Sources":
            continue
        gco = _match_company(ws["C2"].value or ws.title, golden["companies"])
        if not gco:
            continue
        col = 3
        while ws.cell(5, col).value:
            fy = str(ws.cell(5, col).value)
            v = {}
            for row, _, _, field in ROWS:
                if field and isinstance(ws.cell(row, col).value, (int, float)):
                    v[field] = ws.cell(row, col).value * 1e7
            for row, _, field in WORKINGS + CHECK_ROWS:
                if isinstance(ws.cell(row, col).value, (int, float)):
                    v[field] = ws.cell(row, col).value * 1e7
            statuses = [str(ws.cell(r, 3).value or "") for r in range(69, ws.max_row + 1)
                        if str(ws.cell(r, 2).value or "").startswith(f"FY {fy} ")]
            verified = bool(statuses) and all(x.startswith("PASS") for x in statuses)
            pred.setdefault(gco, {})[fy] = {"metrics": metrics(v), "verified": verified, "pan": ws["C4"].value or ""}
            col += 1
    return pred


def report(results: dict, golden: dict) -> str:
    out = []
    for label, res in results.items():
        out.append(f"## {label}: {res['ok']}/{res['total']} correct ({100 * res['ok'] / res['total']:.0f}%)")
        by = {}
        for gco, fy, f, want, got, good in res["rows"]:
            by.setdefault((gco, fy), []).append((f, want, got, good))
        for (gco, fy), items in by.items():
            bad = [i for i in items if not i[3]]
            out.append(f"- {gco} FY {fy}: {len(items) - len(bad)}/{len(items)}"
                       + ("" if not bad else " — wrong: " + ", ".join(
                           f"{f} (want {w:,.2f}, got {'—' if g is None else (f'{g:,.2f}' if isinstance(g, (int, float)) and not isinstance(g, bool) else g)})"
                           if isinstance(w, (int, float)) and not isinstance(w, bool) else f"{f} (want {w}, got {g})"
                           for f, w, g, _ in bad)))
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--after")
    ap.add_argument("--before")
    ap.add_argument("--xlsx")
    ap.add_argument("--md")
    a = ap.parse_args()
    golden = json.load(open(GOLDEN))
    results = {}
    if a.before:
        results["Before (old chat reply)"] = score(before_pred(json.load(open(a.before)), golden), golden)
    if a.after:
        results["After (new pipeline)"] = score(after_pred(json.load(open(a.after)), golden), golden)
    if a.xlsx:
        results["After (delivered Excel)"] = score(xlsx_pred(a.xlsx, golden), golden)
    text = report(results, golden)
    print(text)
    if a.md:
        open(a.md, "w").write(text + "\n")


if __name__ == "__main__":
    main()
