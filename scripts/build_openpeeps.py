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

import re
import sys
from pathlib import Path

import genlib

FULL = (850, 1200)  # react-peeps' canvas (it also holds sitting and standing poses)
# key, label, source dir, group transform (from react-peeps' head/index.tsx), extra settings
#
# Open Peeps has a single "paper" colour. The outfit's paper is its fabric *and* the
# neck and hands, and the hair's paper is the face (and grey hair or a hat), so both
# layers must share one colour or the face and neck come out different colours.
LAYERS = [
    ("body", "Outfit", "pose/bust", "", {"fill_label": "Skin and outfit"}),
    ("hair", "Hair", "hair", "translate(225 0)", {"color_from": "body"}),
    ("face", "Face", "face", "translate(384 186)", {}),
    ("facial_hair", "Facial hair", "facialHair", "translate(348 338)", {"chance": 0.4}),
    ("accessory", "Accessory", "accessories", "translate(272 241)", {"chance": 0.4}),
]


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


def main(root: Path) -> None:
    src = root / "src/peeps"
    layers, all_boxes = [], []
    for key, label, d, transform, extra in LAYERS:
        options = []
        for f in sorted((src / d).glob("*.tsx")):
            if f.stem in ("index", "z_options"):
                continue
            frag = convert(f.read_text())
            if frag is None:
                continue
            box = genlib.measure(frag, transform, FULL)
            all_boxes.append(box)
            options.append({"id": f.stem, "label": words(f.stem), "svg": frag, "box": box})
        layers.append(
            {
                "key": key,
                "label": label,
                "transform": transform,
                "chance": 1,
                # a layer that borrows another's colour has no colour picker of its own
                "fill": "color_from" not in extra and any("{{FILL}}" in o["svg"] for o in options),
                "box": genlib.union([genlib.clip(o["box"], FULL) for o in options]),
                "options": options,
                **extra,
            }
        )
        print(f"{key}: {len(options)} parts, fill={layers[-1]['fill']}")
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
        # default framing; parts that overflow it widen it (see compose in build.js)
        "view": genlib.default_view(all_boxes, FULL),
        "layers": layers,
    }
    genlib.write(data)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
