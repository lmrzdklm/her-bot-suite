# -*- coding: utf-8 -*-
"""2026-12-28 三项学习落地单测：记忆保鲜期 / 体检分母 / 费用软限额。"""
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugins"))
sys.path.insert(0, str(ROOT / "plugins" / "astrbot_plugin_cost_control"))

try:
    from astrbot.api import logger  # noqa: F401
except Exception:
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")

    class _Logger:
        def info(self, *args, **kwargs):
            pass

        warning = debug = info

    api.logger = _Logger()
    api.__path__ = []
    astrbot.__path__ = []
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = type("ProviderRequest", (), {})
    sys.modules["astrbot.api.provider"] = provider
    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api

from astrbot_plugin_long_memory_agent.src import feedback_learning as fl  # noqa: E402
from astrbot_plugin_long_memory_agent.src import memory_health as mh  # noqa: E402
from astrbot_plugin_long_memory_agent.src import cost_gate as cg  # noqa: E402


class FreshnessTest(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(fl.freshness_days("task"), 30)
        self.assertEqual(fl.freshness_days("fact"), 90)
        self.assertEqual(fl.freshness_days("preference"), 180)
        self.assertEqual(fl.freshness_days("unknown_kind"), 90)

    def test_note_states_checked_date_and_tier(self):
        now = datetime(2026, 12, 28, tzinfo=timezone.utc)
        old = (now - timedelta(days=100)).isoformat()
        note = fl.freshness_note(old, "fact", now=now)
        self.assertIn("核对日期是 2026-09-19", note)
        self.assertIn("超过 90 天档", note)
        fresh = (now - timedelta(days=10)).isoformat()
        self.assertEqual(fl.freshness_note(fresh, "fact", now=now), "")

    def test_checked_date(self):
        self.assertEqual(fl.checked_date("2026-12-01T08:00:00Z"), "2026-12-01")
        self.assertEqual(fl.checked_date(""), "")


class HealthSummaryTest(unittest.TestCase):
    def test_summary_reports_denominator_and_unscanned(self):
        line = mh.summary_line([], scanned=2500, total=3000)
        self.assertIn("扫描 2500/3000 条", line)
        self.assertIn("未扫 500 条，未扫部分不算通过", line)

    def test_summary_full_scan(self):
        line = mh.summary_line([], scanned=10, total=10)
        self.assertIn("扫描 10/10 条", line)
        self.assertNotIn("未扫", line)


class SoftLimitTest(unittest.TestCase):
    def test_budget_state_and_cost_gate_soft(self):
        payload = {"exceeded": False, "soft": True, "soft_dim": "global_daily",
                   "soft_metric": "cost", "soft_used": 9.0, "soft_limit": 10.0,
                   "soft_ratio": 90.0, "updated_at": datetime.now(timezone.utc).isoformat()}
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "plugin_data" / "astrbot_plugin_cost_control"
            p.mkdir(parents=True)
            (p / "budget_state.json").write_text(json.dumps(payload), encoding="utf-8")
            state = cg.read_state(tmp)
            self.assertFalse(state["exceeded"])
            self.assertTrue(state["soft"])
            self.assertEqual(state["soft_dim"], "global_daily")
            self.assertEqual(state["soft_ratio"], 90.0)

    def test_read_state_empty_when_neither(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "plugin_data" / "astrbot_plugin_cost_control"
            p.mkdir(parents=True)
            (p / "budget_state.json").write_text(
                json.dumps({"exceeded": False, "soft": False,
                            "updated_at": datetime.now(timezone.utc).isoformat()}),
                encoding="utf-8")
            self.assertEqual(cg.read_state(tmp)["exceeded"], False)
            self.assertEqual(cg.read_state(tmp)["soft"], False)

    def test_soft_level_picks_highest(self):
        from cost_control.budget import soft_level
        out = soft_level([("d", "token", 80, 100), ("d2", "cost", 9, 10)], 85)
        self.assertTrue(out["soft"])
        self.assertEqual(out["soft_dim"], "d2")
        self.assertEqual(out["soft_ratio"], 90.0)
        self.assertFalse(soft_level([("d", "token", 10, 100)], 85)["soft"])
        self.assertFalse(soft_level([("d", "token", 90, 100)], 0)["soft"])


if __name__ == "__main__":
    unittest.main()
