"""Combination generators: sticker art assembled from interchangeable parts.

A generator is a JSON file in static/generators/ (built by scripts/). The same
file drives the in-browser preview (static/build.js) and the PNG saved here,
so keep `compose_svg` in step with `compose` in build.js.

The client only ever sends *choices* (part ids and colours). The server checks
them against the registry and renders the SVG itself, so no user-supplied
markup or image bytes get anywhere near the rasteriser.
"""

from __future__ import annotations

import io
import json
import re
import threading
from functools import cache
from pathlib import Path

import numpy as np
import resvg_py
from PIL import Image, ImageFilter
from PIL.PngImagePlugin import PngInfo

DIR = Path(__file__).parent / "static" / "generators"
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
LICENSE_URLS = {
    "cc0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "cc-by": "https://creativecommons.org/licenses/by/4.0/",
}
RENDER_WIDTH = 1600  # px across the full view; the result is trimmed afterwards
_slots = threading.BoundedSemaphore(2)


class GeneratorError(ValueError):
    """A user-facing problem with a selection."""


@cache
def get(gen_id: str) -> dict | None:
    if not re.fullmatch(r"[a-z0-9-]{1,32}", gen_id or ""):
        return None
    path = DIR / f"{gen_id}.json"
    if not path.is_file():
        return None
    gen = json.loads(path.read_text())
    for layer in gen["layers"]:
        layer["by_id"] = {o["id"]: o for o in layer["options"]}
    return gen


def available() -> list[dict]:
    """Summaries of every installed generator, for the Build page."""
    out = []
    for p in sorted(DIR.glob("*.json")):
        if g := get(p.stem):
            out.append({k: g[k] for k in ("id", "name", "blurb", "credit", "license")})
    return out


def clean_selection(gen: dict, data: object) -> dict:
    """Validate `{parts, colors, stroke, mirror}` from a client against the registry."""
    if not isinstance(data, dict):
        raise GeneratorError("Nothing to build.")
    parts_in = data.get("parts") if isinstance(data.get("parts"), dict) else {}
    colors_in = data.get("colors") if isinstance(data.get("colors"), dict) else {}
    parts: dict[str, str | None] = {}
    colors: dict[str, str] = {}
    for layer in gen["layers"]:
        key = layer["key"]
        choice = parts_in.get(key)
        if choice in (None, ""):
            parts[key] = layer["options"][0]["id"] if layer.get("required") else None
        elif isinstance(choice, str) and choice in layer["by_id"]:
            parts[key] = choice
        else:
            raise GeneratorError(f"Unknown {layer['label'].lower()} option.")
        if layer["fill"]:
            colors[key] = _color(colors_in.get(key), layer.get("default", "#FFFFFF"))
    if not any(parts_in.get(layer["key"]) for layer in gen["layers"]):
        raise GeneratorError("Pick at least one part.")
    return {
        "parts": parts,
        "colors": colors,
        "stroke": _color(data.get("stroke"), "#000000"),
        "mirror": data.get("mirror") is True,
    }


def _color(value: object, default: str) -> str:
    if value in (None, ""):
        return default
    if not isinstance(value, str) or not COLOR_RE.match(value):
        raise GeneratorError("Colours must look like #aabbcc.")
    return value.upper()


VIEW_PAD = 24


def view_for(gen: dict, sel: dict) -> list[int]:
    """The default view, widened to hold every chosen part (a few poses overflow it)."""
    x0, y0, w, h = gen["view"]
    x1, y1 = x0 + w, y0 + h
    for layer in gen["layers"]:
        if "into" in layer:
            continue
        if pid := sel["parts"].get(layer["key"]):
            bx, by, bw, bh = layer["by_id"][pid]["box"]
            x0, y0 = min(x0, bx - VIEW_PAD), min(y0, by - VIEW_PAD)
            x1, y1 = max(x1, bx + bw + VIEW_PAD), max(y1, by + bh + VIEW_PAD)
    return [x0, y0, x1 - x0, y1 - y0]


def _fragment(layer: dict, sel: dict) -> str:
    """The chosen part of one layer, coloured; "" when the layer is off."""
    pid = sel["parts"].get(layer["key"])
    if not pid:
        return ""
    return paint(layer["by_id"][pid]["svg"], layer, sel)


def paint(frag: str, layer: dict, sel: dict, uid: str = "") -> str:
    """Fill in a part's colours (keep in step with paint in build.js).

    {{FILL}} is paper (the layer's colour, or the one it borrows with color_from),
    {{INK}} the part's own colour on its ink (or the one it borrows with ink_from),
    {{STROKE}} the line colour shared by the whole sticker. {{UID}} names the part's
    clip path; it only has to be unique within one picture.
    """
    key = layer["key"]
    colours = sel["colors"]
    paper = colours.get(layer.get("color_from", key), "#FFFFFF")
    ink = colours.get(layer.get("ink_from", key), sel["stroke"])
    frag = frag.replace("{{FILL}}", paper).replace("{{INK}}", ink)
    return frag.replace("{{STROKE}}", sel["stroke"]).replace("{{UID}}", uid or f"clip-{key}")


def fit_print(frag: str, box: list[int], slot: list[int] | None) -> str:
    """Shrink a print into the strip of shirt an open jacket leaves (keep in step with fitPrint).

    The print keeps its own height on the shirt and is centred across the strip.
    """
    if not slot:
        return frag
    bx, by, bw, bh = box
    sx, sy, sw, sh = slot
    k = min(1, sw / bw, sh / bh)
    cx = sx + sw / 2
    cy = min(max(by + bh / 2, sy + k * bh / 2), sy + sh - k * bh / 2)
    tx, ty = cx - k * (bx + bw / 2), cy - k * (by + bh / 2)
    return f'<g transform="translate({tx:.2f} {ty:.2f}) scale({k:.4f})">{frag}</g>'


def compose_svg(gen: dict, sel: dict, only: set[str] | None = None) -> str:
    """The sticker as SVG; `only` draws just those layers, in the same frame (for checks)."""
    x, y, w, h = view_for(gen, sel)
    slots = [layer for layer in gen["layers"] if "into" in layer]
    groups = []
    for layer in gen["layers"]:
        if "into" in layer or not (frag := _fragment(layer, sel)):
            continue
        if only is not None and layer["key"] not in only:
            continue
        host = layer["by_id"][sel["parts"][layer["key"]]]
        for slot in slots:
            if slot["into"] != layer["key"]:
                continue
            inner = _fragment(slot, sel) if only is None or slot["key"] in only else ""
            if inner:
                box = slot["by_id"][sel["parts"][slot["key"]]]["box"]
                inner = fit_print(inner, box, host.get("slot"))
            frag = frag.replace("{{" + slot["key"] + "}}", inner)
        t = layer["transform"]
        groups.append(f'<g transform="{t}">{frag}</g>' if t else frag)
    body = "".join(groups)
    if sel["mirror"]:
        body = f'<g transform="translate({2 * x + w} 0) scale(-1 1)">{body}</g>'
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x} {y} {w} {h}">{body}</svg>'


def render_png(gen: dict, sel: dict, title: str = "") -> bytes:
    """Rasterise a validated selection to a PNG that carries the generator's credit.

    The text chunks are the same ones storage.normalise reads on upload, so the
    sticker arrives with its name, credit, licence, source and tags filled in.
    """
    svg = compose_svg(gen, sel)
    with _slots:
        try:
            raw = resvg_py.svg_to_bytes(svg_string=svg, width=RENDER_WIDTH)
        except ValueError as exc:  # never expected: all inputs are validated
            raise GeneratorError("Couldn't draw that combination.") from exc
    info = PngInfo()
    info.add_text("Title", title or gen["name"])
    info.add_text("Author", gen["credit"])
    info.add_text("License", LICENSE_URLS[gen["license"]])
    info.add_text("Source", gen["source"])
    info.add_text("Keywords", gen["tags"])
    out = io.BytesIO()
    Image.open(io.BytesIO(bytes(raw))).save(out, "PNG", pnginfo=info)
    return out.getvalue()


def colour_users(gen: dict, key: str) -> set[str]:
    """The layers a colour paints: its own, and those that borrow it."""
    return {
        layer["key"]
        for layer in gen["layers"]
        if key in (layer["key"], layer.get("color_from"), layer.get("ink_from"))
    }


def colour_leaks(gen: dict, sel: dict, width: int = 400) -> dict[str, tuple[int, int]]:
    """Change each part colour in turn and see which pixels change.

    Returns {layer key: (pixels changed, pixels changed outside the parts that use
    that colour)}. A colour must only reach its own part (and parts that borrow it,
    such as eyebrows following the hair), so the second number should be 0.
    """

    def draw(s: dict, only: set[str] | None = None):
        png = resvg_py.svg_to_bytes(svg_string=compose_svg(gen, s, only), width=width)
        return np.asarray(Image.open(io.BytesIO(bytes(png))).convert("RGBA"), dtype=np.int16)

    base = draw(sel)
    out = {}
    for layer in gen["layers"]:
        key = layer["key"]
        users = colour_users(gen, key)
        if not layer["fill"] or not any(sel["parts"].get(k) for k in users):
            continue
        new = "#FF00FF" if sel["colors"][key] != "#FF00FF" else "#00FF00"
        changed = (abs(draw(_with_colour(sel, key, new)) - base) > 2).any(axis=2)
        mine = draw(sel, users)[..., 3] > 0
        near = Image.fromarray(mine.astype("uint8") * 255).filter(ImageFilter.MaxFilter(5))
        outside = changed & ~(np.asarray(near) > 0)
        out[key] = (int(changed.sum()), int(outside.sum()))
    return out


def _with_colour(sel: dict, key: str, colour: str) -> dict:
    return {**sel, "colors": {**sel["colors"], key: colour}}
