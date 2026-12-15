"""Shared by the generator build scripts: measuring parts and writing the JSON."""

from __future__ import annotations

import io
import json
from pathlib import Path

import resvg_py
from PIL import Image

OUT_DIR = Path(__file__).resolve().parent.parent / "sticker_homes/static/generators"
PAD = 24
MARGIN = 600  # measure on a canvas this much bigger on every side: some parts overflow it


def measure(frag: str, transform: str, canvas: tuple[int, int]) -> list[int]:
    """Bounding box [x, y, w, h] of a part in canvas coordinates (not clipped to the canvas)."""
    w, h = canvas[0] + 2 * MARGIN, canvas[1] + 2 * MARGIN
    body = frag.replace("{{FILL}}", "#fff").replace("{{STROKE}}", "#000")
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-MARGIN} {-MARGIN} {w} {h}">'
        f'<g transform="{transform}">{body}</g></svg>'
    )
    png = resvg_py.svg_to_bytes(svg_string=svg, width=w, height=h)
    box = Image.open(io.BytesIO(bytes(png))).getchannel("A").getbbox()
    assert box, "empty part"
    assert box[0] > 0 and box[1] > 0 and box[2] < w and box[3] < h, "part overflows MARGIN"
    return [box[0] - MARGIN, box[1] - MARGIN, box[2] - box[0], box[3] - box[1]]


def render(frag: str, window: tuple[int, int, int, int]) -> Image.Image:
    """Draw a fragment (line colour black, paper white) at one pixel per unit."""
    x, y, w, h = window
    body = frag.replace("{{FILL}}", "#fff").replace("{{STROKE}}", "#000")
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x} {y} {w} {h}">{body}</svg>'
    png = resvg_py.svg_to_bytes(svg_string=svg, width=w, height=h)
    return Image.open(io.BytesIO(bytes(png)))


def union(boxes: list[list[int]]) -> list[int]:
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes)
    y1 = max(b[1] + b[3] for b in boxes)
    return [x0, y0, x1 - x0, y1 - y0]


def clip(b: list[int], canvas: tuple[int, int]) -> list[int]:
    """Clip a box to the canvas: the framing most parts fit in, used as the default."""
    x0, y0 = max(b[0], 0), max(b[1], 0)
    x1, y1 = min(b[0] + b[2], canvas[0]), min(b[1] + b[3], canvas[1])
    return [x0, y0, x1 - x0, y1 - y0]


def default_view(boxes: list[list[int]], canvas: tuple[int, int]) -> list[int]:
    x, y, w, h = union([clip(b, canvas) for b in boxes])
    return [x - PAD, y - PAD, w + 2 * PAD, h + 2 * PAD]


def write(data: dict) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"{data['id']}.json"
    out.write_text(json.dumps(data, separators=(",", ":")))
    print(f"wrote {out} ({out.stat().st_size // 1024} KB), view {data['view']}")
