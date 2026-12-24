"""Windows icons: BMP frames up to 128 px and PNG only at 256 px. Small PNG frames are drawn with inverted colors in
the header of Windows 10 tray notifications."""

import os
import struct
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from PIL import Image  # noqa: E402

import ico  # noqa: E402


def layout(path):
    with open(path, "rb") as f:
        data = f.read()
    out = {}
    for i in range(struct.unpack("<H", data[4:6])[0]):
        w, _h, _c, _r, _planes, bpp, _size, off = struct.unpack("<BBBBHHII", data[6 + 16 * i:22 + 16 * i])
        out[w or 256] = ("PNG" if data[off:off + 4] == b"\x89PNG" else "BMP", bpp)
    return out


class IconLayoutTest(unittest.TestCase):
    def test_shipped_icons(self):
        for name in ("kumanda.ico", "kumanda-setup.ico"):
            frames = layout(os.path.join(ROOT, "assets", "icon", name))
            for size in (16, 20, 24, 32, 48):
                self.assertEqual(frames[size], ("BMP", 32), f"{name} {size}px")
            self.assertEqual(frames[256][0], "PNG")

    def test_bmp_frame_keeps_colors_and_alpha(self):
        im = Image.new("RGBA", (64, 64), (11, 18, 31, 255))
        im.putpixel((0, 0), (0, 0, 0, 0))
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "x.ico")
            ico.save_ico(im, path, sizes=(16, 256))
            with Image.open(path) as back:  # closed before the folder goes (Windows)
                back.size = (16, 16)
                px = back.convert("RGBA")
            self.assertEqual(px.getpixel((8, 8)), (11, 18, 31, 255))
            self.assertEqual(layout(path)[16], ("BMP", 32))


class MenuBarTemplateTest(unittest.TestCase):
    """macOS paints a template image itself, so the files must be a bare black shape: a colored icon with a
    background shows up as a colored square between the other menu bar icons."""

    def test_shipped_files_are_black_shapes_on_transparent(self):
        for name, px in (("menu-bar-template.png", 18), ("menu-bar-template@2x.png", 36)):
            with Image.open(os.path.join(ROOT, "assets", "icon", name)) as f:
                im = f.convert("RGBA")
            self.assertEqual(im.size, (px, px), name)
            red, green, blue, alpha = im.split()
            for band in (red, green, blue):
                self.assertEqual(band.getextrema(), (0, 0), name)
            self.assertEqual(alpha.getextrema(), (0, 255), name)
            for corner in ((0, 0), (px - 1, 0), (0, px - 1), (px - 1, px - 1)):
                self.assertEqual(alpha.getpixel(corner), 0, name)

    def test_shipped_files_match_the_generator(self):
        import make_icons
        from PIL import ImageChops
        for name, scale in (("menu-bar-template.png", 1), ("menu-bar-template@2x.png", 2)):
            with Image.open(os.path.join(ROOT, "assets", "icon", name)) as f:
                shipped = f.convert("RGBA").getchannel("A")
            drawn = make_icons.menu_bar_template(scale).getchannel("A")
            # Curves may differ by a shade between Pillow versions; a stale file differs by whole pixels.
            self.assertLessEqual(ImageChops.difference(shipped, drawn).getextrema()[1], 48, name)

    def test_packaged_and_used_by_the_mac_tray(self):
        with open(os.path.join(ROOT, "league-remote.spec"), encoding="utf-8") as f:
            spec = f.read()
        self.assertIn('"menu-bar-template.png"', spec)
        self.assertIn('"menu-bar-template@2x.png"', spec)
        with open(os.path.join(ROOT, "kumanda_tray_mac.py"), encoding="utf-8") as f:
            tray = f.read()
        self.assertIn('"menu-bar-template.png"', tray)
        self.assertIn("setTemplate_(True)", tray)


if __name__ == "__main__":
    unittest.main()
