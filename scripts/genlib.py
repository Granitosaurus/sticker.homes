"""Shared by the generator build scripts: measuring parts and writing the JSON."""

from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
import resvg_py
from PIL import Image, ImageFilter

OUT_DIR = Path(__file__).resolve().parent.parent / "sticker_homes/static/generators"
PAD = 24
MARGIN = 600  # measure on a canvas this much bigger on every side: some parts overflow it


def plain(frag: str) -> str:
    """A fragment with its colour placeholders filled in: line colour black, paper white."""
    for k, v in (("{{FILL}}", "#fff"), ("{{STROKE}}", "#000"), ("{{INK}}", "#000")):
        frag = frag.replace(k, v)
    return frag.replace("{{UID}}", "u")


def measure(frag: str, transform: str, canvas: tuple[int, int]) -> list[int]:
    """Bounding box [x, y, w, h] of a part in canvas coordinates (not clipped to the canvas)."""
    w, h = canvas[0] + 2 * MARGIN, canvas[1] + 2 * MARGIN
    body = plain(frag)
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
    body = plain(frag)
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


def mass(ink: str, window: tuple[int, int, int, int], radius: int, grow: int) -> tuple[float, str]:
    """Where an ink drawing is thick: (share of the ink that is, SVG path of that area).

    Some parts draw a filled shape and thin outlines in one path (Open Peeps hair is
    the hair *and* the jaw line). An opening (erode, then dilate, by `radius`) keeps
    only the areas thicker than about 2 * radius, then the area grows by `grow` so
    it covers the antialiased edge. The path is in the fragment's coordinates.
    """
    a = np.array(render(ink, window).getchannel("A")) > 127
    im = Image.fromarray((a * 255).astype("uint8"))
    size = 2 * radius + 1
    opened = im.filter(ImageFilter.MinFilter(size)).filter(ImageFilter.MaxFilter(size))
    area = opened.filter(ImageFilter.MaxFilter(2 * grow + 1))
    share = (np.array(opened) > 127).sum() / max(a.sum(), 1)
    return float(share), trace(np.array(area) > 127, window[0], window[1])


def trace(mask: np.ndarray, ox: float = 0, oy: float = 0, tol: float = 1.0) -> str:
    """Outline a binary mask as an SVG path, following pixel edges, then simplify.

    Edges run with the filled pixel on their right, so outer loops are clockwise
    and holes anticlockwise; the default nonzero fill rule draws holes as holes.
    """
    m = np.pad(mask.astype(bool), 1)
    core = m[1:-1, 1:-1]
    edges: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def add(sel, a, b):
        for i, j in zip(*np.nonzero(sel), strict=True):
            edges.setdefault((j + a[0], i + a[1]), []).append((j + b[0], i + b[1]))

    add(core & ~m[:-2, 1:-1], (0, 0), (1, 0))  # top edge, left to right
    add(core & ~m[1:-1, 2:], (1, 0), (1, 1))  # right edge, downwards
    add(core & ~m[2:, 1:-1], (1, 1), (0, 1))  # bottom edge, right to left
    add(core & ~m[1:-1, :-2], (0, 1), (0, 0))  # left edge, upwards
    loops = []
    while edges:
        start = next((k for k, v in edges.items() if len(v) == 1), next(iter(edges)))
        loop, cur, heading = [start], start, (1, 0)
        while True:
            outs = edges[cur]
            if len(outs) == 1:
                nxt = outs.pop()
            else:  # two pixels touching at a corner: turn right, keep them apart
                right = (cur[0] - heading[1], cur[1] + heading[0])
                nxt = right if right in outs else outs[0]
                outs.remove(nxt)
            if not outs:
                del edges[cur]
            heading = (nxt[0] - cur[0], nxt[1] - cur[1])
            cur = nxt
            if cur == start:
                break
            loop.append(cur)
        loops.append(loop)
    out = []
    for loop in loops:
        pts = _simplify(loop, tol)
        if len(pts) >= 3:
            xy = [f"{x + ox:g} {y + oy:g}" for x, y in pts]
            out.append("M" + xy[0] + "L" + " ".join(xy[1:]) + "Z")
    return "".join(out)


def _simplify(loop: list, tol: float) -> list:
    n = len(loop)
    corners = [
        p
        for k, p in enumerate(loop)
        if (loop[k - 1][0] - p[0]) * (loop[(k + 1) % n][1] - p[1])
        != (loop[k - 1][1] - p[1]) * (loop[(k + 1) % n][0] - p[0])
    ]
    if len(corners) < 4:
        return corners
    far = max(range(len(corners)), key=lambda k: _d2(corners[k], corners[0]))
    return _dp(corners[: far + 1], tol)[:-1] + _dp(corners[far:] + corners[:1], tol)[:-1]


def _d2(p, q) -> float:
    return (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2


def _dp(pts: list, tol: float) -> list:
    """Douglas-Peucker."""
    if len(pts) < 3:
        return pts
    (x0, y0), (x1, y1) = pts[0], pts[-1]
    dx, dy = x1 - x0, y1 - y0
    n = (dx * dx + dy * dy) ** 0.5 or 1
    k, best = 0, -1.0
    for i in range(1, len(pts) - 1):
        d = abs(dy * (pts[i][0] - x0) - dx * (pts[i][1] - y0)) / n
        if d > best:
            k, best = i, d
    if best <= tol:
        return [pts[0], pts[-1]]
    return _dp(pts[: k + 1], tol)[:-1] + _dp(pts[k:], tol)
