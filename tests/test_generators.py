import io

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
    token = csrf(client, "/generate/openpeeps")
    return client.post(f"/api/generate/{gen_id}", json=body, headers={"x-csrftoken": token})


def test_generate_saves_a_private_cc0_sticker_with_credit(client):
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


def test_generate_rejects_bad_input(client):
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


def test_generate_needs_login_but_page_is_public(client):
    logout(client)
    assert client.get("/generate").status_code == 200
    assert "Open Peeps" in client.get("/generate").text
    assert client.get("/generate/openpeeps").status_code == 200
    assert client.get("/generate/nope").status_code == 404
    assert client.get("/generate/..%2f..%2fsecrets").status_code == 404
    token = csrf(client, "/generate/openpeeps")
    r = client.post(
        "/api/generate/openpeeps",
        json=SEL,
        headers={"x-csrftoken": token},
        follow_redirects=False,
    )
    assert r.status_code in (302, 401, 403)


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
