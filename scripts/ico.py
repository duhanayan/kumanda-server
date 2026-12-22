"""Writes Windows .ico files the way Windows' own tools do: 32-bit BMP frames (with an AND mask) up to 128 px and
a PNG frame only at 256 px.

Pillow stores every frame as PNG. Explorer copes, but some shell paths (the header icon of tray notifications on
Windows 10) draw small PNG frames through the AND mask and show the icon with inverted colors.

    from ico import save_ico
    save_ico(image, "out.ico")
"""

import io
import struct

from PIL import Image

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def _bmp_frame(im):
    """BITMAPINFOHEADER + bottom-up BGRA pixels + 1-bit AND mask (1 = transparent)."""
    w, h = im.size
    header = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    px = im.load()
    rows, mask_rows = [], []
    stride = ((w + 31) // 32) * 4
    for y in range(h - 1, -1, -1):
        row = bytearray()
        bits = bytearray(stride)
        for x in range(w):
            r, g, b, a = px[x, y]
            row += bytes((b, g, r, a))
            if a == 0:
                bits[x // 8] |= 0x80 >> (x % 8)
        rows.append(bytes(row))
        mask_rows.append(bytes(bits))
    return header + b"".join(rows) + b"".join(mask_rows)


def frames(image, sizes=SIZES, provided=None):
    """[provided]: {size: image} drawn for that size (used as is); other sizes are scaled from [image]."""
    src = image.convert("RGBA")
    out = []
    for s in sizes:
        im = (provided or {}).get(s)
        im = im.convert("RGBA").resize((s, s), Image.LANCZOS) if im is not None else src.resize((s, s), Image.LANCZOS)
        if s >= 256:
            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=True)
            out.append((s, buf.getvalue()))
        else:
            out.append((s, _bmp_frame(im)))
    return out


def ico_bytes(image, sizes=SIZES, provided=None):
    items = frames(image, sizes, provided)
    head = struct.pack("<HHH", 0, 1, len(items))
    offset = 6 + 16 * len(items)
    entries, data = b"", b""
    for s, blob in items:
        d = 0 if s >= 256 else s
        entries += struct.pack("<BBBBHHII", d, d, 0, 0, 1, 32, len(blob), offset + len(data))
        data += blob
    return head + entries + data


def save_ico(image, path, sizes=SIZES, provided=None):
    with open(path, "wb") as f:
        f.write(ico_bytes(image, sizes, provided))


def rewrite(path):
    """Rewrites an existing .ico in this layout, keeping each frame's pixels."""
    ico = Image.open(path)
    have = sorted(ico.info["sizes"])
    provided = {}
    for size in have:
        ico.size = size
        provided[size[0]] = ico.copy()
    largest = provided[max(provided)]
    save_ico(largest, path, sizes=tuple(sorted(set(SIZES) | set(provided))), provided=provided)


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        rewrite(p)
        print("  rewrote " + p)
