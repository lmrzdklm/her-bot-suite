import asyncio
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugins"))

try:
    from astrbot.api import logger  # noqa: F401
except Exception:  # 无 AstrBot 环境时用最小桩
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")

    class _Logger:
        def info(self, *args, **kwargs):
            pass

        warning = debug = info

    api.logger = _Logger()
    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api

from astrbot_plugin_long_memory_agent.src import memewiki_bridge  # noqa: E402
from astrbot_plugin_long_memory_agent.src import user_registry  # noqa: E402


class UserRegistryProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old = (
            user_registry.DATA_DIR,
            user_registry.REGISTRY,
            user_registry.CONF,
        )
        user_registry.DATA_DIR = str(root)
        user_registry.REGISTRY = str(root / "registry.json")
        user_registry.CONF = str(root / "conf.json")

    def tearDown(self):
        (
            user_registry.DATA_DIR,
            user_registry.REGISTRY,
            user_registry.CONF,
        ) = self._old
        self.tmp.cleanup()

    def test_merge_profile_and_identify(self):
        profile = {
            "card": "晴天",
            "role_name": "群管理员",
            "group_id": "123",
            "birthday": {"month": "3", "day": "7"},
        }
        self.assertTrue(user_registry.merge_profile("3447861932", profile))
        self.assertFalse(user_registry.merge_profile("3447861932", profile))
        text = user_registry.identify("3447861932")
        self.assertIn("群名片: 晴天", text)
        self.assertIn("群身份: 群管理员", text)
        self.assertIn("生日: 03-07", text)
        self.assertIn("3447861932", user_registry.find("晴天"))


class MemeWikiBridgeTest(unittest.TestCase):
    def test_lookup_miss_and_hit(self):
        class Tool:
            handler = None

            async def run(self, event, query):
                if query == "空":
                    return "词库里没有收录「空」。"
                return "【梗】飞八分钱：来自某视频"

        tool = Tool()
        self.assertIsNone(
            asyncio.run(memewiki_bridge.lookup(None, "空", tool))
        )
        hit = asyncio.run(memewiki_bridge.lookup(None, "飞八分钱", tool))
        self.assertIn("飞八分钱", hit)

    def test_handler_style_tool(self):
        class Tool:
            async def handler(self, event, query):
                return f"解释：{query}"

        hit = asyncio.run(memewiki_bridge.lookup(None, "寿来", Tool()))
        self.assertEqual(hit, "解释：寿来")


if __name__ == "__main__":
    unittest.main()
