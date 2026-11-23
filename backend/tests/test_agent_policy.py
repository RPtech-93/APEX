"""Hard send rules (services/agent_policy.py): only @rptechindia.com, and nothing is sent
without a person approving it.

    venv/bin/python -m unittest tests.test_agent_policy

Uses a throw-away agent DB (APEX_AGENT_DB) and a fake SMTP, so nothing is stored in
staging's agent_engine.db and no mail can leave the machine.
"""
import os
import re
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="apex_policy_test_")
os.environ["APEX_AGENT_DB"] = os.path.join(_TMP, "agent_engine.db")

from services import agent_actions, agent_policy, agent_store, agent_tools  # noqa: E402

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CTX = {"agent_id": "warehouse", "run_id": "testrun0001", "email": "apex-test-plain@rptechindia.com"}


def _propose(to):
    return agent_tools.get("propose_email")["fn"]({"to": to, "subject": "Low stock", "body": "List attached."}, CTX)


class RecipientRule(unittest.TestCase):
    def test_external_address_is_blocked_by_the_tool_and_logged(self):
        before = len(agent_store.list_approvals())
        with self.assertLogs("apex.agent_policy", "WARNING") as logs:
            with self.assertRaises(agent_tools.ToolError) as err:
                _propose(["someone@gmail.com"])
        self.assertIn("blocked", str(err.exception))
        self.assertIn("someone@gmail.com", logs.output[0])
        self.assertEqual(len(agent_store.list_approvals()), before)          # nothing entered Approvals
        block = agent_store.list_policy_blocks(1)[0]
        self.assertEqual((block["stage"], block["rule"]), ("propose_email", "external_recipient"))
        self.assertIn("someone@gmail.com", block["detail"])

    def test_one_external_among_internal_blocks_the_whole_email(self):
        with self.assertRaises(agent_tools.ToolError):
            _propose(["jayesh@rptechindia.com", "vendor@supplier.in"])

    def test_look_alike_domains_are_blocked(self):
        for addr in ["x@rptechindia.com.evil.com", "x@mail.rptechindia.com", "x@rptechindia.co",
                     "x@rptechindia.com@gmail.com", "Boss <x@gmail.com>", "x@rptech-india.com",
                     "x@RPTECHINDIA.COM.attacker.net", "x@rptechindiacom", "rptechindia.com"]:
            self.assertEqual(agent_policy.blocked_recipients([addr]), [addr], addr)

    def test_internal_addresses_pass_case_insensitive(self):
        self.assertEqual(agent_policy.blocked_recipients(["a.b@rptechindia.com", "X@RPTechIndia.COM"]), [])

    def test_store_refuses_outside_recipient_even_without_the_tool(self):
        # e.g. a scheduled report whose email_to has an outside address
        with self.assertRaises(agent_policy.PolicyError):
            agent_store.add_approval("warehouse", "r2", "apex-test-plain@rptechindia.com", "email", "t",
                                     {"to": ["boss@outlook.com"], "subject": "s", "body": "b"})
        with self.assertRaises(agent_policy.PolicyError):
            agent_store.add_approval("warehouse", "r2", "apex-test-plain@rptechindia.com", "ticket", "t",
                                     {"to": ["helpdesk@vendor.com"], "subject": "s", "body": "b"})

    def test_send_step_blocks_an_outside_item_already_in_the_queue(self):
        # simulate an item that got into the DB some other way (older code, manual edit)
        aid = agent_store.add_approval("warehouse", "r3", "apex-test-plain@rptechindia.com", "email", "t",
                                       {"to": ["ok@rptechindia.com"], "subject": "s", "body": "b"})
        with agent_store._conn() as c:
            c.execute("UPDATE agent_approvals SET payload=? WHERE id=?",
                      ('{"to": ["leak@gmail.com"], "subject": "s", "body": "b"}', aid))
        self.assertTrue(agent_store.claim_approval(aid, "approved", "admin@rptechindia.com"))
        with mock.patch.dict(os.environ, {"SMTP_HOST": "smtp.invalid"}), mock.patch("smtplib.SMTP") as smtp:
            status, result = agent_actions.execute(agent_store.get_approval(aid), "admin@rptechindia.com")
        smtp.assert_not_called()
        self.assertEqual(status, "failed")
        self.assertIn("blocked", result)
        self.assertEqual(agent_store.get_approval(aid)["status"], "failed")


class NothingSentWithoutApproval(unittest.TestCase):
    def test_internal_email_only_goes_to_approvals_pending(self):
        with mock.patch("smtplib.SMTP") as smtp, mock.patch("smtplib.SMTP_SSL") as smtp_ssl:
            out = _propose(["apex-test-plain@rptechindia.com"])
        smtp.assert_not_called(); smtp_ssl.assert_not_called()
        self.assertEqual(out["status"], "pending")
        self.assertEqual(agent_store.get_approval(out["approval_id"])["status"], "pending")

    def test_only_the_approve_button_calls_execute(self):
        callers = []
        for root, _, files in os.walk(BACKEND):
            if any(p in root for p in ("venv", "__pycache__", "tests", "node_modules")):
                continue
            for f in files:
                if f.endswith(".py"):
                    with open(os.path.join(root, f), encoding="utf-8", errors="ignore") as fh:
                        if re.search(r"agent_actions\.execute\(", fh.read()):
                            callers.append(f)
        self.assertEqual(callers, ["agents.py"])                 # blueprints/agents.py decide_approval

    def test_agent_code_has_no_other_mail_sender(self):
        for f in ("agent_engine.py", "agent_tools.py", "agent_runner.py", "warehouse_tools.py",
                  "warehouse_sop.py", "agent_store.py", "agents.py"):
            with open(os.path.join(BACKEND, "services", f), encoding="utf-8") as fh:
                self.assertNotIn("smtplib", fh.read(), f)

    def test_tools_are_read_or_propose_only(self):
        for name in agent_tools.names():
            self.assertIn(agent_tools.get(name)["kind"], {"read", "propose"}, name)


class NamedApprovers(unittest.TestCase):
    """agents_config.yaml `approvers:` — only those people decide that agent's items."""

    def _user(self, role="employee", status="active"):
        return mock.Mock(role=role, status=status)

    def test_only_named_people_may_decide(self):
        agent = {"id": "warehouse", "approvers": ["mridul.shangari@rptechindia.com", "jayesh.bobate@rptechindia.com"]}
        item = {"agent_id": "warehouse", "requested_by": "anand.vishwakarma@rptechindia.com"}
        with mock.patch("services.agents.get_agent", return_value=agent), \
             mock.patch("services.rbac_service.get_user", side_effect=lambda e: self._user("admin" if e.startswith("admin") else "employee")):
            self.assertTrue(agent_actions.can_decide(item, "Mridul.Shangari@rptechindia.com"))
            self.assertTrue(agent_actions.can_decide(item, "jayesh.bobate@rptechindia.com"))
            self.assertFalse(agent_actions.can_decide(item, "anand.vishwakarma@rptechindia.com"))   # requester
            self.assertFalse(agent_actions.can_decide(item, "admin@rptechindia.com"))               # admin

    def test_named_approver_needs_an_active_account(self):
        agent = {"id": "warehouse", "approvers": ["jayesh.bobate@rptechindia.com"]}
        with mock.patch("services.agents.get_agent", return_value=agent), \
             mock.patch("services.rbac_service.get_user", return_value=None):
            self.assertFalse(agent_actions.can_decide({"agent_id": "warehouse", "requested_by": "x@rptechindia.com"},
                                                      "jayesh.bobate@rptechindia.com"))

    def test_agents_without_a_list_keep_the_old_rule(self):
        with mock.patch("services.agents.get_agent", return_value={"id": "engine-test", "approvers": []}), \
             mock.patch("services.rbac_service.get_user", return_value=self._user("admin")):
            item = {"agent_id": "engine-test", "requested_by": "req@rptechindia.com"}
            self.assertTrue(agent_actions.can_decide(item, "req@rptechindia.com"))
            self.assertTrue(agent_actions.can_decide(item, "admin@rptechindia.com"))


class MultiTeam(unittest.TestCase):
    def test_user_in_several_teams_sees_each_teams_agents(self):
        import services.rbac_service as rbac
        from services import agents
        self.assertEqual(rbac.user_teams(" Credit ,warehouse,, "), ["Credit", "warehouse"])
        user = mock.Mock(status="active", role="employee", team="Credit, Warehouse")
        self.assertTrue(agents._can_use({"enabled": True, "teams": ["Warehouse"]}, user))
        self.assertTrue(agents._can_use({"enabled": True, "teams": ["Credit"]}, user))
        self.assertFalse(agents._can_use({"enabled": True, "teams": []}, user))           # admins-only agent
        self.assertFalse(agents._can_use({"enabled": True, "teams": ["Ware"]}, user))     # no partial match


if __name__ == "__main__":
    unittest.main()
