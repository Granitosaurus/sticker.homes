"""Build sticker_homes/static/generators/notionists.json from @dicebear/styles.

    mkdir -p /tmp/dicebear && cd /tmp/dicebear
    curl -sL https://registry.npmjs.org/@dicebear/styles/-/styles-11.2.0.tgz | tar xz
    uv run python scripts/build_notionists.py /tmp/dicebear/package/src/notionists.json

Notionists by Zoish (https://heyzoish.gumroad.com/l/notionists) is CC0. DiceBear
describes it as an element tree with two named colours: "ink" becomes {{STROKE}}
and "paper" {{FILL}}. Hair, beards, glasses and eyebrows are drawn in ink, so on
those layers ink becomes {{INK}}, the part's own colour (eyebrows follow the hair),
and their paper stays white; otherwise the only way to recolour them would be the
line colour, which recolours every line in the sticker.

Some outfits hold a printed graphic. It's its own layer ("into": "clothes"),
substituted for the {{graphic}} placeholder inside the chosen outfit. DiceBear
draws prints white and inverts them onto the shirt with mix-blend-mode, which
turns them a clashing colour on a coloured outfit. Instead each print is drawn in
`currentColor`, and each outfit sets that to whichever of its two colours
contrasts with the shirt under the print. Outfits with an open jacket only show a
narrow strip of shirt, so they also record that strip ("slot") and the print is
shrunk to fit it (see compose_svg in generators.py).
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
    ("hair", "hair", "Hair", {"required": True, "ink": True, "default": "#000000"}),
    ("mouth", "mouth", "Mouth", {}),
    ("beard", "beard", "Beard", {"chance": 0.2, "ink": True, "default": "#000000"}),
    ("nose", "nose", "Nose", {}),
    ("eyes", "eyes", "Eyes", {}),
    ("glasses", "glasses", "Glasses", {"chance": 0.25, "ink": True, "default": "#000000"}),
    ("eyebrows", "eyebrows", "Eyebrows", {"ink_from": "hair"}),
    ("gesture", "gesture", "Gesture", {"chance": 0.15, "color_from": "head"}),
]
# layers whose "paper" areas the user can colour; elsewhere it stays white
COLOURABLE = {"head", "clothes"}
COLOURS = {"ink": "{{STROKE}}", "paper": "{{FILL}}"}
# the site's CSP forbids style attributes; neither of these needs translating
STYLES = {"mix-blend-mode:difference", "mask-type:alpha"}
PRINT_AT = (424, 306)  # where every outfit places its print (DiceBear's translate)
SLOT_MARGIN = 6  # keep a fitted print this far inside the visible shirt


def label(variant: str) -> str:
    if m := re.fullmatch(r"variant(\d+)", variant):
        return str(int(m[1]))
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", variant).title()


def to_svg(el: dict, colours: dict = COLOURS) -> str:
    if el["type"] == "component":
        assert el["name"] == "clothesGraphic", el["name"]
        return "{{graphic}}"
    attrs = []
    for k, v in el.get("attributes", {}).items():
        if k == "style":
            # masks here are plain white shapes, where alpha and luminance masking
            # agree; the blend mode is replaced by picking the print colour (above)
            assert v in STYLES, v
            continue
        if isinstance(v, dict):
            assert v["type"] == "color"
            v = colours[v["name"]]
        attrs.append(f"{k}={quoteattr(v)}")
    head = " ".join([el["name"], *attrs])
    inner = "".join(to_svg(c, colours) for c in el.get("children", []))
    return f"<{head}>{inner}</{el['name']}>" if inner else f"<{head}/>"


def print_frag(v: dict, root_fill: str) -> str:
    frag = "".join(to_svg(e, {"paper": "currentColor"}) for e in v["elements"])
    return f'<g fill="{root_fill}">{frag}</g>'


def place_print(host: str, art: tuple[int, int], content: list[int]) -> tuple[str, list | None]:
    """Which colour a print takes on this outfit, and the strip of shirt it must fit in.

    `content` is the union of the prints' drawn boxes, in print coordinates. Returns
    the outfit's svg with the print slot wrapped to set its colour, and the slot box
    in print coordinates when the outfit shows less shirt than the print is wide.
    """
    px, py = PRINT_AT
    plain = host.replace("{{graphic}}", "")
    probe = host.replace("{{graphic}}", f'<rect width="{art[0]}" height="{art[1]}" fill="#F0F"/>')
    window = (0, 0, px + art[0] + 50, py + art[1] + 50)
    base = genlib.render(plain, window).convert("RGB")
    seen = genlib.render(probe, window).convert("RGB")
    cx, cy = px + art[0] // 2, py + art[1] // 2
    shirt = base.getpixel((cx, cy))
    assert shirt in ((255, 255, 255), (0, 0, 0)), shirt
    colour = "{{STROKE}}" if shirt == (255, 255, 255) else "{{FILL}}"
    wrapped = host.replace("{{graphic}}", f'<g color="{colour}">{{{{graphic}}}}</g>')

    def shows(x: int, y: int) -> bool:  # the print is visible here, over plain shirt
        return seen.getpixel((x, y)) == (255, 0, 255) and base.getpixel((x, y)) == shirt

    left, right = px, px + art[0]
    for y in range(py + content[1], py + content[1] + content[3]):
        assert shows(cx, y), "the print's centre isn't on the shirt"
        x0 = x1 = cx
        while x0 > px and shows(x0 - 1, y):
            x0 -= 1
        while x1 < px + art[0] - 1 and shows(x1 + 1, y):
            x1 += 1
        left, right = max(left, x0), min(right, x1 + 1)
    if left <= px + content[0] and right >= px + content[0] + content[2]:
        return wrapped, None  # the prints already fit
    m = SLOT_MARGIN
    return wrapped, [left - px + m, content[1], right - left - 2 * m, content[3]]


def main(source: Path) -> None:
    src = json.loads(source.read_text())
    assert src["meta"]["license"]["name"] == "CC0 1.0"
    canvas = (src["canvas"]["width"], src["canvas"]["height"])
    placed = {e["name"]: e["attributes"]["transform"] for e in src["canvas"]["elements"]}
    root_fill = src["attributes"]["fill"]
    layers, all_boxes = [], []
    prints = src["components"]["clothesGraphic"]
    art = (prints["width"], prints["height"])
    print_boxes = {
        k: genlib.measure(print_frag(v, root_fill), "", art) for k, v in prints["variants"].items()
    }
    print_area = genlib.union(list(print_boxes.values()))
    for key, component, name, extra in LAYERS:
        transform = placed.get(component, "")
        options = []
        for variant, v in src["components"][component]["variants"].items():
            if "into" in extra:
                frag = print_frag(v, root_fill)
            else:
                frag = "".join(to_svg(e) for e in v["elements"])
                frag = f'<g fill="{root_fill}">{frag}</g>'
            if key not in COLOURABLE and "color_from" not in extra:
                frag = frag.replace("{{FILL}}", "#FFFFFF")
            if extra.get("ink") or "ink_from" in extra:
                frag = frag.replace("{{STROKE}}", "{{INK}}")
            slot = None
            if "{{graphic}}" in frag:
                frag, slot = place_print(frag, art, print_area)
            option = {"id": variant, "label": label(variant), "svg": frag}
            if "into" not in extra:  # a slot layer has no position of its own
                option["box"] = genlib.measure(frag.replace("{{graphic}}", ""), transform, canvas)
                all_boxes.append(option["box"])
            else:  # where it's drawn, in its own coordinates; see place_print
                option["box"] = print_boxes[variant]
            if slot:
                option["slot"] = slot
            options.append(option)
        boxes = [o["box"] for o in options]
        if "into" not in extra:
            boxes = [genlib.clip(b, canvas) for b in boxes]
        layers.append(
            {
                "key": key,
                "label": name,
                "transform": transform,
                # whether it has a colour of its own (paper, or ink for "ink" layers)
                "fill": extra.get("ink", False)
                or (key in COLOURABLE and any("{{FILL}}" in o["svg"] for o in options)),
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
