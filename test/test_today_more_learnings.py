# -*- coding: utf-8 -*-
"""2026-12-28 追加两项学习落地单测：断网冷却 / 表达学习审批闸。"""
import asyncio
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

from astrbot_plugin_long_memory_agent.src import offline_cooldown as oc  # noqa: E402
from astrbot_plugin_long_memory_agent.src.review_gate import ReviewGate  # noqa: E402
from astrbot_plugin_long_memory_agent.src.storage import Storage  # noqa: E402


class OfflineCooldownTest(unittest.TestCase):
    def test_looks_offline_recognizes_connection_errors(self):
        self.assertTrue(oc.looks_offline(ConnectionResetError("connection reset")))
        self.assertTrue(oc.looks_offline(RuntimeError("getaddrinfo failed")))
        self.assertTrue(oc.looks_offline(RuntimeError("Temporary failure in name resolution")))
        self.assertTrue(oc.looks_offline(RuntimeError("ProxyError: Max retries exceeded")))
        self.assertTrue(oc.looks_offline(RuntimeError("SSL: CERTIFICATE_VERIFY_FAILED")))

    def test_looks_offline_ignores_business_errors(self):
        self.assertFalse(oc.looks_offline(RuntimeError("内容审核拦截：PROHIBITED_CONTENT")))
        self.assertFalse(oc.looks_offline(RuntimeError("LLM返回空输出")))
        self.assertFalse(oc.looks_offline(TimeoutError("LLM总超时")))
        self.assertFalse(oc.looks_offline(None))

    def test_cooldown_window_and_early_recovery(self):
        clock = [1000.0]
        cool = oc.OfflineCooldown(180.0, clock=lambda: clock[0])
        self.assertEqual(cool.active(), 0.0)
        cool.note_failure(RuntimeError("connection refused"))
        self.assertAlmostEqual(cool.active(), 180.0)
        clock[0] += 100.0
        self.assertAlmostEqual(cool.active(), 80.0)
        cool.note_success()
        self.assertEqual(cool.active(), 0.0)
        # 业务错误不开冷却
        self.assertEqual(cool.note_failure(RuntimeError("内容审核拦截")), 0.0)
        self.assertEqual(cool.active(), 0.0)


class StyleApprovalTest(unittest.TestCase):
    def test_gate_accepts_expression_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate = ReviewGate(Path(tmp) / "review_pending.jsonl")
            res = gate.submit("style_rule_bind", source="群文化学习",
                              preview="当夸人时，可以说好耶",
                              evidence={"rule_id": "r1", "scope_id": "s1"})
            self.assertEqual(res["status"], "pending")
            res2 = gate.submit("lexicon", source="群文化学习",
                               preview="yyds = 永远的神",
                               evidence={"term_id": "t1", "scope_id": "s1"})
            self.assertEqual(res2["status"], "pending")
            self.assertEqual(res2["entry"]["type"], "lexicon_bind")
            self.assertEqual(len(gate.list_pending()), 2)

    def test_pending_not_listed_until_approved(self):
        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                db = await Storage(Path(tmp) / "mem.db").open()
                try:
                    await db.db.execute(
                        "INSERT INTO scopes(scope_id,platform,account_id,conversation_id,"
                        "created_at) VALUES('s1','aiocqhttp','a1','c1','2026-12-28')")
                    await db.db.commit()
                    r1 = await db.upsert_style_rule("s1", "夸人", "好耶", approved=False)
                    self.assertFalse(r1["approved"])
                    self.assertEqual(await db.list_style_rules("s1"), [])
                    pending = await db.list_style_rules("s1", include_pending=True)
                    self.assertEqual(len(pending), 1)
                    approved = await db.approve_style_rule(r1["rule_id"])
                    self.assertTrue(approved["ok"])
                    rules = await db.list_style_rules("s1")
                    self.assertEqual(len(rules), 1)
                    self.assertTrue(rules[0]["approved"])

                    # 已批准的同条再学一次：只加 hits，不会被降级成候选
                    again = await db.upsert_style_rule("s1", "夸人", "好耶", approved=False)
                    self.assertTrue(again["approved"])
                    self.assertEqual(again["hits"], 2)

                    # 黑话：新释义待审，批准后可见；同义再次学习保持已批准
                    w1 = await db.upsert_lexicon("s1", "yyds", "永远的神", approved=False)
                    self.assertFalse(w1["approved"])
                    self.assertEqual(await db.list_lexicon("s1"), [])
                    self.assertTrue((await db.approve_lexicon(w1["term_id"]))["ok"])
                    self.assertEqual(len(await db.list_lexicon("s1")), 1)
                    w2 = await db.upsert_lexicon("s1", "yyds", "永远的神", approved=False)
                    self.assertTrue(w2["approved"])
                    # 释义变了 → 重新待审，不直接替换线上释义
                    w3 = await db.upsert_lexicon("s1", "yyds", "永远滴神", approved=False)
                    self.assertFalse(w3["approved"])
                    self.assertEqual(await db.list_lexicon("s1"), [])
                finally:
                    await db.close()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
