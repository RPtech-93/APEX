"""n8n data APIs (/api/wh/*): access rules, read-only SQL guard, timeline logic, approvals.

    venv/bin/python -m unittest tests.test_wh_api

Offline: SAP is replaced by canned rows, the agent DB is a throw-away file.
"""
import os
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="apex_whapi_test_")
os.environ["APEX_AGENT_DB"] = os.path.join(_TMP, "agent_engine.db")
os.environ["WH_API_KEY"] = "k" * 43
os.environ["WH_API_CALL_LOG"] = os.path.join(_TMP, "wh_api_calls.log")   # not the real call log

from flask import Flask  # noqa: E402

from blueprints import wh_api  # noqa: E402
from services import agent_store, hana_readonly, wh_dispatch  # noqa: E402

KEY = {"X-API-Key": "k" * 43}
LOCAL = {"REMOTE_ADDR": "127.0.0.1"}


def _client():
    app = Flask(__name__)
    app.register_blueprint(wh_api.wh_api_bp)
    return app.test_client()


class ReadOnlyGuard(unittest.TestCase):
    def test_allows_select_and_with(self):
        hana_readonly.check_sql("SELECT VBELN FROM SAPABAP1.LIKP WHERE VBELN=?")
        hana_readonly.check_sql("  -- comment\n WITH a AS (SELECT 1 X FROM DUMMY) SELECT * FROM a;")
        hana_readonly.check_sql("SELECT * FROM T WHERE S='DELETE; DROP'")      # text inside a literal

    def test_refuses_writes_and_tricks(self):
        for sql in ("DELETE FROM LIKP", "UPDATE LIKP SET X=1", "SELECT 1 FROM DUMMY; DELETE FROM LIKP",
                    "WITH a AS (SELECT 1 FROM DUMMY) DELETE FROM LIKP", "SELECT * FROM LIKP FOR UPDATE",
                    "CALL SYS.X()", "/* */ INSERT INTO T VALUES (1)", "SELECT 1 FROM DUMMY /* ; */ ; COMMIT"):
            with self.assertRaises(hana_readonly.ReadOnlyViolation, msg=sql):
                hana_readonly.check_sql(sql)


class Access(unittest.TestCase):
    def setUp(self):
        self.c = _client()

    def test_missing_and_wrong_key(self):
        self.assertEqual(self.c.get("/api/wh/briefing", environ_base=LOCAL).status_code, 401)
        self.assertEqual(self.c.get("/api/wh/briefing", headers={"X-API-Key": "nope"}, environ_base=LOCAL).status_code, 401)

    def test_non_local_ip(self):
        r = self.c.get("/api/wh/briefing", headers=KEY, environ_base={"REMOTE_ADDR": "192.168.10.77"})
        self.assertEqual(r.status_code, 403)

    def test_proxied_request_from_localhost_is_refused(self):
        r = self.c.get("/api/wh/briefing", headers={**KEY, "X-Forwarded-For": "192.168.10.77"}, environ_base=LOCAL)
        self.assertEqual(r.status_code, 403)

    def test_no_key_configured_fails_closed(self):
        with mock.patch.dict(os.environ, {"WH_API_KEY": ""}):
            self.assertEqual(self.c.get("/api/wh/briefing", headers=KEY, environ_base=LOCAL).status_code, 503)

    def test_bad_input(self):
        self.assertEqual(self.c.get("/api/wh/order-status?doc=1;DROP", headers=KEY, environ_base=LOCAL).status_code, 400)
        self.assertEqual(self.c.get("/api/wh/briefing?plant=2000&date=2030-01-01", headers=KEY,
                                    environ_base=LOCAL).status_code, 400)

    def test_calls_are_logged_without_body(self):
        with self.assertLogs("apex.wh_api.calls", "INFO") as logs:
            self.c.post("/api/wh/approval", json={"to": ["a@gmail.com"], "subject": "Secret subject",
                                                  "body": "Customer XYZ"}, headers=KEY, environ_base=LOCAL)
        self.assertNotIn("Secret subject", logs.output[0])
        self.assertNotIn("Customer XYZ", logs.output[0])
        self.assertIn("gmail.com", logs.output[0])


def _fake_q(**over):
    """Canned SAP rows keyed by the table the SQL reads."""
    rows = {
        "LIKP": [{"VBELN": "8000000001", "ERDAT": "20261013", "ERZET": "101500", "WADAT_IST": "20261013",
                  "WBSTK": "C", "VSTEL": "SVAC", "LFART": "ZRLF", "BOLNR": "", "PLANTS": "2000"}],
        "VBRK": [{"VBELN": "2000000001", "FKDAT": "20261013", "ERDAT": "20261013", "ERZET": "110000",
                  "XBLNR": "S27001", "FKSTO": ""}],
        "EDOCUMENT": [{"PROC_STATUS": "GEN_EINV", "CREATE_DATE": "20261013", "INV_REG_NUM": "x" * 64,
                       "ACK_DATE": "20261013", "ACK_TIME": "111000", "CANCEL_EDOC_FLAG": "", "CANC_DATE": "00000000",
                       "EWBNO": "000000000000", "EWB_CREATE_DATE": "00000000", "EWB_VALID_END_DATE": "00000000",
                       "EWB_VALID_ENDAT": "000000", "EWB_STATUS": "", "EWB_TRANS_NAME": "", "TRANS_DOC_NO": ""}],
        "EWB_HDR": [], "ZSD_ESHIP": [], "VTTP": [],
    }
    rows.update(over)

    def q(sql, params=None):
        hana_readonly.check_sql(sql)
        for key in ("EWB_HDR", "ZSD_ESHIP", "VTTP", "EDOCUMENT"):
            if key in sql:
                return rows[key]
        if "FROM SAPABAP1.VBRP r" in sql or "FROM SAPABAP1.VBRK" in sql:
            return rows["VBRK"]
        if "LIKP" in sql:
            return rows["LIKP"]
        raise AssertionError(sql)
    return q


class Timeline(unittest.TestCase):
    def test_stuck_at_first_missing_step(self):
        out = wh_dispatch.order_status("8000000001", _fake_q())
        self.assertEqual(out["doc_type"], "delivery")
        self.assertEqual(out["stuck_at"], "e_way_bill")      # EDOINEINV '000000000000' is NOT an e-way bill
        self.assertEqual(out["dispatched"], "not available in SAP (WMS)")
        self.assertEqual(out["timeline"][-1]["step"], "dispatched")

    def test_complete_with_eway_docket_and_validity(self):
        ewb = [{"EWB_NO": "152582251069", "STATUS": "G", "MARK_AS_DELETE": "", "CREATED_TS": "20261013060000",
                "TRANSPORTER_NAME": "BLUE DART", "TRANS_DOC_NO": "", "EDATE": "20261013", "ETIME": "11:30:00",
                "EVDATE": "20261014", "EVTIME": "11:59 PM", "EWB_STATUS": "GENERATED"}]
        out = wh_dispatch.order_status("8000000001", _fake_q(EWB_HDR=ewb, ZSD_ESHIP=[{"DOCKET": "123", "VENDOR": "9"}]))
        self.assertIsNone(out["stuck_at"])
        step = {s["step"]: s for s in out["timeline"]}
        self.assertEqual(step["e_way_bill"]["valid_until"], "2026-10-14T23:59+05:30")
        self.assertEqual((step["docket"]["doc"], step["docket"]["source"]), ("123", "ZSD_ESHIP"))
        self.assertEqual(step["transporter"]["name"], "BLUE DART")

    def test_cancelled_eway_does_not_count(self):
        ewb = [{"EWB_NO": "1", "STATUS": "G", "MARK_AS_DELETE": "", "CREATED_TS": "", "TRANSPORTER_NAME": "",
                "TRANS_DOC_NO": "", "EDATE": "", "ETIME": "", "EVDATE": "", "EVTIME": "", "EWB_STATUS": "CANCELLED"}]
        self.assertEqual(wh_dispatch.order_status("8000000001", _fake_q(EWB_HDR=ewb))["stuck_at"], "e_way_bill")

    def test_no_pgi(self):
        likp = [{"VBELN": "8000000001", "ERDAT": "20261013",
                 "ERZET": "101500", "WADAT_IST": "00000000", "WBSTK": "A", "VSTEL": "SVAC", "LFART": "ZRLF",
                 "BOLNR": "", "PLANTS": "2000"}]
        out = wh_dispatch.order_status("8000000001", _fake_q(LIKP=likp, VBRK=[], EDOCUMENT=[]))
        self.assertEqual(out["stuck_at"], "pgi")

    def test_doc_numbers_are_padded(self):
        self.assertEqual(wh_dispatch.normalize_doc(" 8003916978 "), "8003916978")
        self.assertEqual(wh_dispatch.normalize_doc("123"), "0000000123")
        self.assertEqual(wh_dispatch.normalize_doc("s2701728404"), "S2701728404")


class EwayCheckSwitch(unittest.TestCase):
    def _briefing(self):
        with mock.patch.object(wh_dispatch, "_counts", return_value={}), \
                mock.patch.object(wh_dispatch, "_stuck_do", return_value={}), \
                mock.patch.object(wh_dispatch, "_expiring_ewb", return_value={}), \
                mock.patch.object(wh_dispatch, "_low_stock", return_value={}), \
                mock.patch.object(wh_dispatch, "email_text", return_value=""), \
                mock.patch.object(wh_dispatch, "_stuck_no_ewb", return_value={"total": 1}) as no_ewb:
            return wh_dispatch.briefing("2000", None, q=object()), no_ewb

    def test_off_by_default_with_one_line(self):
        with mock.patch.dict(os.environ, {"WH_BRIEFING_EWB_CHECK": ""}):
            out, no_ewb = self._briefing()
        self.assertNotIn("invoice_without_eway", out["stuck"])
        self.assertTrue(out["eway_check"].startswith("E-way bill check off"))
        no_ewb.assert_not_called()

    def test_on_by_setting(self):
        with mock.patch.dict(os.environ, {"WH_BRIEFING_EWB_CHECK": "on"}):
            out, _ = self._briefing()
        self.assertEqual(out["stuck"]["invoice_without_eway"], {"total": 1})
        self.assertNotIn("eway_check", out)


class EmailText(unittest.TestCase):
    """email_text is built from the JSON only; every number in it must match the JSON."""
    DO = {"total": 12, "older_than_lookback": 46, "items": [
        {"delivery": f"80000000{i:02d}", "age_days": 30 - i, "age_hours": (30 - i) * 24 + 3} for i in range(7)]}
    EX = {"expiring_total": 9, "without_docket": 8,
          "valid_until_coverage_last_7d": {"with_valid_until": 48, "e_way_bills": 671, "percent": "7%"},
          "items": [{"e_way_bill": f"29230450{i:04d}", "invoice": f"20000000{i:02d}",
                     "delivery": None if i == 1 else f"81000000{i:02d}", "valid_until": f"2026-10-15T2{i}:59+05:30",
                     "hours_left": 10 + i} for i in range(6)]}
    LS = {"warning": "TEST DATA", "source": "fixture", "total": 2, "items": [
        {"description": "ASUS ROG Strix G16", "material": "90NB0002", "stock": 0, "shortfall_units": 5},
        {"description": "Lenovo IdeaPad Slim 3", "material": "82XV0001", "stock": 25, "shortfall_units": 5}]}
    COUNTS = {"deliveries_pgi": 298, "invoices": 297, "e_way_bills": 112}

    def _briefing(self):
        with mock.patch.dict(os.environ, {"WH_BRIEFING_EWB_CHECK": ""}), \
                mock.patch.object(wh_dispatch, "_counts", return_value=self.COUNTS), \
                mock.patch.object(wh_dispatch, "_stuck_do", return_value=self.DO), \
                mock.patch.object(wh_dispatch, "_expiring_ewb", return_value=self.EX), \
                mock.patch.object(wh_dispatch, "_low_stock", return_value=self.LS):
            return wh_dispatch.briefing("2000", "2026-10-14", q=object())

    def test_numbers_match_json(self):
        import re
        b = self._briefing()
        t = b["email_text"]
        self.assertTrue(t.startswith("Good morning,\n\nYESTERDAY (2026-10-14, plant 2000)\n"))
        self.assertNotRegex(t, r"[*#`|]")                                   # plain text, no markdown
        num = lambda label: int(re.search(re.escape(label) + r" (\d+)", t).group(1))  # noqa: E731
        self.assertEqual(num("- Deliveries posted (PGI):"), b["counts"]["deliveries_pgi"])
        self.assertEqual(num("- Invoices:"), b["counts"]["invoices"])
        self.assertEqual(num("- E-way bills in SAP:"), b["counts"]["e_way_bills"])
        self.assertEqual(int(re.search(r"DOs waiting for PGI \(top 5 oldest of last 30 days, total (\d+)\)", t).group(1)),
                         b["stuck"]["do_without_pgi"]["total"])
        self.assertEqual(int(re.search(r"no docket in SAP \(top 5, total (\d+)\)", t).group(1)),
                         b["stuck"]["eway_expiring_no_docket"]["without_docket"])
        dos = re.findall(r"^- DO (\d+) - waiting (\d+) days?$", t, re.M)
        self.assertEqual(dos, [(i["delivery"], str(i["age_days"])) for i in self.DO["items"][:5]])
        ewbs = re.findall(r"^- (?:DO|invoice) (\d+) - e-way bill expires (\S+ \S+)$", t, re.M)
        self.assertEqual(ewbs, [(i["delivery"] or i["invoice"], i["valid_until"][:16].replace("T", " "))
                                for i in self.EX["items"][:5]])
        stock = re.findall(r"^- .+ \((\w+)\): stock (\d+), short by (\d+)$", t, re.M)
        self.assertEqual(stock, [(i["material"], str(i["stock"]), str(i["shortfall_units"])) for i in self.LS["items"]])
        self.assertIn("LOW STOCK (TEST DATA - not real stock)", t)
        self.assertIn("- E-way bill check off:", t)
        self.assertIn("valid-until date in SAP (48 of 671).", t)

    def test_empty_sections_say_none(self):
        self.DO, self.EX = {**self.DO, "total": 0, "items": []}, {**self.EX, "without_docket": 0, "items": []}
        t = self._briefing()["email_text"]
        self.assertEqual(t.count("\n- none\n"), 2)


class Approval(unittest.TestCase):
    def setUp(self):
        self.c = _client()

    def test_external_refused_and_not_queued(self):
        before = len(agent_store.list_approvals())
        r = self.c.post("/api/wh/approval", json={"to": ["x@gmail.com"], "subject": "s", "body": "b"},
                        headers=KEY, environ_base=LOCAL)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(len(agent_store.list_approvals()), before)
        self.assertEqual(agent_store.list_policy_blocks(1)[0]["stage"], "wh_api.approval")

    def test_internal_goes_to_warehouse_approvals_and_only_named_approvers_decide(self):
        from services import agent_actions
        r = self.c.post("/api/wh/approval", json={"to": "someone@rptechindia.com", "subject": "s", "body": "b"},
                        headers=KEY, environ_base=LOCAL)
        self.assertEqual(r.status_code, 201)
        item = agent_store.get_approval(r.get_json()["approval_id"])
        self.assertEqual((item["agent_id"], item["status"], item["requested_by"]), ("warehouse", "pending", "n8n-api"))
        with mock.patch.object(agent_actions, "_named_approvers", return_value=["mridul.shangari@rptechindia.com"]), \
                mock.patch.object(agent_actions.rbac, "get_user",
                                  return_value=mock.Mock(status="active", role="admin")):
            self.assertTrue(agent_actions.can_decide(item, "mridul.shangari@rptechindia.com"))
            self.assertFalse(agent_actions.can_decide(item, "n8n-api"))
            self.assertFalse(agent_actions.can_decide(item, "some.admin@rptechindia.com"))


if __name__ == "__main__":
    unittest.main()
