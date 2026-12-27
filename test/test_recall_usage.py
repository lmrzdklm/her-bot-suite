import os
import sys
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
    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api

from astrbot_plugin_long_memory_agent.src import recall_usage as ru  # noqa: E402


class RecallUsageTest(unittest.TestCase):
    def test_normalize_and_ngrams(self):
        self.assertEqual(ru.normalize("Hello, 世界!  "), "hello世界")
        self.assertEqual(ru.ngrams("ab"), set())
        self.assertEqual(ru.ngrams("abcd"), {"abc", "bcd"})
        self.assertEqual(ru.ngrams("我 喜欢喝拿铁！"),
                         {"我喜欢", "喜欢喝", "欢喝拿", "喝拿铁"})

    def test_fragments_from_memory_shapes(self):
        mem = {
            "memory_catalog": [
                {"entry_id": "e1", "subject": "饮品偏好", "value": "主人喜欢喝拿铁"},
                {"entry_id": "e1", "subject": "饮品偏好", "value": "主人喜欢喝拿铁"},
            ],
            "summary_memory": [
                {"summary_id": "s1", "title": "周末", "body": "一起去了公园"}
            ],
            "semantic_hits": [
                {"subject": "生日", "value": "三月八号"}
            ],
            "cue_prefetch": "今天他提到要加班",
            "memory_web": [{"subject": "工作", "value": "在写报告"}],
            "current_index": "现行索引内容",
        }
        frags = ru.fragments_from_memory(mem)
        by_src = {}
        for f in frags:
            by_src.setdefault(f["source"], []).append(f)
        self.assertEqual(len(by_src["catalog"]), 1)
        self.assertEqual(by_src["catalog"][0]["ref_id"], "e1")
        self.assertIn("主人喜欢喝拿铁", by_src["catalog"][0]["text"])
        self.assertEqual(by_src["summary"][0]["ref_id"], "s1")
        self.assertIn("一起去了公园", by_src["summary"][0]["text"])
        self.assertEqual(by_src["semantic"][0]["ref_id"], "生日")
        self.assertEqual(by_src["cue"][0]["ref_id"], "cue_prefetch")
        self.assertEqual(by_src["index"][0]["ref_id"], "current_index")

    def test_judge_used_vs_unused(self):
        frags = [{"source": "catalog", "ref_id": "e1",
                  "text": "饮品偏好 主人喜欢喝拿铁"}]
        used = ru.judge("我也记得你喜欢喝拿铁呀", frags)[0]
        self.assertTrue(used["used"])
        self.assertGreaterEqual(used["shared_grams"], 3)
        self.assertEqual(used["fragment_grams"], len(ru.ngrams("饮品偏好 主人喜欢喝拿铁")))

        unused = ru.judge("今天天气真不错", frags)[0]
        self.assertFalse(unused["used"])
        self.assertEqual(unused["shared_grams"], 0)

    def test_judge_short_fragment_needs_fewer_grams(self):
        # 两字片段只有 0 个 3-gram，判不了（宁漏勿假）
        self.assertEqual(ru.judge("来杯拿铁", [{"source": "x", "ref_id": "y",
                                                "text": "拿铁"}]), [])
        short = ru.judge("来杯拿铁呀", [{"source": "x", "ref_id": "y",
                                         "text": "拿铁呀"}])[0]
        self.assertEqual(short["shared_grams"], 1)
        self.assertTrue(short["used"])
        self.assertGreater(short["fragment_tokens"], 0)
        self.assertGreater(short["reply_tokens"], 0)

    def test_empty_reply_and_summary_line(self):
        frags = [{"source": "summary", "ref_id": "s1", "text": "一起去了公园"}]
        res = ru.judge("", frags)
        self.assertFalse(res[0]["used"])
        self.assertIn("注入=1", ru.summary_line(res))
        self.assertIn("用上=0", ru.summary_line(res))
        self.assertIn("注入=1", ru.summary_line(ru.judge("一起去了公园", frags)))
        self.assertIn("用上=1", ru.summary_line(ru.judge("一起去了公园", frags)))
        self.assertIn("t)", ru.summary_line(res))

    def test_env_switch(self):
        old = os.environ.pop("DSH_RECALL_USAGE", None)
        try:
            self.assertTrue(ru.enabled())
            os.environ["DSH_RECALL_USAGE"] = "0"
            self.assertFalse(ru.enabled())
            os.environ["DSH_RECALL_USAGE"] = "on"
            self.assertTrue(ru.enabled())
        finally:
            os.environ.pop("DSH_RECALL_USAGE", None)
            if old is not None:
                os.environ["DSH_RECALL_USAGE"] = old


if __name__ == "__main__":
    unittest.main()
