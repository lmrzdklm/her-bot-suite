import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugins"))

from astrbot_plugin_long_memory_agent.src import config as cfg  # noqa: E402
from astrbot_plugin_long_memory_agent.src import low_freq_gate as gate  # noqa: E402


class FakeStorage:
    """只实现低频闸会发的那两条查询。"""

    def __init__(self, freq_rows, senders):
        self.freq_rows = freq_rows
        self.senders = senders

    async def _fetchall(self, sql, params=()):
        if "GROUP BY mr.sender_id" in sql:
            return [
                {"sid": sid, "name": name, "recent": count}
                for sid, name, count in self.freq_rows
            ]
        if "message_id IN" in sql:
            out = []
            seen = set()
            for mid in list(params):
                for sid, name in self.senders.get(mid, []):
                    if (sid, name) not in seen:
                        seen.add((sid, name))
                        out.append({"sid": sid, "name": name})
            return out
        return []


class LowFreqGateTest(unittest.TestCase):
    def setUp(self):
        # 默认阈值 30 天 10 条；owner 是豁免号
        cfg._ACTIVE_LOW_FREQ_OPTIONS = (True, 30, 10, frozenset({"wz-owner"}))
        gate._CACHE.update({"key": None, "at": 0.0, "snap": None})
        self.storage = FakeStorage(
            freq_rows=[
                ("low-1", "小明", 2),
                ("hi-1", "常聊", 50),
                ("wz-owner", "主人", 1),
                ("sys-1", "system", 1),
            ],
            senders={
                "m-low": [("low-1", "小明")],
                "m-high": [("hi-1", "常聊")],
                "m-owner": [("wz-owner", "主人")],
                "m-sys": [("sys-1", "system")],
                "m-mix": [("low-1", "小明"), ("hi-1", "常聊")],
            },
        )

    def _run(self, **kw):
        return asyncio.run(gate.block_reason(self.storage, **kw))

    def test_low_sender_blocked(self):
        reason = self._run(subject="闲聊", value="小明喜欢猫", evidence_ids=["m-low"])
        self.assertIn("低频", reason)

    def test_high_sender_allowed(self):
        self.assertEqual(
            self._run(subject="常聊的喜好", value="喜欢猫", evidence_ids=["m-high"]), "")
        self.assertEqual(
            self._run(subject="猫的喜好", value="有人喜欢猫", evidence_ids=["m-high"]), "")

    def test_owner_and_system_exempt(self):
        self.assertEqual(
            self._run(subject="主人的喜好", value="喜欢猫", evidence_ids=["m-owner"]), "")
        self.assertEqual(
            self._run(subject="系统记录", value="x", evidence_ids=["m-sys"]), "")

    def test_subject_names_low_person_even_with_high_evidence(self):
        reason = self._run(
            subject="小明喜欢猫", value="常聊的人说小明喜欢猫", evidence_ids=["m-high"])
        self.assertIn("低频", reason)

    def test_subject_names_high_person_even_with_low_evidence(self):
        self.assertEqual(
            self._run(subject="常聊的喜好", value="喜欢猫", evidence_ids=["m-low"]), "")

    def test_mixed_evidence_allows(self):
        self.assertEqual(
            self._run(subject="一起聊天", value="x", evidence_ids=["m-mix"]), "")

    def test_disabled_allows(self):
        cfg._ACTIVE_LOW_FREQ_OPTIONS = (False, 30, 10, frozenset({"wz-owner"}))
        gate._CACHE.update({"key": None, "at": 0.0, "snap": None})
        self.assertEqual(
            self._run(subject="小明", value="喜欢猫", evidence_ids=["m-low"]), "")

    def test_low_freq_ids(self):
        ids = asyncio.run(gate.low_freq_ids(
            self.storage, ["low-1", "hi-1", "wz-owner", "sys-1"]))
        self.assertEqual(ids, {"low-1"})

    def test_config_options(self):
        cfg.PluginConfig.from_mapping({
            "low_freq_memory_guard": False,
            "low_freq_window_days": 7,
            "low_freq_min_messages": 3,
            "owner_ids": ["1"],
            "private_allow_ids": ["2"],
        })
        enabled, days, min_messages, exempt = cfg.low_freq_options()
        self.assertFalse(enabled)
        self.assertEqual((days, min_messages), (7, 3))
        self.assertTrue({"1", "2"} <= set(exempt))
        # 收尾恢复默认，避免影响其它测试
        cfg._ACTIVE_LOW_FREQ_OPTIONS = (True, 30, 10, frozenset())


if __name__ == "__main__":
    unittest.main()
