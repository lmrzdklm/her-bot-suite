import base64
import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from media_compat import gif_data_url_to_png, uninstall_media_compat  # noqa: E402


def _make_gif_data_url() -> str:
    from PIL import Image

    im = Image.new("RGB", (2, 2), (255, 0, 0))
    buf = io.BytesIO()
    im.save(buf, format="GIF")
    return "data:image/gif;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class MediaCompatTest(unittest.TestCase):
    def test_gif_converts_to_png(self):
        out = gif_data_url_to_png(_make_gif_data_url())
        self.assertIsNotNone(out)
        self.assertTrue(out.startswith("data:image/png;base64,"))
        from PIL import Image

        raw = base64.b64decode(out.split(",", 1)[1])
        with Image.open(io.BytesIO(raw)) as im:
            self.assertEqual(im.format, "PNG")
            self.assertEqual(im.size, (2, 2))

    def test_png_passthrough(self):
        self.assertIsNone(
            gif_data_url_to_png("data:image/png;base64," + base64.b64encode(b"x").decode())
        )

    def test_bad_gif_returns_none(self):
        self.assertIsNone(gif_data_url_to_png("data:image/gif;base64,bm90LWdpZg=="))

    def test_uninstall_without_install_is_noop(self):
        uninstall_media_compat()


if __name__ == "__main__":
    unittest.main()
