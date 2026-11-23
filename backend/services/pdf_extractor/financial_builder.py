"""Insurance-credit financial summary builder.

Raw figures (Turnover, PAT, Capital, ...) come from AI extraction off the
customer's balance sheet / P&L. Every ratio below is deterministically
computed here in Python from those raw figures -- never left to the model --
matching this app's established rule that the LLM presents numbers, it never
computes them (see the SAP module for the same convention).

Formulas were reverse-engineered against a real filled-in sample of the
credit team's "Financial template" sheet and confirmed to reproduce it
exactly, except Current Ratio (the sample showed an unrelated placeholder
value) -- confirmed with the user as the standard Current Assets / Current
Liabilities, Current Liabilities = Sundry Creditors + Other Current
Liabilities only (loans are treated as financial debt, not operating
current liabilities).

Units: the model copies amounts exactly as printed plus the document's
declared unit (amount_unit); conversion to Crores happens here, in code.

Blanks: a figure the model could not find stays blank (None) -- it is never
turned into 0, and any computed row whose inputs are missing stays blank too,
so "not in the document" is never confused with a real zero.
"""
import io
import re
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

# Row order and formulas follow the finance team's updated sheet
# ("Financial_template_filled 2.xlsx", Sep 2026).
FIELD_PAIRS = [
    ("turnover", "Turnover"),
    ("gp", "GP"),
    (None, "GP%"),                       # computed
    (None, "EBITA"),                     # computed
    (None, "EBITA%"),                    # computed
    ("interest_cost", "Interest Cost"),
    ("tax", "Tax"),
    ("depreciation", "Depreciation"),
    ("pat", "PAT"),
    (None, "PAT%"),                      # computed
    ("capital", "Share Capital"),
    ("reserves", "Reserves & Surplus"),
    (None, "Networth"),                  # computed
    ("secured_loans", "Secured loans"),                  # current liabilities
    ("unsecured_loans", "Unsecured loans"),              # current liabilities
    ("sundry_creditors", "Sundry Creditors"),
    ("other_current_liabilities", "Other current Liabilities"),
    ("non_current_secured_loans", "Secured loans (Non current)"),
    ("non_current_unsecured_loans", "Unsecured loans (Non current)"),
    ("other_non_current_liabilities", "Other Non current Liabilities"),
    (None, "Capital Employed"),          # computed
    ("closing_stock", "Closing Stock"),
    ("sundry_debtors", "Sundry Debtors"),
    ("cash", "Cash & cash equivalent"),
    ("current_investments", "Current Investments"),
    ("short_term_loans_advances", "Short term Loans and Advance"),
    (None, "Other current assets"),      # computed: deposits + other current assets
    ("fixed_assets", "Fixed Assets"),
    ("long_term_loans_advances", "Long term Loans and Advance"),
    ("other_non_current_assets", "other Non current Assets"),
    (None, "Total Asset"),               # computed
    (None, "Total Liabilities"),         # computed
    (None, "Difference check"),          # computed
    (None, "Inventory Days"),            # computed
    (None, "Debtors Days"),              # computed
    (None, "Creditors Days"),            # computed
    (None, "Current Ratio"),             # computed
    (None, "Debt Equity Ratio"),         # computed
    (None, "TOL/TNW"),                   # computed
    (None, "ROCE (on closing)"),         # computed
    (None, "ROE (on closing)"),          # computed
    (None, "ROCE Average"),              # computed, current FY only
    (None, "ROE Average"),               # computed, current FY only
    ("balance_sheet_total", "Balance Sheet Total (printed)"),
]

# Multiplier that converts an amount in the document's declared unit to Crores.
_RUPEES_TO_CRORES = 1e-7


def _crore_factor(unit) -> float:
    u = str(unit or "").lower()
    if "crore" in u or re.search(r"\bcrs?\b", u):
        return 1.0
    if "lakh" in u or "lac" in u:
        return 1e-2
    if "million" in u or re.search(r"\bmn\b", u):
        return 1e-1
    if "thousand" in u or "'000" in u or "000s" in u:
        return 1e-4
    return _RUPEES_TO_CRORES


def _num(row, key):
    """Parse one extracted figure. Missing / unreadable -> None (not 0).
    Accepts Indian/Western comma grouping, currency symbols, and accounting
    negatives like (1,234.00)."""
    v = row.get(key)
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) or None
    s = str(v).strip()
    negative = s.startswith("(") and s.endswith(")")
    s = re.sub(r"(?i)rs\.?|inr|₹|[,\s()]", "", s)
    if s in ("", "-", "--"):
        return None
    try:
        n = float(s)
    except ValueError:
        return None
    # The model writes 0 for figures it could not find despite being told to
    # leave them blank; a printed nil and "not shown" read the same on the
    # credit sheet, so 0 is treated as blank rather than as a real value.
    if n == 0:
        return None
    return -n if negative else n


def _sum(*vals):
    present = [v for v in vals if v is not None]
    return sum(present) if present else None


def _div(a, b, mult=1.0):
    if a is None or not b:
        return None
    return a / b * mult


# Tax is only kept when it came from a P&L tax line. A proprietorship /
# partnership P&L has no tax line, and the model otherwise pulls the owner's
# personal "Net tax payable" from the ITR -- which was never deducted from
# that PAT and would inflate EBITA.
_PL_TAX_LABEL = re.compile(r"(?i)provision\s+for\s+(income\s+)?tax|current\s+tax|deferred\s+tax|tax\s+expense|income\s+tax(?!\s+(payable|return))|taxes?\s+for\s+the\s+year")
_NOT_PL_TAX_LABEL = re.compile(r"(?i)payable|refund|total\s+income|computation|\bitr\b|cess|tax\s+on\s+rs")


def _pl_tax_allowed(row) -> bool:
    label = str(row.get("tax_source_label") or "")
    return bool(_PL_TAX_LABEL.search(label)) and not _NOT_PL_TAX_LABEL.search(label)


def _compute_year(row, suffix, factor):
    """Pull every raw figure for one FY (suffix = 'current' or 'previous'),
    convert it to Crores, and return {label: value} for the full row order,
    raw + computed. Missing inputs give None, never 0."""
    def g(base):
        n = _num(row, f"{base}_{suffix}")
        return None if n is None else n * factor

    turnover, gp             = g("turnover"), g("gp")
    interest, dep            = g("interest_cost"), g("depreciation")
    tax                      = g("tax") if _pl_tax_allowed(row) else None
    pat                      = g("pat")
    capital, reserves        = g("capital"), g("reserves")
    secured, unsecured       = g("secured_loans"), g("unsecured_loans")
    creditors, other_cl      = g("sundry_creditors"), g("other_current_liabilities")
    nc_secured, nc_unsecured = g("non_current_secured_loans"), g("non_current_unsecured_loans")
    other_ncl                = g("other_non_current_liabilities")
    stock, debtors           = g("closing_stock"), g("sundry_debtors")
    cash, cur_inv            = g("cash"), g("current_investments")
    st_loans_adv             = g("short_term_loans_advances")
    other_ca                 = _sum(g("deposits"), g("other_current_assets"))
    fixed_assets             = g("fixed_assets")
    lt_loans_adv             = g("long_term_loans_advances")
    other_nca                = g("other_non_current_assets")
    bs_total                 = g("balance_sheet_total")

    # EBITA = PAT + Tax + Interest + Depreciation (profit before interest,
    # tax and depreciation). Needs PAT; a missing add-back counts as nil.
    ebita          = _sum(pat, tax, interest, dep) if pat is not None else None
    # Formulas as in the finance team's sheet. Note Current Ratio uses only
    # Sundry Creditors + Other current Liabilities (not the current loans),
    # and Debt Equity uses only the current-liability loans -- per that sheet.
    networth       = _sum(capital, reserves)
    capital_emp    = _sum(networth, secured, unsecured, nc_secured, nc_unsecured)
    current_assets = _sum(stock, debtors, cash, cur_inv, st_loans_adv, other_ca)
    current_liab   = _sum(creditors, other_cl)
    total_asset    = _sum(current_assets, fixed_assets, lt_loans_adv, other_nca)
    total_liab     = _sum(networth, secured, unsecured, creditors, other_cl, nc_secured, nc_unsecured, other_ncl)
    cur_debt       = _sum(secured, unsecured)
    tol            = _sum(secured, unsecured, creditors, other_cl, nc_secured, nc_unsecured, other_ncl)  # + non-current (credit team 2026-11-23)

    values = {
        "Turnover": turnover, "GP": gp,
        "GP%": _div(gp, turnover, 100),
        "EBITA": ebita, "EBITA%": _div(ebita, turnover, 100),
        "Interest Cost": interest, "Tax": tax, "Depreciation": dep,
        "PAT": pat, "PAT%": _div(pat, turnover, 100),
        "Share Capital": capital, "Reserves & Surplus": reserves, "Networth": networth,
        "Secured loans": secured, "Unsecured loans": unsecured,
        "Sundry Creditors": creditors, "Other current Liabilities": other_cl,
        "Secured loans (Non current)": nc_secured, "Unsecured loans (Non current)": nc_unsecured,
        "Other Non current Liabilities": other_ncl,
        "Capital Employed": capital_emp,
        "Closing Stock": stock, "Sundry Debtors": debtors,
        "Cash & cash equivalent": cash, "Current Investments": cur_inv,
        "Short term Loans and Advance": st_loans_adv,
        "Other current assets": other_ca, "Fixed Assets": fixed_assets,
        "Long term Loans and Advance": lt_loans_adv, "other Non current Assets": other_nca,
        "Total Asset": total_asset,
        "Total Liabilities": total_liab,
        "Difference check": None if total_asset is None or total_liab is None else total_asset - total_liab,
        "Inventory Days": _div(stock, turnover, 365),
        "Debtors Days": _div(debtors, turnover, 365),
        "Creditors Days": _div(creditors, turnover, 365),
        "Current Ratio": _div(current_assets, current_liab),
        "Debt Equity Ratio": _div(cur_debt, networth),
        "TOL/TNW": _div(tol, networth),
        "ROCE (on closing)": _div(ebita, capital_emp, 100),
        "ROE (on closing)": _div(pat, networth, 100),
        # Averages need both years; filled in by _add_averages().
        "ROCE Average": None, "ROE Average": None,
        "Balance Sheet Total (printed)": bs_total,
    }
    return values


def _avg(a, b):
    return None if a is None or b is None else (a + b) / 2


def _add_averages(cur, prev):
    """ROCE / ROE on the average of opening (previous FY) and closing
    (current FY) figures -- only the current-FY column, as in the finance
    team's sheet; there is no earlier year to average the previous FY with."""
    cur["ROCE Average"] = _div(_avg(cur["EBITA"], prev["EBITA"]), _avg(cur["Capital Employed"], prev["Capital Employed"]), 100)
    cur["ROE Average"]  = _div(_avg(cur["PAT"], prev["PAT"]), _avg(cur["Networth"], prev["Networth"]), 100)


def _bs_tolerance(printed):
    # Rs 100, or 0.01% of the total -- absorbs paise the model drops and
    # Lakh-rounded statements, but not a missed line item.
    return max(100 * _RUPEES_TO_CRORES, abs(printed) * 1e-4)


def _balance_review(cur, prev):
    """Compare the sheet's Total Asset / Total Liabilities with the Balance
    Sheet grand total printed in the document. The model is not
    deterministic (a missed or mis-assigned line item happens on some runs),
    so a mismatch is surfaced as NEEDS REVIEW instead of passing silently.
    Returns (needs_review, [notes])."""
    notes, needs_review = [], False

    def check(vals, fy, required):
        nonlocal needs_review
        printed = vals["Balance Sheet Total (printed)"]
        ta, tl = vals["Total Asset"], vals["Total Liabilities"]
        if ta is None and tl is None and printed is None:
            if required:
                needs_review = True
                notes.append(f"{fy}: no balance sheet figures found in the document -- balance check not possible.")
            return
        if printed is None:
            if required:
                needs_review = True
                notes.append(f"{fy}: printed Balance Sheet total not found -- figures could not be verified.")
            else:
                notes.append(f"{fy}: not verified (no printed Balance Sheet total for this year).")
            return
        tol = _bs_tolerance(printed)
        for name, val in (("Total Asset", ta), ("Total Liabilities", tl)):
            if val is None or abs(val - printed) > tol:
                needs_review = True
                if val is None:
                    notes.append(f"{fy}: {name} could not be computed (printed total {printed:,.4f} Cr).")
                else:
                    diff = val - printed
                    notes.append(f"{fy}: {name} {val:,.4f} Cr vs printed Balance Sheet total {printed:,.4f} Cr "
                                 f"({'short' if diff < 0 else 'over'} by {abs(diff):,.4f} Cr) -- a line item is "
                                 f"missing or mis-assigned; check against the PDF.")

    check(cur, "Current FY", required=True)
    check(prev, "Previous FY", required=False)
    return needs_review, notes


_RATIO_ROWS   = {"Current Ratio", "Debt Equity Ratio", "TOL/TNW"}
_PERCENT_ROWS = {"GP%", "EBITA%", "PAT%", "ROCE (on closing)", "ROE (on closing)", "ROCE Average", "ROE Average"}
_DAY_ROWS     = {"Inventory Days", "Debtors Days", "Creditors Days"}

_INVALID_SHEET_CHARS = re.compile(r"[\\/*?:\[\]]")


def _sheet_title(raw: str, used: set, fallback: str) -> str:
    """Excel sheet names can't contain \\ / * ? : [ ], exceed 31 chars, start
    or end with an apostrophe, or repeat. Company names like "M/S ABC" used
    to crash the whole download, so clean them here."""
    t = _INVALID_SHEET_CHARS.sub(" ", (raw or "").replace("/", ""))  # "M/S" -> "MS"
    t = re.sub(r"\s+", " ", t).strip().strip("'").strip()[:31] or fallback
    base, n = t, 2
    while t.lower() in used:
        suffix = f" ({n})"
        t = base[:31 - len(suffix)] + suffix
        n += 1
    used.add(t.lower())
    return t


def build_financial_excel(rows: list) -> io.BytesIO:
    """One sheet per extracted company, laid out exactly like the credit
    team's "Financial template" sheet: identity block, then a
    metric-by-metric current-vs-previous-FY table (raw figures + the
    computed ratios above, in the same row order as the source template)."""
    wb = Workbook()
    wb.remove(wb.active)

    thin = Side(style="thin", color="D1D5DB")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    hdr_fill = PatternFill("solid", start_color="1E3A5F")
    hdr_font = Font(name="Calibri", bold=True, color="FFFFFF", size=11)
    label_font = Font(name="Calibri", bold=True, size=10)
    val_font = Font(name="Calibri", size=10)
    identity_fill = PatternFill("solid", start_color="F3F4F6")
    used_titles = set()

    for idx, row in enumerate(rows or []):
        title = str(row.get("partner_name") or row.get("_source") or "").strip()
        ws = wb.create_sheet(title=_sheet_title(title, used_titles, f"Company {idx+1}"))

        unit = str(row.get("amount_unit") or "").strip() or "Rupees"
        ws.cell(row=1, column=3, value=f"(Amount in Crs; source in {unit})").font = Font(italic=True, size=9, color="6B7280")

        identity = [
            ("Partner Name", row.get("partner_name", "")),
            ("Sap Code", row.get("sap_code", "")),
            ("PAN NO", row.get("pan_no", "")),
        ]
        r = 2
        for label, val in identity:
            ws.cell(row=r, column=1, value=label).font = label_font
            c = ws.cell(row=r, column=2, value=val); c.font = val_font
            for col in (1, 2):
                ws.cell(row=r, column=col).fill = identity_fill
                ws.cell(row=r, column=col).border = border
            r += 1

        fy_cur  = row.get("fy_current_label")  or "Current FY"
        fy_prev = row.get("fy_previous_label") or "Previous FY"
        c1 = ws.cell(row=r, column=1, value="Financial details for FY")
        c2 = ws.cell(row=r, column=2, value=fy_cur)
        c3 = ws.cell(row=r, column=3, value=fy_prev)
        for c in (c1, c2, c3):
            c.font = hdr_font; c.fill = hdr_fill; c.border = border
            c.alignment = Alignment(horizontal="center", vertical="center")
        r += 1

        factor    = _crore_factor(row.get("amount_unit"))
        cur_vals  = _compute_year(row, "current", factor)
        prev_vals = _compute_year(row, "previous", factor)
        _add_averages(cur_vals, prev_vals)

        needs_review, notes = _balance_review(cur_vals, prev_vals)
        flag = ws.cell(row=1, column=1, value="⚠ NEEDS REVIEW -- see notes below" if needs_review else "✓ Balance check passed")
        flag.font = Font(name="Calibri", bold=True, size=11, color="FFFFFF")
        flag.fill = PatternFill("solid", start_color="DC2626" if needs_review else "16A34A")
        ws.sheet_properties.tabColor = "DC2626" if needs_review else "16A34A"
        bad_fill = PatternFill("solid", start_color="FEE2E2")

        for _raw_key, label in FIELD_PAIRS:
            lc = ws.cell(row=r, column=1, value=label)
            lc.font = label_font; lc.border = border

            cv, pv = cur_vals.get(label), prev_vals.get(label)
            if label in _PERCENT_ROWS:   # computed as x100; Excel's % format wants the fraction -> shows "5.23%"
                cv, pv = (None if v is None else v / 100 for v in (cv, pv))
            vc = ws.cell(row=r, column=2, value=None if cv is None else round(cv, 8))
            vp = ws.cell(row=r, column=3, value=None if pv is None else round(pv, 8))
            for cell in (vc, vp):
                cell.font = val_font; cell.border = border
                if label in _RATIO_ROWS:
                    cell.number_format = "0.0000"
                elif label in _PERCENT_ROWS:
                    cell.number_format = "0.00%"
                elif label in _DAY_ROWS:
                    cell.number_format = "0.00"
                else:
                    cell.number_format = "#,##0.00"
            if needs_review and label in ("Total Asset", "Total Liabilities", "Difference check", "Balance Sheet Total (printed)"):
                for col in (1, 2, 3):
                    ws.cell(row=r, column=col).fill = bad_fill
            r += 1

        if notes:
            r += 1
            ws.cell(row=r, column=1, value="Review notes").font = label_font
            r += 1
            for note in notes:
                nc = ws.cell(row=r, column=1, value=note)
                nc.font = Font(name="Calibri", size=10, color="B91C1C" if needs_review else "374151")
                nc.alignment = Alignment(wrap_text=True, vertical="top")
                ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=3)
                ws.row_dimensions[r].height = 42
                r += 1

        ws.column_dimensions["A"].width = 32
        ws.column_dimensions["B"].width = 16
        ws.column_dimensions["C"].width = 16
        ws.freeze_panes = "A3"

    if not wb.sheetnames:
        wb.create_sheet(title="No data")

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
