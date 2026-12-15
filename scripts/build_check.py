"""Render a batch of built stickers, check them, and (optionally) ask Claude to review them.

    uv run python scripts/build_check.py                  # renders + automatic checks
    uv run --with anthropic python scripts/build_check.py --review   # + visual review

It renders, for each sticker set, a seeded sample of random combinations (the same
way the Randomise button picks them), every outfit with every print, and every
part of every layer on a plain base. Each picture goes through the same code as
a saved sticker (generators.render_png), so what you see is what users get.

Automatic checks, no network needed:
- crop: a part touches the edge of the picture, so something was cut off.
- print: a print is wider than the strip of shirt its outfit shows.
- colour: changing one part's colour changes pixels outside that part (a leak),
  or changes nothing although the chosen part is drawn in that colour.

With --review, contact sheets of the renders are sent to Claude, which lists the
visual bugs it sees (parts not lining up, gaps, odd colours, cut-off art). It
needs ANTHROPIC_API_KEY (or a signed-in `ant auth login` profile) and skips
cleanly without one. STICKER_REVIEW_MODEL picks the model.

Everything lands in --out (default build-check/): the PNGs, contact sheets, and
report.md. The exit status is 1 when an automatic check fails, so it can gate CI.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sticker_homes import generators  # noqa: E402

# same as PALETTE in static/build.js, so random picks look like the page's (parts
# coloured on their lines pick from the darker half, like INK_PALETTE there)
PALETTE = [
    "#FFFFFF", "#FFD6E0", "#FFE9A8", "#B8E8C0", "#BFE3FF", "#D8C8FF",
    "#FF7A59", "#F4C430", "#2F9E8F", "#3B6FD4", "#7B4BB5", "#8B5A2B", "#2B2B2B",
]  # fmt: skip
TILE = 400
SHEET_COLS, SHEET_ROWS = 4, 3
MODEL = os.environ.get("STICKER_REVIEW_MODEL", "claude-opus-5-5")


@dataclass
class Case:
    set_id: str
    name: str
    sel: dict
    problems: list[str] = field(default_factory=list)
    png: str = ""

    def parts(self) -> str:
        chosen = [f"{k}={v}" for k, v in self.sel["parts"].items() if v]
        return ", ".join(chosen) + (", mirrored" if self.sel["mirror"] else "")


def random_selection(gen: dict, rng: random.Random) -> dict:
    """What the Randomise button does (randomise in static/build.js)."""
    parts, colors = {}, {}
    for layer in gen["layers"]:
        on = rng.random() < layer.get("chance", 1)
        parts[layer["key"]] = rng.choice(layer["options"])["id"] if on else None
        if layer["fill"]:
            colors[layer["key"]] = rng.choice(PALETTE[6:] if layer.get("ink") else PALETTE)
    return {"parts": parts, "colors": colors, "mirror": rng.random() < 0.5}


def base_parts(gen: dict) -> dict:
    """The first option of every required layer: something to hang one part on."""
    return {
        layer["key"]: layer["options"][0]["id"] if layer.get("required") else None
        for layer in gen["layers"]
    }


def cases_for(set_id: str, count: int, seed: int, sweep: bool) -> list[Case]:
    gen = generators.get(set_id)
    rng = random.Random(f"{seed}-{set_id}")
    out = []
    for i in range(count):
        data = random_selection(gen, rng)
        out.append(Case(set_id, f"random-{i:02d}", generators.clean_selection(gen, data)))
    slots = [layer for layer in gen["layers"] if "into" in layer]
    for slot in slots:  # every print on every outfit that can hold one, on a colour
        host = gen["layers"][[la["key"] for la in gen["layers"]].index(slot["into"])]
        for h in host["options"]:
            if "{{" + slot["key"] + "}}" not in h["svg"]:
                continue
            for o in slot["options"]:
                parts = base_parts(gen) | {host["key"]: h["id"], slot["key"]: o["id"]}
                colors = {host["key"]: "#3B6FD4"} if host["fill"] else {}
                data = {"parts": parts, "colors": colors}
                sel = generators.clean_selection(gen, data)
                out.append(Case(set_id, f"print-{h['id']}-{o['id']}", sel))
    if sweep:  # every part of every layer, mirrored too, so nothing goes unseen
        for layer in gen["layers"]:
            if "into" in layer:
                continue
            for o in layer["options"]:
                parts = base_parts(gen) | {layer["key"]: o["id"]}
                for mirror in (False, True):
                    data = {"parts": parts, "mirror": mirror}
                    sel = generators.clean_selection(gen, data)
                    name = f"part-{layer['key']}-{o['id']}" + ("-mirrored" if mirror else "")
                    out.append(Case(set_id, name, sel))
    return out


def check(case: Case, im: Image.Image) -> None:
    gen = generators.get(case.set_id)
    box = im.getchannel("A").getbbox()
    if not box:
        case.problems.append("crop: the picture is empty")
    elif box[0] == 0 or box[1] == 0 or box[2] == im.width or box[3] == im.height:
        case.problems.append("crop: art touches the edge of the picture")
    for slot in (layer for layer in gen["layers"] if "into" in layer):
        pid, hid = case.sel["parts"].get(slot["key"]), case.sel["parts"].get(slot["into"])
        if not (pid and hid):
            continue
        host = next(la for la in gen["layers"] if la["key"] == slot["into"])["by_id"][hid]
        if not (strip := host.get("slot")):
            continue
        bx, by, bw, bh = slot["by_id"][pid]["box"]
        k = min(1, strip[2] / bw, strip[3] / bh)
        if k * bw > strip[2] + 0.5 or k * bh > strip[3] + 0.5:
            case.problems.append(f"print: {pid} is wider than the shirt on {hid}")


def check_colours(case: Case) -> None:
    gen = generators.get(case.set_id)
    for key, (changed, outside) in generators.colour_leaks(gen, case.sel).items():
        if outside:
            case.problems.append(f"colour: {key} colour changes {outside} pixels outside it")
        layer = next(la for la in gen["layers"] if la["key"] == key)
        pid = case.sel["parts"].get(key)
        svg = layer["by_id"][pid]["svg"] if pid else ""
        own = "{{INK}}" in svg or ("color_from" not in layer and "{{FILL}}" in svg)
        if own and not changed:
            case.problems.append(f"colour: {key} colour doesn't change {pid}")


def render(case: Case, out: Path) -> Image.Image:
    gen = generators.get(case.set_id)
    png = generators.render_png(gen, case.sel)
    path = out / case.set_id / f"{case.name}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    case.png = str(path.relative_to(out))
    return Image.open(io.BytesIO(png)).convert("RGBA")


def tile(im: Image.Image, label: str) -> Image.Image:
    bg = Image.new("RGBA", im.size, (236, 240, 245, 255))  # light grey shows white parts
    bg.alpha_composite(im)
    t = bg.convert("RGB")
    t.thumbnail((TILE, TILE))
    framed = Image.new("RGB", (TILE, TILE), (236, 240, 245))
    framed.paste(t, ((TILE - t.width) // 2, (TILE - t.height) // 2))
    draw = ImageDraw.Draw(framed)
    draw.rectangle((0, 0, 28 + 7 * len(label), 16), fill=(255, 255, 255))
    draw.text((4, 3), label, fill=(200, 0, 0))
    return framed


def sheets(cases: list[Case], images: list[Image.Image], out: Path) -> list[tuple[Path, list]]:
    """Contact sheets of SHEET_COLS x SHEET_ROWS numbered tiles, one set per sheet."""
    per = SHEET_COLS * SHEET_ROWS
    made = []
    for set_id in dict.fromkeys(c.set_id for c in cases):
        mine = [(c, im) for c, im in zip(cases, images, strict=True) if c.set_id == set_id]
        for n in range(0, len(mine), per):
            chunk = mine[n : n + per]
            sheet = Image.new("RGB", (SHEET_COLS * TILE, SHEET_ROWS * TILE), "white")
            for i, (_c, im) in enumerate(chunk):
                sheet.paste(
                    tile(im, str(i + 1)), ((i % SHEET_COLS) * TILE, (i // SHEET_COLS) * TILE)
                )
            path = out / "sheets" / f"{set_id}-{n // per + 1:02d}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            sheet.save(path)
            made.append((path, [c for c, _ in chunk]))
    return made


REVIEW_PROMPT = """\
These are stickers built by combining pre-drawn parts (an outfit, a head, hair, a \
face, a print on the shirt and so on) from the "{name}" set. Each numbered tile is \
one sticker on a light grey background. The parts are meant to look like one \
drawing. List every visual bug you can see, such as:
- parts that don't line up: a gap between head and neck, hair floating off the \
head, glasses or a beard in the wrong place, a hand detached from an arm
- art that is cut off: a straight edge where a line or shape should continue, \
including at the picture's edge
- a print that spills off the shirt onto a jacket, or is cut off by a lapel
- colours that don't match where they should, like a face that is a different \
colour from the neck or hands
- a part drawn over something that should be on top of it, or hidden behind it
Don't report the art style, the colour choices themselves, or a part that simply \
looks unusual. Leave the list empty for a sheet with no bugs.

Tiles:
{tiles}"""

SCHEMA = {
    "type": "object",
    "properties": {
        "bugs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "tile": {"type": "integer"},
                    "part": {"type": "string"},
                    "problem": {"type": "string"},
                    "severity": {"type": "string", "enum": ["low", "medium", "high"]},
                },
                "required": ["tile", "part", "problem", "severity"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["bugs"],
    "additionalProperties": False,
}


def review(made: list[tuple[Path, list]]) -> list[dict] | None:
    """Ask Claude for the visual bugs on each sheet. None when it can't run."""
    try:
        import anthropic
    except ImportError:
        print("review skipped: run with `uv run --with anthropic ...`")
        return None
    try:
        client = anthropic.Anthropic()
        found = []
        for path, cases in made:
            name = generators.get(cases[0].set_id)["name"]
            tiles = "\n".join(f"{i + 1}. {c.parts()}" for i, c in enumerate(cases))
            image = base64.standard_b64encode(path.read_bytes()).decode()
            response = client.beta.messages.create(
                model=MODEL,
                max_tokens=16000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/png",
                                    "data": image,
                                },
                            },
                            {"type": "text", "text": REVIEW_PROMPT.format(name=name, tiles=tiles)},
                        ],
                    }
                ],
            )
            if response.stop_reason == "refusal":
                print(f"review declined for {path.name}")
                continue
            text = next(b.text for b in response.content if b.type == "text")
            for bug in json.loads(text)["bugs"]:
                if 1 <= bug["tile"] <= len(cases):
                    case = cases[bug["tile"] - 1]
                    found.append(
                        {**bug, "sticker": f"{case.set_id}/{case.name}", "parts": case.parts()}
                    )
            print(f"reviewed {path.name}")
    except (anthropic.AuthenticationError, TypeError):  # TypeError: no credentials at all
        print("review skipped: set ANTHROPIC_API_KEY or run `ant auth login`")
        return None
    except anthropic.AnthropicError as exc:
        print(f"review stopped: {exc}")
        return None
    return found


def report(cases: list[Case], made: list, bugs: list[dict] | None, out: Path) -> str:
    failed = [c for c in cases if c.problems]
    lines = [
        "# Build check",
        "",
        f"{len(cases)} stickers rendered, {len(failed)} with automatic-check problems.",
        "",
    ]
    if failed:
        lines += ["## Automatic checks", ""]
        lines += [f"- `{c.set_id}/{c.name}` ({c.parts()}): {'; '.join(c.problems)}" for c in failed]
        lines.append("")
    if bugs is None:
        lines += ["Visual review not run (see the script's docstring).", ""]
    else:
        lines += [f"## Visual review ({MODEL})", ""]
        if not bugs:
            lines.append("No bugs reported.")
        order = {"high": 0, "medium": 1, "low": 2}
        for b in sorted(bugs, key=lambda b: order[b["severity"]]):
            lines.append(f"- **{b['severity']}** `{b['sticker']}` {b['part']}: {b['problem']}")
            lines.append(f"  ({b['parts']})")
        lines.append("")
    lines += ["## Contact sheets", ""]
    lines += [f"- {p.relative_to(out)}" for p, _ in made]
    text = "\n".join(lines) + "\n"
    (out / "report.md").write_text(text)
    return text


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--set", action="append", help="sticker set id (default: all)")
    ap.add_argument("--count", type=int, default=24, help="random stickers per set")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--sweep", action="store_true", help="also render every part on its own")
    ap.add_argument("--review", action="store_true", help="ask Claude to review the sheets")
    ap.add_argument("--out", type=Path, default=Path("build-check"))
    args = ap.parse_args()
    set_ids = args.set or [g["id"] for g in generators.available()]
    cases = [c for s in set_ids for c in cases_for(s, args.count, args.seed, args.sweep)]
    images = []
    for case in cases:
        im = render(case, args.out)
        check(case, im)
        if case.name.startswith("random-"):
            check_colours(case)
        images.append(im)
    made = sheets(cases, images, args.out)
    bugs = review(made) if args.review else None
    print(report(cases, made, bugs, args.out))
    return 1 if any(c.problems for c in cases) else 0


if __name__ == "__main__":
    sys.exit(main())
