import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugins" / "astrbot_plugin_identity_guard"))
from guard import GuardStore, digest_rules


class IdentityGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "guard"
        self.db = Path(self.tmp.name) / "memory.db"
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE prompt_injections (name TEXT, content TEXT, enabled INT)")
        con.execute("INSERT INTO prompt_injections VALUES ('拟人·人设与语言铁律', '原规则', 0)")
        con.commit()
        con.close()
        self.store = GuardStore(self.dir, memory_db=self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_seal_and_inject(self):
        rules = [{"name": "A", "content": "第一条"}, {"name": "B", "content": "第二条"}]
        self.store.save_sealed(rules)
        self.assertEqual(self.store.load(), "ok")
        text = self.store.injection_text()
        self.assertIn("第一条", text)
        self.assertIn("第二条", text)

    def test_tamper_rolls_back(self):
        rules = [{"name": "A", "content": "原版"}]
        self.store.save_sealed(rules)
        self.store.load()
        p = self.dir / "archive.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        data["rules"][0]["content"] = "被偷偷改了"
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        store2 = GuardStore(self.dir, memory_db=self.db)
        self.assertEqual(store2.load(), "tampered")
        self.assertEqual(store2.valid_rules()[0]["content"], "原版")
        self.assertTrue((self.dir / "denials.jsonl").exists())

    def test_propose_and_approve(self):
        self.store.save_sealed([{"name": "A", "content": "原版"}])
        msg = self.store.propose("当被夸时，我会先否一句，因为不好意思", "测试", "真实例子")
        self.assertIn("已申报", msg)
        pending = [p for p in self.store.pending_items() if p["status"] == "pending"]
        self.assertEqual(len(pending), 1)
        out = self.store.resolve(pending[0]["id"], True)
        self.assertIn("已批准", out)
        self.assertEqual(len(self.store.valid_rules()), 2)
        self.assertEqual(self.store.load(), "ok")

    def test_reject(self):
        self.store.save_sealed([{"name": "A", "content": "原版"}])
        self.store.propose("空话", "x", "y")
        pid = [p for p in self.store.pending_items() if p["status"] == "pending"][0]["id"]
        self.assertIn("已驳回", self.store.resolve(pid, False))
        self.assertEqual(len(self.store.valid_rules()), 1)

    def test_duplicate_rule_row_disabled(self):
        self.store.save_sealed([{"name": "拟人·人设与语言铁律", "content": "封存版"}])
        con = sqlite3.connect(self.db)
        con.execute("UPDATE prompt_injections SET enabled=1, content='篡改版' WHERE name='拟人·人设与语言铁律'")
        con.commit()
        con.close()
        n = self.store.check_db_drift(force=True)
        self.assertEqual(n, 1)
        con = sqlite3.connect(self.db)
        enabled = con.execute("SELECT enabled FROM prompt_injections WHERE name='拟人·人设与语言铁律'").fetchone()[0]
        con.close()
        self.assertEqual(enabled, 0)
        self.assertTrue((self.dir / "denials.jsonl").exists())

    def test_digest_order_sensitive(self):
        a = [{"name": "A", "content": "1"}, {"name": "B", "content": "2"}]
        b = list(reversed(a))
        self.assertNotEqual(digest_rules(a), digest_rules(b))


if __name__ == "__main__":
    unittest.main()
