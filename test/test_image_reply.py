import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugins"))

from astrbot_plugin_long_memory_agent.src.image_reply import (  # noqa: E402
    IMAGE_ATTACHED_NOTE,
    IMAGE_CAPTION_NOTE,
    IMAGE_UNSEEN_NOTE,
    image_only_note,
    strip_image_note_label,
)


class ImageReplyTest(unittest.TestCase):
    def test_caption_present_uses_description_instead_of_unseen(self):
        note = image_only_note("一张写着 10 元的付款页面截图", [])
        self.assertEqual(note, IMAGE_CAPTION_NOTE)
        self.assertIn("已转述", note)

    def test_urls_present_uses_attached_note(self):
        self.assertEqual(image_only_note("", ["data:image/png;base64,xx"]), IMAGE_ATTACHED_NOTE)

    def test_nothing_available_keeps_unseen_note(self):
        self.assertEqual(image_only_note("", []), IMAGE_UNSEEN_NOTE)

    def test_strip_label(self):
        self.assertEqual(strip_image_note_label("[图片] 一只猫"), "一只猫")
        self.assertEqual(strip_image_note_label("[表情包] 狗头"), "狗头")
        self.assertEqual(strip_image_note_label(" 没有标签 "), "没有标签")


if __name__ == "__main__":
    unittest.main()
