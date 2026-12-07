"""Build sticker_homes/static/generators/openpeeps.json from a react-peeps checkout.

    git clone https://github.com/CeamKrier/react-peeps /tmp/rp
    uv run python scripts/build_openpeeps.py /tmp/rp

The Open Peeps art (Pablo Stanley, https://www.openpeeps.com/) is CC0. react-peeps
(MIT) ships it as TSX components; this flattens each bust-pose part into a plain
SVG fragment with {{FILL}} / {{STROKE}} placeholders. The same JSON is read by
the browser (live preview) and by sticker_homes/generators.py (the saved PNG).
Part boxes are measured by rendering each part with resvg, so thumbnails frame
sensibly.
"""

from __future__ import annotations

import io
import json
import re
import sys
from pathlib import Path

import resvg_py
from PIL import Image

OUT = Path(__file__).resolve().parent.parent / "sticker_homes/static/generators/openpeeps.json"
FULL = (850, 1200)  # react-peeps' canvas (it also holds sitting and standing poses)
# key, label, source dir, group transform (from react-peeps' head/index.tsx), colourable
LAYERS = [
    ("body", "Outfit", "pose/bust", ""),
    ("hair", "Hair", "hair", "translate(225 0)"),
    ("face", "Face", "face", "translate(384 186)"),
    ("facial_hair", "Facial hair", "facialHair", "translate(348 338)"),
    ("accessory", "Accessory", "accessories", "translate(272 241)"),
]
PAD = 24


def words(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)


def convert(tsx: str) -> str | None:
    m = re.search(r"return \(\s*(<g.*</g>)\s*\);", tsx, re.S)
    if not m:
        return None  # the "None" parts return an empty fragment
    s = m.group(1)
    s = re.sub(r"\{\s*backgroundColor \|\| '#FFFFFF'\s*\}", '"{{FILL}}"', s)
    s = re.sub(r"\{\s*strokeColor \|\| '#000000'\s*\}", '"{{STROKE}}"', s)
    s = s.replace("'", '"').replace("fillRule", "fill-rule").replace("clipRule", "clip-rule")
    assert "{" not in s.replace("{{FILL}}", "").replace("{{STROKE}}", ""), s[:200]
    return re.sub(r"\s+", " ", s).replace("> <", "><").replace(" />", "/>")


MARGIN = 600  # measure on a canvas this much bigger on every side: some parts overflow it


def measure(frag: str, transform: str) -> list[int]:
    """Bounding box [x, y, w, h] of a part in canvas coordinates (not clipped to the canvas)."""
    w, h = FULL[0] + 2 * MARGIN, FULL[1] + 2 * MARGIN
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


def union(boxes: list[list[int]]) -> list[int]:
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes)
    y1 = max(b[1] + b[3] for b in boxes)
    return [x0, y0, x1 - x0, y1 - y0]


def clip(b: list[int]) -> list[int]:
    """Clip a box to the canvas: the framing most parts fit in, used as the default."""
    x0, y0 = max(b[0], 0), max(b[1], 0)
    x1, y1 = min(b[0] + b[2], FULL[0]), min(b[1] + b[3], FULL[1])
    return [x0, y0, x1 - x0, y1 - y0]


def main(root: Path) -> None:
    src = root / "src/peeps"
    layers, all_boxes = [], []
    for key, label, d, transform in LAYERS:
        options = []
        for f in sorted((src / d).glob("*.tsx")):
            if f.stem in ("index", "z_options"):
                continue
            frag = convert(f.read_text())
            if frag is None:
                continue
            box = measure(frag, transform)
            all_boxes.append(box)
            options.append({"id": f.stem, "label": words(f.stem), "svg": frag, "box": box})
        layers.append(
            {
                "key": key,
                "label": label,
                "transform": transform,
                "fill": any("{{FILL}}" in o["svg"] for o in options),
                "box": union([clip(o["box"]) for o in options]),
                "options": options,
            }
        )
        print(f"{key}: {len(options)} parts, fill={layers[-1]['fill']}")
    x, y, w, h = union([clip(b) for b in all_boxes])
    data = {
        "id": "openpeeps",
        "name": "Open Peeps",
        "blurb": (
            "Mix and match hand-drawn people: outfit, hair, face, facial hair and accessories."
        ),
        "credit": "Open Peeps by Pablo Stanley",
        "source": "https://www.openpeeps.com/",
        "license": "cc0",
        "tags": "people peep character",
        # default framing; parts that overflow it widen it (see compose in generate.js)
        "view": [x - PAD, y - PAD, w + 2 * PAD, h + 2 * PAD],
        "layers": layers,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, separators=(",", ":")))
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB), view {data['view']}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
