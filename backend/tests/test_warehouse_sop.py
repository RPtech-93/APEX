"""Warehouse SOP lookup (services/warehouse_sop.py) — offline, no model.

    venv/bin/python -m unittest tests.test_warehouse_sop

The live check with the model (question -> answer -> source) is in
tests/warehouse_sop_live.py.
"""
import unittest

from services import warehouse_sop as ws

CTX = {"agent_id": "warehouse", "run_id": "t", "email": "apex-test-plain@rptechindia.com"}


def _top(q):
    hits = ws.search(q)
    return hits[0][1]["section"] if hits else None


class Knowledge(unittest.TestCase):
    def test_all_three_documents_loaded(self):
        sources = {p["source"] for p in ws.passages()}
        self.assertEqual(sources, {"SOP_Warehouse.docx", "RPTech-WMS-Workflow-Inbound1.pdf",
                                   "RPTech-WMS-Workflow-Outbound1.pdf"})

    def test_flowchart_steps_in_order(self):
        for src in ("RPTech-WMS-Workflow-Inbound1.pdf", "RPTech-WMS-Workflow-Outbound1.pdf"):
            nums = []
            for p in ws.passages():
                if p["source"] == src and "Step" in p["section"]:
                    n = p["section"].split("Step")[1].strip(" s:").split(":")[0].split("-")[0]
                    nums.append(int(n))
            self.assertEqual(nums, sorted(nums), src)


class Retrieval(unittest.TestCase):
    CASES = {
        "What happens if goods are short on a domestic inbound?": "Inbound flow > Step 10",
        "How often does WMS pull DO details at month-end?": "Outbound flow > Steps 1-3",
        "What does the packer scan?": "Outbound flow > Steps 13-17",
        "How are returns handled?": "5. Returns & Reverse Logistics",
        "What is the dock-to-stock target?": "6.3. Space Utilization",
        "How is inventory accuracy calculated?": "6.1. Inventory Management KPIs",
        "How often are cycle counts done for fast-moving items?": "3. Storage & Inventory Management > Step 2",
    }

    def test_expected_passage_is_first(self):
        for q, want in self.CASES.items():
            self.assertTrue((_top(q) or "").startswith(want), f"{q} -> {_top(q)}")

    def test_m2m_finds_both_m2m_cases(self):
        secs = [p["section"] for _, p in ws.search("When is M2M done?")]
        self.assertTrue(any("Step 11" in s for s in secs) and any("Step 12" in s for s in secs), secs)

    def test_unrelated_questions_find_nothing(self):
        for q in ("What is the overtime policy for warehouse staff?", "What is the GST rate on laptops?",
                  "How many warehouses does RP tech have?", "What is the maximum weight a forklift can lift?"):
            self.assertEqual(ws.search(q), [], q)


class Tool(unittest.TestCase):
    def test_result_carries_source_and_scope(self):
        out = ws.warehouse_sop_lookup({"question": "What is the dock-to-stock target?"}, CTX)
        self.assertTrue(out["found"])
        self.assertEqual(out["passages"][0]["source"],
                         "SOP_Warehouse.docx — 6.3. Space Utilization & Productivity KPIs")
        self.assertIn("<4 hours", out["passages"][0]["text"])
        self.assertIn("Central warehouse only", out["scope"])

    def test_inventory_accuracy_comes_with_the_correction(self):
        out = ws.warehouse_sop_lookup({"question": "How is inventory accuracy calculated?"}, CTX)
        p = next(p for p in out["passages"] if p["source"].endswith("6.1. Inventory Management KPIs"))
        self.assertIn("100 - (|System Inventory - Physical Inventory| / System Inventory) x 100", p["caution"])

    def test_not_found_tells_the_agent_what_to_say(self):
        out = ws.warehouse_sop_lookup({"question": "What is the GST rate on laptops?"}, CTX)
        self.assertFalse(out["found"])
        self.assertIn(ws.NOT_COVERED, out["instruction"])


class EngineGuards(unittest.TestCase):
    """Answer checks in services/agent_engine.py that back up the SOP rules in code."""

    def setUp(self):
        import json
        from services import agent_engine
        self.e, self.json = agent_engine, json
        self.result = json.dumps(ws.warehouse_sop_lookup({"question": "How are returns handled?"}, CTX))

    def test_invented_expansions_removed_real_ones_kept(self):
        text, removed = self.e._strip_invented_expansions(
            [self.result], "Verify RMA (Return Merchandise Authorization) after PGI (Post Goods Issue).")
        self.assertEqual(text, "Verify RMA (Return Merchandise Authorization) after PGI.")
        self.assertEqual(removed, ["PGI (Post Goods Issue)"])

    def test_central_note_added_when_sop_cited_without_it(self):
        self.assertEqual(self.e._source_notes([self.result], "Source: SOP_Warehouse.docx — 5."), [ws.CENTRAL_NOTE])
        self.assertEqual(self.e._source_notes([self.result], ws.CENTRAL_NOTE + " Source: SOP_Warehouse.docx"), [])

    def test_not_covered_without_lookup_is_caught(self):
        agent = {"tools": ["warehouse_sop_lookup", "calculate"]}
        self.assertEqual(self.e._unchecked_refusal(agent, ws.NOT_COVERED + ".", set())[0], "warehouse_sop_lookup")
        self.assertIsNone(self.e._unchecked_refusal(agent, ws.NOT_COVERED + ".", {"warehouse_sop_lookup"}))


if __name__ == "__main__":
    unittest.main()
