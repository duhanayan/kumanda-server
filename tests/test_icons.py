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


if __name__ == "__main__":
    unittest.main()
