"""require_tool guard (agent_engine): an agent that must use tools never shows an answer made without one.

    venv/bin/python -m unittest tests.test_agent_guard
"""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("APEX_AGENT_DB", os.path.join(tempfile.mkdtemp(prefix="apex_guard_test_"), "agent_engine.db"))

from services import agent_engine, agents  # noqa: E402

MADE_UP = "According to the SOP the receiving team raises a discrepancy report.\n\nSource: SOP_Warehouse.docx - 4.3"
SOP_CALL = {"tool_calls": [{"id": "c1", "type": "function", "function": {
    "name": "warehouse_sop_lookup", "arguments": '{"question": "short goods"}'}}], "content": ""}


def _run(agent_id, prompt, replies):
    fake = mock.Mock(side_effect=replies)
    with mock.patch.object(agent_engine.llm_client, "chat_tools", fake), \
            mock.patch.dict(agent_engine.agent_tools._REGISTRY["warehouse_sop_lookup"],
                            {"fn": lambda a, c: {"passages": [{"text": "Perform MIGO-Return in SAP.",
                                                               "source": "Inbound flow > Step 10"}]}}):
        ans = agent_engine.run_to_end(agents.get_agent(agent_id), "x@rptechindia.com", prompt)
    return ans, fake


class RequireTool(unittest.TestCase):
    def test_warehouse_requires_tools(self):
        self.assertTrue(agents.get_agent("warehouse")["require_tool"])
        self.assertFalse(agents.get_agent("engine-test")["require_tool"])

    def test_no_tool_twice_gives_the_fixed_message(self):
        ans, fake = _run("warehouse", "What happens if goods are short on a domestic inbound?",
                         [{"tool_calls": [], "content": MADE_UP}] * 2)
        self.assertEqual(ans["text"], agent_engine.NO_TOOL_ANSWER)
        self.assertEqual(ans["status"], "no_tool")
        self.assertEqual(fake.call_count, 2)
        nudge = fake.call_args_list[1].args[1][-1]
        self.assertEqual(nudge, {"role": "user", "content": agent_engine._NO_TOOL_NOTE})
        self.assertEqual(fake.call_args_list[0].kwargs["tool_choice"], "auto")
        self.assertEqual(fake.call_args_list[1].kwargs["tool_choice"], "required")   # the retry must call a tool

    def test_helper_tool_alone_is_not_a_check(self):
        date_call = {"tool_calls": [{"id": "d1", "type": "function", "function": {
            "name": "resolve_period", "arguments": '{"text": "today"}'}}], "content": ""}
        ans, fake = _run("warehouse", "What happens if goods are short on a domestic inbound?",
                         [{"tool_calls": [], "content": MADE_UP}, date_call, {"tool_calls": [], "content": MADE_UP}])
        self.assertEqual(ans["text"], agent_engine.NO_TOOL_ANSWER)
        self.assertEqual(fake.call_args_list[2].kwargs["tool_choice"], "auto")

    def test_nudge_then_tool_gives_the_real_answer(self):
        ans, fake = _run("warehouse", "What happens if goods are short on a domestic inbound?",
                         [{"tool_calls": [], "content": MADE_UP}, SOP_CALL,
                          {"tool_calls": [], "content": "Perform MIGO-Return in SAP.\n\nSource: Inbound flow > Step 10"}])
        self.assertIn("MIGO-Return", ans["text"])
        self.assertNotIn("discrepancy report", ans["text"])
        self.assertEqual(fake.call_count, 3)

    def test_small_talk_needs_no_tool(self):
        for q in ("hi", "Thanks!", "What can you do?"):
            ans, fake = _run("warehouse", q, [{"tool_calls": [], "content": "Hello! I can answer SOP questions."}])
            self.assertEqual(ans["text"], "Hello! I can answer SOP questions.", q)
            self.assertEqual(fake.call_count, 1, q)

    def test_small_talk_detection(self):
        yes = ["hi", "Hello!", "Good morning team", "thank you so much", "ok thanks", "What can you do?",
               "who are you", "help", "namaste ji", "dhanyavad"]
        no = ["Hi, where is DO 8003921168?", "Please check that document again", "thanks, check it again",
              "Which items are below minimum stock?", "What happens if goods are short on a domestic inbound?"]
        for t in yes:
            self.assertTrue(agent_engine.is_small_talk(t), t)
        for t in no:
            self.assertFalse(agent_engine.is_small_talk(t), t)

    def test_doc_recheck_detection(self):
        yes = ["Please check that document again", "check the invoice again", "recheck the challan",
               "Re-check this PDF", "verify the document once more", "document dobara check karo",
               "invoice phir se check karo"]
        no = ["check it again", "check the stock again", "Which items are below minimum stock?",
              "Please check this document against SAP.", "What happens if goods are short on a domestic inbound?", "hi"]
        for t in yes:
            self.assertTrue(agent_engine.is_doc_recheck(t), t)
        for t in no:
            self.assertFalse(agent_engine.is_doc_recheck(t), t)

    def test_doc_recheck_forces_a_fresh_document_check(self):
        fresh = {"files": ["a.pdf"], "reply": "Document check: a.pdf (fresh)", "verbatim_reply": True}
        doc_call = {"tool_calls": [{"id": "k1", "type": "function", "function": {
            "name": "document_check", "arguments": "{}"}}], "content": ""}
        fake = mock.Mock(side_effect=[doc_call, {"tool_calls": [], "content": "Document check: a.pdf (fresh)"}])
        with mock.patch.object(agent_engine.llm_client, "chat_tools", fake), \
                mock.patch.dict(agent_engine.agent_tools._REGISTRY["document_check"], {"fn": lambda a, c: fresh}):
            ans = agent_engine.run_to_end(agents.get_agent("warehouse"), "x@rptechindia.com",
                                          "Please check that document again", history="User: (upload)\nAssistant: old result")
        self.assertEqual(fake.call_args_list[0].kwargs["tool_choice"],
                         {"type": "function", "function": {"name": "document_check"}})
        self.assertEqual(fake.call_args_list[1].kwargs["tool_choice"], "auto")    # only the first step is forced
        self.assertIn("(fresh)", ans["text"])

    def test_agents_without_the_option_are_unchanged(self):
        ans, fake = _run("engine-test", "What is 2 plus 2?", [{"tool_calls": [], "content": "4"}])
        self.assertEqual(ans["text"], "4")
        self.assertEqual(fake.call_count, 1)


if __name__ == "__main__":
    unittest.main()
