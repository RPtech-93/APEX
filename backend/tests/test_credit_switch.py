"""Credit Agent on/off switch (agents_config.yaml `enabled:`): when off, nobody sees the agent and the
General chat stops pointing people to it. Code, config and data stay.

    venv/bin/python -m unittest tests.test_credit_switch
"""
import unittest
from unittest import mock

from services import agents


class CreditSwitch(unittest.TestCase):
    def _cfg(self, enabled):
        cfg = [dict(a) for a in agents.all_agents()]
        for a in cfg:
            if a["id"] == "credit":
                a["enabled"] = enabled
        return cfg

    def test_off_hides_agent_and_hint(self):
        from blueprints import assistant
        ask = "please fill the financial template from these balance sheets"
        with mock.patch.object(agents, "all_agents", return_value=self._cfg(False)):
            self.assertIsNone(agents.get_agent("credit"))
            self.assertFalse(assistant._wants_credit_template(ask, "general"))
        with mock.patch.object(agents, "all_agents", return_value=self._cfg(True)):
            self.assertIsNotNone(agents.get_agent("credit"))
            self.assertTrue(assistant._wants_credit_template(ask, "general"))


if __name__ == "__main__":
    unittest.main()
