# -*- coding: utf-8 -*-
"""2026-12-28 追加两项学习落地单测：未回复软降频+低压提示 / 人类可读 Markdown 记忆快照。"""
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugins"))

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

from astrbot_plugin_long_memory_agent.src.proactive_rules import GLOBAL, ProactiveRules  # noqa: E402
from astrbot_plugin_long_memory_agent.src import memory_snapshot  # noqa: E402


class UnansweredSoftSlowdownTest(unittest.TestCase):
    def test_no_hard_pause_and_keeps_slowdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            rules = ProactiveRules(Path(tmp), pause_after=3, max_backoff=2.2,
                                   backoff_step=0.4, closing_silence=0.0)
            t = 100000.0
            for _ in range(3):
                rules.note_sent("private:1", delivered=True, ts=t, touch_global=False)
            row = rules.status("private:1")
            self.assertEqual(row["unanswered"], 3)
            # 刚发完：按降低后的频率继续等，不是「暂停」原因
            ok, reason, next_at = rules.check("private:1", base_interval=1000.0, now=t + 1)
            self.assertFalse(ok)
            self.assertEqual(reason, "backoff")
            self.assertAlmostEqual(next_at, t + 1000.0 * 2.2)
            # 到了降频后的间隔就允许再探一句，未回复计数不降档（仍按软降频节奏走）
            ok, reason, _ = rules.check("private:1", base_interval=1000.0,
                                        now=t + 1000.0 * 2.2)
            self.assertTrue(ok)
            self.assertEqual(reason, "ok")
            self.assertEqual(rules.status("private:1")["unanswered"], 3)
            # 对方回话后才清零
            rules.note_inbound("private:1", ts=t + 5000.0, reset_global=False)
            self.assertEqual(rules.status("private:1")["unanswered"], 0)

    def test_low_pressure_hint_levels(self):
        with tempfile.TemporaryDirectory() as tmp:
            rules = ProactiveRules(Path(tmp), pause_after=3)
            self.assertEqual(rules.low_pressure_hint(GLOBAL), "")
            rules.note_sent(GLOBAL, delivered=True, ts=10.0)
            mild = rules.low_pressure_hint(GLOBAL)
            self.assertIn("不催不追问", mild)
            rules.note_sent(GLOBAL, delivered=True, ts=20.0)
            rules.note_sent(GLOBAL, delivered=True, ts=30.0)
            strong = rules.low_pressure_hint(GLOBAL)
            self.assertIn("低压", strong)
            self.assertIn("不追问", strong)


class MemorySnapshotTest(unittest.TestCase):
    def _tables(self):
        return {
            "scopes": [{"scope_id": "s1", "display_name": "测试群", "tag": "group"}],
            "catalog_entries": [
                {"scope_id": "s1", "kind": "fact", "subject": "地球",
                 "value": "是圆的", "status": "active", "importance": 0.8,
                 "updated_at": "2026-12-28T10:00:00"},
                {"scope_id": "s1", "kind": "preference", "subject": "口味",
                 "value": "喜欢辣", "status": "active", "importance": 0.5,
                 "updated_at": "2026-12-27T10:00:00"},
                {"scope_id": "s1", "kind": "fact", "subject": "作废条目",
                 "value": "不该出现", "status": "archived", "importance": 0.5},
            ],
            "user_impressions": [
                {"scope_id": "s1", "user_id": "u1", "display_name": "阿明",
                 "impression": "爱开玩笑"},
            ],
            "group_lexicon": [
                {"scope_id": "s1", "term": "yyds", "meaning": "永远的神"},
            ],
            "group_style_rules": [
                {"scope_id": "s1", "situation": "夸人时", "style": "说好耶"},
            ],
        }

    def test_render_groups_by_scope_and_kind(self):
        text = memory_snapshot.render(self._tables())
        self.assertIn("## 测试群", text)
        self.assertIn("### 事实（1）", text)
        self.assertIn("**地球**：是圆的", text)
        self.assertIn("### 偏好（1）", text)
        self.assertIn("喜欢辣", text)
        self.assertNotIn("不该出现", text)
        self.assertIn("### 人物印象（1）", text)
        self.assertIn("**阿明**：爱开玩笑", text)
        self.assertIn("**yyds**：永远的神", text)
        self.assertIn("夸人时 → 说好耶", text)

    def test_write_if_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory-snapshot.md"
            text = memory_snapshot.render(self._tables())
            self.assertTrue(memory_snapshot.write_if_changed(path, text))
            self.assertEqual(path.read_text(encoding="utf-8"), text)
            # 内容没变 → 不重写
            self.assertFalse(memory_snapshot.write_if_changed(path, text))
            # 内容变了 → 重写
            self.assertTrue(memory_snapshot.write_if_changed(path, text + "\n新内容\n"))

    def test_empty_library(self):
        text = memory_snapshot.render({})
        self.assertIn("记忆库目前是空的", text)


class MemoryBackupRetentionTest(unittest.TestCase):
    def test_default_keep_is_three(self):
        self.assertEqual(memory_snapshot.DEFAULT_KEEP, 3)

    def test_create_snapshot_keeps_latest_three_and_has_snapshot_since(self):
        import sqlite3
        import time
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "memory.db"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
            con.execute("INSERT INTO t (v) VALUES ('hello')")
            con.commit()
            con.close()
            backups = root / "backups"
            names = []
            for i in range(5):
                result = memory_snapshot.create_snapshot(db, backups, keep=3, label="daily")
                names.append(result["name"])
                time.sleep(0.01)
            left = [row["name"] for row in memory_snapshot.list_snapshots(backups)]
            self.assertEqual(len(left), 3)
            self.assertIn(names[-1], left)
            self.assertNotIn(names[0], left)
            self.assertTrue(memory_snapshot.has_snapshot_since(backups, 0, label="daily"))
            self.assertFalse(memory_snapshot.has_snapshot_since(backups, time.time() + 60, label="daily"))

    def test_restore_snapshot_roundtrip(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "memory.db"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE t (v TEXT)")
            con.execute("INSERT INTO t (v) VALUES ('old')")
            con.commit()
            con.close()
            backups = root / "backups"
            snap = memory_snapshot.create_snapshot(db, backups, keep=3, label="daily")
            con = sqlite3.connect(db)
            con.execute("UPDATE t SET v='new'")
            con.commit()
            con.close()
            result = memory_snapshot.restore_snapshot(db, snap["path"], safety_copy=True)
            con = sqlite3.connect(db)
            self.assertEqual(con.execute("SELECT v FROM t").fetchone()[0], "old")
            con.close()
            self.assertTrue(Path(result["safety"]).is_file())


if __name__ == "__main__":
    unittest.main()
