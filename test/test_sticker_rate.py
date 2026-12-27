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

from astrbot_plugin_long_memory_agent.src import config as cfg  # noqa: E402
from astrbot_plugin_long_memory_agent.src.stickers import (  # noqa: E402
    normalize_sticker_rate,
    sticker_rate_allows,
    sticker_rate_hint,
    sticker_rate_limit,
)


class StickerRateTest(unittest.TestCase):
    def test_normalize_defaults_and_unknown(self):
        self.assertEqual(normalize_sticker_rate("normal"), "normal")
        self.assertEqual(normalize_sticker_rate("RARE"), "rare")
        self.assertEqual(normalize_sticker_rate("bogus"), "normal")
        self.assertEqual(normalize_sticker_rate(None), "normal")

    def test_off_blocks_all_auto_stickers_other_rates_cap_at_one(self):
        self.assertFalse(sticker_rate_allows("off", 0))
        self.assertEqual(sticker_rate_limit("off"), 0)
        for rate in ("rare", "normal", "more", "many"):
            self.assertEqual(sticker_rate_limit(rate), 1)
            self.assertTrue(sticker_rate_allows(rate, 0))
            self.assertFalse(sticker_rate_allows(rate, 1))

    def test_hints_mention_rate_meaning(self):
        self.assertIn("不要", sticker_rate_hint("off"))
        self.assertIn("很少", sticker_rate_hint("rare"))
        self.assertIn("每轮最多", sticker_rate_hint("normal"))

    def test_config_loads_sticker_rate(self):
        c = cfg.PluginConfig.from_mapping({"sticker_rate": "many"})
        self.assertEqual(c.sticker_rate, "many")
        c2 = cfg.PluginConfig.from_mapping({"sticker_rate": "nope"})
        self.assertEqual(c2.sticker_rate, "normal")


if __name__ == "__main__":
    unittest.main()
