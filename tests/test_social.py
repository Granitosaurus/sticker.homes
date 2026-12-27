"""Link previews and page metadata."""

import io
import re
from html import unescape

import pytest
from conftest import login_as, logout, make_user, png_bytes, upload
from PIL import Image

from sticker_homes import cards, db, services


def metas(html: str) -> dict[str, str]:
    found = re.findall(r'<meta (?:name|property)="([^"]+)" content="([^"]*)"', html)
    return {k: unescape(v) for k, v in found}


def path_of(url: str) -> str:
    assert url.startswith("http://testserver/")
    return url.removeprefix("http://testserver")


def make_home(client, visibility="unlisted", blurb="", title="Sea friends"):
    user = make_user()
    login_as(client, user)
    sticker = upload(client, ("crab.png", png_bytes()))["added"][0]
    with db.connect() as conn:
        home = services.create_home(conn, user, title, blurb, "ocean", "🦀", visibility)
        services.add_home_stickers(conn, user, home["id"], [sticker["id"]])
    return user, home, sticker


@pytest.mark.parametrize(
    "path", ["/", "/library", "/houses", "/guide", "/about", "/build", "/terms", "/claims"]
)
def test_every_public_page_has_a_full_preview(client, path):
    html = client.get(path).text
    m = metas(html)
    assert m["og:url"] == f"http://testserver{path}"
    assert m["og:title"] and m["twitter:card"] == "summary_large_image"
    assert 40 <= len(m["description"]) <= 200 and m["og:description"] == m["description"]
    assert m["og:image:alt"] and "robots" not in m
    img = client.get(path_of(m["og:image"]))
    assert Image.open(io.BytesIO(img.content)).size == (1200, 630)
    assert len(img.content) < 300_000


def test_home_preview(client):
    _, home, _ = make_home(client, blurb="First line\n\nsecond " + "long " * 80)
    logout(client)
    m = metas(client.get(services.home_url(home)).text)
    assert m["og:title"] == "🦀 Sea friends"
    assert m["description"].startswith("First line second long") and len(m["description"]) <= 201
    assert m["fediverse:creator"] == "@alice@example.social"
    assert m["robots"] == "noindex"  # link-only homes still get a card
    img = client.get(path_of(m["og:image"]))
    assert img.headers["content-type"] == "image/jpeg"
    assert "s-maxage=300" in img.headers["cache-control"] and "set-cookie" not in img.headers
    assert Image.open(io.BytesIO(img.content)).size == (1200, 630)


def test_private_home_has_no_card_even_for_its_owner(client):
    _, home, _ = make_home(client, visibility="private")
    m = metas(client.get(services.home_url(home)).text)
    assert "/static/social/site.jpg" in m["og:image"]
    resp = client.get(services.home_url(home) + "/card.jpg")
    assert (resp.status_code, resp.headers["cache-control"]) == (404, "no-store")


def test_card_url_changes_with_the_home_and_stops_when_hidden(client):
    user, home, _ = make_home(client)
    url = services.home_url(home)
    before = metas(client.get(url).text)["og:image"]
    with db.connect() as conn:
        services.update_home(
            conn,
            user,
            home["id"],
            title="Renamed",
            blurb="",
            theme="ocean",
            emoji="",
            is_public=True,
        )
        home = services.get_home(conn, home["id"])
    assert metas(client.get(services.home_url(home)).text)["og:image"] != before
    with db.connect() as conn:
        services.set_home_hidden(conn, home["id"], True)
    logout(client)
    assert client.get(services.home_url(home) + "/card.jpg").status_code == 404


def test_library_sticker_preview(client):
    _, _, sticker = make_home(client)
    assert client.get(f"/s/{sticker['id']}/card.jpg").status_code == 404  # still private
    with db.connect() as conn:
        conn.execute("UPDATE stickers SET status = 'public' WHERE id = ?", (sticker["id"],))
    html = client.get(f"/library?sticker={sticker['id']}").text
    m = metas(html)
    assert m["og:title"] == sticker["name"]
    assert m["og:url"].endswith(f"/library?sticker={sticker['id']}")
    assert '<link rel="canonical" href="http://testserver/library" />' in html
    assert client.get(path_of(m["og:image"])).status_code == 200


def test_missing_pages_are_not_indexable(client):
    resp = client.get("/user/nobody@example.social")
    assert resp.status_code == 404
    assert metas(resp.text)["robots"] == "noindex"
    assert "canonical" not in resp.text and "og:" not in resp.text


def test_head_answers_like_get_without_a_body(client):
    for path, status in (("/", 200), ("/guide", 200), ("/nope", 404), ("/robots.txt", 200)):
        resp = client.head(path)
        assert (resp.status_code, resp.content) == (status, b"")


def test_icons_and_manifest(client):
    assert client.get("/favicon.ico").headers["content-type"] == "image/x-icon"
    for icon in client.get("/static/site.webmanifest").json()["icons"]:
        im = Image.open(io.BytesIO(client.get(icon["src"]).content))
        assert f"{im.width}x{im.height}" == icon["sizes"]
    assert client.get("/static/apple-touch-icon.png").status_code == 200


def test_sitemap_lists_directories_but_not_link_only_homes(client):
    _, home, _ = make_home(client)
    xml = client.get("/sitemap.xml").text
    for path in ("/houses", "/about", "/build", "/build/openpeeps"):
        assert f"<loc>http://testserver{path}</loc>" in xml
    assert services.home_url(home) not in xml and "/user/" not in xml
    with db.connect() as conn:
        conn.execute("UPDATE homes SET listing = 'listed'")
    assert (
        "<loc>http://testserver/user/alice@example.social</loc>" in client.get("/sitemap.xml").text
    )


@pytest.mark.parametrize(
    "title, shown",
    [
        ("Koh Tao Dogs 🐶", "Koh Tao Dogs"),
        ("Žvėrys и звери", "Žvėrys и звери"),
        ("ステッカー", "fallback"),
        ("🐶🐱", "fallback"),
    ],
)
def test_titles_the_font_cannot_draw(title, shown):
    assert cards.printable(title, "fallback") == shown


def test_every_home_theme_has_card_colours():
    assert set(services.THEMES) <= set(cards.THEMES)


def test_card_layout_handles_odd_shapes():
    shapes = [(2000, 20), (20, 2000), (1, 1), (300, 300)]
    for n in range(len(shapes) + 1):
        art = [Image.new("RGBA", s, "red") for s in shapes[:n]]
        assert cards.draw(art, "W" * 300, "x" * 300, "midnight").size == cards.SIZE
