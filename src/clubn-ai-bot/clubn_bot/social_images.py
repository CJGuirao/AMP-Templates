"""Make a picture acceptable to Instagram's API before posting it.

Instagram only takes JPEG images with an aspect ratio between 4:5 (portrait) and 1.91:1 (landscape), and at
least 320 px wide. Anything else ("The aspect ratio is not supported") is fitted here: the picture is kept
whole and centred on a blurred, enlarged copy of itself, so nothing is cropped away.
"""
from __future__ import annotations

import io

from PIL import Image, ImageFilter, ImageOps

MIN_RATIO, MAX_RATIO = 4 / 5, 1.91
MIN_WIDTH, TARGET_WIDTH = 320, 1080


def instagram_ready(data: bytes) -> bytes | None:
    """A JPEG Instagram accepts, or None when the picture already is one (or can't be read)."""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    w, h = img.size
    ratio = w / h if h else 0
    if img.format == "JPEG" and MIN_RATIO <= ratio <= MAX_RATIO and w >= MIN_WIDTH:
        return None
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        flat = Image.new("RGB", img.size, (255, 255, 255))
        flat.paste(img, mask=img.split()[-1])
        img = flat
    else:
        img = img.convert("RGB")
    w, h = img.size
    ratio = min(max(w / h, MIN_RATIO), MAX_RATIO)
    cw = max(TARGET_WIDTH, MIN_WIDTH) if w < TARGET_WIDTH else min(w, 1440)
    ch = round(cw / ratio)
    # Background: the same picture stretched to fill, blurred and slightly darkened.
    bg = ImageOps.fit(img, (cw, ch)).filter(ImageFilter.GaussianBlur(max(cw, ch) // 30))
    bg = Image.blend(bg, Image.new("RGB", bg.size, (0, 0, 0)), 0.25)
    scale = min(cw / w, ch / h)
    fg = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
    bg.paste(fg, ((cw - fg.width) // 2, (ch - fg.height) // 2))
    out = io.BytesIO()
    bg.save(out, "JPEG", quality=90, optimize=True)
    return out.getvalue()
