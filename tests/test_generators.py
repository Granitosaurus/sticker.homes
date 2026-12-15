import io
import random

import pytest
import resvg_py
from conftest import csrf, login_as, logout, make_user
from PIL import Image

from sticker_homes import generators, storage

SEL = {
    "parts": {
        "body": "Hoodie",
        "hair": "Afro",
        "face": "Calm",
        "facial_hair": "Chin",
        "accessory": None,
    },
    "colors": {"body": "#3B6FD4", "hair": "#8B5A2B", "facial_hair": "#2B2B2B"},
    "stroke": "#000000",
}


def gen_post(client, body, gen_id="openpeeps"):
    token = csrf(client, "/build/openpeeps")
    return client.post(f"/api/build/{gen_id}", json=body, headers={"x-csrftoken": token})


def test_build_saves_a_private_cc0_sticker_with_credit(client):
    login_as(client, make_user())
    r = gen_post(client, {**SEL, "name": "Me"})
    assert r.status_code == 200, r.text
    s = r.json()["sticker"]
    assert (s["name"], s["license"], s["status"]) == ("Me", "cc0", "private")
    assert s["credit"] == "Open Peeps by Pablo Stanley"
    assert "peep" in s["tags"].split()
    img = Image.open(io.BytesIO(client.get(f"/img/{s['sha']}.png").content))
    assert img.mode == "RGBA" and 300 < img.width < 4000 and 300 < img.height < 4000
    assert img.getchannel("A").getextrema()[0] == 0  # transparent background
    # the same choices again land on the same sticker
    again = gen_post(client, {**SEL, "name": "Me"}).json()
    assert again["created"] is False and again["sticker"]["id"] == s["id"]


def test_flip_changes_the_picture_and_colours_apply(client):
    login_as(client, make_user())
    a = gen_post(client, SEL).json()["sticker"]["sha"]
    b = gen_post(client, {**SEL, "mirror": True}).json()["sticker"]["sha"]
    c = gen_post(client, {**SEL, "colors": {**SEL["colors"], "body": "#FF0000"}}).json()["sticker"][
        "sha"
    ]
    assert len({a, b, c}) == 3


def test_build_rejects_bad_input(client):
    login_as(client, make_user())
    bad = [
        {**SEL, "parts": {**SEL["parts"], "hair": "../../etc/passwd"}},
        {**SEL, "parts": {**SEL["parts"], "hair": ["Afro"]}},
        {**SEL, "colors": {"body": "red"}},
        {**SEL, "colors": {"body": '#000000"/><script>'}},
        {**SEL, "stroke": "url(#x)"},
        {"parts": {}},
        {"parts": {k: None for k in SEL["parts"]}},
    ]
    for body in bad:
        r = gen_post(client, body)
        assert r.status_code == 400 and r.json()["error"], body
    assert gen_post(client, SEL, "nope").status_code == 400


def test_build_needs_login_but_page_is_public(client):
    logout(client)
    assert client.get("/build").status_code == 200
    assert "Open Peeps" in client.get("/build").text
    assert client.get("/build/openpeeps").status_code == 200
    assert client.get("/build/nope").status_code == 404
    assert client.get("/build/..%2f..%2fsecrets").status_code == 404
    token = csrf(client, "/build/openpeeps")
    r = client.post(
        "/api/build/openpeeps",
        json=SEL,
        headers={"x-csrftoken": token},
        follow_redirects=False,
    )
    assert r.status_code in (302, 401, 403)


def test_old_generate_links_redirect_to_build(client):
    for old, new in [("/generate", "/build"), ("/generate/notionists", "/build/notionists")]:
        r = client.get(old, follow_redirects=False)
        assert r.status_code == 301 and r.headers["location"] == new
    page = client.get("/build/openpeeps").text
    assert "/static/build.js" in page and "Generate" not in page
    assert "/build" in client.get("/library").text


@pytest.mark.parametrize("gen_id", ["openpeeps", "notionists"])
def test_every_part_renders(gen_id):
    gen = generators.get(gen_id)
    for layer in gen["layers"]:
        for o in layer["options"]:
            parts = {layer["key"]: o["id"]}
            if host := layer.get("into"):
                parts[host] = "variant01"
            svg = generators.compose_svg(gen, generators.clean_selection(gen, {"parts": parts}))
            assert "{{" not in svg and "style=" not in svg, o["id"]
            png = resvg_py.svg_to_bytes(svg_string=svg, width=200)
            assert Image.open(io.BytesIO(bytes(png))).getbbox(), o["id"]


def test_notionists_print_sits_inside_the_outfit_and_skin_colour_carries(client):
    gen = generators.get("notionists")
    # every outfit with a print slot must visibly change when a print is picked,
    # including the masked ones under open jackets (variant05, 07, 10)
    for o in gen["layers"][1]["options"]:
        if "{{graphic}}" not in o["svg"]:
            continue
        plain, printed = (
            generators.render_png(
                gen,
                generators.clean_selection(gen, {"parts": {"clothes": o["id"], "graphic": g}}),
            )
            for g in (None, "saturn")
        )
        assert plain != printed, o["id"]
    printed = {"parts": {"clothes": "variant05", "graphic": "saturn"}}
    sel = generators.clean_selection(
        gen, {"parts": {"gesture": "hand"}, "colors": {"head": "#123456"}}
    )
    assert sel["parts"]["head"] == "variant01"  # required layers are filled in
    assert generators.compose_svg(gen, sel).count("#123456") >= 2
    login_as(client, make_user())
    r = gen_post(client, printed, "notionists")
    assert r.status_code == 200, r.text
    assert r.json()["sticker"]["credit"] == "Notionists by Zoish"


def test_parts_that_overflow_the_canvas_are_not_cropped():
    gen = generators.get("openpeeps")
    parts = {k: None for k in SEL["parts"]} | {"body": "Whatever"}
    sel = generators.clean_selection(gen, {"parts": parts})
    # "Whatever" sticks out of the 850px canvas on both sides; the view must hold it
    x, _, w, _ = generators.view_for(gen, sel)
    assert x < 0 and x + w > 850
    im = Image.open(io.BytesIO(storage.normalise(generators.render_png(gen, sel)).png))
    # un-cropped: the trimmed picture is as wide as the part's measured box (render scale 1600/w)
    bw = gen["layers"][0]["by_id"]["Whatever"]["box"][2]
    assert abs(im.width - bw * generators.RENDER_WIDTH / w) < 6
    # and a pose that fits keeps the default view
    ok = generators.clean_selection(gen, {"parts": {**parts, "body": "Hoodie"}})
    assert generators.view_for(gen, ok) == gen["view"]


def test_open_peeps_skin_is_one_colour():
    # Open Peeps has one "paper" colour: the outfit paints neck and hands, the hair
    # part paints the face. Both must share the outfit colour or the skin splits.
    # The hair's own colour goes on its ink, never its paper.
    gen = generators.get("openpeeps")
    hair = gen["layers"][1]
    assert hair["key"] == "hair" and hair["color_from"] == "body" and hair["ink"]
    sel = generators.clean_selection(
        gen, {**SEL, "colors": {"body": "#123456", "hair": "#ABCDEF", "facial_hair": "#2B2B2B"}}
    )
    svg = generators.compose_svg(gen, sel)
    assert svg.count("#123456") >= 2
    # the hair colour is only on the ink overlay, clipped to the hair itself
    before, after = svg.split('clip-path="url(#clip-hair)"')
    assert "#ABCDEF" not in before and "#ABCDEF" in after


def test_notionists_prints_contrast_and_fit_their_outfit():
    gen = generators.get("notionists")
    clothes = gen["layers"][1]
    prints = next(layer for layer in gen["layers"] if layer.get("into") == "clothes")
    for o in clothes["options"]:
        assert "mix-blend" not in o["svg"] and "style=" not in o["svg"], o["id"]
        if "{{graphic}}" not in o["svg"]:
            continue
        # prints are drawn in currentColor; the outfit sets the colour that stands
        # out on its own fabric (line colour on light shirts, outfit colour on dark)
        assert '<g color="{{STROKE}}">{{graphic}}' in o["svg"] or (
            '<g color="{{FILL}}">{{graphic}}' in o["svg"]
        ), o["id"]
        for g in prints["options"]:
            assert "currentColor" in g["svg"] and "#FFFFFF" not in g["svg"].upper(), g["id"]
            slot = o.get("slot")
            if slot is None:
                continue
            frag = generators.fit_print(g["svg"], g["box"], slot)
            k = float(frag.split("scale(")[1].split(")")[0])
            x, y, w, h = g["box"]
            # the shrunk print stays inside the visible strip of shirt
            assert w * k <= slot[2] + 0.5 and h * k <= slot[3] + 0.5, (o["id"], g["id"])
            tx, ty = map(float, frag.split("translate(")[1].split(")")[0].split())
            assert tx + x * k >= slot[0] - 0.5 and tx + (x + w) * k <= slot[0] + slot[2] + 0.5


@pytest.mark.parametrize("gen_id", ["openpeeps", "notionists"])
def test_random_builds_are_not_cropped(gen_id):
    # like the Randomise button; the full check is scripts/build_check.py
    gen = generators.get(gen_id)
    rng = random.Random(gen_id)
    for _ in range(4):
        parts = {
            layer["key"]: rng.choice(layer["options"])["id"]
            if rng.random() < layer.get("chance", 1)
            else None
            for layer in gen["layers"]
        }
        colors = {layer["key"]: "#E4572E" for layer in gen["layers"] if layer["fill"]}
        sel = generators.clean_selection(gen, {"parts": parts, "colors": colors})
        im = Image.open(io.BytesIO(generators.render_png(gen, sel)))
        x0, y0, x1, y1 = im.getchannel("A").getbbox()
        assert x0 > 0 and y0 > 0 and x1 < im.width and y1 < im.height, parts


@pytest.mark.parametrize("gen_id", ["openpeeps", "notionists"])
def test_part_colours_stay_on_their_part(gen_id):
    # changing one part's colour must only repaint that part (and parts that borrow
    # its colour, like eyebrows following the hair); the full run is build_check.py
    gen = generators.get(gen_id)
    rng = random.Random(f"leak-{gen_id}")
    for _ in range(3):
        parts = {layer["key"]: rng.choice(layer["options"])["id"] for layer in gen["layers"]}
        colors = {layer["key"]: "#3B6FD4" for layer in gen["layers"] if layer["fill"]}
        sel = generators.clean_selection(gen, {"parts": parts, "colors": colors})
        for key, (_changed, outside) in generators.colour_leaks(gen, sel, width=240).items():
            assert outside == 0, (key, parts)


def test_line_colour_leaves_part_colours_alone():
    # hair, beards and glasses have their own colour; the line colour is everything else
    gen = generators.get("notionists")
    parts = {"hair": "variant01", "beard": "variant01", "glasses": "variant01"}
    sel = generators.clean_selection(gen, {"parts": parts, "colors": {"hair": "#8B5A2B"}})
    svg = generators.compose_svg(gen, {**sel, "stroke": "#FF00FF"})
    hair = generators.paint(gen["layers"][3]["by_id"]["variant01"]["svg"], gen["layers"][3], sel)
    assert "#8B5A2B" in hair and "#FF00FF" not in hair and "#8B5A2B" in svg


def test_the_leak_check_catches_a_leak(monkeypatch):
    # the bug it guards against: a part's colour repainting every line
    gen = generators.get("openpeeps")
    sel = generators.clean_selection(gen, SEL)
    real = generators.paint

    def leaky(frag, layer, s, uid=""):
        return real(frag.replace("{{STROKE}}", "{{INK}}"), {**layer, "ink_from": "hair"}, s, uid)

    monkeypatch.setattr(generators, "paint", leaky)
    assert generators.colour_leaks(gen, sel, width=240)["hair"][1] > 0
