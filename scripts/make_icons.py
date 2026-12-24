#!/usr/bin/env python3
"""Builds the app icons from the mobile app's 1024 px icon.

    python3 scripts/make_icons.py [kaynak.png]

Outputs (committed, no need to rebuild during packaging):
    assets/icon/kumanda.png    1024 px source (copy of kumanda-app/assets/icon/icon.png)
    assets/icon/kumanda.ico    Windows (16–256 px)
    assets/icon/kumanda.icns   macOS (macOS only; Pillow + iconutil instead of sips)
    web/desktop-icon.png       small icon in the desktop window title
    assets/icon/menu-bar-template.png, menu-bar-template@2x.png
                               macOS menu bar mark: black on transparent, 18 pt at 1x and 2x

To match the post-Big Sur style, the macOS icon is placed in an 824 px rounded square in the
middle of a 1024 canvas. Requires: Pillow (requirements-dev.txt).
"""

import os
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ico import save_ico  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets", "icon")


def mac_canvas(src):
    """1024 canvas with an 824 px rounded square in the middle (Apple icon grid)."""
    size, inner, radius = 1024, 824, 185
    art = src.resize((inner, inner), Image.LANCZOS)
    mask = Image.new("L", (inner * 4, inner * 4), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, inner * 4 - 1, inner * 4 - 1), radius * 4, fill=255)
    mask = mask.resize((inner, inner), Image.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    off = (size - inner) // 2
    canvas.paste(art, (off, off), mask)
    return canvas


def make_icns(src, dst):
    if sys.platform != "darwin" or not shutil.which("iconutil"):
        print("  .icns skipped (iconutil is macOS only)")
        return
    img = mac_canvas(src)
    with tempfile.TemporaryDirectory() as tmp:
        iconset = os.path.join(tmp, "kumanda.iconset")
        os.makedirs(iconset)
        for base in (16, 32, 128, 256, 512):
            img.resize((base, base), Image.LANCZOS).save(os.path.join(iconset, f"icon_{base}x{base}.png"))
            img.resize((base * 2, base * 2), Image.LANCZOS).save(os.path.join(iconset, f"icon_{base}x{base}@2x.png"))
        subprocess.run(["iconutil", "-c", "icns", iconset, "-o", dst], check=True)
    print("  " + os.path.relpath(dst, ROOT))


def menu_bar_template(scale=1, over=8):
    """The logo mark (the L and its two signal arcs) in black on a transparent 18 pt canvas.

    macOS menu bar icons are template images: only the alpha channel is used and the system paints the
    shape white or black to fit the bar. The mark is redrawn on an 18 x 18 grid instead of scaling the app
    icon (which has a background and colors): the L's edges sit on whole points so they stay sharp on a
    1x display, and the gap between the L and the arcs is one full point. Proportions follow
    web/desktop-logo.svg. `scale` is 1 or 2 (@2x).
    """
    k = scale * over
    size = 18 * k
    ox, oy = 2, 1  # the mark is 13.25 x 16 points

    def pt(x, y, dx=0, dy=0):  # dx/dy = -1 on right and bottom edges: Pillow fills the pixel an edge ends on
        return ((ox + x) * k + dx, (oy + y) * k + dy)

    def box(r):  # circle around the inner corner of the L, where the arcs start
        return [*pt(5 - r, 12 - r), *pt(5 + r, 12 + r)]

    mask = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(mask)
    d.pieslice(box(5), 270, 360, fill=255)
    d.arc(box(8.25), 270, 360, fill=255, width=round(1.75 * k))
    d.rectangle([0, 0, pt(6, 0, -1)[0], size], fill=0)    # one point between the stem and the arcs
    d.rectangle([0, pt(0, 11)[1], size, size], fill=0)    # and between the arcs and the foot
    d.polygon([pt(0, 0), pt(5, 0, -1), pt(5, 12, -1), pt(13.25, 12, -1), pt(11.75, 16, -1, -1), pt(0, 16, 0, -1)],
              fill=255)
    out = Image.new("RGBA", (18 * scale, 18 * scale), (0, 0, 0, 0))
    out.putalpha(mask.resize(out.size, Image.BOX))  # exact area average: whole-point edges stay hard
    return out


def main():
    src_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(OUT, "kumanda.png")
    src = Image.open(src_path).convert("RGBA")
    if src.size != (1024, 1024):
        src = src.resize((1024, 1024), Image.LANCZOS)
    os.makedirs(OUT, exist_ok=True)
    png = os.path.join(OUT, "kumanda.png")
    if os.path.abspath(src_path) != os.path.abspath(png):
        src.save(png, optimize=True)
        print("  " + os.path.relpath(png, ROOT))

    ico = os.path.join(OUT, "kumanda.ico")
    save_ico(src, ico)  # BMP frames + PNG at 256 (see scripts/ico.py)
    print("  " + os.path.relpath(ico, ROOT))

    make_icns(src, os.path.join(OUT, "kumanda.icns"))

    web = os.path.join(ROOT, "web", "desktop-icon.png")
    mac_canvas(src).resize((128, 128), Image.LANCZOS).save(web, optimize=True)
    print("  " + os.path.relpath(web, ROOT))

    for scale, suffix in ((1, ""), (2, "@2x")):
        bar = os.path.join(OUT, f"menu-bar-template{suffix}.png")
        menu_bar_template(scale).save(bar, optimize=True)
        print("  " + os.path.relpath(bar, ROOT))


if __name__ == "__main__":
    main()
