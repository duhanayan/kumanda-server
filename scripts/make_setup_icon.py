"""Draws the Windows installer icon: the app icon with a gold download badge (bottom right).

    python scripts/make_setup_icon.py assets/icon/kumanda.png out.png assets/icon/kumanda-setup.ico preview.png

Rerun when the app icon changes. Needs Pillow."""
import sys
from PIL import Image, ImageDraw
src, out_png, out_ico, preview = sys.argv[1:5]
S = 1024
base = Image.open(src).convert("RGBA").resize((S, S), Image.LANCZOS)
# Badge: gold disc with a dark ring, bottom right; dark download arrow over a tray line.
cx, cy, r, ring = 800, 800, 180, 30
over = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(over)
d.ellipse([cx - r - ring, cy - r - ring, cx + r + ring, cy + r + ring], fill=(10, 16, 28, 255))
# vertical gold gradient like the L
disc = Image.new("RGBA", (S, S), (0, 0, 0, 0))
top, bot = (246, 228, 160), (176, 136, 64)
for y in range(cy - r, cy + r + 1):
    t = (y - (cy - r)) / (2 * r)
    col = tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)) + (255,)
    ImageDraw.Draw(disc).line([(cx - r, y), (cx + r, y)], fill=col)
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).ellipse([cx - r, cy - r, cx + r, cy + r], fill=255)
over.paste(disc, (0, 0), mask)
dark = (12, 20, 34, 255)
w = 44
d.rectangle([cx - w // 2, cy - 110, cx + w // 2, cy + 20], fill=dark)          # shaft
d.polygon([(cx - 88, cy - 18), (cx + 88, cy - 18), (cx, cy + 70)], fill=dark)  # head
d.rectangle([cx - 100, cy + 92, cx + 100, cy + 92 + 36], fill=dark)          # tray
img = Image.alpha_composite(base, over)
img.save(out_png)
sizes = [16, 24, 32, 48, 64, 128, 256]
img.save(out_ico, sizes=[(s, s) for s in sizes])
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
__import__('ico').rewrite(out_ico)  # BMP frames + PNG at 256 (see scripts/ico.py)
# preview: original vs setup at several sizes on a light and a dark strip
pv = Image.new("RGBA", (900, 420), (243, 243, 243, 255))
dk = ImageDraw.Draw(pv); dk.rectangle([0, 210, 900, 420], fill=(32, 32, 32, 255))
x = 20
for s in [256, 48, 32, 16]:
    for row, bg in ((0, None), (1, None)):
        pass
    a = base.resize((s, s), Image.LANCZOS); b = img.resize((s, s), Image.LANCZOS)
    y = 20 if s == 256 else 60
    if s == 256:
        pv.alpha_composite(b.resize((170, 170), Image.LANCZOS), (x, 20)); pv.alpha_composite(b.resize((170, 170), Image.LANCZOS), (x, 230)); x += 200
    else:
        pv.alpha_composite(a, (x, 60)); pv.alpha_composite(b, (x + s + 20, 60))
        pv.alpha_composite(a, (x, 270)); pv.alpha_composite(b, (x + s + 20, 270)); x += 2 * s + 80
pv.save(preview)
