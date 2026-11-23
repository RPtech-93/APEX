"""Warehouse Agent order_status tool + the engine's date check. Offline (SAP mocked).

    venv/bin/python -m unittest tests.test_warehouse_orders
"""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("APEX_AGENT_DB", os.path.join(tempfile.mkdtemp(prefix="apex_orders_test_"), "agent_engine.db"))

from services import agent_engine, agent_tools, warehouse_orders, wh_dispatch  # noqa: E402
from tests.test_wh_api import _fake_q  # noqa: E402

CTX = {"agent_id": "warehouse", "run_id": "testrun0001", "email": "apex-test-plain@rptechindia.com"}
TOOL = agent_tools.get("order_status")["fn"]


def _api(**over):
    """What /api/wh/order-status returns for a canned delivery."""
    return wh_dispatch.order_status("8000000001", _fake_q(**over))


class OrderStatusTool(unittest.TestCase):
    def test_uses_the_same_code_as_the_api(self):
        api = _api()
        with mock.patch.object(wh_dispatch, "order_status", return_value=api) as fn:
            out = TOOL({"doc": " 8000000001 "}, CTX)
        fn.assert_called_once_with("8000000001")
        self.assertEqual(out["stuck_at"], "E-way bill")
        self.assertIn("portal", out["stuck_meaning"])

    def test_timeline_lines_in_order_with_api_dates(self):
        with mock.patch.object(wh_dispatch, "order_status", return_value=_api()):
            out = TOOL({"doc": "8000000001"}, CTX)
        self.assertEqual(out["timeline"], [
            "DO created: 2026-10-13 10:15 (DO 8000000001)",
            "PGI: 2026-10-13",
            "Invoice: 2000000001, ODN S27001, dated 2026-10-13",
            "E-invoice (IRN): yes, 2026-10-13",
            "E-way bill: not in SAP",
            "Transporter: not in SAP",
            "Docket / AWB: not in SAP",
            "Dispatched: not available in SAP (WMS)",
        ])
        self.assertNotIn("back_dated", out)
        self.assertTrue(out["reply"].startswith("DO 8000000001 - status in SAP:\n\n- DO created: 2026-10-13 10:15"))
        self.assertIn("\nStuck at: E-way bill\n", out["reply"])
        self.assertIn("- Dispatched: not available in SAP (WMS)", out["reply"])

    def test_back_dated_pgi(self):
        likp = [{"VBELN": "8000000001", "ERDAT": "20261013", "ERZET": "133337", "WADAT_IST": "20261008",
                 "WBSTK": "C", "VSTEL": "SVIR", "LFART": "ZRLF", "BOLNR": "", "PLANTS": "2000"}]
        with mock.patch.object(wh_dispatch, "order_status", return_value=_api(LIKP=likp)):
            out = TOOL({"doc": "8000000001"}, CTX)
        self.assertIn("back-dated", out["back_dated"])
        self.assertIn("2026-10-08", out["back_dated"])

    def test_not_found(self):
        with mock.patch.object(wh_dispatch, "order_status", side_effect=wh_dispatch.NotFound("x")):
            out = TOOL({"doc": "9999999999"}, CTX)
        self.assertEqual(out["found"], False)
        self.assertEqual(out["answer"], "I could not find this document in SAP (9999999999).")

    def test_garbage_refused_without_sap(self):
        with mock.patch.object(wh_dispatch, "order_status") as fn:
            for bad in ("1;DROP", "' OR 1=1 --", "", "8003916978 UNION SELECT"):
                with self.assertRaises(agent_tools.ToolError, msg=bad) as err:
                    TOOL({"doc": bad}, CTX)
                self.assertIn("refused", str(err.exception))
        fn.assert_not_called()

    def test_hinglish_line_only_for_hinglish_questions(self):
        with mock.patch.object(wh_dispatch, "order_status", return_value=_api()):
            for q in ("Where is DO 8000000001?", "Track DO 8000000001 please", "Is DO 8000000001 delayed?",
                      "Check DO 8000000001 for Kab Logistics"):
                out = TOOL({"doc": "8000000001"}, {**CTX, "prompt": q})
                self.assertTrue(out["reply"].startswith("DO 8000000001 - status in SAP:"), q)
                self.assertNotIn("atka", out["reply"])
                self.assertNotIn("hinglish_line", out)
            for q in ("DO 8000000001 kahan atka hai?", "8000000001 ka status kya hai", "DO 8000000001 कहाँ है?"):
                out = TOOL({"doc": "8000000001"}, {**CTX, "prompt": q})
                self.assertTrue(out["reply"].startswith("Yeh E-way bill step par atka hai.\n\nDO 8000000001"), q)
        self.assertTrue(out["verbatim_reply"])

    def test_registered_for_warehouse_agent(self):
        from services import agents
        self.assertIn("order_status", agents.get_agent("warehouse")["tools"])
        self.assertEqual(agent_tools.get("order_status")["kind"], "read")


class DateCheck(unittest.TestCase):
    SRC = ['{"timeline": ["DO created: 2026-10-13 13:33", "PGI: 2026-10-08"]}']

    def test_same_dates_any_format_pass(self):
        self.assertEqual(agent_engine.unverified_dates(
            "DO 2026-10-13, i.e. 13-10-2026 / 13 Oct 2026 / October 13, 2026; PGI 8 October 2026", self.SRC), [])

    def test_invented_date_flagged(self):
        self.assertEqual(agent_engine.unverified_dates("Invoice on 09-10-2026", self.SRC), ["2026-10-09"])

    def test_iso_timestamp_counts_as_a_date(self):
        self.assertEqual(agent_engine.unverified_dates("valid until 2026-10-21 23:59",
                                                       ['{"valid_until": "2026-10-21T23:59+05:30"}']), [])


if __name__ == "__main__":
    unittest.main()
