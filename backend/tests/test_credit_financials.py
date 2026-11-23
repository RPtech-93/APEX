"""Credit Agent financial template (services/credit_financials.py, services/credit_template.py).

Offline:  venv/bin/python -m unittest tests.test_credit_financials
Live accuracy on the 5 real PDFs (OCR + the served model, ~5 min):
          APEX_LIVE=1 venv/bin/python -m unittest tests.test_credit_financials.LiveAccuracy
          (APEX_CREDIT_PAGES=<dir> reuses page texts cached as <file>.json, skipping OCR)
"""
import io
import json
import os
import unittest

from services import credit_financials as cf
from services import credit_template as ct


def _tag(line):
    _, amts = cf.tag_pages([line])
    return list(amts.values())


class OcrRepairAndTagging(unittest.TestCase):
    def test_split_digit_is_joined_and_kept_ambiguous(self):
        a = _tag("iii Cash & Bank Balance J 5 4,92,624 74,72,508")
        self.assertEqual([x.text for x in a], ["54,92,624", "74,72,508"])
        self.assertEqual(a[0].alt, 492624.0)        # the other reading, settled by the printed totals

    def test_certain_joins(self):
        self.assertEqual([x.text for x in _tag("Owner's Funds A 2,31,05,006 2 ,11,91,609")], ["2,31,05,006", "2,11,91,609"])
        self.assertEqual([x.text for x in _tag("Interest on Bank Term Loan 1 0,320 1,09,039")][0], "10,320")
        self.assertEqual([x.text for x in _tag("SALARY ADVANCE 1,6 0,000.00")], ["1,60,000.00"])
        self.assertEqual([x.text for x in _tag("Reserve 5,25,95, 174 .34")], ["5,25,95,174.34"])

    def test_malformed_grouping_is_never_guessed(self):
        self.assertEqual(_tag("GP 13,71,87,89"), [])

    def test_negatives_and_nil(self):
        a = _tag("(c) Other Current Liabilities | 6 | 16,68,096.00 | (11,05,588.00)")
        self.assertEqual([(x.text, x.negative) for x in a], [("16,68,096.00", False), ("11,05,588.00", True)])
        self.assertTrue(_tag("Duties & Taxes -13,67,614.66")[0].negative)
        a = _tag("Rent Payable - 61,128")
        self.assertEqual([(x.text, x.nil) for x in a], [("-", True), ("61,128", False)])
        self.assertEqual(_tag("Note - B"), [])


class Years(unittest.TestCase):
    def test_statement_year_not_assessment_year(self):
        self.assertEqual(cf.period_end_fys("Particulars Note As at 31.03.2025 As at 31.03.2024"), [2025, 2024])
        self.assertEqual(cf.period_end_fys("Assessment Year 2025-26 | Date of filing : 31-03-2025"), [])
        self.assertEqual(cf.period_end_fys("1-Apr-25 to 31-Mar-26"), [2026])
        self.assertEqual(cf.period_end_fys("For the year ended 31 March 2025 | For the year ended 31 March 2024"), [2025, 2024])
        self.assertEqual(cf.fy_label(2025), "24-25")

    def test_columns_follow_the_header(self):
        cols = cf.page_columns("BALANCE SHEET\nParticulars | As at 31.03.2025 | As at 31.03.2024\nTrade payables 1 2")
        self.assertEqual(cols[2], [2025, 2024])

    def test_row_year_assignment(self):
        _, amts = cf.tag_pages(["Reserves | 2 | 5,24,80,498.00 | 5,25,80,498.00 | 5,16,69,307.00 | 5,32,44,263.00"])
        row = cf.build_rows(amts, {1})[0]
        assign, alt = cf.row_years(row, [2025, 2024], 2025, False)
        self.assertEqual((assign[2025].text, assign[2024].text, alt), ("5,24,80,498.00", "5,16,69,307.00", None))


class MappingRules(unittest.TestCase):
    def test_credit_team_rules(self):
        self.assertEqual(cf.mapping_rule("unsecured_loans_current", "Yes Bank - CF"), "secured_loans_current")
        self.assertEqual(cf.mapping_rule("borrowings_current", "Yes Bank - OD Limit"), "secured_loans_current")
        self.assertEqual(cf.mapping_rule("other_current_liabilities", "Cash Credit A/c"), "secured_loans_current")
        self.assertEqual(cf.mapping_rule("secured_loans_noncurrent", "Unsecured - From Relatives"), "unsecured_loans_noncurrent")
        self.assertEqual(cf.mapping_rule("sundry_creditors", "Provision for Audit Fees"), "other_current_liabilities")
        self.assertIsNone(cf.mapping_rule("sundry_creditors", "Current LiabilitiesTrade payablesShort Term Borrowing"
                                                             "Other current liabilitiesShort-term provisions"))

    def test_cin_is_not_a_pan(self):
        self.assertEqual(cf._PAN.findall("CIN U62099PN2023PTC220739 PAN AAACZ0217B"), ["AAACZ0217B"])


class WrongSide(unittest.TestCase):
    def test_mirror_difference_is_never_a_pass(self):
        y = _fy({"share_capital": 10_00_000, "sundry_creditors": 90_00_000 + 50, "cash": 1_00_00_000 - 50,
                 "bs_total_assets_printed": 1_00_00_000, "bs_total_liabilities_printed": 1_00_00_000})
        cf.run_checks(y, {"x": 1})
        self.assertEqual([c[1] for c in y.checks], ["FAIL", "FAIL"])
        self.assertIn("wrong side", y.checks[0][2])


class OtherLayouts(unittest.TestCase):
    """General layout rules found on partner files outside the golden set (synthetic text, not their figures)."""
    def test_statement_footer_is_not_a_notes_title(self):
        page = ("M/s ABC TRADERS BALANCE SHEET AS ON 31 MARCH, 2025\nLIABILITIES | SCH. | AMOUNT | ASSETS | SCH. | AMOUNT\n"
                "Capital A/c | 1 | 1,000.00 | Debtors | 2 | 1,000.00\nTOTAL | 1,000.00 | TOTAL | 1,000.00\n"
                "SIGNIFICANT ACCOUNTING POLICIES & NOTES TO THE ACCOUNTS")
        self.assertEqual(cf.classify(page), "bs")
        notes = "ABC TRADERS\nNOTES FORMING PART OF THE BALANCE SHEET AS AT 31.03.2025\nNote 2 Reserves | 1,000.00 | 900.00"
        self.assertEqual(cf.classify(notes), "notes")

    def test_pin_code_after_a_dash_is_not_a_nil_amount(self):
        self.assertEqual(_tag("2nd Stage, Bengaluru - 560076"), [])
        self.assertEqual([x.nil for x in _tag("VI | Exceptional items | - | -")], [True, True])

    def test_personal_pan_is_not_the_company_pan(self):
        text = "PAN AAACX1234B ... Director PAN ABCPX9876K"
        self.assertEqual(cf.pick_pan(text, "ABCPX9876K", "company"), "AAACX1234B")
        self.assertEqual(cf.pick_pan(text, "ABCPX9876K", "proprietorship"), "ABCPX9876K")

    def test_t_format_grand_totals_per_side(self):
        _, amts = cf.tag_pages(["7,00,000.00 | 4,00,000.00 | 7,00,000.00 | 4,00,000.00"])
        row = cf.build_rows(amts, {1})[0]
        assign, _ = cf.row_years(row, [2025, 2024], 2025, False)
        self.assertEqual((assign[2025].text, assign[2024].text), ("7,00,000.00", "4,00,000.00"))

    def test_fixed_assets_end_at_a_heading_without_amounts(self):
        page = ("BALANCE SHEET AS AT 31ST MARCH 2026\nCapital Account | Fixed Assets | 1,000.00\n"
                "Opening Balance | 5,000.00 | Investment\nShares | 500.00\nBorrowings | Current Assets\n"
                "Debtors | 2,000.00\nCash in hand | 3,000.00")
        r = cf.DocResult("x"); r.pages = [page]
        _, amts = cf.tag_pages([page])
        rows = cf.build_rows(amts, {1})
        ans = {row.id: "fixed_assets" if "Fixed" in row.label else "share_capital" if "Opening" in row.label
               else "current_investments" if "Shares" in row.label else "sundry_debtors" if "Debtors" in row.label
               else "cash" for row in rows}
        cf._tally_bs_fixed_assets(rows, ans, r)
        got = {row.label: ans[row.id] for row in rows}
        self.assertEqual((got["Debtors"], got["Cash in hand"], got["Shares"]), ("sundry_debtors", "cash", "current_investments"))


def _fy(values, has_bs=True, has_pl=False):
    y = cf.FyData(2025)
    y.has_bs, y.has_pl = has_bs, has_pl
    y.values, y.identity_values = dict(values), dict(values)
    return y


class Checks(unittest.TestCase):
    def test_pass_only_when_totals_agree(self):
        ok = _fy({"share_capital": 100, "sundry_creditors": 900, "cash": 1000,
                  "bs_total_assets_printed": 1000, "bs_total_liabilities_printed": 1000})
        cf.run_checks(ok, {"x": 1})
        self.assertTrue(cf.verified(ok))
        bad = _fy({"share_capital": 100, "sundry_creditors": 900, "cash": 1000,
                   "bs_total_assets_printed": 1000, "bs_total_liabilities_printed": 1500})
        cf.run_checks(bad, {"x": 1})
        self.assertFalse(cf.verified(bad))
        self.assertIn("FAIL", [c[1] for c in bad.checks])

    def test_a_difference_is_never_a_clean_pass(self):
        y = _fy({"share_capital": 100, "cash": 10_000_200, "sundry_creditors": 10_000_100,
                 "bs_total_assets_printed": 10_000_200, "bs_total_liabilities_printed": 10_000_000})
        cf.run_checks(y, {"x": 1})
        st = {c[0]: c for c in y.checks}
        self.assertEqual(st["Total Asset = printed Balance Sheet total"][1], "PASS")
        liab = st["Total Liabilities = printed Balance Sheet total"]
        self.assertEqual(liab[1], "PASS within ₹200.00")
        self.assertIn("tolerance", liab[2])
        self.assertTrue(cf.verified(y))
        self.assertFalse(cf.clean_pass(y))

    def test_missing_total_is_not_a_pass(self):
        y = _fy({"share_capital": 100, "cash": 100})
        cf.run_checks(y, {"x": 1})
        self.assertFalse(cf.verified(y))
        self.assertIn("NOT CHECKED", [c[1] for c in y.checks])


_BS = ("ACME TRADERS PRIVATE LIMITED\nBALANCE SHEET AS AT 31.03.2025\n"
       "Particulars | Note | As at 31.03.2025 | As at 31.03.2024\n"
       "Share Capital | 1 | 1,00,000.00 | 1,00,000.00\n"
       "Reserves and Surplus | 2 | 5,00,000.00 | 4,00,000.00\n"
       "Trade Payables | 3 | 2,00,000.00 | 1,00,000.00\n"
       "TOTAL | 8,00,000.00 | 7,00,000.00\n"
       "Cash and Bank | 8,00,000.00 | 7,00,000.00\n"
       "TOTAL | 8,00,000.00 | 7,00,000.00")


def _face_vs_notes(notes_page, buckets=("share_capital", "reserves", "sundry_creditors")):
    """Contributions for FY 23-24 of _BS, with each line's note figure attached as extract_document does."""
    pages = [_BS, notes_page]
    _, amts = cf.tag_pages(pages)
    kinds = ["bs", "notes"]
    sections = cf._note_sections(pages, kinds, {a.note for a in amts.values() if a.note and a.page == 1})
    by_line = cf.defaultdict(list)
    for a in amts.values():
        by_line[(a.page, a.line_no)].append(a)
    cols = {i + 1: cf.page_columns(p) for i, p in enumerate(pages)}
    rows = cf.build_rows(amts, {1})
    y = cf.FyData(2024)
    y.has_bs = True
    fields = list(buckets) + ["bs_total_liabilities_printed", "cash", "bs_total_assets_printed"]
    for row, field in zip(rows, fields):
        assign, _ = cf.row_years(row, cols[1][row.line_no], 2025, False)
        noted = cf._note_figures(row, assign, sections, by_line, cols)
        c = cf.Contribution(field, assign[2024], row, "acme.pdf")
        c.note_alt = noted.get(2024)
        y.contrib.append(c)
    y.values = y.identity_values = cf._values(y.contrib, {"acme.pdf": 1})
    cf.run_checks(y, {"acme.pdf": 1})
    return y


class FaceVersusNotes(unittest.TestCase):
    """Rule: when the Balance Sheet face figures do not add up to its printed total but the notes'
    figures do, the notes' figures are used, flagged and explained."""

    def test_notes_used_when_they_add_up(self):
        notes = ("NOTES TO THE FINANCIAL STATEMENTS\nNOTE-1 Share Capital | As at 31.03.2025 | As at 31.03.2024\n"
                 "Equity shares | 1,00,000.00 | 1,00,000.00\n"
                 "NOTE-2 Reserves & Surplus | As at 31.03.2025 | As at 31.03.2024\n"
                 "Opening balance | 4,50,000.00 | 3,00,000.00\nClosing balance | 5,00,000.00 | 4,50,000.00\n"
                 "NOTE-3 Trade payables | As at 31.03.2025 | As at 31.03.2024\n"
                 "Sundry Creditors | 2,00,000.00 | 1,50,000.00")
        y = _face_vs_notes(notes)
        self.assertTrue(cf.verified(y), y.checks)
        self.assertEqual(y.values["reserves"], 450000.0)
        self.assertEqual(y.values["sundry_creditors"], 150000.0)
        self.assertEqual(set(y.from_notes), {"reserves", "sundry_creditors"})
        self.assertIn("Note 2", y.from_notes["reserves"][0])
        self.assertFalse(cf.clean_pass(y))                      # shown as verified with the notes, not a clean pass
        src = {f: s[0][5] for f, s in y.sources.items()}
        self.assertTrue(src["reserves"].startswith("Note 2"))
        self.assertEqual(src["share_capital"], "Balance Sheet / P&L")

    def test_face_kept_when_notes_do_not_add_up_either(self):
        notes = ("NOTES TO THE FINANCIAL STATEMENTS\nNOTE-2 Reserves & Surplus | As at 31.03.2025 | As at 31.03.2024\n"
                 "Closing balance | 5,00,000.00 | 4,10,000.00\n"
                 "NOTE-3 Trade payables | As at 31.03.2025 | As at 31.03.2024\nSundry Creditors | 2,00,000.00 | 1,20,000.00")
        y = _face_vs_notes(notes)
        self.assertFalse(cf.verified(y))
        self.assertEqual(y.values["reserves"], 400000.0)
        self.assertEqual(y.from_notes, {})

    def test_note_line_must_match_the_other_year(self):
        # the current-year figure in the note differs from the face too: not the same line, never used
        notes = ("NOTES TO THE FINANCIAL STATEMENTS\nNOTE-2 Reserves & Surplus | As at 31.03.2025 | As at 31.03.2024\n"
                 "Closing balance | 5,10,000.00 | 4,50,000.00\n"
                 "NOTE-3 Trade payables | As at 31.03.2025 | As at 31.03.2024\nSundry Creditors | 2,10,000.00 | 1,50,000.00")
        y = _face_vs_notes(notes)
        self.assertFalse(cf.verified(y))
        self.assertEqual(y.from_notes, {})


class Template(unittest.TestCase):
    def test_formulas_and_layout(self):
        import openpyxl
        y1, y2 = cf.FyData(2024), cf.FyData(2025)
        for y in (y1, y2):
            y.has_bs = y.has_pl = True
            y.values = {"turnover": 1e8, "purchases": 9e7, "pat": 1e6, "share_capital": 1e6, "cash": 1e6,
                        "bs_total_assets_printed": 1e6, "bs_total_liabilities_printed": 1e6}
            y.checks = [("Total Asset = printed Balance Sheet total", "PASS", "", True)]
        wb = openpyxl.load_workbook(io.BytesIO(ct.build_workbook(
            [{"name": "ACME PVT LTD", "pan": "AAACA1234B", "years": [y1, y2], "notes": [], "units": {"a.pdf": ("rupees", "")}}])))
        ws = wb["ACME PVT LTD"]
        self.assertEqual([ws["C5"].value, ws["D5"].value], ["24-25", "23-24"])          # current FY left (team's request)
        self.assertEqual(ws["C7"].value, "=C6-(C52-C53+C54-C55+C56+C57+C58)")           # GP from the P&L workings
        self.assertEqual(ws["C9"].value, "=SUM(C11:C14)")                               # EBITA = PAT+Tax+Interest+Dep
        self.assertEqual(ws["C36"].value, "=C28+C27+C32+C30+C29+C33+C31+C34+C35")
        self.assertEqual(ws["C47"].value, '=IFERROR(AVERAGE(D9,C9)/AVERAGE(D26,C26),"")')  # averages on the current year
        self.assertIsNone(ws["D47"].value)
        self.assertEqual(ws["C8"].number_format, "0.00%")
        for row in (8, 10, 15, 45, 46, 47):                                             # GP%, EBITA%, PAT%, ROCE, ROE in %
            self.assertEqual(ws[f"C{row}"].number_format, "0.00%")
        self.assertEqual(ws["C43"].value, '=IFERROR(SUM(C19:C20,C23:C24)/C18,"")')       # D/E: current + non-current loans
        self.assertEqual(ws["C44"].value, '=IFERROR(SUM(C19:C25)/C18,"")')              # TOL/TNW: current + non-current liabilities
        self.assertIsNone(ws["C3"].value)                                               # SAP code never from the PDF
        self.assertAlmostEqual(ws["C6"].value, 10.0)                                    # Crores
        self.assertIn("Sources", wb.sheetnames)


class ResultsFormatAndGrouping(unittest.TestCase):
    def test_listed_results_use_full_year_columns(self):
        page = ("Statement of Financial Results for the Half Year Ended & Year Ended 31st March, 2026\n"
                "Particulars | Half year Ended | Full year Ended\n"
                "For the period ended | For the period ended | For the period ended | For the year ended | For the year ended\n"
                "31st March, 2026 | 30th Sept, 2025 | 31th March, 2025 | March 31, 2026 | March 31, 2025\n"
                "Revenue from operations (net) | 3,727.90 | 2,119.37 | 1,301.60 | 5,847.26 | 3,650.59\n")
        self.assertEqual(cf.classify(page), "pl")
        self.assertEqual(cf.page_columns(page)[4], [None, None, None, 2026, 2025])

    def _doc(self, name, co, sec, pan=""):
        d = cf.DocResult(name)
        d.company, d.pan = co, pan
        for fy in (2025, 2026):
            d.sections[fy] = {sec}
            d.contrib[fy] = []
        return d

    def test_split_bs_and_pl_files_are_one_partner(self):
        for a, b in (("M/s ABC Traders", "ABC Trading Co. Pvt Ltd"), ("Dolly Exim Private Limited", "Dolly Exlm Pvt Ltd"),
                     ("Sun Infotech", ""), ("Zest Computers", "Kumar & Associates")):
            groups = cf.group_docs([self._doc("bs.pdf", a, "bs"), self._doc("pl.pdf", b, "pl")])
            self.assertEqual(len(groups), 1, (a, b))
            self.assertIn(groups[0]["name"], (a, b))
            self.assertTrue(groups[0]["merge_notes"])               # every join is shown to the user

    def test_different_partners_stay_apart(self):
        a, b = self._doc("a.pdf", "Zest Computers", "bs"), self._doc("b.pdf", "Computek Systems", "bs")
        for d in (a, b):
            d.sections[2026].add("pl")
        self.assertEqual(len(cf.group_docs([a, b])), 2)
        x, y = self._doc("x.pdf", "Sun Infotech", "bs", "AAAPS1234C"), self._doc("y.pdf", "Sun Infotech", "pl", "BBBPS9999C")
        self.assertEqual(len(cf.group_docs([x, y])), 2)             # PANs differ: never joined


class GeneralChatTemplateNote(unittest.TestCase):
    def test_template_requests_get_the_note(self):
        fields = ("extract these for Future IT Zone: Turnover, GP, GP%, EBITA, Interest Cost, Tax, Depreciation, PAT, "
                  "Share Capital, Reserves & Surplus, Secured loans, Sundry Creditors, Closing Stock, Sundry Debtors")
        self.assertTrue(ct.is_template_request(fields))
        self.assertTrue(ct.is_template_request("PAN NO\nPartner Name\nTurnover\nNetworth\nCurrent Ratio\nTOL/TNW"))
        self.assertTrue(ct.is_template_request("please fill the financial template from this pdf"))
        self.assertTrue(ct.is_template_request("fill this template for both years"))

    def test_ordinary_questions_do_not(self):
        for q in ("What is the turnover and PAT of this company?", "Summarize this document and describe what it contains.",
                  "Compare depreciation and fixed assets across years", "Make an Excel of the sales report",
                  "Create a quotation template", "what's the ROE?",
                  "Company, Location/Type, Period, Sales/Revenue, Net Profit, BS Total"):
            self.assertFalse(ct.is_template_request(q), q)


@unittest.skipUnless(os.getenv("APEX_LIVE"), "live: OCR + model on the 5 real PDFs")
class LiveAccuracy(unittest.TestCase):
    def test_five_pdfs_against_golden(self):
        from tests.credit_accuracy import GOLDEN, after_pred, score
        golden = json.load(open(GOLDEN))
        folder = "/home/admin/Downloads/OneDrive_2026-07-27/DEMO PDF/"
        cache = os.getenv("APEX_CREDIT_PAGES")
        from app import create_app
        app = create_app()
        docs = []
        with app.app_context():
            for name in golden["files"]:
                raw = open(folder + name, "rb").read()
                pages = None
                if cache and os.path.exists(os.path.join(cache, name + ".json")):
                    pages = json.load(open(os.path.join(cache, name + ".json")))[0]
                docs.append(cf.extract_document(raw, name, "qwen3-coder:30b", pages=pages))
        companies = cf.build_companies(docs)
        after = {co["name"]: {cf.fy_label(y.fy): {"values": y.values, "checks": [c[:3] for c in y.checks], "pan": co["pan"]}
                              for y in co["years"]} for co in companies}
        res = score(after_pred(after, golden), golden)
        wrong = [r for r in res["rows"] if not r[5]]
        # the verified flag must never be wrong: a sheet is only marked verified when code checks passed
        self.assertFalse([r for r in wrong if r[2] == "verified flag"], wrong)
        self.assertGreaterEqual(res["ok"] / res["total"], 0.97, wrong)


if __name__ == "__main__":
    unittest.main()
