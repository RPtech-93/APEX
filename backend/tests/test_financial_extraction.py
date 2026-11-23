"""Regression tests for the PDF Extractor "Insurance Financials" template.

Two layers:
  1. Fast tests (always run) for the Excel builder: sheet-name cleaning,
     blank-vs-zero, unit conversion, computed rows.
  2. LIVE golden tests (APEX_LIVE=1) that send real demo PDFs through the
     real HTTP endpoint + real model, using the template schema read straight
     from the frontend page.js, and compare against verified correct values.

Run:
  venv/bin/python -m unittest tests.test_financial_extraction            # fast only
  APEX_LIVE=1 venv/bin/python -m unittest tests.test_financial_extraction  # + live

To add a PDF to the golden set: append an entry to GOLDEN below with values
checked by hand against the PDF (in the document's own unit, as printed).
Use None for a field that must come back blank.
"""
import io
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from openpyxl import load_workbook
from services.pdf_extractor.financial_builder import build_financial_excel, _compute_year, _crore_factor

BACKEND = os.getenv("APEX_BACKEND_URL", "http://localhost:8005")
PAGE_JS = os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "app", "dashboard", "invoice-extractor", "page.js")
DEMO_DIR = "/home/admin/Downloads/OneDrive_2026-07-27/DEMO PDF"

# Verified 2026-09-30 against the OCR text of the PDF itself.
GOLDEN = [
    {
        "file": "Aadhar Infotech FY24-25.pdf",
        "balance_sheet_total": 47173555.94,   # Balance Sheet "As at 31st March 2025" grand total
        "expect": {
            "pan_no": "AGNPA1631N",
            "sap_code": None,                  # not in the document (JPRA09550C is the TAN)
            "turnover_current": 99568853, "turnover_previous": 92890026,
            "gp_current": 4167748.25, "gp_previous": 3909233,
            "interest_cost_current": 23332.08,
            "depreciation_current": 15710.00,
            "pat_current": 948792.19, "pat_previous": 1183571,
            "capital_current": 6791296.66,
            "unsecured_loans_current": 845754.42,
            "sundry_creditors_current": 38254596.39,
            "other_current_liabilities_current": 1281908.47,
            "closing_stock_current": 14871692.51, "closing_stock_previous": 1763382,
            "sundry_debtors_current": 18462238.26,
            "cash_current": 10500862.88,       # cash 339,500.86 + HDFC 10,161,362.02
            "deposits_current": 358442.00,
            "fixed_assets_current": 356958.89,
        },
        "partner_name_must_not_contain": ["MANISH", "CHATURVEDI"],  # the auditor
        "excel_tax_blank": True,               # proprietorship P&L has no tax line (ITR tax must not be used)
    },
]


def _close(a, b):
    return abs(float(a) - float(b)) <= max(1.0, abs(float(b)) * 0.001)


def _sheet_rows(buf):
    ws = load_workbook(buf).active
    return ws.title, {r[0]: (r[1], r[2]) for r in ws.iter_rows(values_only=True) if r[0]}


class TestFinancialBuilder(unittest.TestCase):

    def test_slash_in_company_name_does_not_crash(self):
        # "M/S ..." used to raise "Invalid character / found in sheet title"
        title, _ = _sheet_rows(build_financial_excel([{"partner_name": "M/S AADHAR INFOTECH [PROP]: A*B?"}]))
        self.assertEqual(title, "MS AADHAR INFOTECH PROP A B")

    def test_duplicate_and_long_names_get_unique_sheets(self):
        name = "X" * 40
        wb = load_workbook(build_financial_excel([{"partner_name": name}, {"partner_name": name}]))
        self.assertEqual(len(wb.sheetnames), 2)
        self.assertTrue(all(len(t) <= 31 for t in wb.sheetnames))

    def test_missing_values_stay_blank_not_zero(self):
        _, rows = _sheet_rows(build_financial_excel([{"partner_name": "A", "turnover_current": 100}]))
        self.assertIsNone(rows["PAT"][0])
        self.assertIsNone(rows["Fixed Assets"][1])
        self.assertIsNone(rows["Current Ratio"][0])      # no inputs -> no ratio
        self.assertIsNone(rows["Difference check"][0])
        # model-written 0 for a not-found figure is shown blank too
        _, rows = _sheet_rows(build_financial_excel([{"partner_name": "A", "cash_previous": 0, "pat_previous": "0.00"}]))
        self.assertIsNone(rows["Cash & cash equivalent"][1])
        self.assertIsNone(rows["PAT"][1])

    def test_unit_conversion_to_crores(self):
        self.assertEqual(_crore_factor("Rupees"), 1e-7)
        self.assertEqual(_crore_factor(""), 1e-7)
        self.assertEqual(_crore_factor("₹ in Lakhs"), 1e-2)
        self.assertEqual(_crore_factor("Rs. in thousands"), 1e-4)
        self.assertEqual(_crore_factor("Amount in Crores"), 1.0)
        v = _compute_year({"turnover_current": "9,95,68,853.00"}, "current", 1e-7)
        self.assertAlmostEqual(v["Turnover"], 9.9568853)

    def test_computed_rows(self):
        row = {"turnover_current": 1000, "gp_current": 100, "pat_current": 50, "tax_current": 10,
               "interest_cost_current": 5, "tax_source_label": "Provision for Tax", "depreciation_current": 5, "capital_current": 200,
               "deposits_current": 30, "other_current_assets_current": "(10)"}
        v = _compute_year(row, "current", 1.0)
        self.assertAlmostEqual(v["GP%"], 10.0)
        self.assertAlmostEqual(v["EBITA"], 70.0)
        self.assertAlmostEqual(v["EBITA%"], 7.0)
        self.assertAlmostEqual(v["PAT%"], 5.0)
        self.assertAlmostEqual(v["Networth"], 200.0)     # reserves blank -> capital only
        self.assertAlmostEqual(v["Other current assets"], 20.0)  # deposits + (negative) OCA

    def test_tax_only_kept_from_pl_line(self):
        base = {"pat_current": 100, "tax_current": 30}
        for label, kept in [("Provision for Tax", True), ("Current Tax", True), ("Deferred Tax", True),
                            ("Net tax payable", False), ("Total tax, interest and Fee payable", False),
                            ("Tax on total income", False), ("", False)]:
            v = _compute_year({**base, "tax_source_label": label}, "current", 1.0)
            self.assertEqual(v["Tax"] is not None, kept, label)


class TestBalanceReviewFlag(unittest.TestCase):
    BAL = {"partner_name": "A", "capital_current": 6000000, "sundry_creditors_current": 4000000,
           "fixed_assets_current": 3000000, "cash_current": 7000000}   # rupees, balances at 1 Cr

    def _flag(self, row):
        ws = load_workbook(build_financial_excel([row])).active
        return ws["A1"].value, [c.value for c in ws["A"] if c.value and ": " in str(c.value) and "FY" in str(c.value)]

    def test_balanced_sheet_passes(self):
        flag, _ = self._flag({**self.BAL, "balance_sheet_total_current": 10000000})
        self.assertTrue(flag.startswith("✓"))

    def test_missing_line_item_is_flagged(self):
        # Aadhar case: TDS receivable missed -> assets short of the printed total
        flag, notes = self._flag({**self.BAL, "cash_current": 6601567.44, "balance_sheet_total_current": 10000000})
        self.assertTrue(flag.startswith("⚠ NEEDS REVIEW"))
        self.assertTrue(any("Total Asset" in n and "short by" in n for n in notes))

    def test_no_printed_total_is_flagged(self):
        flag, notes = self._flag(dict(self.BAL))
        self.assertTrue(flag.startswith("⚠ NEEDS REVIEW"))
        self.assertTrue(any("printed Balance Sheet total not found" in n for n in notes))

    def test_paise_rounding_is_tolerated(self):
        flag, _ = self._flag({**self.BAL, "balance_sheet_total_current": 10000000.19})
        self.assertTrue(flag.startswith("✓"))


class TestGluedAmountSplit(unittest.TestCase):

    def test_splits_ocr_glued_amounts(self):
        from services.pdf_extractor.extractor import split_glued_amounts as f
        self.assertEqual(f("2,224,928.84398,432.56"), "2,224,928.84 | 398,432.56")
        self.assertEqual(f("339,500.8610,161,362.02"), "339,500.86 | 10,161,362.02")
        self.assertEqual(f("1,000.002,000.003,000.00"), "1,000.00 | 2,000.00 | 3,000.00")

    def test_leaves_normal_values_alone(self):
        from services.pdf_extractor.extractor import split_glued_amounts as f
        for t in ["9,95,68,853.00", "12.03.2025", "106.219.68.100", "rate 12.3456 qty",
                  "Total 10,500,862.88 | 47,173,555.94", "x 99,568,853.00,"]:
            self.assertEqual(f(t), t)


def _template_schema():
    js = (
        "const fs=require('fs');const src=fs.readFileSync(process.argv[1],'utf8');"
        "const a=src.indexOf('const TEMPLATES = [');const b=src.indexOf('\\n];',a);"
        "const T=eval(src.slice(a+'const TEMPLATES = '.length,b+3));"
        "const t=T.find(x=>x.id==='insurance_financial');"
        "console.log(JSON.stringify({doc_fields:t.doc_fields,row_fields:t.row_fields,"
        "has_rows:t.has_rows,row_label:t.row_label,user_request:t.user_request}));"
    )
    return subprocess.check_output(["node", "-e", js, PAGE_JS], text=True)


@unittest.skipUnless(os.getenv("APEX_LIVE") == "1", "set APEX_LIVE=1 to run live golden tests")
class TestFinancialGoldenLive(unittest.TestCase):

    def test_golden_pdfs(self):
        import requests
        schema = _template_schema()
        for case in GOLDEN:
            with self.subTest(pdf=case["file"]):
                with open(os.path.join(DEMO_DIR, case["file"]), "rb") as f:
                    res = requests.post(f"{BACKEND}/pdf-extractor/extract-custom",
                                        files={"pdf": (case["file"], f, "application/pdf")},
                                        data={"schema": schema}, timeout=1800)
                self.assertEqual(res.status_code, 200, res.text[:300])
                data = res.json()["doc_data"]
                print(f"\n[{case['file']}] extracted:", json.dumps(data, ensure_ascii=False))

                failures = []
                for key, want in case["expect"].items():
                    got = data.get(key)
                    if want is None:
                        if got not in (None, "", 0, "0"):
                            failures.append(f"{key}: expected blank, got {got!r}")
                    elif isinstance(want, str):
                        if str(got or "").strip().upper() != want.upper():
                            failures.append(f"{key}: expected {want!r}, got {got!r}")
                    else:
                        try:
                            ok = got not in (None, "") and _close(str(got).replace(",", ""), want)
                        except ValueError:
                            ok = False
                        if not ok:
                            failures.append(f"{key}: expected {want}, got {got!r}")

                name = str(data.get("partner_name") or "").upper()
                for bad in case.get("partner_name_must_not_contain", []):
                    if bad in name:
                        failures.append(f"partner_name is the auditor: {name!r}")

                # Balance sheet must balance once converted: assets == liabilities
                v = _compute_year(data, "current", 1.0)
                if case.get("excel_tax_blank") and v["Tax"] is not None:
                    failures.append(f"Excel Tax should be blank, got {v['Tax']} (source label {data.get('tax_source_label')!r})")
                if case.get("balance_sheet_total"):
                    for lbl in ("Total Asset", "Total Liabilities"):
                        if v[lbl] is None or not _close(v[lbl], case["balance_sheet_total"]):
                            failures.append(f"{lbl} = {v[lbl]} != balance sheet total {case['balance_sheet_total']}")

                if not _close(data.get("balance_sheet_total_current") or 0, case["balance_sheet_total"]):
                    failures.append(f"balance_sheet_total_current: expected {case['balance_sheet_total']}, got {data.get('balance_sheet_total_current')!r}")

                # The Excel must build, and its review flag must agree with the balance check above
                ws = load_workbook(build_financial_excel([data])).active
                balance_ok = not any("balance sheet total" in f_ for f_ in failures)
                print(f"[{case['file']}] Excel flag: {ws['A1'].value}")
                if ws["A1"].value.startswith("✓") and not balance_ok:
                    failures.append("Excel says 'Balance check passed' but the figures do not balance")

                self.assertEqual(failures, [], "\n" + "\n".join(failures))


if __name__ == "__main__":
    unittest.main()
