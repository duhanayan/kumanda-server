#!/usr/bin/env python3
"""Uygulama simgelerini mobil uygulamanın 1024 px simgesinden üretir.

    python3 scripts/make_icons.py [kaynak.png]

Üretilenler (depoya girer, derleme sırasında yeniden üretmek gerekmez):
    assets/icon/kumanda.png    1024 px kaynak (kumanda-app/assets/icon/icon.png kopyası)
    assets/icon/kumanda.ico    Windows (16–256 px)
    assets/icon/kumanda.icns   macOS (sadece macOS'te; sips yerine Pillow + iconutil)
    web/desktop-icon.png       masaüstü penceresi başlığındaki küçük simge

macOS simgesi, Big Sur sonrası biçime uysun diye 1024 tuvalin ortasında 824 px'lik
yuvarlatılmış kareye yerleştirilir. Gerekenler: Pillow (requirements-dev.txt).
"""

import os
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets", "icon")


def mac_canvas(src):
    """1024 tuval, ortada 824 px yuvarlatılmış kare (Apple simge ızgarası)."""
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
        print("  .icns atlandı (iconutil sadece macOS'te)")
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
    src.save(ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("  " + os.path.relpath(ico, ROOT))

    make_icns(src, os.path.join(OUT, "kumanda.icns"))

    web = os.path.join(ROOT, "web", "desktop-icon.png")
    mac_canvas(src).resize((128, 128), Image.LANCZOS).save(web, optimize=True)
    print("  " + os.path.relpath(web, ROOT))


if __name__ == "__main__":
    main()
