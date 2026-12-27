# -*- coding: utf-8 -*-
"""2026-12-27 六条联动里新增的纯逻辑/小模块回归测试。"""
import importlib.util
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugins"))


def _load_meme_history():
    path = ROOT / "plugins" / "meme_manager" / "backend" / "delivery_history.py"
    spec = importlib.util.spec_from_file_location("_meme_delivery_history", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


from astrbot_plugin_cost_control.cost_control import budget_state  # noqa: E402
from astrbot_plugin_long_memory_agent.src import cost_gate  # noqa: E402
from astrbot_plugin_long_memory_agent.src import identity_pending  # noqa: E402
from astrbot_plugin_long_memory_agent.src import meme_history  # noqa: E402
from astrbot_plugin_long_memory_agent.src import memewiki_context  # noqa: E402


class BudgetStateTest(unittest.TestCase):
    def test_write_then_read_and_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = {
                "exceeded": True, "dim": "global_daily", "metric": "token",
                "used": 120, "limit": 100, "on_exceeded": "warn",
                "currency": "CNY", "note": "超了",
            }
            self.assertTrue(budget_state.write_state(tmp, result))
            state = budget_state.build_state(result, now=datetime(2026, 12, 27, 12, 0, tzinfo=UTC))
            self.assertEqual(state["exceeded"], True)
            self.assertEqual(state["dim"], "global_daily")
            self.assertEqual(state["day"], "2026-12-27")
            back = budget_state.read_state(tmp)
            self.assertTrue(back["exceeded"])

    def test_cost_gate_reads_fresh_and_ignores_stale(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = root / "plugin_data" / "astrbot_plugin_cost_control"
            d.mkdir(parents=True)
            d.joinpath("budget_state.json").write_text(json.dumps({
                "exceeded": True, "dim": "global_daily", "metric": "token",
                "note": "到顶了", "updated_at": now.isoformat(),
            }), encoding="utf-8")
            got = cost_gate.read_state(root, now=now)
            self.assertTrue(got["exceeded"])
            self.assertEqual(got["dim"], "global_daily")
            stale = cost_gate.read_state(root, now=now + timedelta(days=2))
            self.assertFalse(stale["exceeded"])

    def test_cost_gate_missing_or_not_exceeded(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(cost_gate.read_state(tmp)["exceeded"])


class MemeWikiContextTest(unittest.TestCase):
    def test_lookup_matches_title_in_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "memes.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE memes(title TEXT PRIMARY KEY, summary TEXT)")
            conn.executemany("INSERT INTO memes VALUES (?, ?)", [
                ("典", "老梗"), ("闭嘴", "让人安静"), ("大肥鱼", "AI 伙伴的昵称"),
            ])
            conn.commit()
            conn.close()
            hits = memewiki_context.lookup("你家大肥鱼真可爱", db)
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["term"], "大肥鱼")
            self.assertEqual(memewiki_context.lookup("无关句子", db), [])
            self.assertEqual(memewiki_context.lookup("大肥鱼", Path(tmp) / "none.db"), [])


class MemeHistoryTest(unittest.TestCase):
    def test_read_recent_scopes_and_sorts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = root / "plugin_data" / "meme_manager"
            d.mkdir(parents=True)
            d.joinpath("delivery_history.json").write_text(json.dumps({
                "sessions": {
                    "qq:1": {"saved_at": "2026-12-27T12:00:00", "records": [
                        {"category": "happy", "candidate_id": "m1", "content_sha256": "aa"},
                    ]},
                    "qq:2": {"saved_at": "2026-12-27T12:00:01", "records": [
                        {"category": "sad", "candidate_id": "m2", "content_sha256": "bb"},
                    ]},
                }
            }), encoding="utf-8")
            got = meme_history.read_recent(root, "qq:1")
            self.assertEqual(len(got), 1)
            self.assertEqual(got[0]["category"], "happy")
            all_got = meme_history.read_recent(root, "")
            self.assertEqual({x["category"] for x in all_got}, {"happy", "sad"})


class MemeDeliveryHistoryPersistTest(unittest.TestCase):
    def test_persist_roundtrip(self):
        mod = _load_meme_history()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "delivery_history.json"
            h = mod.DeliveryHistory(max_sessions=2, max_records=2, path=path)
            h.record("a", {"category": "happy"})
            h.record("a", {"category": "sad"})
            h2 = mod.DeliveryHistory(max_sessions=2, max_records=2, path=path)
            self.assertEqual([x["category"] for x in h2.recent("a")], ["happy", "sad"])


class IdentityPendingParseTest(unittest.TestCase):
    def test_parse_filters_pending_and_applies_events(self):
        text = "\n".join([
            json.dumps({"id": "p1", "trait": "话少", "status": "pending"}),
            json.dumps({"id": "p2", "trait": "爱笑", "status": "pending"}),
            json.dumps({"id": "p1", "event": True, "status": "approved"}),
        ])
        got = identity_pending.parse_pending(text)
        self.assertEqual([x["id"] for x in got], ["p2"])
        self.assertEqual(got[0]["trait"], "爱笑")
        self.assertEqual(identity_pending.parse_pending("坏行\n{}"), [])


if __name__ == "__main__":
    unittest.main()
