"""Sticker layout pipeline, ported from sticker-sheet (raven:~/projects/sticker-sheet).

Each sticker is trimmed to its visible pixels, scaled to its print size, given
colour effects, then ONE printed cut line around its whole shape (so a
scan-to-cut machine cuts it as a single piece). Stickers are nested by actual
shape (not bounding box, at any rotation) onto A4 pages with a fixed gap, and
written as a lossless A4 PDF plus one PNG per page.

Differences from the CLI tool: no Real-ESRGAN (the server has no GPU; sources
are enlarged by plain resampling and the editor warns when that prints soft),
no sticker directory or KDE Connect, and options come from `Options` instead of
argparse. Keep the numeric code in sync with sticker-sheet when either changes:
the browser preview's CSS filters must match `apply_fx` exactly.
"""

import heapq
import math
import os
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

import img2pdf
import numpy as np
from PIL import Image
from scipy import ndimage

from . import backprint

A4_MM = (210.0, 297.0)
ALPHA_CUTOFF = 40  # alpha below this is treated as empty (drop shadows, halos)

LOG_SINK: list | None = None  # the export worker sets a list here to capture progress


def log(*a):
    if LOG_SINK is not None:
        LOG_SINK.append(" ".join(map(str, a)))


class LayoutError(Exception):
    """A user-facing problem with the requested sheet (too big, transparent...)."""


@dataclass
class Options:
    """Sheet-wide settings (the CLI's flags). Per-sticker borders override the border ones."""

    gap: float = 5.0  # mm between neighbouring outlines
    margin: float = 10.0  # page margin, mm
    outline: float = 2.0  # default clearance of the cut line, mm
    line_width: float = 0.35  # 1 pt: a 200 dpi scan sees it whole
    line_color: tuple = (0, 0, 0)
    shape: str = "contour"
    edge: str = "plain"
    corner: float = 4.0
    tooth: float = 6.0
    depth: float = 2.0
    join: float = 2.0  # smallest bridge (mm) tried when joining a sticker's pieces
    dpi: int = 360
    rotate: bool = True
    angle_step: float = 15.0
    fill: bool = False
    grid: float = 0.5  # nesting resolution, mm
    workers: int = 4  # processes for the layout strategies
    backprint: bool = False  # add a back page per sheet with a QR code behind each sticker
    qr_base: str = ""  # site address the back-print codes point at


@dataclass
class Spec:
    path: Path  # normalised PNG in the image store
    name: str
    size_mm: float
    count: int
    fx: dict | None = None
    border: dict | None = None
    loader: Callable[[], Image.Image] | None = field(default=None, repr=False)
    sticker_id: int = 0  # library id, for the back-print QR code


# ---------------------------------------------------------------- sticker prep
#
# The cutter scans the sheet and cuts around every separate blob of ink, so a
# sticker made of separate pieces (eds-running is three characters plus sweat
# drops) would come out as several stickers. Each sticker therefore gets ONE
# printed outline: a thin line at a fixed offset around a single solid shape
# that encloses all its pieces. Inside that line there is nothing but art and
# white, so the cutter sees a single object.


@dataclass
class Sticker:
    name: str
    image: Image.Image  # RGBA at print resolution: art + its one outline, trimmed
    shape: np.ndarray  # bool, same size as image: everything up to the outline's outer edge
    sticker_id: int = 0


def load_rgba(path: Path) -> Image.Image:
    img = Image.open(path)
    img.seek(0)  # first frame of GIFs
    return img.convert("RGBA")


def close(mask: np.ndarray, r: float) -> np.ndarray:
    """Morphological closing by a disk of radius r (mask must be padded by > r)."""
    grown = ndimage.distance_transform_edt(~mask) <= r
    return ndimage.distance_transform_edt(grown) > r


def one_piece(art: np.ndarray, join_px: float, max_px: float) -> np.ndarray:
    """A single solid region enclosing all of the art: bridge the gaps between
    pieces with the smallest closing that connects them (from join_px up to
    max_px), fill holes; if even max_px leaves pieces apart, use the convex hull."""
    r = max(join_px, 1.0)
    while True:
        solid = ndimage.binary_fill_holes(close(art, r)) | art
        if ndimage.label(solid)[1] <= 1:
            return solid
        if r >= max_px:
            break
        r = min(r * 1.5, max_px)
    from PIL import ImageDraw
    from scipy.spatial import ConvexHull

    pts = np.argwhere(art)[:, ::-1]
    hull = pts[ConvexHull(pts).vertices]
    im = Image.new("L", (art.shape[1], art.shape[0]), 0)
    ImageDraw.Draw(im).polygon([tuple(map(float, p)) for p in hull], fill=255)
    return np.asarray(im) > 0


# ---------------------------------------------------------------- effects
#
# Colour effects are the CSS filter functions with their spec'd sRGB matrices,
# applied in the same order as the GUI's `filter:` string, so the browser
# preview matches the print. Applied after upscaling (the upscale cache stays
# valid) and before the outline (which stays black).

FX_DEFAULT = {
    "flip_h": False,
    "flip_v": False,
    "grayscale": 0.0,
    "sepia": 0.0,
    "saturate": 1.0,
    "hue": 0.0,
    "brightness": 1.0,
    "contrast": 1.0,
    "invert": False,
}
_LUM = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)


def _mix(full: np.ndarray, a: float) -> np.ndarray:
    return np.eye(3, dtype=np.float32) * (1 - a) + full * a


def clamp(v, lo: float, hi: float, default: float) -> float:
    """float(v) limited to [lo, hi]; anything that isn't a finite number gives `default`."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return min(max(x, lo), hi) if math.isfinite(x) else default


def clean_fx(fx) -> dict:
    """Validate an effects dict (from JSON) into FX_DEFAULT's types and ranges."""
    out = dict(FX_DEFAULT)
    for k, d in FX_DEFAULT.items():
        if not fx or k not in fx:
            continue
        v = fx[k]
        if isinstance(d, bool):
            out[k] = bool(v)
        else:
            lo, hi = {
                "hue": (-180, 180),
                "saturate": (0, 3),
                "brightness": (0, 2),
                "contrast": (0, 3),
            }.get(k, (0, 1))
            out[k] = clamp(v, lo, hi, d)
    return out


def describe_fx(fx) -> str:
    fx = clean_fx(fx)
    bits = [k for k in ("flip_h", "flip_v") if fx[k]]
    bits += [
        f"{k} {fx[k]:g}"
        for k in ("grayscale", "sepia", "saturate", "hue", "brightness", "contrast")
        if fx[k] != FX_DEFAULT[k]
    ]
    if fx["invert"]:
        bits.append("invert")
    return ", ".join(bits)


def apply_fx(img: Image.Image, fx) -> Image.Image:
    if not fx:
        return img
    fx = clean_fx(fx)
    if fx["flip_h"]:
        img = img.transpose(Image.FLIP_LEFT_RIGHT)
    if fx["flip_v"]:
        img = img.transpose(Image.FLIP_TOP_BOTTOM)

    steps = []
    if fx["grayscale"]:
        steps.append(_mix(np.tile(_LUM, (3, 1)), fx["grayscale"]))
    if fx["sepia"]:
        sep = np.array(
            [[0.393, 0.769, 0.189], [0.349, 0.686, 0.168], [0.272, 0.534, 0.131]], dtype=np.float32
        )
        steps.append(_mix(sep, fx["sepia"]))
    if fx["saturate"] != 1:
        s = fx["saturate"]
        steps.append(
            np.array(
                [
                    [0.213 + 0.787 * s, 0.715 - 0.715 * s, 0.072 - 0.072 * s],
                    [0.213 - 0.213 * s, 0.715 + 0.285 * s, 0.072 - 0.072 * s],
                    [0.213 - 0.213 * s, 0.715 - 0.715 * s, 0.072 + 0.928 * s],
                ],
                dtype=np.float32,
            )
        )
    if fx["hue"]:
        t = math.radians(fx["hue"])
        base = np.array([[0.213, 0.715, 0.072]] * 3, dtype=np.float32)
        cos = np.array(
            [[0.787, -0.715, -0.072], [-0.213, 0.285, -0.072], [-0.213, -0.715, 0.928]],
            dtype=np.float32,
        )
        sin = np.array(
            [[-0.213, -0.715, 0.928], [0.143, 0.140, -0.283], [-0.787, 0.715, 0.072]],
            dtype=np.float32,
        )
        steps.append(base + math.cos(t) * cos + math.sin(t) * sin)
    if fx["brightness"] != 1:
        steps.append(("lin", fx["brightness"], 0.0))
    if fx["contrast"] != 1:
        c = fx["contrast"]
        steps.append(("lin", c, 0.5 - 0.5 * c))
    if fx["invert"]:
        steps.append(("lin", -1.0, 1.0))
    if not steps:
        return img

    arr = np.asarray(img).astype(np.float32) / 255
    rgb = arr[..., :3]
    for st in steps:  # browsers clamp after each filter function
        rgb = rgb * st[1] + st[2] if isinstance(st, tuple) else rgb @ st.T
        rgb = np.clip(rgb, 0, 1)
    arr = np.concatenate([rgb, arr[..., 3:]], axis=-1)
    return Image.fromarray((arr * 255).round().astype(np.uint8), "RGBA")


# ---------------------------------------------------------------- borders
#
# Each sticker's cut line can follow the art (contour), or be a circle or a
# rounded rectangle around it, with a plain, zigzag or scalloped edge. Every
# variant is turned into one signed distance field g (px, <= 0 inside the
# line's inner edge), so the line is drawn identically and antialiased in all
# cases. Limits keep the line something the ScanNCut's 200 dpi scan finds and
# its blade can follow:
#   clearance 1-8 mm   the cut lands at clearance + line - |Outline Distance|
#                      (-0.5 mm on the machine): ~0.85 mm from the art at 1 mm,
#                      which still absorbs the scan-to-cut registration error
#   line 0.35-1 mm     a thinner line breaks up in the scan
#   teeth >= 4 mm      smaller detail gets rounded off by the cutter
#   depth <= tooth/2   keeps tooth angles >= 90 deg, so the paper doesn't tear

SHAPES = ("contour", "circle", "rect")
EDGES = ("plain", "zigzag", "scallop")
BORDER_LIMITS = {
    "offset": (1, 8),
    "width": (0.35, 1.0),
    "radius": (0, 20),
    "tooth": (4, 15),
    "depth": (1, 4),
}


def clean_border(b, opts: Options) -> dict:
    """Validate a border dict (from JSON) into its ranges, defaults from `opts`."""
    b = b or {}
    out = {
        "shape": b.get("shape") if b.get("shape") in SHAPES else opts.shape,
        "edge": b.get("edge") if b.get("edge") in EDGES else opts.edge,
    }
    defaults = {
        "offset": opts.outline,
        "width": opts.line_width,
        "radius": opts.corner,
        "tooth": opts.tooth,
        "depth": opts.depth,
    }
    for k, (lo, hi) in BORDER_LIMITS.items():
        out[k] = clamp(b.get(k, defaults[k]), lo, hi, defaults[k])
    out["depth"] = min(out["depth"], out["tooth"] / 2)
    return out


def min_circle(pts: np.ndarray):
    """Smallest circle around 2-D points (Welzl, randomised incremental)."""
    P = pts[np.random.default_rng(0).permutation(len(pts))].astype(float)

    def two(a, b):
        c = (a + b) / 2
        return c, float(np.hypot(*(a - c)))

    def three(a, b, c):
        d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
        if abs(d) < 1e-9:
            return max((two(a, b), two(a, c), two(b, c)), key=lambda t: t[1])
        sa, sb, sc = a @ a, b @ b, c @ c
        ux = (sa * (b[1] - c[1]) + sb * (c[1] - a[1]) + sc * (a[1] - b[1])) / d
        uy = (sa * (c[0] - b[0]) + sb * (a[0] - c[0]) + sc * (b[0] - a[0])) / d
        o = np.array([ux, uy])
        return o, float(np.hypot(*(a - o)))

    def inside(c, r, p):
        return np.hypot(*(p - c)) <= r + 1e-6

    c, r = P[0], 0.0
    for i in range(1, len(P)):
        if not inside(c, r, P[i]):
            c, r = P[i], 0.0
            for j in range(i):
                if not inside(c, r, P[j]):
                    c, r = two(P[i], P[j])
                    for k in range(j):
                        if not inside(c, r, P[k]):
                            c, r = three(P[i], P[j], P[k])
    return c, r


def trace(mask: np.ndarray) -> np.ndarray:
    """Outer boundary of a single blob as an ordered (x, y) pixel path (Moore neighbour)."""
    ys, xs = np.nonzero(mask)
    i = np.lexsort((xs, ys))[0]
    start = (int(ys[i]), int(xs[i]))
    nb = [(0, -1), (-1, -1), (-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1)]  # clockwise from W
    idx = {d: k for k, d in enumerate(nb)}
    cur, back = start, 0  # start is leftmost in the top row: its west is outside
    path = [start]
    for _ in range(mask.size):
        for k in range(1, 9):
            d = (back + k) % 8
            q = (cur[0] + nb[d][0], cur[1] + nb[d][1])
            if mask[q]:
                prev = nb[(d - 1) % 8]
                b = (cur[0] + prev[0] - q[0], cur[1] + prev[1] - q[1])
                cur, back = q, idx[b]
                break
        else:
            break  # isolated pixel
        if cur == start:
            break
        path.append(cur)
    return np.array(path, dtype=float)[:, ::-1]


def wavy(base: np.ndarray, edge: str, tooth_px: float, depth_px: float) -> np.ndarray:
    """Base region with zigzag or scalloped bumps along its outline."""
    pts = trace(base)
    # Smooth away the pixel staircase so the normals are steady.
    k = max(3, int(tooth_px / 3)) | 1
    ker = np.ones(k) / k
    pts = np.stack(
        [np.convolve(np.r_[pts[-k:, j], pts[:, j], pts[:k, j]], ker, "same")[k:-k] for j in (0, 1)],
        1,
    )
    seg = np.hypot(*np.diff(np.r_[pts, pts[:1]], axis=0).T)
    s = np.r_[0, np.cumsum(seg)]
    per = s[-1]
    n = max(6, round(per / tooth_px))
    K = 8  # samples per tooth
    t = np.arange(n * K) / (n * K) * per
    closed = np.r_[pts, pts[:1]]
    x = np.interp(t, s, closed[:, 0])
    y = np.interp(t, s, closed[:, 1])
    dx, dy = np.gradient(np.r_[x[-1], x, x[0]])[1:-1], np.gradient(np.r_[y[-1], y, y[0]])[1:-1]
    ln = np.hypot(dx, dy) + 1e-9
    nx, ny = dy / ln, -dx / ln
    area = 0.5 * np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y)
    if area < 0:  # make the normal point outward
        nx, ny = -nx, -ny
    u = (np.arange(n * K) % K) / K
    wave = 1 - np.abs(2 * u - 1) if edge == "zigzag" else np.sin(np.pi * u)
    px, py = x + nx * depth_px * wave, y + ny * depth_px * wave
    from PIL import ImageDraw

    im = Image.new("L", (base.shape[1], base.shape[0]), 0)
    ImageDraw.Draw(im).polygon(list(zip(px.tolist(), py.tolist())), fill=255)
    return ndimage.binary_fill_holes((np.asarray(im) > 0) | base)


def signed_dist(mask: np.ndarray) -> np.ndarray:
    return np.where(
        mask,
        0.5 - ndimage.distance_transform_edt(mask),
        ndimage.distance_transform_edt(~mask) - 0.5,
    )


def border_field(
    art: np.ndarray, b: dict, px_per_mm: float, join_px: float, max_join: float
) -> np.ndarray:
    """Signed distance (px) to the cut line's inner edge; <= 0 is the sticker."""
    off = b["offset"] * px_per_mm
    H, W = art.shape
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    if b["shape"] == "contour":
        solid = one_piece(art, join_px, max_join)
        g = ndimage.distance_transform_edt(~solid) - off
        # Only the outside gets cut. Growing by the offset can close over a bay
        # in the art and leave a pocket with its own line, so fill those, along
        # with slits too narrow (< 2 mm) for the blade to follow.
        filled = ndimage.binary_fill_holes(close(g <= 0, px_per_mm))
        g = np.minimum(g, signed_dist(filled))
    elif b["shape"] == "circle":
        from scipy.spatial import ConvexHull

        pts = np.argwhere(art)[:, ::-1].astype(float)
        hull = pts[ConvexHull(pts).vertices]
        c, r = min_circle(hull)
        g = np.hypot(xx - c[0], yy - c[1]) - (r + 0.5 + off)
    else:  # rounded rectangle around the art's bounding box
        ys, xs = np.nonzero(art)
        cx, cy = (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2
        hw, hh = (xs.max() - xs.min() + 1) / 2 + off, (ys.max() - ys.min() + 1) / 2 + off
        rr = min(b["radius"] * px_per_mm, hw, hh)
        qx, qy = np.abs(xx - cx) - (hw - rr), np.abs(yy - cy) - (hh - rr)
        g = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - rr
    if b["edge"] != "plain":
        g = signed_dist(wavy(g <= 0, b["edge"], b["tooth"] * px_per_mm, b["depth"] * px_per_mm))
    return g


def describe_border(b) -> str:
    bits = [b["shape"]] + ([b["edge"]] if b["edge"] != "plain" else [])
    return f"{' '.join(bits)} {b['offset']:g}mm"


def prepare(spec: Spec, opts: Options, img: Image.Image | None = None) -> Sticker:
    """`img` overrides loading the source (previews pass a small cached copy)."""
    if img is None:
        img = spec.loader() if spec.loader else load_rgba(spec.path)
    alpha = np.asarray(img)[:, :, 3]
    ys, xs = np.nonzero(alpha >= ALPHA_CUTOFF)
    if len(xs) == 0:
        raise LayoutError(f"{spec.name} is fully transparent")
    img = img.crop((xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))

    px_per_mm = opts.dpi / 25.4
    long_px = max(8, round(spec.size_mm * px_per_mm))
    factor = long_px / max(img.size)
    if factor > 1.15:
        log(f"  note: {spec.name} enlarged {factor:.2f}x by resampling; may print soft")
    w, h = img.size
    img = img.resize((max(1, round(w * factor)), max(1, round(h * factor))), Image.LANCZOS)
    img = apply_fx(img, spec.fx)

    border = clean_border(spec.border, opts) if (spec.border or opts.outline > 0) else None
    # A thin line needs at least 1.5 px, or antialiasing turns it
    # pale grey and the cutter's scanner may lose it.
    line_px = max(border["width"] * px_per_mm, 1.5) if border else 0.0
    max_join = 15 * px_per_mm
    reach = 0.0
    if border:
        reach = (
            border["offset"] + border["depth"] * (border["edge"] != "plain")
        ) * px_per_mm + line_px
        if border["shape"] == "circle":  # the circle bulges past the short side
            reach += (math.hypot(img.width, img.height) - min(img.size)) / 2
    pad = math.ceil(max(reach, max_join)) + 3
    canvas = Image.new("RGBA", (img.width + 2 * pad, img.height + 2 * pad), (0, 0, 0, 0))
    canvas.alpha_composite(img, (pad, pad))
    arr = np.asarray(canvas).astype(np.float32)
    art = arr[:, :, 3] >= ALPHA_CUTOFF
    # Specks of a few pixels (stray noise) shouldn't drag the outline around.
    lab, n = ndimage.label(art)
    if n > 1:
        sizes = ndimage.sum(art, lab, range(1, n + 1))
        art &= np.isin(lab, 1 + np.nonzero(sizes >= (0.5 * px_per_mm) ** 2)[0])

    if border:
        g = border_field(art, border, px_per_mm, opts.join * px_per_mm, max_join)
        # White out to the line, then the line itself (antialiased both edges).
        cover = np.clip(line_px + 0.5 - g, 0, 1)
        line = np.clip(g + 0.5, 0, 1) * cover
        rgb = np.array(opts.line_color, dtype=np.float32)
        under = np.empty_like(arr)
        under[:, :, :3] = 255 * (1 - line[..., None]) + rgb * line[..., None]
        under[:, :, 3] = 255 * cover
        a = arr[:, :, 3:4] / 255
        out = np.empty_like(arr)
        out[:, :, :3] = arr[:, :, :3] * a + under[:, :, :3] * (1 - a)
        out[:, :, 3] = np.maximum(arr[:, :, 3], under[:, :, 3])
        canvas = Image.fromarray(out.round().astype(np.uint8), "RGBA")
        shape = cover > 0.02
    else:
        # No outline: pack by the art itself, nearby pieces joined.
        shape = ndimage.binary_fill_holes(close(art, opts.join * px_per_mm)) | art
    ys, xs = np.nonzero(shape)
    box = (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1)
    return Sticker(spec.name, canvas.crop(box), shape[box[1] : box[3], box[0] : box[2]])


# ---------------------------------------------------------------- nesting
#
# Raster nesting on a grid of `--grid` mm cells. Each page keeps an occupancy
# map: margins plus every placed sticker's footprint grown by the gap. A
# candidate (sticker, angle, position) is legal when its footprint hits no
# occupied cell; all legal positions for one angle come from a single FFT
# cross-correlation. Each sticker takes the legal spot that sits furthest
# toward the strategy's gravity (up, or left).
#
# Greedy placement is short-sighted: with free angles, repeated stickers
# interlock but drift, and the last row comes up a few mm short. So the whole
# layout is run under several strategies in parallel (all angles, opposite
# pairs like 0/180, a single fixed angle; filling by rows or by columns) and
# the one that fits the most wins. Restricted angle sets often yield the
# regular lattice that free rotation misses.

import multiprocessing
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

from scipy import fft as sfft


@dataclass
class Variant:
    angle: float  # degrees, counter-clockwise (PIL convention)
    cells: np.ndarray  # footprint on the grid
    halo: np.ndarray  # footprint grown by the gap (reserved once placed)
    pad: int  # halo is `pad` cells bigger than cells on every side
    ox: int  # grid cells trimmed off the rotated image's left/top
    oy: int


class Page:
    def __init__(self, grid_shape, margin_cells, fshape):
        self.occ = np.zeros(grid_shape, dtype=np.float32)
        m = margin_cells
        self.occ[:m, :] = 1
        self.occ[-m:, :] = 1
        self.occ[:, :m] = 1
        self.occ[:, -m:] = 1
        self.fshape = fshape
        self._f = None
        self.items = []  # (sticker index, angle, image x mm, image y mm)
        self.bottom = 0  # lowest occupied row, for ranking layouts

    def spectrum(self):
        if self._f is None:
            self._f = sfft.rfft2(self.occ, self.fshape)
        return self._f

    def mark(self, v: Variant, y: int, x: int):
        y0, x0 = y - v.pad, x - v.pad
        H, W = self.occ.shape
        ys0, xs0, ys1, xs1 = (
            max(0, y0),
            max(0, x0),
            min(H, y0 + v.halo.shape[0]),
            min(W, x0 + v.halo.shape[1]),
        )
        sub = v.halo[ys0 - y0 : ys1 - y0, xs0 - x0 : xs1 - x0]
        self.occ[ys0:ys1, xs0:xs1] = np.maximum(self.occ[ys0:ys1, xs0:xs1], sub)
        self.bottom = max(self.bottom, y + v.cells.shape[0])
        self._f = None


def disk(r: int) -> np.ndarray:
    y, x = np.ogrid[-r : r + 1, -r : r + 1]
    return x * x + y * y <= r * r


def grow(cells: np.ndarray, r: int) -> np.ndarray:
    """Binary dilation by a disk of radius r, output padded by r on every side."""
    return ndimage.binary_dilation(np.pad(cells, r), disk(r)) if r else cells.copy()


def mask_to_grid(mask: Image.Image, px_per_cell: float) -> np.ndarray:
    """Conservative downsample: a cell is taken if any pixel in it is."""
    w, h = math.ceil(mask.width / px_per_cell), math.ceil(mask.height / px_per_cell)
    padded = Image.new("L", (round(w * px_per_cell), round(h * px_per_cell)), 0)
    padded.paste(mask, (0, 0))
    return np.asarray(padded.resize((w, h), Image.BOX)) > 0


def build_variants(st: Sticker, angles, px_per_cell, gap) -> dict:
    """angle -> Variant for every angle (computed once, shared by all strategies)."""
    mask = Image.fromarray(st.shape.astype(np.uint8) * 255, "L")
    out = {}
    for a in angles:
        m = mask.rotate(a, resample=Image.BILINEAR, expand=True) if a else mask
        cells = mask_to_grid(m, px_per_cell)
        ys, xs = np.nonzero(cells)
        cells = cells[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
        out[a] = Variant(a, cells, grow(cells, gap), gap, int(xs.min()), int(ys.min()))
    return out


class TooBig(Exception):
    """Sticker (by index) doesn't fit on an empty page."""


class Nester:
    def __init__(self, ctx, angles, gravity):
        self.ctx = ctx
        self.angles = angles
        self.gravity = gravity
        self.pages: list[Page] = []
        self._kernels = {}
        self._uniq = {}
        self._spots = {}  # (page, sticker, angle) -> (score, y, x), or None: doesn't fit

    def variants(self, i):
        """Variants of sticker i at this strategy's angles, minus duplicate footprints."""
        if i not in self._uniq:
            seen, out = set(), []
            for a in self.angles:
                v = self.ctx["variants"][i][a]
                key = (v.cells.shape, v.cells.tobytes())
                if key not in seen:
                    seen.add(key)
                    out.append(v)
            self._uniq[i] = out
        return self._uniq[i]

    def kernel(self, i, v: Variant):
        k = (i, v.angle)
        if k not in self._kernels:
            self._kernels[k] = sfft.rfft2(
                v.cells[::-1, ::-1].astype(np.float32), self.ctx["fshape"]
            )
        return self._kernels[k]

    # A page only ever gets fuller, so a spot found earlier stays the best one
    # while it is still free, its score is otherwise an upper bound, and "doesn't
    # fit" stays true. That saves most of the correlations.

    def search(self, page: Page, i, v: Variant):
        """Correlate to find v's best legal (score, y, x) on `page`, and remember it."""
        H, W = page.occ.shape
        h, w = v.cells.shape
        spot = None
        if h <= H and w <= W:
            # 'valid' region of the full correlation starts at (h-1, w-1).
            corr = sfft.irfft2(page.spectrum() * self.kernel(i, v), self.ctx["fshape"])
            ys, xs = np.nonzero(corr[h - 1 : H, w - 1 : W] < 0.5)
            if len(ys):
                if self.gravity == "up":
                    score = -(ys + h) / H - 0.25 * (xs + w) / W
                else:
                    score = -(xs + w) / W - 0.25 * (ys + h) / H
                j = score.argmax()
                spot = (score[j], int(ys[j]), int(xs[j]))
        self._spots[page, i, v.angle] = spot
        return spot

    @staticmethod
    def is_free(page: Page, v: Variant, spot) -> bool:
        _, y, x = spot
        h, w = v.cells.shape
        return not page.occ[y : y + h, x : x + w][v.cells].any()

    def spot(self, page: Page, i, v: Variant):
        """v's current best (score, y, x) on `page`, or None."""
        known = self._spots.get((page, i, v.angle), False)
        if known is None or (known and self.is_free(page, v, known)):
            return known
        return self.search(page, i, v)

    def best_spot(self, page: Page, i):
        """(score, variant, y, x) of the best legal spot on `page`, or None."""
        best = None
        for v in self.variants(i):
            s = self.spot(page, i, v)
            if s and (best is None or s[0] > best[0]):
                best = (s[0], v, s[1], s[2])
        return best

    def commit(self, page: Page, i, spot):
        _, v, y, x = spot
        page.mark(v, y, x)
        c = self.ctx["cell_mm"]
        page.items.append((i, v.angle, (x - v.ox) * c, (y - v.oy) * c))

    def place(self, i):
        for pg in self.pages:
            spot = self.best_spot(pg, i)
            if spot:
                return self.commit(pg, i, spot)
        self.pages.append(Page(self.ctx["grid"], self.ctx["margin"], self.ctx["fshape"]))
        spot = self.best_spot(self.pages[-1], i)
        if not spot:
            raise TooBig(i)
        self.commit(self.pages[-1], i, spot)

    def fill(self, counts):
        """Top up the last page with extra copies, shared out evenly.

        The next copy goes to the design that has had the fewest extras for the
        number asked for; among equals the biggest goes first, while there is
        still room for it, at its best spot. A design that no longer fits drops
        out and the others carry on into the gaps.

        Candidates wait in a queue in that order. A candidate can only move back
        (more copies, a worse spot), so only the one at the front ever needs to
        be brought up to date.
        """
        pg = self.pages[-1]
        requested, area = self.ctx["requested"], self.ctx["area"]
        queue = []

        def push(i, k, v, spot):
            # (i, k) breaks ties: earliest design, then earliest angle.
            share = counts[i] / requested[i]
            heapq.heappush(queue, (share, -area[i], -spot[0], i, k, counts[i], v))

        for i in range(len(self.ctx["variants"])):
            for k, v in enumerate(self.variants(i)):
                known = self._spots.get((pg, i, v.angle), False)
                if known is False:
                    known = self.search(pg, i, v)
                if known:
                    push(i, k, v, known)
        while queue:
            *_, i, k, count, v = heapq.heappop(queue)
            spot = self._spots[pg, i, v.angle]
            if not self.is_free(pg, v, spot):
                spot = self.search(pg, i, v)
                if spot:
                    push(i, k, v, spot)
            elif count != counts[i]:
                push(i, k, v, spot)
            else:
                self.commit(pg, i, (spot[0], v, spot[1], spot[2]))
                counts[i] += 1
                push(i, k, v, spot)  # taken now, but still an upper bound


_CTX = None  # set before forking workers, so they inherit it without pickling


def run_strategy(strategy):
    angles, gravity, label = strategy
    ctx = _CTX
    n = Nester(ctx, angles, gravity)
    try:
        for i in ctx["order"]:
            n.place(i)
    except TooBig as e:
        return None, label, e.args[0]
    if ctx["fill"]:
        counts = dict.fromkeys(range(len(ctx["variants"])), 0)
        n.fill(counts)
        # Leftover gaps rarely suit the strategy's angles: top up at any angle.
        if n.angles != ctx["all_angles"]:
            n.angles, n._uniq = ctx["all_angles"], {}
            n.fill(counts)
    placed = Counter(item[0] for p in n.pages for item in p.items)
    # Fewest pages, then the most paper used, where each further copy of a design
    # is worth less than the one before: so not "whoever repeats the smallest most".
    # (Without fill every layout places the same copies and this ties.)
    worth = sum(ctx["area"][i] * math.sqrt(c / ctx["requested"][i]) for i, c in placed.items())
    key = (len(n.pages), -worth, n.pages[-1].bottom)
    return key, label, [p.items for p in n.pages]


def nest(stickers, opts: Options):
    """stickers: list of (Sticker, count). Returns pages of (Sticker, angle, x_mm, y_mm)."""
    global _CTX
    cell = opts.grid
    px_per_cell = cell * opts.dpi / 25.4
    grid = (math.ceil(A4_MM[1] / cell), math.ceil(A4_MM[0] / cell))
    gap = max(1, math.ceil(opts.gap / cell))
    step = opts.angle_step if opts.rotate else 360
    all_angles = [float(a) for a in np.arange(0, 360, step)]
    strategies = [
        (all_angles, g, f"every {step:g}°, by {'rows' if g == 'up' else 'columns'}")
        for g in ("up", "left")
    ]
    if opts.rotate:
        for base in (0.0, 90.0):
            for g in ("up", "left"):
                by = "rows" if g == "up" else "columns"
                strategies.append(([base, base + 180], g, f"{base:g}/{base + 180:g}°, by {by}"))
                strategies.append(([base], g, f"{base:g}° only, by {by}"))
    needed = sorted({a for s in strategies for a in s[0]})

    uniq = [st for st, _ in stickers]
    # FFT size: page + the largest sticker at any angle (its diagonal), so the
    # circular correlation never wraps into the part we read.
    k = max(math.ceil(math.hypot(*s.shape.shape) / px_per_cell) + 2 for s in uniq)
    order = [i for i, (st, n) in enumerate(stickers) for _ in range(n)]
    order.sort(key=lambda i: -uniq[i].shape.sum())
    _CTX = dict(
        variants=[build_variants(s, needed, px_per_cell, gap) for s in uniq],
        fshape=(sfft.next_fast_len(grid[0] + k), sfft.next_fast_len(grid[1] + k, real=True)),
        grid=grid,
        margin=math.ceil(opts.margin / cell),
        cell_mm=cell,
        order=order,
        requested=[n for _, n in stickers],
        area=[int(s.shape.sum()) for s in uniq],
        fill=opts.fill,
        all_angles=all_angles,
    )
    log(f"nesting: trying {len(strategies)} layouts ...")
    workers = max(1, min(len(strategies), os.cpu_count() or 1, opts.workers))
    with ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("fork")) as ex:
        results = list(ex.map(run_strategy, strategies))
    good = [r for r in results if r[0] is not None]
    if not good:
        raise LayoutError(f"{uniq[results[0][2]].name} is too big for A4 with these margins")
    for key, label, pages in sorted(good, key=lambda r: r[0]):
        log(f"  {sum(map(len, pages)):3d} stickers on {key[0]} page(s)  {label}")
    key, label, pages = min(good, key=lambda r: r[0])
    log(f"  -> using: {label}")
    return [[(uniq[i], a, x, y) for i, a, x, y in items] for items in pages]


# ---------------------------------------------------------------- render


def render(pages, opts: Options, out: Path):
    px_per_mm = opts.dpi / 25.4
    W, H = round(A4_MM[0] * px_per_mm), round(A4_MM[1] * px_per_mm)
    sheets, backs, rotated = [], [], {}
    for pg in pages:
        sheet = Image.new("RGBA", (W, H), (255, 255, 255, 255))
        for st, angle, x_mm, y_mm in pg:
            key = (id(st), angle)
            if key not in rotated:
                rotated[key] = (
                    st.image.rotate(angle, resample=Image.BICUBIC, expand=True)
                    if angle
                    else st.image
                )
            x, y = round(x_mm * px_per_mm), round(y_mm * px_per_mm)
            sheet.alpha_composite(rotated[key], (x, y)) if x >= 0 and y >= 0 else paste_clipped(
                sheet, rotated[key], x, y
            )
        sheets.append(sheet.convert("RGB"))
        if opts.backprint:
            back, placed, skipped = backprint.render_back(pg, opts, (W, H))
            backs.append(back)
            log(
                f"back print: {placed} QR codes"
                + (f", {skipped} stickers too small" if skipped else "")
            )
    out.parent.mkdir(parents=True, exist_ok=True)
    pngs, pdf_pages = [], []
    for i, s in enumerate(sheets, 1):
        p = out.with_name(f"{out.stem}-p{i}.png")
        s.save(p, dpi=(opts.dpi, opts.dpi))
        pngs.append(p)
        pdf_pages.append(p)
        if backs:  # front, back, front, back: the order a duplex printer takes
            pb = out.with_name(f"{out.stem}-p{i}-back.png")
            backs[i - 1].save(pb, dpi=(opts.dpi, opts.dpi))
            pdf_pages.append(pb)
    # img2pdf embeds the PNGs losslessly (Pillow's PDF writer re-encodes as JPEG)
    # on pages of exactly A4, whatever the dpi.
    a4 = img2pdf.get_layout_fun(
        (img2pdf.mm_to_pt(A4_MM[0]), img2pdf.mm_to_pt(A4_MM[1])), fit=img2pdf.FitMode.into
    )
    out.write_bytes(img2pdf.convert([str(p) for p in pdf_pages], layout_fun=a4))
    return pngs


def paste_clipped(sheet, im, x, y):
    # Only transparent padding can stick out past the page edge.
    im = im.crop((max(0, -x), max(0, -y), im.width, im.height))
    sheet.alpha_composite(im, (max(0, x), max(0, y)))


def build(specs: list[Spec], opts: Options, out: Path):
    """Prepare, nest and render. Returns (pages, pngs)."""
    for sp in specs:
        bits = ", ".join(
            filter(
                None,
                [
                    describe_fx(sp.fx) if sp.fx else "",
                    describe_border(clean_border(sp.border, opts)) if sp.border else "",
                ],
            )
        )
        log(f"{sp.name}: {sp.size_mm:g} mm x{sp.count}" + (f"  [{bits}]" if bits else ""))
    # Threads, joined before nest() forks. numpy, scipy and Pillow mostly let go
    # of the GIL, so this about halves the time.
    with ThreadPoolExecutor(max(1, min(os.cpu_count() or 1, opts.workers))) as ex:
        stickers = list(
            ex.map(
                lambda sp: (replace(prepare(sp, opts), sticker_id=sp.sticker_id), sp.count), specs
            )
        )
    pages = nest(stickers, opts)
    pngs = render(pages, opts, out)
    log(f"wrote {len(pages)} page{'s' * (len(pages) > 1)}")
    return pages, pngs
