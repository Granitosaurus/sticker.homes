"""Back-of-sheet QR codes: one behind every sticker, pointing at its library page.

The sheet is printed double sided (or flipped by hand, long edge). Each sticker's
code sits at the middle of its shape, mirrored across the page so that it lands
behind the sticker once the paper is turned over. The code itself is not
mirrored: it reads normally from the back.

Codes are small on purpose. The URL is upper-cased so the QR alphanumeric mode
applies (5.5 bits a character instead of 8) and error correction Q keeps the
whole thing at version 2 (25x25 modules) for ids up to five digits. Every module
is a whole number of printer dots, never resampled, so edges stay crisp.
"""

from __future__ import annotations

import math

import numpy as np
import segno
from PIL import Image
from scipy import ndimage

MODULE_MM = 0.28  # 4 dots at 360 dpi; phone cameras read 3 dots too (tested on an inkjet)
SLACK_MM = 1.0  # front/back registration of home printers is about this good
COARSE = 4  # the fit search runs on a mask this many times smaller


def code_url(qr_base: str, sticker_id: int) -> str:
    """What the code encodes. Upper case on purpose; the server lower-cases nothing it needs."""
    return f"{qr_base.rstrip('/')}/s/{sticker_id}".upper()


def code_image(url: str, module_px: int) -> Image.Image:
    """The code as black on white, `module_px` dots per module, no quiet zone."""
    qr = segno.make(url, error="q", boost_error=False)
    cells = np.array(qr.matrix, dtype=bool)
    big = np.kron(cells, np.ones((module_px, module_px), dtype=bool))
    return Image.fromarray(np.where(big, 0, 255).astype(np.uint8), "L")


def best_spot(shape: np.ndarray) -> tuple[float, float, float]:
    """Centre (x, y) and radius, in pixels, of the biggest circle inside the mask."""
    small = shape[::COARSE, ::COARSE]
    dist = ndimage.distance_transform_edt(np.pad(small, 1))[1:-1, 1:-1]
    y, x = np.unravel_index(int(np.argmax(dist)), dist.shape)
    return (x + 0.5) * COARSE, (y + 0.5) * COARSE, float(dist[y, x]) * COARSE


def render_back(pg, opts, size_px: tuple[int, int]) -> tuple[Image.Image, int, int]:
    """The back of one sheet page. Returns (image, codes placed, stickers too small)."""
    px_per_mm = opts.dpi / 25.4
    module_px = max(3, round(MODULE_MM * px_per_mm))
    W, H = size_px
    back = Image.new("L", (W, H), 255)
    spots: dict = {}
    codes: dict = {}
    placed = skipped = 0
    for st, angle, x_mm, y_mm in pg:
        if not st.sticker_id:
            continue
        code = codes.get(st.sticker_id)
        if code is None:
            code = codes[st.sticker_id] = code_image(
                code_url(opts.qr_base, st.sticker_id), module_px
            )
        key = (id(st), angle)
        if key not in spots:
            mask = Image.fromarray(st.shape.astype(np.uint8) * 255)
            if angle:  # same transform as the printed image, so the offsets agree
                mask = mask.rotate(angle, resample=Image.NEAREST, expand=True)
            spots[key] = best_spot(np.asarray(mask) > 127)
        cx, cy, r = spots[key]
        side = code.width
        if r < side / math.sqrt(2) + SLACK_MM * px_per_mm:
            skipped += 1
            continue
        fx = round(x_mm * px_per_mm) + cx
        fy = round(y_mm * px_per_mm) + cy
        back.paste(code, (round(W - fx - side / 2), round(fy - side / 2)))
        placed += 1
    return back.convert("RGB"), placed, skipped
