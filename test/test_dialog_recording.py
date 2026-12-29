import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugins"))

from astrbot_plugin_long_memory_agent.src import config as cfg  # noqa: E402
from astrbot_plugin_long_memory_agent.src import dialog_gate as gate  # noqa: E402


class DialogRecordingTest(unittest.TestCase):
    BASE = dict(sender_id="stranger", self_id="2000",
                owner_ids={"1000"}, is_private=False, is_wake=False)

    def test_owner_always_recorded(self):
        self.assertTrue(gate.should_record(**{**self.BASE, "sender_id": "1000"}, in_dialog=False))

    def test_own_and_sister_bot_always_recorded(self):
        self.assertTrue(gate.should_record(**{**self.BASE, "sender_id": "2000"}, in_dialog=False))
        self.assertTrue(gate.should_record(**{**self.BASE, "sender_id": "2164057009"}, in_dialog=False))

    def test_stranger_group_chatter_skipped(self):
        self.assertFalse(gate.should_record(**self.BASE, in_dialog=False))

    def test_stranger_recorded_while_in_dialog(self):
        self.assertTrue(gate.should_record(**self.BASE, in_dialog=True))

    def test_private_counts_as_dialog(self):
        self.assertTrue(gate.should_record(**{**self.BASE, "is_private": True}, in_dialog=False))

    def test_wake_counts_as_dialog(self):
        self.assertTrue(gate.should_record(**{**self.BASE, "is_wake": True}, in_dialog=False))

    def test_disabled_keeps_old_behavior(self):
        self.assertTrue(gate.should_record(**self.BASE, in_dialog=False, enabled=False))

    def test_config_defaults_and_override(self):
        c = cfg.PluginConfig.from_mapping({})
        self.assertTrue(c.other_messages_only_in_dialog)
        self.assertEqual(c.other_dialog_window_seconds, 600)
        c2 = cfg.PluginConfig.from_mapping({
            "other_messages_only_in_dialog": False,
            "other_dialog_window_seconds": 120,
        })
        self.assertFalse(c2.other_messages_only_in_dialog)
        self.assertEqual(c2.other_dialog_window_seconds, 120)


if __name__ == "__main__":
    unittest.main()
