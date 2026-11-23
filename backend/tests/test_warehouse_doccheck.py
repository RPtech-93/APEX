"""Warehouse document check (Phase A): reading rules, storage/retention, SAP matching, answer text.

    venv/bin/python -m unittest tests.test_warehouse_doccheck

Offline: SAP is faked, the model is not called, files go to a temp folder.
"""
import json
import os
import stat
import tempfile
import time
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="apex_doccheck_test_")
os.environ["WH_DOC_DIR"] = os.path.join(_TMP, "wh_docs")
os.environ.setdefault("APEX_AGENT_DB", os.path.join(_TMP, "agent_engine.db"))

from services import warehouse_doccheck as wd  # noqa: E402
from services import warehouse_doccheck_sap as ws  # noqa: E402
from services import warehouse_doccheck_tool as wt  # noqa: E402


class ReadingRules(unittest.TestCase):
    def test_bank_details_are_masked(self):
        lines, n = wd.mask_bank(["Invoice No: X1", "Bank Detail", "0035570004, Citibank N.A., MG Road",
                                 "Type of Supply: B2B Bank name: BANK OF AMERICA", "Account number: 70011010",
                                 "Swift Code: BOFAIN4XMAA", "(MICR#560037002, RTGS/NEFT#CITI0000004)", "Total 5"])
        self.assertEqual(lines[0], "Invoice No: X1")
        self.assertEqual(lines[-1], "Total 5")
        self.assertEqual(n, 6)
        self.assertFalse(any(x in " ".join(lines) for x in ("0035570004", "70011010", "BOFAIN", "CITI0000004")))

    def test_po_suffixes_are_cleaned(self):
        self.assertEqual(wd.clean_po("4503880263A125")[0], "4503880263")
        self.assertEqual(wd.clean_po("4503737329-R1306HE")[0], "4503737329")
        self.assertEqual(wd.clean_po("4503916087"), ("4503916087", None))
        self.assertIsNone(wd.clean_po("ABC123")[0])

    def test_gstin_check_digit(self):
        for g in ("27AAACR2162H1ZK", "34AABCI3372H1ZR", "27AAACC9862F1ZI"):
            self.assertTrue(wd.gstin_ok(g), g)
        self.assertFalse(wd.gstin_ok("27AAACR2162H1ZL"))
        self.assertFalse(wd.gstin_ok("27AAACR2162H1Z"))

    def test_copy_pages_are_counted_once(self):
        body = ["PAN: X", "Invoice No: RV1", "10 13DNS09300", "84715000 102 EA"]
        pages = [{"no": 1, "lines": ["Tax Invoice ORIGINAL FOR RECIPIENT"] + body},
                 {"no": 2, "lines": ["Annexure to Tax ORIGINAL FOR RECIPIENT", "HSN summary"]},
                 {"no": 3, "lines": ["Tax Invoice DUPLICATE FOR TRANSPORTER"] + body},
                 {"no": 4, "lines": ["Tax Invoice TRIPLICATE FOR SUPPLIER"] + body},
                 {"no": 5, "lines": ["Tax Invoice Copy"] + body}]
        kept, copies = wd.unique_pages(pages)
        self.assertEqual([p["no"] for p in kept], [1, 2])
        self.assertEqual(copies, {3: 1, 4: 1, 5: 1})

    def test_serial_lists_only(self):
        pages = [{"no": 7, "lines": ["Sr No Part No Description Qty Serial Number", "GSTIN/Unique ID: 27AAACR2162H1ZK",
                                     "SO No/Date G001003205/19.09.2026", "PG064R7H/PG064R6S/PG064R6E",
                                     "Desktop TC neo U5225 /PG064R84/PG064R7M", "                      /PG064R7X"]},
                 {"no": 1, "lines": ["Tax Invoice (no list heading)", "AAA111/BBB222/CCC333"]}]
        self.assertEqual(wd.printed_serials(pages),
                         ["PG064R7H", "PG064R6S", "PG064R6E", "PG064R84", "PG064R7M", "PG064R7X"])

    def test_numbers_match_whole_tokens_only(self):
        pages = [{"no": 1, "lines": ["10 13DNS09300", "84715000 102 EA 117048.00"]}]
        self.assertFalse(wd.locate("10", [{"no": 1, "lines": ["84715000 102 EA"]}], 1, 1, token=True)[0])
        self.assertEqual(wd.locate("102", pages, 1, 2, token=True)[:3], (True, 1, 2))
        self.assertEqual(wd.locate("10", pages, 1, 1, token=True)[:3], (True, 1, 1))

    def test_numbers_and_dates(self):
        self.assertEqual(wd._to_num("7,11,000.00 INR"), 711000.0)
        self.assertIsNone(wd._to_num("1 0"))
        self.assertEqual(wd.iso_date("13.10.2026"), "2026-10-13")
        self.assertEqual(wd.iso_date("13 Oct 2026"), "2026-10-13")

    def test_scanned_pdf_is_refused(self):
        with mock.patch("pdfplumber.open") as op:
            page = mock.Mock(); page.extract_text.return_value = ""
            op.return_value.pages = [page, page]
            with self.assertRaises(wd.DocError) as err:
                wd.read_pdf(b"%PDF-1.4 fake")
        self.assertIn("Phase B", str(err.exception))
        with self.assertRaises(wd.DocError):
            wd.read_pdf(b"\x89PNG not a pdf")


class Storage(unittest.TestCase):
    def test_backend_only_and_owner_only(self):
        doc_id = wd.save_upload("a.pdf", b"%PDF-1.4 x", "Someone@rptechindia.com")
        self.assertEqual(stat.S_IMODE(os.stat(wd.STORE_DIR).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(wd.STORE_DIR, doc_id + ".pdf")).st_mode), 0o600)
        meta, raw = wd.load(doc_id, "someone@rptechindia.com")
        self.assertEqual((meta["file"], raw), ("a.pdf", b"%PDF-1.4 x"))
        with self.assertRaises(wd.DocError):
            wd.load(doc_id, "other@rptechindia.com")
        with self.assertRaises(wd.DocError):
            wd.load("../../etc/passwd", "someone@rptechindia.com")

    def test_deleted_after_7_days(self):
        doc_id = wd.save_upload("old.pdf", b"%PDF-1.4 x", "a@rptechindia.com")
        old = time.time() - 8 * 86400
        for ext in (".pdf", ".json"):
            os.utime(os.path.join(wd.STORE_DIR, doc_id + ext), (old, old))
        self.assertGreaterEqual(wd.sweep(), 2)
        with self.assertRaises(wd.DocError) as err:
            wd.load(doc_id, "a@rptechindia.com")
        self.assertIn("7 days", str(err.exception))


def _doc(lines, po="4503880263", gst="34AABCI3372H1ZR", serials=()):
    f = lambda v: {"value": v, "source": "page 1, line 1"}  # noqa: E731
    return {"file": "t.pdf", "n_pages": 1, "copies": {}, "masked_lines": 0, "doc_type": "tax_invoice",
            "header": {"invoice_no": f("RV1"), "invoice_date": {**f("13.10.2026"), "iso": "2026-10-13"},
                       "supplier_gstin": f(gst), "buyer_gstin": f("27AAACR2162H1ZK"),
                       "po_no": {**f(po + "A125"), "clean": po}},
            "lines": [{"item_no": f(i), "part_no": f(p), "description": f("d"), "qty": {**f(str(q)), "number": q},
                       "uom": f("EA"), "review": [], "qty_check": "ok"} for i, p, q in lines],
            "qr": None, "serials": list(serials), "review": []}


def _fake_sap(grn=(), inbound=(), received=None, serials=None):
    """SAP as in the Lenovo sample: real PO 4503916087 (seller GSTIN), printed PO 4503880263 (other GSTIN)."""
    def q(sql, params=None):
        if "FROM SAPABAP1.MATDOC" in sql and "XBLNR=?" in sql:
            return list(grn)
        if "SUM(CASE WHEN BWART='101'" in sql:
            return [{"EBELN": k[0], "EBELP": k[1], "QTY": v} for k, v in (received or {}).items()]
        if "LIKP" in sql:
            return list(inbound)
        if "IHREZ" in sql:
            return []
        if "FROM SAPABAP1.EKKO k" in sql:
            return [{"EBELN": "4503916087", "BSART": "RDO", "BEDAT": "20261014", "LIFNR": "1", "STCD3": "34AABCI3372H1ZR"},
                    {"EBELN": "4503880263", "BSART": "RDO", "BEDAT": "20260916", "LIFNR": "2", "STCD3": "33AABCI3372H1ZT"}]
        if "FROM SAPABAP1.EKPO p" in sql:
            it = lambda po, i, m, f, q: {"EBELN": po, "EBELP": i, "MATNR": m, "MFRPN": f, "TXZ01": "", "WERKS": "2000",  # noqa
                                          "LGORT": "SVIR", "MENGE": q, "MEINS": "EA", "LOEKZ": "", "ELIKZ": ""}
            return [it("4503916087", "00010", "R-64A1KACMWW", "64A1KACMWW", 102),
                    it("4503916087", "00020", "R-13DNS09300", "13DNS09300", 102),
                    it("4503880263", "00010", "SM-5WS0Q81877", "5WS0Q81877", 4)]
        if "SER03" in sql:
            return [{"SERNR": s} for s in (serials or {}).get(params[2], [])]
        raise AssertionError(sql)
    return q


INB = [{"VBELN": "0180748454", "ERDAT": "20261014", "POSNR": "000010", "VGBEL": "4503916087", "VGPOS": "000010",
        "MATNR": "R-64A1KACMWW", "LFIMG": 102, "VRKME": "EA", "WERKS": "2000"},
       {"VBELN": "0180748454", "ERDAT": "20261014", "POSNR": "000020", "VGBEL": "4503916087", "VGPOS": "000020",
        "MATNR": "R-13DNS09300", "LFIMG": 102, "VRKME": "EA", "WERKS": "2000"}]


class SapMatching(unittest.TestCase):
    def test_grn_not_posted_uses_inbound_po_and_flags_wrong_printed_po(self):
        doc = _doc([("10", "13DNS09300", 102), ("20", "64A1KACMWW", 102)])
        r = ws.check(doc, _fake_sap(inbound=INB))
        self.assertEqual([p["po"] for p in r["pos"]], ["4503916087"])
        self.assertFalse(r["grn_posted"])
        self.assertEqual([(x["status"], x["po_item"], x["sap_material"]) for x in r["lines"]],
                         [("match", "20", "R-13DNS09300"), ("match", "10", "R-64A1KACMWW")])
        self.assertIn("is not the PO SAP links", r["review"][0])
        self.assertIn("33AABCI3372H1ZT", r["review"][0])
        text = wt.reply_text(doc, r)
        self.assertIn("GRN not posted yet - compared with the PO and the inbound delivery.", text)
        self.assertIn("Summary: 2 line(s) - 2 match, 0 short, 0 excess, 0 not on PO.", text)
        self.assertIn("Nothing was written to SAP", text)

    def test_excess_and_not_on_po(self):
        doc = _doc([("10", "13DNS09300", 150), ("30", "XYZ999", 5)])
        r = ws.check(doc, _fake_sap(inbound=INB[1:]))
        self.assertEqual([x["status"] for x in r["lines"]], ["excess", "not on PO"])
        self.assertIn("more than the open PO qty 102", r["lines"][0]["detail"])

    def test_already_received_reduces_open_qty(self):
        doc = _doc([("10", "13DNS09300", 102)])
        r = ws.check(doc, _fake_sap(inbound=INB[1:], received={("4503916087", "00020"): 50}))
        self.assertEqual(r["lines"][0]["status"], "excess")
        self.assertIn("already received 50", r["lines"][0]["detail"])

    def test_grn_posted_short_and_serials(self):
        grn = [{"MBLNR": "5000000001", "MJAHR": "2026", "ZEILE": "0001", "BWART": "101", "EBELN": "4503916087",
                "EBELP": "00020", "MATNR": "R-13DNS09300", "WERKS": "2000", "MENGE": 100, "MEINS": "EA",
                "BUDAT": "20261015", "XBLNR": "RV1"}]
        doc = _doc([("10", "13DNS09300", 102)], serials=["S1", "S2", "S3"])
        r = ws.check(doc, _fake_sap(grn=grn, serials={"0001": ["S1", "S2", "S9"]}))
        self.assertTrue(r["grn_posted"])
        self.assertEqual(r["lines"][0]["status"], "short")
        self.assertIn("short by 2", r["lines"][0]["detail"])
        self.assertEqual((r["serials"]["missing_in_grn"], r["serials"]["extra_in_grn"]), (["S3"], ["S9"]))
        text = wt.reply_text(doc, r)
        self.assertIn("serial missing: S3", text)
        self.assertIn("extra serial: S9", text)

    def test_printed_po_only_must_have_the_sellers_gstin(self):
        doc = _doc([("10", "5WS0Q81877", 4)])
        r = ws.check(doc, _fake_sap())
        self.assertEqual(r["pos"], [])
        self.assertIn("33AABCI3372H1ZT", r["review"][0])
        self.assertEqual(r["lines"][0]["status"], "not on PO")

    def test_part_number_forms(self):
        item = {"MATNR": "R-13DNS09300", "MFRPN": "13DNS09300"}
        self.assertTrue(ws.part_matches("13DNS09300", item))
        self.assertTrue(ws.part_matches("13dns 09300", item))
        self.assertFalse(ws.part_matches("13DNS0930", item))


class Tool(unittest.TestCase):
    def test_tool_reply_and_errors(self):
        doc = _doc([("10", "13DNS09300", 102)])
        with mock.patch.object(wd, "load", return_value=({"doc_id": "a" * 16, "file": "t.pdf"}, b"%PDF")) as ld, \
                mock.patch.object(wd, "analyse", return_value=doc), \
                mock.patch.object(ws, "check", return_value=ws.check(doc, _fake_sap(inbound=INB[1:]))):
            # an id typed by the model is ignored: the ids come from code (ctx["uploaded_docs"])
            out = wt.document_check({"doc_id": "ba36370b6a64e27"}, {"email": "x@rptechindia.com",
                                                                     "uploaded_docs": ["a" * 16]})
        ld.assert_called_once_with("a" * 16, "x@rptechindia.com")
        self.assertIn("| 10 | 13DNS09300 |", out["reply"])
        self.assertTrue(out["verbatim_reply"])
        self.assertEqual(out["counts"][0]["match"], 1)
        from services.agent_tools import ToolError
        with self.assertRaises(ToolError):
            wt.document_check({}, {"email": "x@rptechindia.com", "uploaded_docs": ["nope"]})

    def test_two_uploads_one_call(self):
        doc = _doc([("10", "13DNS09300", 102)])
        with mock.patch.object(wd, "load", side_effect=lambda i, e: ({"doc_id": i, "file": i + ".pdf"}, b"%PDF")), \
                mock.patch.object(wd, "analyse", side_effect=lambda raw, f: {**doc, "file": f}), \
                mock.patch.object(ws, "check", return_value=ws.check(doc, _fake_sap(inbound=INB[1:]))):
            out = wt.document_check({}, {"email": "x@rptechindia.com", "uploaded_docs": ["a" * 16, "b" * 16]})
        self.assertEqual(out["files"], ["a" * 16 + ".pdf", "b" * 16 + ".pdf"])
        self.assertEqual(out["reply"].count("Document check: "), 2)

    def test_no_upload_in_message_uses_latest_of_this_user(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(wd, "STORE_DIR", d):
            old = wd.save_upload("old.pdf", b"%PDF-1.4 a", "u@rptechindia.com")
            mine = wd.save_upload("new.pdf", b"%PDF-1.4 b", "u@rptechindia.com")
            wd.save_upload("other.pdf", b"%PDF-1.4 c", "someone.else@rptechindia.com")
            meta = os.path.join(d, old + ".json")
            m = json.load(open(meta)); m["uploaded"] -= 100; json.dump(m, open(meta, "w"))
            self.assertEqual(wd.latest_upload("U@rptechindia.com"), mine)
            self.assertIsNone(wd.latest_upload("nobody@rptechindia.com"))
        with mock.patch.object(wd, "latest_upload", return_value=None):
            from services.agent_tools import ToolError
            with self.assertRaises(ToolError):
                wt.document_check({}, {"email": "x@rptechindia.com"})

    def test_upload_note_has_no_id(self):
        import inspect
        from blueprints import assistant
        src = inspect.getsource(assistant._warehouse_doc_stream)
        self.assertNotIn("doc_id=", src)
        self.assertIn('context={"uploaded_docs": doc_ids}', src)


class VerbatimReply(unittest.TestCase):
    def test_engine_shows_the_tools_text_when_the_model_rewords_it(self):
        from services import agent_engine, agents
        reply = "Document check: t.pdf\nInvoice no: RV1 (page 1, line 3)\nNothing was written to SAP."
        calls = [{"tool_calls": [{"id": "c1", "type": "function", "function": {
                     "name": "document_check", "arguments": '{}'}}], "content": ""},
                 {"tool_calls": [], "content": "The invoice RV1 looks fine."}]
        with mock.patch.object(agent_engine.llm_client, "chat_tools", side_effect=calls), \
                mock.patch.dict(agent_engine.agent_tools._REGISTRY["document_check"],
                                {"fn": lambda a, c: {"reply": reply, "verbatim_reply": True}}):
            ans = agent_engine.run_to_end(agents.get_agent("warehouse"), "x@rptechindia.com", "check")
        self.assertEqual(ans["text"], reply)


if __name__ == "__main__":
    unittest.main()
