"""The credit team's Financial template ("Financial_template_filled 2.xlsx"),
filled from services.credit_financials: one sheet per company, financial years
side by side (oldest left), raw figures in Crores and every computed row a live
Excel formula exactly as in the team's sheet. GP is a formula over the P&L
inputs listed under "Workings"; the code-run checks are listed under the table
and only a passed check is ever shown as passed.
"""
import io
import re

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from services.credit_financials import clean_pass, fy_label, passed, verified

CRORE = 1e7

# (row, grouping, label, field or None) — rows 6..48 as in the team's sheet
ROWS = [
    (6, "Profit and Loss", "Turnover", "turnover"),
    (7, "Profit and Loss", "GP", None),
    (8, "Profit and Loss", "GP%", None),
    (9, "Profit and Loss", "EBITA", None),
    (10, "Profit and Loss", "EBITA%", None),
    (11, "Profit and Loss", "Interest Cost", "interest_cost"),
    (12, "Profit and Loss", "Tax", "tax"),
    (13, "Profit and Loss", "Depreciation", "depreciation"),
    (14, "Profit and Loss", "PAT", "pat"),
    (15, "Profit and Loss", "PAT%", None),
    (16, "Equity", "Share Capital", "share_capital"),
    (17, "Equity", "Reserves & Surplus", "reserves"),
    (18, "Equity", "Networth", None),
    (19, "Current Liabilities", "Secured loans", "secured_loans_current"),
    (20, "Current Liabilities", "Unsecured loans", "unsecured_loans_current"),
    (21, "Current Liabilities", "Sundry Creditors", "sundry_creditors"),
    (22, "Current Liabilities", "Other current Liabilities", "other_current_liabilities"),
    (23, "Non current Liabilities", "Secured loans", "secured_loans_noncurrent"),
    (24, "Non current Liabilities", "Unsecured loans", "unsecured_loans_noncurrent"),
    (25, "Non current Liabilities", "Other Non current Liabilities", "other_noncurrent_liabilities"),
    (26, "", "Capital Employed", None),
    (27, "Current Asset", "Closing Stock", "closing_stock"),
    (28, "Current Asset", "Sundry Debtors", "sundry_debtors"),
    (29, "Current Asset", "Cash & cash equivalent", "cash"),
    (30, "Current Asset", "Current Investments", "current_investments"),
    (31, "Current Asset", "Short term Loans and Advance", "short_term_loans_advances"),
    (32, "Current Asset", "Other current assets", "other_current_assets"),
    (33, "Non current Asset", "Fixed Assets", "fixed_assets"),
    (34, "Non current Asset", "Long term Loans and Advance", "long_term_loans_advances"),
    (35, "Non current Asset", "other Non current Assets", "other_noncurrent_assets"),
    (36, "", "Total Asset", None),
    (37, "", "Total Liabilities", None),
    (38, "", "Difference check", None),
    (39, "", "Inventory Days", None),
    (40, "", "Debtors Days", None),
    (41, "", "Creditors Days", None),
    (42, "", "Current Ratio", None),
    (43, "", "Debt Equity Ratio", None),
    (44, "", "TOL/TNW", None),
    (45, "", "ROCE (on closing)", None),
    (46, "", "ROE (on closing)", None),
    (47, "", "ROCE Average", None),
    (48, "", "ROE Average", None),
]
WORKINGS = [  # GP = Turnover - (Purchases - deductions + Opening - Closing + Change in inventories + Direct + COGS)
    (52, "Purchases", "purchases"),
    (53, "Less: purchase returns / discounts", "purchase_deductions"),
    (54, "Opening Stock", "opening_stock"),
    (55, "Closing Stock (P&L)", "closing_stock_pl"),
    (56, "Changes in inventories (as printed)", "change_in_inventories"),
    (57, "Direct expenses", "direct_expenses"),
    (58, "Cost of goods sold (printed; only when purchases are not shown)", "cost_of_goods_sold"),
]
CHECK_ROWS = [
    (61, "Printed Balance Sheet total — liabilities side", "bs_total_liabilities_printed"),
    (62, "Printed Balance Sheet total — assets side", "bs_total_assets_printed"),
    (65, "Profit before tax (printed)", "pbt"),
]
def total_income(v):
    """Turnover on the credit template = Total income = Revenue from operations + Other income
    (credit team's definition, 2026-11-16). None when neither line is in the P&L."""
    if "turnover" not in v and "other_income" not in v:
        return None
    return (v.get("turnover", 0.0) or 0.0) + (v.get("other_income", 0.0) or 0.0)


PL_ROW_FIELDS = {"turnover", "interest_cost", "tax", "depreciation", "pat"} | {f for _, _, f in WORKINGS}
PERCENT_ROWS = {8, 10, 15, 45, 46, 47, 48}
RATIO_ROWS = {42, 43, 44}
DAY_ROWS = {39, 40, 41}


def _formulas(c, p):
    """Row -> formula for column letter c (p = the previous FY column or None)."""
    f = {
        7: f"={c}6-({c}52-{c}53+{c}54-{c}55+{c}56+{c}57+{c}58)",
        8: f'=IFERROR({c}7/{c}6,"")',
        9: f"=SUM({c}11:{c}14)",
        10: f'=IFERROR({c}9/{c}6,"")',
        15: f'=IFERROR({c}14/{c}6,"")',
        18: f"={c}16+{c}17",
        26: f"={c}18+{c}19+{c}20+{c}23+{c}24",
        36: f"={c}28+{c}27+{c}32+{c}30+{c}29+{c}33+{c}31+{c}34+{c}35",
        37: f"={c}21+{c}19+{c}20+{c}18+{c}22+{c}23+{c}24+{c}25",
        38: f"={c}36-{c}37",
        39: f'=IFERROR({c}27/{c}6*365,"")',
        40: f'=IFERROR({c}28/{c}6*365,"")',
        41: f'=IFERROR({c}21/{c}6*365,"")',
        42: f'=IFERROR(SUM({c}27:{c}32)/SUM({c}21:{c}22),"")',
        43: f'=IFERROR(SUM({c}19:{c}20,{c}23:{c}24)/{c}18,"")',     # all secured + unsecured loans, current and non-current
        44: f'=IFERROR(SUM({c}19:{c}25)/{c}18,"")',      # TOL: current + non-current liabilities (credit team 2026-11-23)
        45: f'=IFERROR({c}9/{c}26,"")',
        46: f'=IFERROR({c}14/{c}18,"")',
        63: f'=IF({c}62="","",{c}36-{c}62)',
        64: f'=IF({c}61="","",{c}37-{c}61)',
        66: f'=IF({c}65="","",{c}65-{c}12-{c}14)',
    }
    if p:
        f[47] = f'=IFERROR(AVERAGE({p}9,{c}9)/AVERAGE({p}26,{c}26),"")'
        f[48] = f'=IFERROR(AVERAGE({p}14:{c}14)/AVERAGE({p}18:{c}18),"")'
    return f


_BAD_SHEET = re.compile(r"[\\/*?:\[\]]")


def _title(raw, used, fallback):
    t = _BAD_SHEET.sub(" ", (raw or "").replace("M/S", "").replace("m/s", ""))
    t = re.sub(r"\s+", " ", t).strip().strip("'")[:31] or fallback
    base, n = t, 2
    while t.lower() in used:
        t = f"{base[:27]} ({n})"
        n += 1
    used.add(t.lower())
    return t


def build_workbook(companies: list[dict]) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    thin = Side(style="thin", color="D1D5DB")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    bold = Font(name="Calibri", bold=True, size=10)
    plain = Font(name="Calibri", size=10)
    hdr = PatternFill("solid", start_color="1E3A5F")
    calc = PatternFill("solid", start_color="EEF2FF")
    noted = PatternFill("solid", start_color="FDE68A")       # figure from the notes (see the cell comment)
    used = set()
    src_rows = []

    for idx, co in enumerate(companies):
        years = sorted(co["years"], key=lambda y: -y.fy)      # current year first (team's request)
        ws = wb.create_sheet(_title(co["name"], used, f"Company {idx + 1}"))
        bs_years = [y for y in years if y.has_bs]
        all_ok = bool(years) and all(verified(y) for y in bs_years)
        exact = all_ok and all(clean_pass(y) for y in years)
        ws["B1"] = "Detailed - " + ("✓ Balance Sheet totals verified by code" if exact else
                                    "✓ Verified by code — with notes figures / tolerances, see below" if all_ok else
                                    "⚠ NEEDS REVIEW — see checks below")
        color = "16A34A" if exact else "D97706" if all_ok else "DC2626"
        ws["B1"].font = Font(bold=True, color="FFFFFF")
        ws["B1"].fill = PatternFill("solid", start_color=color)
        ws.sheet_properties.tabColor = color
        cols = [get_column_letter(3 + i) for i in range(len(years))]
        last = get_column_letter(3 + len(years))
        units = sorted({u for u, _ in co["units"].values()})
        ws["B2"], ws["C2"] = " Partner Name ", co["name"]
        ws[f"{last}2"] = f"(Amount in Crs; source figures in {', '.join(units)})"
        ws[f"{last}2"].font = Font(italic=True, size=9, color="6B7280")
        ws["B3"], ws["C3"] = " Sap Code ", None          # internal RP tech code — never taken from the PDF
        ws["B4"], ws["C4"] = "PAN NO", co["pan"] or None
        ws["A5"], ws["B5"] = "Grouping", " Financial details for FY "
        for c, y in zip(cols, years):
            ws[f"{c}5"] = fy_label(y.fy)
        for cell in ws[5][:2 + len(years)]:
            cell.font, cell.fill, cell.border = Font(bold=True, color="FFFFFF"), hdr, border
            cell.alignment = Alignment(horizontal="center")

        for row, group, label, _ in ROWS:
            ws.cell(row=row, column=1, value=group or None).font = plain
            ws.cell(row=row, column=2, value=label).font = bold
        ws.cell(row=51, column=2, value="Workings — GP inputs from the P&L (GP = Turnover − cost of goods sold; Turnover = Revenue from operations + Other income)").font = bold
        for row, label, _ in WORKINGS:
            ws.cell(row=row, column=2, value=label).font = plain
        ws.cell(row=60, column=2, value="Checks (live formulas)").font = bold
        for row, label, _ in CHECK_ROWS:
            ws.cell(row=row, column=2, value=label).font = plain
        ws.cell(row=63, column=2, value="Total Asset − printed total").font = plain
        ws.cell(row=64, column=2, value="Total Liabilities − printed total").font = plain
        ws.cell(row=66, column=2, value="PBT − Tax − PAT").font = plain

        for i, (c, y) in enumerate(zip(cols, years)):
            p = cols[i + 1] if i + 1 < len(cols) else None     # the previous FY is the column to the right
            v = y.values
            for row, _, _, field in ROWS:
                if not field:
                    continue
                present = y.has_pl if field in PL_ROW_FIELDS else y.has_bs
                val = v.get(field, 0.0 if present else None)
                if field == "turnover":
                    ti = total_income(v)
                    val = ti if ti is not None else val
                    if v.get("other_income"):
                        ws[f"{c}{row}"].comment = Comment(
                            f"Turnover = Total income = Revenue from operations {(v.get('turnover', 0.0) or 0.0) / CRORE:,.4f} Cr"
                            f" + Other income {v['other_income'] / CRORE:,.4f} Cr", "Apex Credit Agent", width=360, height=80)
                ws[f"{c}{row}"] = None if val is None else val / CRORE
            for row, _, field in WORKINGS:
                val = v.get(field, 0.0 if y.has_pl else None)
                ws[f"{c}{row}"] = None if val is None else val / CRORE
            for row, _, field in CHECK_ROWS:
                val = v.get(field)
                ws[f"{c}{row}"] = None if val is None else val / CRORE
            for row, formula in _formulas(c, p).items():
                ws[f"{c}{row}"] = formula
                ws[f"{c}{row}"].fill = calc
            for row in list(range(6, 49)) + list(range(52, 59)) + [61, 62, 63, 64, 65, 66]:
                cell = ws[f"{c}{row}"]
                cell.border = border
                cell.number_format = "0.00%" if row in PERCENT_ROWS else "0.00" if row in RATIO_ROWS else \
                    "0" if row in DAY_ROWS else "#,##0.0000"
            for field, whys in y.from_notes.items():      # figure taken from the notes, not the Balance Sheet face
                row = next((rw for rw, _, _, f in ROWS if f == field), None)
                if row:
                    ws[f"{c}{row}"].fill = noted
                    ws[f"{c}{row}"].comment = Comment("\n\n".join(whys), "Apex Credit Agent", width=420, height=160)
            for field, items in y.sources.items():
                for name, page, label, printed, rupees, origin in items:
                    src_rows.append((co["name"], fy_label(y.fy), field, round(rupees / CRORE, 6), printed,
                                     co["units"].get(name, ("rupees",))[0], name, page, label, origin))

        r = 68
        ws.cell(row=r, column=2, value="Validation run by code (PASS only when the code check passed)").font = bold
        r += 1
        for y in years:
            for label, status, detail, _ in y.checks:
                color = {"PASS": "15803D", "FAIL": "B91C1C"}.get(status, "92400E")
                ws.cell(row=r, column=2, value=f"FY {fy_label(y.fy)} — {label}").font = plain
                c = ws.cell(row=r, column=3, value=f"{status}: {detail} (₹)")
                c.font = Font(size=10, color=color, bold=status != "PASS")
                r += 1
            for field, whys in y.from_notes.items():
                ws.cell(row=r, column=2, value=f"Figure from the notes — FY {fy_label(y.fy)} {field}").font = plain
                ws.cell(row=r, column=3, value=" ".join(whys)).font = Font(size=10, color="92400E", bold=True)
                r += 1
        notes = [n for y in years for n in y.notes] + co["notes"] + \
            [f"{f}: amounts in {u}" + (f" — {n}" if n else "") for f, (u, n) in co["units"].items()]
        if notes:
            r += 1
            ws.cell(row=r, column=2, value="Notes").font = bold
            r += 1
            for n in notes:
                ws.cell(row=r, column=2, value=n).font = Font(size=9, color="374151")
                r += 1
        ws.column_dimensions["A"].width = 22
        ws.column_dimensions["B"].width = 44
        for c in cols:
            ws.column_dimensions[c].width = 16
        ws.freeze_panes = "C6"

    src = wb.create_sheet("Sources")
    src.append(["Company", "FY", "Template field", "Value (Cr)", "As printed", "Unit", "File", "Page", "Line in the PDF",
                "Taken from"])
    for cell in src[1]:
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), hdr
    for row in src_rows:
        src.append(list(row))
    for col, w in zip("ABCDEFGHIJ", (28, 8, 28, 12, 18, 10, 36, 6, 50, 50)):
        src.column_dimensions[col].width = w
    if not companies:
        wb.create_sheet("No data", 0)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── Chat summary (written by code; the model never states a check result) ────
def _gp(v):
    g = lambda k: v.get(k, 0.0) or 0.0
    return (total_income(v) or 0.0) - (g("purchases") - g("purchase_deductions") + g("opening_stock") - g("closing_stock_pl")
                            + g("change_in_inventories") + g("direct_expenses") + g("cost_of_goods_sold"))


def _key_rows(y):
    from services.credit_financials import ASSET_BUCKETS, LIABILITY_BUCKETS
    v = y.values
    g = lambda k: v.get(k, 0.0) or 0.0
    rows = {}
    if y.has_pl:
        rows["Turnover"] = total_income(v) or 0.0
        rows["GP"] = _gp(v)
        rows["PAT"] = g("pat")
    if y.has_bs:
        rows["Networth"] = g("share_capital") + g("reserves")
        rows["Total Asset"] = sum(g(k) for k in ASSET_BUCKETS)
        rows["Total Liabilities"] = sum(g(k) for k in LIABILITY_BUCKETS)
    return rows


# General chat: someone pasting the template's field list (or asking to fill "the template")
# gets pointed to the Credit Agent instead of a model guessing the numbers from the PDF.
_TEMPLATE_TERMS = ["turnover", "gp%", "ebita", "interest cost", "depreciation", "pat%", "share capital",
                   "reserves & surplus", "reserves and surplus", "networth", "net worth", "sundry creditors",
                   "sundry debtors", "closing stock", "secured loans", "unsecured loans", "capital employed",
                   "other current liabilities", "cash & cash equivalent", "short term loans and advance",
                   "long term loans and advance", "fixed assets", "total asset", "total liabilities",
                   "inventory days", "debtors days", "creditors days", "current ratio", "debt equity",
                   "tol/tnw", "roce", "roe", "sap code", "pan no", "partner name"]
_TEMPLATE_ASK = re.compile(r"\b(financial|credit)\s+template\b|\bfill\b[^.\n]{0,40}\btemplate\b", re.I)
CREDIT_AGENT_NOTE = (
    "**Use the Credit Agent for accurate template filling.**\n\n"
    "General chat reads PDFs as plain text and can misread numbers, units and years in financial statements, "
    "so I won't fill the template here. Open **Credit Agent** from the agents menu and upload the PDFs there: "
    "it copies every figure exactly as printed, detects units (₹ / thousands / lakhs), takes the correct year column, "
    "computes GP, EBITA and the ratios with Excel formulas, and checks the totals before marking anything verified. "
    "You get the filled Financial template in the File Hub.\n\n"
    "_If you don't see the Credit Agent, ask your admin to add you to the Credit team._")


def is_template_request(text: str) -> bool:
    """True for a pasted template field list (5+ of its labels) or an explicit ask to fill the template."""
    t = (text or "").lower()
    if _TEMPLATE_ASK.search(t):
        return True
    hits = {term for term in _TEMPLATE_TERMS if re.search(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])", t)}
    return len(hits) >= 5


def summary_markdown(companies, file_name=None) -> str:
    out = []
    if file_name:
        out.append(f"**Financial template filled — `{file_name}` is in your File Hub.** One sheet per company, "
                   "financial years side by side, every computed row a live formula. The *Sources* sheet lists the file, "
                   "page and printed line of every figure.")
    else:
        out.append("**Financial template filled** (it could not be saved to your File Hub — see below).")
    for co in companies:
        years = sorted(co["years"], key=lambda y: -y.fy)      # current year first
        head = f"### {co['name']}" + (f" — PAN {co['pan']}" if co["pan"] else "")
        files = ", ".join(co["units"])
        units = sorted({u for u, _ in co["units"].values()})
        out += ["", head, f"_From: {files} (figures printed in {', '.join(units)}; shown here in ₹ Cr)_", ""]
        labels = [f"FY {fy_label(y.fy)}" for y in years]
        out.append("| ₹ Cr | " + " | ".join(labels) + " |")
        out.append("|---|" + "---:|" * len(years))
        keys = []
        for y in years:
            for k in _key_rows(y):
                if k not in keys:
                    keys.append(k)
        for k in keys:
            cells = []
            for y in years:
                kr = _key_rows(y)
                cells.append(f"{kr[k] / CRORE:,.2f}" if k in kr else "—")
            out.append(f"| {k} | " + " | ".join(cells) + " |")
        status = []
        for y in years:
            fails = [c for c in y.checks if c[1] == "FAIL"]
            unchecked = [c for c in y.checks if c[1] == "NOT CHECKED"]
            status.append("✓ verified" if clean_pass(y) and not unchecked else
                          "✓ verified (see below)" if verified(y) and not unchecked else
                          f"⚠ {len(fails)} failed" if fails else "⚠ not checked")
        out.append("| Checks (run by code) | " + " | ".join(status) + " |")
        problems = [(y, c) for y in years for c in y.checks if c[1] != "PASS"]
        if problems:
            out.append("")
            for y, (label, st, detail, _) in problems:
                out.append(f"- **FY {fy_label(y.fy)} — {label}: {st}.** {detail}" +
                           (" The PDF's own line items do not add up to its printed total, or a line was missed — "
                            "please check against the PDF." if st == "FAIL" else
                            " Not an exact match: the difference is inside the rounding tolerance." if passed(st) else ""))
        for y in years:
            for whys in y.from_notes.values():
                out += [f"- **Figure from the notes** — {w}" for w in whys]
        flagged = [n for y in years for n in y.notes if "please check" in n] + \
                  [n for n in co["notes"] if "please check" in n]
        repairs = [n for y in years for n in y.notes if "minus sign" in n or "OCR showed" in n or "counted twice" in n]
        for n in (flagged + repairs)[:6]:
            out.append(f"- {n}")
        if not co["pan"]:
            out.append("- No PAN is printed in these files; SAP Code is left for you to fill (it is never taken from the PDF).")
    return "\n".join(out)


def computed_rows(y, prev=None) -> dict:
    """The template's computed rows, calculated in code with the same formulas as the
    sheet (for the chat; the workbook keeps its live formulas). label -> (value, kind)."""
    from services.credit_financials import ASSET_BUCKETS, LIABILITY_BUCKETS
    g = lambda k, d=y: (d.values.get(k, 0.0) or 0.0)
    div = lambda a, b: a / b if b else None
    t = total_income(y.values) or 0.0
    gp = _gp(y.values)
    ebita = g("interest_cost") + g("tax") + g("depreciation") + g("pat")
    nw = g("share_capital") + g("reserves")
    ce = nw + g("secured_loans_current") + g("unsecured_loans_current") + g("secured_loans_noncurrent") + g("unsecured_loans_noncurrent")
    ca = sum(g(k) for k in ("closing_stock", "sundry_debtors", "cash", "current_investments", "short_term_loans_advances", "other_current_assets"))
    cl = g("sundry_creditors") + g("other_current_liabilities")
    ta, tl = sum(g(k) for k in ASSET_BUCKETS), sum(g(k) for k in LIABILITY_BUCKETS)
    out = {"GP": (gp, "amt"), "GP%": (div(gp, t), "pct"), "EBITA": (ebita, "amt"), "EBITA%": (div(ebita, t), "pct"),
           "PAT%": (div(g("pat"), t), "pct"), "Networth": (nw, "amt"), "Capital Employed": (ce, "amt"),
           "Total Asset": (ta, "amt"), "Total Liabilities": (tl, "amt"), "Difference check": (ta - tl, "amt"),
           "Inventory Days": (div(g("closing_stock") * 365, t), "num"), "Debtors Days": (div(g("sundry_debtors") * 365, t), "num"),
           "Creditors Days": (div(g("sundry_creditors") * 365, t), "num"), "Current Ratio": (div(ca, cl), "num"),
           "Debt Equity Ratio": (div(g("secured_loans_current") + g("unsecured_loans_current")
                                     + g("secured_loans_noncurrent") + g("unsecured_loans_noncurrent"), nw), "num"),
           "TOL/TNW": (div(g("secured_loans_current") + g("unsecured_loans_current") + cl + g("secured_loans_noncurrent")
                             + g("unsecured_loans_noncurrent") + g("other_noncurrent_liabilities"), nw), "num"),
           "ROCE (on closing)": (div(ebita, ce), "pct"), "ROE (on closing)": (div(g("pat"), nw), "pct")}
    if prev is not None:
        p_ebita = g("interest_cost", prev) + g("tax", prev) + g("depreciation", prev) + g("pat", prev)
        p_nw = g("share_capital", prev) + g("reserves", prev)
        p_ce = p_nw + sum(g(k, prev) for k in ("secured_loans_current", "unsecured_loans_current",
                                                "secured_loans_noncurrent", "unsecured_loans_noncurrent"))
        out["ROCE Average"] = (div((ebita + p_ebita) / 2, (ce + p_ce) / 2), "pct")
        out["ROE Average"] = (div((g("pat") + g("pat", prev)) / 2, (nw + p_nw) / 2), "pct")
    return out


def _fmt(v, kind):
    from services.credit_financials import inr
    if v is None:
        return "not computable (a divisor is zero)"
    if kind == "amt":
        return f"₹{v / CRORE:,.4f} Cr (₹{inr(v)})"
    if kind == "pct":
        return f"{v * 100:.2f}%"
    return f"{v:.2f}"


def summary_text(companies) -> str:
    """Every template figure, computed row and check, as text — kept as the conversation's
    file context so follow-up questions are answered from these exact numbers."""
    from services.credit_financials import inr
    lines = ["CREDIT TEMPLATE — extracted and computed by code. Answer follow-up questions ONLY with the figures below, "
             "copied exactly with their units. Never calculate a new figure or convert units yourself; if a figure is "
             "not listed here, say it is not in the template."]
    for co in companies:
        lines.append(f"\n== {co['name']} (PAN {co['pan'] or 'not printed'}) — files: {', '.join(co['units'])}")
        prev = None
        for y in co["years"]:
            lines.append(f"-- FY {fy_label(y.fy)}")
            for row, _, label, field in ROWS:
                if field == "turnover" and total_income(y.values) is not None:
                    lines.append(f"Turnover (Total income = Revenue from operations + Other income): "
                                 f"{_fmt(total_income(y.values), 'amt')}")
                elif field and field in y.values:
                    lines.append(f"{label}: {_fmt(y.values[field], 'amt')}")
            for label, (v, kind) in computed_rows(y, prev).items():
                lines.append(f"{label}: {_fmt(v, kind)}")
            for label, st, detail, _ in y.checks:
                lines.append(f"Check — {label}: {st} (amounts in ₹: {detail})")
            for n in y.notes:
                lines.append(f"Note: {n}")
            prev = y
    return "\n".join(lines)
