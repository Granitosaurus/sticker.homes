"""Build sticker_homes/static/generators/notionists.json from @dicebear/styles.

    mkdir -p /tmp/dicebear && cd /tmp/dicebear
    curl -sL https://registry.npmjs.org/@dicebear/styles/-/styles-11.2.0.tgz | tar xz
    uv run python scripts/build_notionists.py /tmp/dicebear/package/src/notionists.json

Notionists by Zoish (https://heyzoish.gumroad.com/l/notionists) is CC0. DiceBear
describes it as an element tree with two named colours: "ink" becomes {{STROKE}}
and "paper" {{FILL}}.

Two things need translating:
- Some outfits hold a printed graphic. It's its own layer ("into": "clothes"),
  substituted for the {{graphic}} placeholder inside the chosen outfit.
- The site's CSP forbids style attributes, so mix-blend-mode becomes a class
  (assets/app.css in the browser, a <style> element in generators.py).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from xml.sax.saxutils import quoteattr

import genlib

# key, DiceBear component, label, extra layer settings; in draw order
LAYERS = [
    ("head", "head", "Head", {"required": True, "fill_label": "Skin"}),
    ("clothes", "clothes", "Outfit", {"required": True}),
    ("graphic", "clothesGraphic", "Print", {"into": "clothes", "chance": 0.5}),
    # required: the head shape has no outline on top, the hair provides it
    ("hair", "hair", "Hair", {"required": True}),
    ("mouth", "mouth", "Mouth", {}),
    ("beard", "beard", "Beard", {"chance": 0.2}),
    ("nose", "nose", "Nose", {}),
    ("eyes", "eyes", "Eyes", {}),
    ("glasses", "glasses", "Glasses", {"chance": 0.25}),
    ("eyebrows", "eyebrows", "Eyebrows", {}),
    ("gesture", "gesture", "Gesture", {"chance": 0.15, "color_from": "head"}),
]
# layers whose "paper" areas the user can colour; elsewhere it stays white
COLOURABLE = {"head", "clothes", "hair", "beard", "glasses"}
COLOURS = {"ink": "{{STROKE}}", "paper": "{{FILL}}"}
STYLES = {"mix-blend-mode:difference": "blend-difference", "mask-type:alpha": None}


def label(variant: str) -> str:
    if m := re.fullmatch(r"variant(\d+)", variant):
        return str(int(m[1]))
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", variant).title()


def hoist_blend(el: dict) -> dict:
    """Move a blend mode from inside a masked group onto the group itself.

    A mask isolates its group, so a blend mode inside it has nothing to blend
    with: prints came out white on white under the open jackets.
    """
    if "mask" not in el.get("attributes", {}) or el["name"] != "g":
        return el
    (child,) = el["children"]
    attrs = dict(child["attributes"])
    style = attrs.pop("style")
    return {
        **el,
        "attributes": {**el["attributes"], "style": style},
        "children": [{**child, "attributes": attrs}],
    }


def to_svg(el: dict) -> str:
    if el["type"] == "component":
        assert el["name"] == "clothesGraphic", el["name"]
        return "{{graphic}}"
    attrs = []
    for k, v in el.get("attributes", {}).items():
        if k == "style":
            # masks here are plain white shapes, where alpha and luminance masking agree
            if cls := STYLES[v]:
                attrs.append(f'class="{cls}"')
            continue
        if isinstance(v, dict):
            assert v["type"] == "color"
            v = COLOURS[v["name"]]
        attrs.append(f"{k}={quoteattr(v)}")
    head = " ".join([el["name"], *attrs])
    inner = "".join(to_svg(c) for c in el.get("children", []))
    return f"<{head}>{inner}</{el['name']}>" if inner else f"<{head}/>"


def main(source: Path) -> None:
    src = json.loads(source.read_text())
    assert src["meta"]["license"]["name"] == "CC0 1.0"
    canvas = (src["canvas"]["width"], src["canvas"]["height"])
    placed = {e["name"]: e["attributes"]["transform"] for e in src["canvas"]["elements"]}
    root_fill = src["attributes"]["fill"]
    layers, all_boxes = [], []
    for key, component, name, extra in LAYERS:
        transform = placed.get(component, "")
        options = []
        for variant, v in src["components"][component]["variants"].items():
            frag = "".join(to_svg(hoist_blend(e)) for e in v["elements"])
            frag = f'<g fill="{root_fill}">{frag}</g>'
            if key not in COLOURABLE and "color_from" not in extra:
                frag = frag.replace("{{FILL}}", "#FFFFFF")
            option = {"id": variant, "label": label(variant), "svg": frag}
            if "into" not in extra:  # a slot layer has no position of its own
                option["box"] = genlib.measure(frag.replace("{{graphic}}", ""), transform, canvas)
                all_boxes.append(option["box"])
            else:
                size = src["components"][component]
                option["box"] = [0, 0, size["width"], size["height"]]
            options.append(option)
        boxes = [o["box"] for o in options]
        if "into" not in extra:
            boxes = [genlib.clip(b, canvas) for b in boxes]
        layers.append(
            {
                "key": key,
                "label": name,
                "transform": transform,
                "fill": key in COLOURABLE and any("{{FILL}}" in o["svg"] for o in options),
                "chance": 1,
                "box": genlib.union(boxes),
                "options": options,
                **extra,
            }
        )
        print(f"{key}: {len(options)} parts, fill={layers[-1]['fill']}")
    genlib.write(
        {
            "id": "notionists",
            "name": "Notionists",
            "blurb": "Clean black-and-white portraits in the style of Notion avatars.",
            "credit": "Notionists by Zoish",
            "source": src["meta"]["source"]["url"],
            "license": "cc0",
            "tags": "people portrait avatar notionists",
            "view": genlib.default_view(all_boxes, canvas),
            "layers": layers,
        }
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
