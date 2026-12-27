import json
import re
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from conftest import csrf, login_as, logout, make_user, png_bytes, upload
from PIL import Image

from sticker_homes import db, render, services, storage
from sticker_homes.config import settings


def test_login_revokes_token_and_creates_user(client, fake):
    from sticker_homes import mastodon

    fake.accounts["token-for-abc"] = mastodon.RemoteAccount(
        "42", "bob", "Bob", "", "https://ex.social/@bob", None
    )
    token = csrf(client, "/auth/login")
    r = client.post(
        "/auth/login", data={"instance": "ex.social", "_csrf_token": token}, follow_redirects=False
    )
    assert r.status_code in (302, 303)
    state = client.get_session_data()["oauth"]["state"]
    r = client.get(f"/auth/callback?code=abc&state={state}", follow_redirects=False)
    assert r.status_code in (302, 303)
    assert fake.revoked == ["token-for-abc"]
    with db.connect() as conn:
        assert services.get_user_by_acct(conn, "bob@ex.social")


def test_upload_dedup_and_private_visibility(client):
    alice, bob = make_user(), make_user("bob@example.social")
    login_as(client, alice)
    r = upload(client, ("cat.png", png_bytes()), ("cat-again.png", png_bytes()))
    assert len(r["added"]) == 2 and r["added"][0]["id"] == r["added"][1]["id"]  # same image
    s = r["added"][0]
    assert s["name"] == "cat" and s["status"] == "private"
    assert client.get(f"/img/{s['sha']}.webp").status_code == 200
    # bob can't see alice's private image, nor can anonymous visitors
    login_as(client, bob)
    assert client.get(f"/img/{s['sha']}.png").status_code == 404
    logout(client)
    assert client.get(f"/img/{s['sha']}.png").status_code == 404


def test_upload_reads_embedded_png_credit_and_strips_the_rest(client):
    import io

    from PIL import Image
    from PIL.PngImagePlugin import PngInfo

    login_as(client, make_user())
    info = PngInfo()
    info.add_text("Title", "Owl")
    info.add_text("Author", "Selina Bauder / OpenMoji")
    info.add_text("License", "https://creativecommons.org/licenses/by-sa/4.0/")
    info.add_text("Source", "https://openmoji.org/library/emoji-1F989")
    info.add_text("Keywords", "animal, bird, <b>wise</b>")
    info.add_text("Comment", "not on the whitelist")
    buf = io.BytesIO()
    Image.open(io.BytesIO(png_bytes())).save(buf, "PNG", pnginfo=info)
    s = upload(client, ("emoji_1F989.png", buf.getvalue()))["added"][0]
    assert (s["name"], s["credit"], s["license"]) == ("Owl", "Selina Bauder / OpenMoji", "cc-by-sa")
    assert s["tags"] == "animal bird b wise"
    assert s["status"] == "private"
    stored = Image.open(io.BytesIO(client.get(f"/img/{s['sha']}.png").content))
    assert not stored.info.get("Author") and not stored.info.get("Comment")
    # unknown licence URLs and junk sources are ignored, not trusted
    info = PngInfo()
    info.add_text("License", "https://example.com/my-own-license")
    info.add_text("Source", "javascript:alert(1)")
    buf = io.BytesIO()
    Image.open(io.BytesIO(png_bytes(color=(1, 2, 3, 255)))).save(buf, "PNG", pnginfo=info)
    s = upload(client, ("plain.png", buf.getvalue()))["added"][0]
    assert s["license"] == "cc0" and s["credit"] == "" and s["name"] == "plain"


def test_upload_rejects_garbage_and_strips_metadata(client):
    alice = make_user()
    login_as(client, alice)
    r = upload(client, ("x.png", b"<?php echo 1; ?>"))
    assert r["added"] == [] and "readable image" in r["errors"][0]
    # A JPEG with EXIF comes back as a metadata-free PNG
    import io

    from PIL import Image

    im = Image.new("RGB", (64, 64), (10, 200, 10))
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=exif)
    r = upload(client, ("photo.jpg", buf.getvalue()))
    sha = r["added"][0]["sha"]
    stored = storage.image_path(sha).read_bytes()
    assert stored.startswith(b"\x89PNG") and b"SecretCam" not in stored


def test_decompression_bomb_rejected(client):
    import io

    from PIL import Image

    alice = make_user()
    login_as(client, alice)
    buf = io.BytesIO()
    Image.new("1", (9000, 9000)).save(buf, "PNG")  # 81 MP, tiny file
    r = upload(client, ("bomb.png", buf.getvalue()))
    assert r["added"] == [] and "too many pixels" in r["errors"][0]


def test_quota(client, monkeypatch):
    from sticker_homes.config import settings

    monkeypatch.setattr(settings, "user_max_stickers", 1)
    login_as(client, make_user())
    upload(client, ("a.png", png_bytes()))
    r = upload(client, ("b.png", png_bytes(color=(0, 0, 255, 255))))
    assert r["added"] == [] and "limit" in r["errors"][0]


def test_admin_limits_are_raised(client, monkeypatch):
    from sticker_homes.config import settings

    monkeypatch.setattr(settings, "user_max_stickers", 1)
    monkeypatch.setattr(settings, "uploads_per_hour", 1)
    login_as(client, make_user(admin=True))
    r = upload(client, ("a.png", png_bytes()), ("b.png", png_bytes(color=(0, 0, 255, 255))))
    assert len(r["added"]) == 2 and r["errors"] == []


def test_url_fetch_blocks_private_addresses(client):
    login_as(client, make_user())
    for url in (
        "http://127.0.0.1/x.png",
        "http://localhost/x.png",
        "http://10.0.0.1/a.png",
        "http://100.74.250.95:8001/",
        "file:///etc/passwd",
        "http://[::1]/x.png",
        "http://169.254.169.254/latest/meta-data",
    ):
        r = upload(client, url=url)
        assert r["added"] == [], url
        assert r["errors"], url


def test_library_review_flow(client):
    alice, admin = make_user(), make_user("root@example.social", admin=True)
    login_as(client, alice)
    s = upload(client, ("star.png", png_bytes()))["added"][0]
    token = csrf(client, "/library?tab=mine")
    # a licence that requires attribution needs a credit before submitting
    client.post(f"/stickers/{s['id']}/edit", data={"_csrf_token": token, "license": "cc-by"})
    client.post(f"/stickers/{s['id']}/submit", data={"_csrf_token": token})
    with db.connect() as conn:
        assert services.get_sticker(conn, s["id"])["status"] == "private"
    client.post(
        f"/stickers/{s['id']}/edit",
        data={"_csrf_token": token, "name": "Star", "tags": "Star Shiny!", "credit": "my own art"},
    )
    client.post(f"/stickers/{s['id']}/submit", data={"_csrf_token": token})
    with db.connect() as conn:
        st = services.get_sticker(conn, s["id"])
        assert st["status"] == "pending" and st["tags"] == "star shiny"
    # non-admins get a 404 from the admin area
    assert client.get("/admin").status_code == 404
    login_as(client, admin)
    page = client.get("/admin")
    assert page.status_code == 200 and "Star" in page.text
    token = csrf(client, "/admin")
    client.post(
        f"/admin/stickers/{s['id']}/review", data={"_csrf_token": token, "decision": "approve"}
    )
    logout(client)
    assert "Star" in client.get("/library").text
    assert client.get(f"/img/{s['sha']}.png").status_code == 200


def test_bulk_review(client):
    alice, admin = make_user(), make_user("root@example.social", admin=True)
    login_as(client, alice)
    ids = [
        upload(client, (f"{c[0]}.png", png_bytes(color=(c[0], 9, 9, 255))))["added"][0]["id"]
        for c in [(10,), (20,), (30,), (40,)]
    ]
    with db.connect() as conn:
        for sid in ids[:3]:  # the last one stays private
            services.submit_sticker(conn, alice, sid)

    def status():
        with db.connect() as conn:
            return [services.get_sticker(conn, i)["status"] for i in ids]

    def post(decision, picked, **extra):
        data = {"_csrf_token": csrf(client, "/admin"), "decision": decision, **extra}
        data.update({f"sticker_{i}": "on" for i in picked})
        return client.post("/admin/review", data=data)

    assert client.post("/admin/review", data={"_csrf_token": csrf(client)}).status_code == 404
    login_as(client, admin)
    assert 'data-review="' in client.get("/admin").text
    post("approve", [ids[0], ids[1], ids[3]], note="unused")
    assert status() == ["public", "public", "pending", "private"]
    post("reject", [ids[0], ids[2]], note="blurry")
    assert status() == ["public", "public", "rejected", "private"]
    with db.connect() as conn:
        assert services.get_sticker(conn, ids[2])["review_note"] == "blurry"


def make_home(client, title="Favourite stickers"):
    token = csrf(client, "/homes")
    r = client.post(
        "/homes",
        data={"_csrf_token": token, "title": title, "theme": "candy"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303), r.text
    return r.headers["location"]


def test_home_designs_sheets_export_and_public_page(client):
    alice, bob = make_user(), make_user("bob@example.social")
    login_as(client, alice)
    s = upload(client, ("cat.png", png_bytes()))["added"][0]
    s2 = upload(client, ("dog.png", png_bytes(color=(0, 0, 200, 255))))["added"][0]
    edit_url = make_home(client)
    assert edit_url == "/user/alice@example.social/home/favourite-stickers/edit"
    assert client.get(edit_url).status_code == 200
    with db.connect() as conn:
        home = services.get_home_by_path(conn, "alice@example.social", "favourite-stickers")
    hdr = {"x-csrftoken": csrf(client, edit_url)}
    hid = home["id"]

    # designs: add two, state lists them
    r = client.post(f"/api/homes/{hid}/stickers", json={"add": [s["id"], s2["id"]]}, headers=hdr)
    assert [x["name"] for x in r.json()["stickers"]] == ["cat", "dog"]
    # the picker's public tab lists approved stickers, the user's own included
    with db.connect() as conn:
        conn.execute("UPDATE stickers SET status = 'public' WHERE id = ?", (s2["id"],))
    pub = client.get("/api/library").json()
    assert [x["name"] for x in pub["stickers"]] == ["dog"] and not pub["more"]
    assert client.get("/api/library", params={"q": "og"}).json()["stickers"][0]["name"] == "dog"
    assert client.get("/api/library", params={"q": "dog"}).json()["stickers"][0]["name"] == "dog"
    assert client.get("/api/library", params={"q": "cat"}).json()["stickers"] == []
    # a new sheet starts with every design at the default size
    r = client.post(f"/api/homes/{hid}/sheets", json={}, headers=hdr).json()
    sheet_id = r["id"]
    assert r["url"].endswith(f"/sheet/{sheet_id}/edit")
    assert client.get(r["url"]).status_code == 200
    state = client.get(f"/api/sheets/{sheet_id}").json()
    assert [i["size"] for i in state["items"]] == [50, 50] and state["sheet"]["title"] == "Sheet 1"
    assert [x["name"] for x in state["library"]] == ["cat", "dog"]

    items = [
        {
            "sticker": s["id"],
            "size": 30,
            "count": 3,
            "fx": {"grayscale": 1},
            "border": {"shape": "circle", "edge": "scallop", "offset": 99},
        }
    ]
    r = client.put(
        f"/api/sheets/{sheet_id}/items", json={"items": items, "options": {"gap": 1}}, headers=hdr
    )
    assert r.json()["ok"]
    state = client.get(f"/api/sheets/{sheet_id}").json()
    assert state["items"][0]["border"]["offset"] == 8  # clamped to the cutter limit
    assert state["options"]["gap"] == 2  # clamped to the minimum
    d = json.dumps({"sticker": s["id"], "size": 30, "fx": {}, "border": {}})
    assert client.get("/api/preview", params={"d": d}).headers["content-type"] == "image/png"
    # a sticker outside the home can't go on its sheets
    out = upload(client, ("bird.png", png_bytes(color=(0, 200, 0, 255))))["added"][0]
    bad = [{"sticker": out["id"], "size": 30, "count": 1}]
    r = client.put(f"/api/sheets/{sheet_id}/items", json={"items": bad, "options": {}}, headers=hdr)
    assert r.status_code == 400 and "isn't in this home" in r.json()["error"]

    # bob can't touch alice's home or sheets, nor add her private sticker to his own home
    login_as(client, bob)
    bh = {"x-csrftoken": csrf(client, "/homes")}
    assert (
        client.put(f"/api/sheets/{sheet_id}/items", json={"items": items}, headers=bh).status_code
        == 400
    )
    assert (
        client.post(f"/api/homes/{hid}/stickers", json={"add": [s2["id"]]}, headers=bh).status_code
        == 400
    )
    bob_edit = make_home(client, "Bob's")
    with db.connect() as conn:
        bob_home = services.get_home_by_path(conn, "bob@example.social", "bob-s")
    bh = {"x-csrftoken": csrf(client, bob_edit)}
    r = client.post(f"/api/homes/{bob_home['id']}/stickers", json={"add": [s["id"]]}, headers=bh)
    assert r.json()["stickers"] == [] and "not available" in r.json()["problems"][0]
    assert client.get("/user/alice@example.social/home/favourite-stickers").status_code == 404

    # export: queue then run the worker step directly
    login_as(client, alice)
    e = client.post(f"/api/sheets/{sheet_id}/export", headers=hdr).json()
    assert e["status"] == "queued"
    import anyio

    assert anyio.run(render.run_next_export) == e["id"]
    e = client.get(f"/api/exports/{e['id']}").json()
    assert e["status"] == "done", e
    assert e["placed"] == 3 and e["pages"] == 1
    pdf = client.get(e["pdf"])
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert "favourite-stickers-sheet-1.pdf" in pdf.headers["content-disposition"]
    # an unchanged sheet is built again; a repeat click while it's pending isn't
    again = client.post(f"/api/sheets/{sheet_id}/export", headers=hdr).json()
    assert again["id"] != e["id"] and again["status"] == "queued"
    assert client.post(f"/api/sheets/{sheet_id}/export", headers=hdr).json()["id"] == again["id"]
    assert anyio.run(render.run_next_export) == again["id"]
    e = client.get(f"/api/exports/{again['id']}").json()
    assert e["status"] == "done", e
    # a second sheet starts independent; duplicate + rename + delete work
    dup = client.post(f"/api/sheets/{sheet_id}/duplicate", headers=hdr).json()["id"]
    client.patch(f"/api/sheets/{dup}", json={"title": "Big ones"}, headers=hdr)
    cards = client.get(f"/api/homes/{hid}").json()["sheets"]
    assert [c["title"] for c in cards] == ["Sheet 1", "Big ones"] and cards[0]["export"]["id"] == e[
        "id"
    ]
    assert cards[1]["export"] is None
    assert client.delete(f"/api/sheets/{dup}", headers=hdr).json() == {"ok": True}

    # make it public: bob (and anonymous) can now see the page, its images and the PDF
    token = csrf(client, edit_url)
    client.post(
        f"/homes/{hid}/settings",
        data={
            "_csrf_token": token,
            "title": "Favourite stickers",
            "theme": "kraft",
            "visibility": "listed",
            "blurb": "hello",
            "emoji": "🐱",
        },
    )
    with db.connect() as conn:
        services.review_listing(conn, None, hid, True)
    logout(client)
    page = client.get("/user/alice@example.social/home/favourite-stickers")
    assert page.status_code == 200 and "Download PDF" in page.text and "Sheet 1" in page.text
    assert "/auth/login?next=/user/alice@example.social/home/favourite-stickers" in page.text
    assert ">Get</a>" in page.text and "print its 1 sheet" in page.text
    assert client.get(f"/img/{s['sha']}.webp").status_code == 200
    assert client.get(e["pdf"]).status_code == 200
    front = client.get("/").text
    assert "Favourite stickers" in front
    # step 3 shows the featured home's real sheet, which anonymous visitors can load
    assert f"/exports/{e['id']}/p1.jpg" in front
    assert client.get(f"/exports/{e['id']}/p1.jpg").status_code == 200

    # cloning copies designs and sheets but skips alice's private stickers
    login_as(client, bob)
    r = client.post(
        f"/homes/{hid}/clone", data={"_csrf_token": csrf(client, "/")}, follow_redirects=True
    )
    assert "left out" in r.text

    # removing a design drops it from the home's sheets too
    login_as(client, alice)
    hdr = {"x-csrftoken": csrf(client, edit_url)}
    client.post(f"/api/homes/{hid}/stickers", json={"remove": [s["id"]]}, headers=hdr)
    assert client.get(f"/api/sheets/{sheet_id}").json()["items"] == []


def test_reorder_home_stickers(client):
    alice, bob = make_user(), make_user("bob@example.social")
    login_as(client, alice)
    colours = {"cat": (220, 60, 60, 255), "dog": (0, 0, 200, 255), "owl": (0, 200, 0, 255)}
    st = {
        n: upload(client, (f"{n}.png", png_bytes(color=c)))["added"][0] for n, c in colours.items()
    }
    edit_url = make_home(client)
    with db.connect() as conn:
        hid = services.get_home_by_path(conn, "alice@example.social", "favourite-stickers")["id"]
    hdr = {"x-csrftoken": csrf(client, edit_url)}
    ids = [st[n]["id"] for n in ("cat", "dog", "owl")]
    client.post(f"/api/homes/{hid}/stickers", json={"add": ids}, headers=hdr)

    def names(r):
        return [x["name"] for x in r.json()["stickers"]]

    # a full new order is saved and returned
    order = [st["owl"]["id"], st["cat"]["id"], st["dog"]["id"]]
    r = client.post(f"/api/homes/{hid}/stickers", json={"order": order}, headers=hdr)
    assert r.status_code == 201 and names(r) == ["owl", "cat", "dog"]
    assert names(client.get(f"/api/homes/{hid}")) == ["owl", "cat", "dog"]
    with db.read() as conn:
        rows = conn.execute(
            "SELECT sticker_id, pos FROM home_stickers WHERE home_id = ? ORDER BY pos", (hid,)
        ).fetchall()
    assert [(r["sticker_id"], r["pos"]) for r in rows] == list(zip(order, range(3), strict=True))
    # junk, duplicates and stickers not in the home are ignored; unlisted ones keep their
    # relative order after the listed ones; new designs go at the end
    junk = [st["dog"]["id"], "x", None, [1], True, 999999, st["dog"]["id"]]
    r = client.post(f"/api/homes/{hid}/stickers", json={"order": junk}, headers=hdr)
    assert names(r) == ["dog", "owl", "cat"]
    bird = upload(client, ("bird.png", png_bytes(color=(200, 200, 0, 255))))["added"][0]
    r = client.post(f"/api/homes/{hid}/stickers", json={"add": [bird["id"]]}, headers=hdr)
    assert names(r) == ["dog", "owl", "cat", "bird"]
    assert client.post(f"/api/homes/{hid}/stickers", json={"order": "1,2"}, headers=hdr).json()[
        "error"
    ]
    # a new sheet and the public page follow the home's order
    sheet = client.post(f"/api/homes/{hid}/sheets", json={}, headers=hdr).json()
    items = client.get(f"/api/sheets/{sheet['id']}").json()["items"]
    assert [i["sticker"] for i in items] == [
        st["dog"]["id"],
        st["owl"]["id"],
        st["cat"]["id"],
        bird["id"],
    ]
    with db.connect() as conn:
        conn.execute("UPDATE homes SET is_public = 1 WHERE id = ?", (hid,))
    page = client.get("/user/alice@example.social/home/favourite-stickers").text
    shas = re.findall(r'src="/img/([0-9a-f]+)\.webp" alt="(\w+)"', page)
    assert [n for _, n in shas] == ["dog", "owl", "cat", "bird"]

    # someone else can't reorder alice's home
    login_as(client, bob)
    bh = {"x-csrftoken": csrf(client, "/homes")}
    r = client.post(f"/api/homes/{hid}/stickers", json={"order": order}, headers=bh)
    assert r.status_code == 400
    login_as(client, alice)
    assert names(client.get(f"/api/homes/{hid}")) == ["dog", "owl", "cat", "bird"]


def test_rate_limit_skips_admins_only(client, monkeypatch):
    from sticker_homes import web

    monkeypatch.setattr(web, "current_user", lambda _request: None)
    assert web._throttled(None) is True
    monkeypatch.setattr(web, "current_user", lambda _request: make_user("u@example.social"))
    assert web._throttled(None) is True
    monkeypatch.setattr(
        web, "current_user", lambda _request: make_user("a@example.social", admin=True)
    )
    assert web._throttled(None) is False
    banned = {**make_user("b@example.social", admin=True), "banned": 1}
    monkeypatch.setattr(web, "current_user", lambda _request: banned)
    assert web._throttled(None) is True


def test_claims_form_and_rate_limit(client):
    form = {
        "kind": "copyright",
        "name": "Rights Holder",
        "email": "legal@example.com",
        "target_url": "http://testserver/user/x/home/y",
        "description": "This sticker is my registered character artwork.",
        "good_faith": "on",
    }
    for _i in range(5):
        r = client.post("/claims", data={**form, "_csrf_token": csrf(client, "/claims")})
        assert r.status_code == 201 or r.status_code == 200, r.text
        assert "Got it" in r.text
    r = client.post("/claims", data={**form, "_csrf_token": csrf(client, "/claims")})
    assert r.status_code == 400 and "several claims" in r.text
    r = client.post(
        "/claims", data={**form, "good_faith": "", "_csrf_token": csrf(client, "/claims")}
    )
    assert r.status_code == 400
    with db.connect() as conn:
        assert len(services.list_claims(conn)) == 5


def test_takedown_hides_everywhere(client):
    alice = make_user()
    login_as(client, alice)
    s = upload(client, ("cat.png", png_bytes()))["added"][0]
    with db.connect() as conn:
        services.review(conn, None, s["id"], True)
        services.set_sticker_hidden(conn, s["id"], True)
    logout(client)
    assert client.get(f"/img/{s['sha']}.png").status_code == 404
    assert "cat" not in client.get("/library").text


def test_csrf_required(client):
    login_as(client, make_user())
    r = client.post("/homes", data={"title": "x"})
    assert r.status_code == 403


def test_security_headers(client):
    r = client.get("/")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def test_inline_sticker_api(client):
    login_as(client, make_user())
    s = upload(client, ("cat.png", png_bytes()))["added"][0]
    assert s["license"] == "cc0"
    h = {"x-csrftoken": csrf(client, "/library?tab=mine")}
    r = client.patch(
        f"/api/stickers/{s['id']}", json={"name": "Neko", "tags": "Cat, cute cat"}, headers=h
    )
    assert r.json()["sticker"]["name"] == "Neko" and r.json()["sticker"]["tags"] == "cat cute"
    # CC0 (the default) needs no credit; CC BY does; a no-sharing licence is refused
    assert (
        client.post(f"/api/stickers/{s['id']}/submit", headers=h).json()["sticker"]["status"]
        == "pending"
    )
    client.post(f"/api/stickers/{s['id']}/withdraw", headers=h)
    client.patch(f"/api/stickers/{s['id']}", json={"license": "cc-by"}, headers=h)
    assert "credit" in client.post(f"/api/stickers/{s['id']}/submit", headers=h).json()["error"]
    client.patch(f"/api/stickers/{s['id']}", json={"credit": "me", "license": "arr"}, headers=h)
    assert "licence" in client.post(f"/api/stickers/{s['id']}/submit", headers=h).json()["error"]
    client.patch(f"/api/stickers/{s['id']}", json={"license": "cc-by"}, headers=h)
    assert (
        client.post(f"/api/stickers/{s['id']}/submit", headers=h).json()["sticker"]["status"]
        == "pending"
    )
    assert client.patch(f"/api/stickers/{s['id']}", json={"license": "arr"}, headers=h).json()[
        "error"
    ]
    assert client.patch(f"/api/stickers/{s['id']}", json={"license": "nope"}, headers=h).json()[
        "error"
    ]
    assert (
        client.post(f"/api/stickers/{s['id']}/withdraw", headers=h).json()["sticker"]["status"]
        == "private"
    )
    assert client.delete(f"/api/stickers/{s['id']}", headers=h).json() == {"ok": True}
    assert client.get("/library?tab=mine").text.count("data-sticker=") == 0


def test_library_sorting(client):
    login_as(client, make_user())
    upload(client, ("b.png", png_bytes()), ("a.png", png_bytes(color=(0, 0, 200, 255))))

    def names(sort):
        t = client.get(f"/library?tab=mine&sort={sort}").text
        return re.findall(r'data-field="name" value="([^"]*)"', t)

    assert names("name") == ["a", "b"] and names("name-desc") == ["b", "a"]
    assert names("bogus") == names("new") and len(names("untagged")) == 2


def test_bulk_actions(client):
    alice, bob = make_user(), make_user("bob@example.social")
    login_as(client, alice)
    r = upload(client, *[(f"s{i}.png", png_bytes(color=(i * 30, 50, 90, 255))) for i in range(4)])
    ids = [s["id"] for s in r["added"]]
    h = {"x-csrftoken": csrf(client, "/library?tab=mine")}

    def bulk(action, value="", pick=None):
        return client.post(
            "/api/stickers/bulk",
            json={"ids": ids if pick is None else pick, "action": action, "value": value},
            headers=h,
        ).json()

    assert all(s["tags"] == "cute" for s in bulk("tag_add", "Cute")["stickers"])
    bulk("tag_add", "pixel", ids[:2])
    out = bulk("tag_remove", "cute", ids[:1])["stickers"]
    assert out[0]["tags"] == "pixel"
    assert all(s["license"] == "cc-by" for s in bulk("license", "cc-by")["stickers"])
    d = bulk("submit")  # no credits yet: everything skipped, nothing breaks
    assert len(d["problems"]) == 4 and d["stickers"] == []
    client.patch(f"/api/stickers/{ids[0]}", json={"credit": "me"}, headers=h)
    d = bulk("submit")
    assert [s["status"] for s in d["stickers"]] == ["pending"] and len(d["problems"]) == 3
    assert bulk("withdraw")["stickers"][0]["status"] == "private"
    assert "error" in bulk("license", "nope") and "error" in bulk("tag_add", "!!")
    # someone else's stickers are skipped, not touched
    login_as(client, bob)
    h = {"x-csrftoken": csrf(client, "/library?tab=mine")}
    assert len(bulk("delete")["problems"]) == 4
    login_as(client, alice)
    h = {"x-csrftoken": csrf(client, "/library?tab=mine")}
    assert bulk("delete")["deleted"] == ids
    assert "error" in bulk("delete", pick=[])


def test_search_index_follows_edits(client):
    login_as(client, make_user())
    s = upload(client, ("bugcat-nap.png", png_bytes()))["added"][0]
    h = {"x-csrftoken": csrf(client, "/library?tab=mine")}

    def mine(q):
        t = client.get("/library", params={"tab": "mine", "q": q}).text
        return re.findall(r'data-field="name" value="([^"]*)"', t)

    assert mine("cat") == ["bugcat-nap"]  # inside a word, via the index
    client.patch(f"/api/stickers/{s['id']}", json={"name": "Zebra", "tags": "striped"}, headers=h)
    assert mine("cat") == [] and mine("zeb") == ["Zebra"] and mine("striped") == ["Zebra"]
    assert mine("ze") == ["Zebra"]  # short queries fall back to a plain scan
    client.delete(f"/api/stickers/{s['id']}", headers=h)
    assert mine("zeb") == []


def test_open_houses_and_likes(client):
    alice, bob = make_user(), make_user("bob@example.social")
    login_as(client, alice)
    s = upload(client, ("cat.png", png_bytes()))["added"][0]
    edit = make_home(client, "Cats")
    with db.connect() as conn:
        home = services.get_home_by_path(conn, "alice@example.social", "cats")
    hdr = {"x-csrftoken": csrf(client, edit)}
    client.post(f"/api/homes/{home['id']}/stickers", json={"add": [s["id"]]}, headers=hdr)
    # private homes aren't listed or likable
    assert "Cats" not in client.get("/houses").text
    login_as(client, bob)
    bh = {"x-csrftoken": csrf(client, "/houses")}
    assert client.post(f"/api/homes/{home['id']}/like", headers=bh).status_code == 400
    login_as(client, alice)
    client.post(
        f"/homes/{home['id']}/settings",
        data={
            "_csrf_token": csrf(client, edit),
            "title": "Cats",
            "theme": "kraft",
            "is_public": "on",  # an older form: public means link only now
        },
    )
    assert "Cats" not in client.get("/houses").text
    with db.connect() as conn:
        conn.execute("UPDATE homes SET listing = 'listed' WHERE id = ?", (home["id"],))
    page = client.get("/houses")
    assert "Cats" in page.text and "Open houses" in page.text
    assert client.post(f"/api/homes/{home['id']}/like", headers=hdr).json()["error"]  # own home
    # bob likes (idempotently), the count shows, the list sorts, unliking works
    login_as(client, bob)
    assert client.post(f"/api/homes/{home['id']}/like", headers=bh).json() == {
        "liked": True,
        "count": 1,
    }
    assert client.post(f"/api/homes/{home['id']}/like", headers=bh).json()["count"] == 1
    assert 'aria-pressed="true"' in client.get("/houses?sort=liked").text
    assert 'aria-pressed="true"' in client.get("/user/alice@example.social/home/cats").text
    assert client.delete(f"/api/homes/{home['id']}/like", headers=bh).json() == {
        "liked": False,
        "count": 0,
    }
    # anonymous visitors see the count and a login link, and the API needs login
    logout(client)
    assert "Log in to like" in client.get("/houses").text
    anon = client.post(f"/api/homes/{home['id']}/like", headers=bh, follow_redirects=False)
    assert anon.status_code in (302, 401, 403)


def test_sticker_likes(client):
    alice, bob = make_user(), make_user("bob@example.social")
    login_as(client, alice)
    s = upload(client, ("cat.png", png_bytes()))["added"][0]
    with db.connect() as conn:
        # private stickers can't be liked, public ones can
        services.review(conn, None, s["id"], True)
        conn.execute("UPDATE stickers SET status = 'private' WHERE id = ?", (s["id"],))
    ah = {"x-csrftoken": csrf(client, "/library?tab=mine")}
    login_as(client, bob)
    bh = {"x-csrftoken": csrf(client, "/library")}
    assert client.post(f"/api/stickers/{s['id']}/like", headers=bh).status_code == 400
    with db.connect() as conn:
        conn.execute("UPDATE stickers SET status = 'public' WHERE id = ?", (s["id"],))
    assert client.post(f"/api/stickers/{s['id']}/like", headers=bh).json() == {
        "liked": True,
        "count": 1,
    }
    assert client.post(f"/api/stickers/{s['id']}/like", headers=bh).json()["count"] == 1
    page = client.get("/library")
    assert 'aria-pressed="true"' in page.text
    assert "Most liked" in page.text
    assert 'aria-pressed="true"' in client.get("/library?sort=liked").text
    # owners can't like their own, and see the count
    login_as(client, alice)
    assert client.post(f"/api/stickers/{s['id']}/like", headers=ah).status_code == 400
    assert "♥ 1" in client.get("/library?tab=mine").text
    login_as(client, bob)
    assert client.delete(f"/api/stickers/{s['id']}/like", headers=bh).json()["count"] == 0
    logout(client)
    assert "Log in to like" in client.get("/library").text


def test_review_fixes(client, monkeypatch):
    import math

    from sticker_homes import config, mastodon, pipeline
    from sticker_homes.routes.auth import _safe_next

    # a public https site refuses the placeholder secret
    with pytest.raises(SystemExit):
        config._check_secret("https://sticker.homes", "change-me")
    config._check_secret("https://sticker.homes", "x" * 32)
    config._check_secret("http://localhost:8000", "change-me")

    # next= only accepts plain local paths
    assert _safe_next("/library?tab=mine") == "/library?tab=mine"
    for bad in ("/\\evil.example", "//evil.example", "https://evil.example", "/a\nb", None):
        assert _safe_next(bad) == "/"

    # instance hosts must be public names
    for bad in ("127.0.0.1", "localhost.localdomain"):
        with pytest.raises(mastodon.MastodonError):
            mastodon._require_public(bad)

    # non-finite numbers fall back to defaults
    assert pipeline.clamp("nan", 5, 270, 50) == 50
    assert pipeline.clamp(float("inf"), 5, 270, 50) == 50
    assert pipeline.clamp("x", 5, 270, 50) == 50
    assert pipeline.clamp(1e9, 5, 270, 50) == 270
    assert math.isfinite(pipeline.clean_fx({"hue": "nan", "sepia": None})["hue"])

    # a renamed/re-registered account takes over a stale acct instead of failing
    def acct(remote_id):
        return mastodon.RemoteAccount(remote_id, "alice", "Alice", "", "https://x.social/@a", None)

    with db.connect() as conn:
        first = services.upsert_user(conn, "x.social", acct("1"))
        second = services.upsert_user(conn, "x.social", acct("2"))
        assert second["acct"] == "alice@x.social" and second["id"] != first["id"]

    # editing a public sticker sends it back to review; CC BY still needs a credit
    alice = make_user("ed@example.social")
    login_as(client, alice)
    s = upload(client, ("cat.png", png_bytes()))["added"][0]
    with db.connect() as conn:
        services.review(conn, None, s["id"], True)
        edited = services.update_sticker(conn, alice, s["id"], name="Other name")
        assert edited["status"] == "pending"
        with pytest.raises(services.InputError):
            services.update_sticker(conn, alice, s["id"], license="cc-by")

    # another user's home settings don't leak its URL
    login_as(client, make_user("eve@example.social"))
    r = client.post(
        f"/homes/{1}/settings",
        data={"_csrf_token": csrf(client, "/homes"), "title": "x"},
        follow_redirects=False,
    )
    assert r.headers.get("location", "/homes") == "/homes"


def test_homepage_home(client, monkeypatch):
    alice = make_user()
    login_as(client, alice)
    cat = upload(client, ("cat.png", png_bytes()))["added"][0]
    dog = upload(client, ("dog.png", png_bytes((20, 90, 200, 255))))["added"][0]
    fan = make_user("bob@example.social")
    with db.connect() as conn:
        ids = []
        for title, sticker, public in (
            ("Loved", cat, True),
            ("Picked", dog, True),
            ("Secret", dog, False),
        ):
            home = services.create_home(conn, alice, title)
            services.add_home_stickers(conn, alice, home["id"], [sticker["id"]])
            conn.execute(
                "UPDATE homes SET is_public = ?, listing = 'listed' WHERE id = ?",
                (public, home["id"]),
            )
            ids.append(home["id"])
        services.set_home_like(conn, fan, ids[0], True)

        def shown(ref):
            return services.homepage_home(conn, ref)["title"]

        assert shown("") == "Loved"
        path = "/user/alice@example.social/home/picked"
        assert shown(path) == "Picked"
        assert shown("https://sticker.homes/user/alice%40example.social/home/picked/") == "Picked"
        for bad in ("/user/alice@example.social/home/secret", "/user/x/home/y", "nonsense"):
            assert shown(bad) == "Loved"

    logout(client)
    monkeypatch.setattr(settings, "homepage_home", path)
    hero = client.get("/").text.split("From a pile of PNGs")[0]
    assert dog["sha"] in hero and cat["sha"] not in hero and path in hero


def test_footer_links_source_and_verifies_mastodon(client):
    page = client.get("/").text
    assert 'rel="me" href="https://mastodon.art/@stickerhomes"' in page
    assert 'href="https://github.com/Granitosaurus/sticker.homes"' in page


def test_guide_page(client):
    r = client.get("/guide")
    assert r.status_code == 200
    # Works under the CSP: nothing inline, only our own scripts.
    assert " style=" not in r.text and "<style" not in r.text and " onclick" not in r.text
    # Every figure has a scene, every control drives a figure, every modal button has a modal.
    static = Path(render.__file__).parent / "static" / "guide"
    scenes = re.search(r"return \{(hero, .*)\};", (static / "scenes.js").read_text())[1]
    figures = set(re.findall(r'data-scene="(\w+)"', r.text))
    assert figures and figures <= {s.split(":")[0].strip() for s in scenes.split(",")}
    assert set(re.findall(r'data-stage="(\w+)"', r.text)) <= figures
    assert {i for i in re.findall(r'data-open="([\w-]+)"', r.text)} <= set(
        re.findall(r'<dialog id="([\w-]+)"', r.text)
    )
    anchors = re.findall(r'"#([a-z]+)", "I', (static / "scenes.js").read_text())
    assert len(anchors) == 5 and all(f'id="{a}"' in r.text for a in anchors)
    # The scripts and the vendored three.js they import are served.
    for name in ("guide/guide.js", "guide/kit.js", "guide/scenes.js"):
        assert client.get(f"/static/{name}").status_code == 200
    vendored = re.search(r'from "\.\./(vendor/[^"]+)"', (static / "kit.js").read_text())[1]
    assert client.get(f"/static/{vendored}").status_code == 200
    # Findable: nav and footer, homepage, about, sitemap.
    assert client.get("/").text.count('href="/guide"') == 3
    assert 'href="/guide"' in client.get("/about").text
    assert "/guide</loc>" in client.get("/sitemap.xml").text


def test_terms_page_is_linked_from_footer_login_and_upload(client, monkeypatch):
    r = client.get("/terms")
    assert r.status_code == 200
    assert "Terms of service" in r.text and 'href="/claims"' in r.text
    assert "mailto:" not in r.text
    monkeypatch.setattr(settings, "contact_email", "abuse@example.org")
    assert 'href="mailto:abuse@example.org"' in client.get("/terms").text
    # Footer (every page), the login page and the upload form point at it.
    assert 'href="/terms"' in client.get("/").text
    assert "By logging in you agree" in client.get("/auth/login").text
    login_as(client, make_user())
    assert "By uploading you agree" in client.get("/library?tab=mine").text
    assert "/terms</loc>" in client.get("/sitemap.xml").text


def _built_sheet(client, owner, sticker_id):
    """A public home of `owner` with one built sheet holding the sticker."""
    with db.connect() as conn:
        home = services.create_home(conn, owner, "Show")
        services.add_home_stickers(conn, owner, home["id"], [sticker_id])
        sheet = services.create_sheet(conn, owner, home["id"])
        export = services.request_export(conn, owner, sheet["id"])
        services.claim_next_export(conn)
        services.finish_export(conn, export["id"], {"pages": 1, "placed": 1})
        services.update_home(
            conn,
            owner,
            home["id"],
            title="Show",
            blurb="",
            theme="meadow",
            emoji="",
            is_public=True,
        )
        home = services.get_home(conn, home["id"])
    job_dir = settings.export_dir / str(export["id"])
    job_dir.mkdir(parents=True)
    (job_dir / "sheet.pdf").write_bytes(b"%PDF-1.4 test")
    return home, export


@pytest.mark.parametrize("how", ["hide", "remove", "delete"])
def test_taken_down_stickers_leave_built_pdfs(client, how):
    alice = make_user()
    login_as(client, alice)
    s = upload(client, ("a.png", png_bytes()))["added"][0]
    home, export = _built_sheet(client, alice, s["id"])
    url = f"/exports/{export['id']}/sheet.pdf"
    logout(client)
    r = client.get(url)
    assert r.status_code == 200 and "no-cache" in r.headers["cache-control"]
    with db.connect() as conn:
        if how == "hide":
            services.set_sticker_hidden(conn, s["id"], True)
        elif how == "remove":
            services.remove_home_stickers(conn, alice, home["id"], [s["id"]])
        else:
            services.delete_sticker(conn, alice, s["id"])
    assert client.get(url).status_code == 404
    assert url not in client.get(services.home_url(home)).text
    login_as(client, alice)  # the owner keeps their own build
    assert client.get(url).status_code == 200


def test_withdrawn_sticker_is_not_served_through_someone_elses_home(client):
    alice, bob = make_user(), make_user("bob@example.social")
    login_as(client, alice)
    s = upload(client, ("a.png", png_bytes()))["added"][0]
    with db.connect() as conn:
        services.review(conn, None, s["id"], True)
    _, export = _built_sheet(client, bob, s["id"])
    logout(client)
    assert client.get(f"/img/{s['sha']}.png").status_code == 200
    with db.connect() as conn:
        services.withdraw_sticker(conn, alice, s["id"])
    assert client.get(f"/img/{s['sha']}.png").status_code == 404
    assert client.get(f"/exports/{export['id']}/sheet.pdf").status_code == 404


def test_reads_do_not_wait_for_the_writer(client):
    with db.connect() as writer:
        writer.execute("UPDATE users SET banned = banned")
        assert client.get("/houses").status_code == 200
    with db.read() as conn, pytest.raises(sqlite3.OperationalError):
        conn.execute("UPDATE users SET banned = 1")


def test_login_does_not_hold_the_database_while_calling_out(client, fake, monkeypatch):
    from sticker_homes import mastodon

    def exchange_code(app, code):
        with db.connect():  # would time out if the handler held the lock
            pass
        return "token-for-abc"

    monkeypatch.setattr(mastodon, "exchange_code", exchange_code)
    fake.accounts["token-for-abc"] = mastodon.RemoteAccount(
        "7", "eve", "Eve", "", "https://ex.social/@eve", None
    )
    token = csrf(client, "/auth/login")
    client.post(
        "/auth/login", data={"instance": "ex.social", "_csrf_token": token}, follow_redirects=False
    )
    state = client.get_session_data()["oauth"]["state"]
    client.get(f"/auth/callback?code=abc&state={state}", follow_redirects=False)
    with db.read() as conn:
        assert services.get_user_by_acct(conn, "eve@ex.social")


def test_small_preview_is_capped_and_budgeted(client, monkeypatch):
    import io

    from PIL import Image

    login_as(client, make_user())
    s = upload(client, ("a.png", png_bytes()))["added"][0]

    def preview(size):
        d = json.dumps({"sticker": s["id"], "size": size, "fx": {}, "border": {"offset": 8}})
        return client.get("/api/preview", params={"d": d})

    r = preview(5)
    assert r.status_code == 200
    assert max(Image.open(io.BytesIO(r.content)).size) < 800
    monkeypatch.setattr(render, "PREVIEW_RENDERS_PER_MINUTE", 1)
    assert preview(6).status_code == 429
    assert preview(5).status_code == 200  # cached: costs nothing


def test_large_bodies_only_on_upload_routes(client):
    login_as(client, make_user())
    token = csrf(client)
    big = "x" * (2 * 1024 * 1024)
    r = client.post("/api/stickers/bulk", json={"action": big}, headers={"x-csrftoken": token})
    assert r.status_code == 413
    # noise doesn't compress: a file well over the 1 MB default
    import io
    import os

    from PIL import Image

    buf = io.BytesIO()
    Image.frombytes("RGB", (800, 800), os.urandom(800 * 800 * 3)).save(buf, "PNG")
    assert len(buf.getvalue()) > 1024 * 1024
    assert len(upload(client, ("noise.png", buf.getvalue()))["added"]) == 1


def test_interrupted_build_is_retried_once(client):
    login_as(client, make_user())
    s = upload(client, ("a.png", png_bytes()))["added"][0]
    with db.connect() as conn:
        user = services.get_user_by_acct(conn, "alice@example.social")
        home = services.create_home(conn, user, "H")
        services.add_home_stickers(conn, user, home["id"], [s["id"]])
        sheet = services.create_sheet(conn, user, home["id"])
        export = services.request_export(conn, user, sheet["id"])
        for expected in ("queued", "failed"):
            services.claim_next_export(conn)
            services.recover_exports(conn)
            assert services.get_export(conn, export["id"])["status"] == expected


def test_old_builds_are_trimmed_to_the_quota(client, monkeypatch):
    monkeypatch.setattr(settings, "export_quota_mb", 1)
    login_as(client, make_user())
    s = upload(client, ("a.png", png_bytes()))["added"][0]
    with db.read() as conn:
        user = services.get_user_by_acct(conn, "alice@example.social")
    ids = []
    for _ in range(3):
        _, export = _built_sheet(client, user, s["id"])
        (settings.export_dir / str(export["id"]) / "p1.png").write_bytes(bytes(700 * 1024))
        ids.append(export["id"])
    with db.connect() as conn:
        assert services.trim_exports(conn, user["id"]) == 2
    assert [(settings.export_dir / str(i)).exists() for i in ids] == [False, False, True]


@pytest.mark.parametrize("mouth", [0, 15, 25])
def test_contour_border_draws_no_line_inside_the_sticker(mouth):
    from PIL import ImageDraw

    from sticker_homes import pipeline

    # A thick C: the 3 mm offset closes over its mouth, leaving a pocket inside.
    art = Image.new("RGBA", (500, 500), (0, 0, 0, 0))
    draw = ImageDraw.Draw(art)
    draw.ellipse((0, 0, 499, 499), fill=(255, 0, 0, 255))
    draw.ellipse((100, 100, 399, 399), fill=(0, 0, 0, 0))
    draw.rectangle((250, 250 - mouth, 499, 250 + mouth), fill=(0, 0, 0, 0))
    spec = pipeline.Spec(name="c", path=None, size_mm=50, count=1, border={"offset": 3})
    out = pipeline.prepare(spec, pipeline.Options(), img=art)

    px = np.asarray(out.image)
    h, w = out.shape.shape
    middle = px[h // 4 : 3 * h // 4, w // 4 : 3 * w // 4]
    dark = (middle[..., 3] > 128) & (middle[..., :3].max(axis=-1) < 128)
    assert not dark.any()
    assert out.shape[h // 2, w // 2]  # nothing else gets nested in the pocket


def test_fill_shares_the_page_instead_of_repeating_the_smallest():
    from sticker_homes import pipeline

    opts = pipeline.Options(fill=True, angle_step=90, workers=2)
    art = Image.new("RGBA", (400, 400), (255, 0, 0, 255))
    stickers = [
        (pipeline.prepare(pipeline.Spec(name=n, path=None, size_mm=mm, count=1), opts, img=art), 1)
        for n, mm in (("big", 60), ("small", 20))
    ]
    [page] = pipeline.nest(stickers, opts)
    placed = [st.name for st, *_ in page]
    # Rounds of one each while both fit; only then do small ones take the gaps.
    assert placed.count("big") >= 5
    assert placed.count("small") < 3 * placed.count("big")


def test_sticker_detail_and_library_link(client):
    alice = make_user()
    login_as(client, alice)
    shared = upload(client, ("shared.png", png_bytes()))["added"][0]
    mine = upload(client, ("secret.png", png_bytes((0, 0, 255, 255))))["added"][0]
    with db.connect() as conn:
        conn.execute(
            "UPDATE stickers SET status = 'public', tags = 'cat' WHERE id = ?", (shared["id"],)
        )
        home = services.create_home(conn, alice, "Show")
        services.add_home_stickers(conn, alice, home["id"], [shared["id"], mine["id"]])
        services.update_home(
            conn,
            alice,
            home["id"],
            title="Show",
            blurb="",
            theme="meadow",
            emoji="",
            is_public=True,
        )
        details = {
            s["id"]: services.sticker_detail(s) for s in services.home_stickers(conn, home["id"])
        }
    # a licence and library link are only offered for stickers that are in the library
    assert details[shared["id"]]["public"] and details[shared["id"]]["license"] == "CC0"
    assert not details[mine["id"]]["public"] and details[mine["id"]]["license"] == ""

    logout(client)
    page = client.get("/user/alice@example.social/home/show").text
    assert page.count("data-detail=") == 2 and 'id="stickerdetail"' in page

    page = client.get(f"/library?sticker={shared['id']}").text
    assert "sticker-tile highlight" in page
    # shown even when the current search wouldn't list it
    assert "sticker-tile highlight" in client.get(f"/library?q=zzzz&sticker={shared['id']}").text
    # a private or unknown sticker is never pulled into the library
    for sid in (mine["id"], 999999):
        page = client.get(f"/library?sticker={sid}").text
        assert "sticker-tile highlight" not in page and "secret" not in page


def test_sticker_ids_are_never_reused(client):
    # A printed QR code points at an id for good: deleting the newest sticker must not
    # hand its id to the next one (plain sqlite rowids would).
    alice = make_user()
    login_as(client, alice)
    first = upload(client, ("a.png", png_bytes()))["added"][0]
    with db.connect() as conn:
        services.delete_sticker(conn, alice, first["id"])
    second = upload(client, ("b.png", png_bytes((0, 255, 0, 255))))["added"][0]
    assert second["id"] > first["id"]


def test_short_sticker_link_redirects_to_the_library(client):
    r = client.get("/s/42", follow_redirects=False)
    assert r.status_code in (301, 302, 307) and r.headers["location"] == "/library?sticker=42"
    # an unknown or private sticker lands on the library with a note, not an error page
    page = client.get("/s/42", follow_redirects=True).text
    assert "isn&#39;t in the public library" in page or "isn't in the public library" in page


def test_sticker_description(client):
    alice = make_user()
    login_as(client, alice)
    s = upload(client, ("cat.png", png_bytes()))["added"][0]
    h = {"x-csrftoken": csrf(client, "/library?tab=mine")}
    r = client.patch(
        f"/api/stickers/{s['id']}",
        json={"description": "  Drawn on a  train.\n\x00Enjoy!  " + "x" * 400},
        headers=h,
    )
    text = r.json()["sticker"]["description"]
    assert text.startswith("Drawn on a train. Enjoy!") and len(text) == services.DESCRIPTION_MAX
    with db.connect() as conn:
        conn.execute("UPDATE stickers SET status = 'public' WHERE id = ?", (s["id"],))
    # the popup shows it, and editing it sends a public sticker back to review
    with db.read() as conn:
        detail = services.sticker_detail(services.get_sticker(conn, s["id"]))
    assert detail["description"] == text
    r = client.patch(f"/api/stickers/{s['id']}", json={"description": "new"}, headers=h)
    assert r.json()["sticker"]["status"] == "pending"


def test_back_print_puts_a_code_behind_each_big_enough_sticker():
    import numpy as np

    from sticker_homes import backprint, pipeline

    opts = pipeline.Options(backprint=True, qr_base="https://sticker.homes", workers=1, dpi=360)
    art = Image.new("RGBA", (400, 400), (255, 0, 0, 255))
    big = pipeline.prepare(pipeline.Spec(name="big", path=None, size_mm=40, count=1), opts, img=art)
    tiny = pipeline.prepare(pipeline.Spec(name="t", path=None, size_mm=3, count=1), opts, img=art)
    big, tiny = (
        pipeline.replace(big, sticker_id=35),
        pipeline.replace(tiny, sticker_id=36),
    )
    W, H = 400, 600
    pg = [(big, 0, 10.0, 20.0), (tiny, 0, 60.0, 20.0)]
    back, placed, skipped = backprint.render_back(pg, opts, (W * 4, H * 4))
    assert (placed, skipped) == (1, 1)
    dark = np.asarray(back.convert("L")) < 128
    ys, xs = np.nonzero(dark)
    # mirrored across the page: the front sticker sits at x = 10 mm .. 50 mm
    mm = 360 / 25.4
    cx_back = (xs.min() + xs.max()) / 2
    expect = W * 4 - (10 + 20) * mm
    assert abs(cx_back - expect) < 3 * mm
    # a version-2 code at 4 dots per module is 100 dots (~7 mm) wide
    assert xs.max() - xs.min() + 1 == 100
    assert backprint.code_url("https://sticker.homes/", 35) == "HTTPS://STICKER.HOMES/S/35"


def test_back_print_option_only_changes_the_spec_when_on(client):
    alice = make_user()
    login_as(client, alice)
    s = upload(client, ("a.png", png_bytes()))["added"][0]
    with db.connect() as conn:
        home = services.create_home(conn, alice, "H")
        services.add_home_stickers(conn, alice, home["id"], [s["id"]])
        sheet = services.create_sheet(conn, alice, home["id"])
        plain = services.export_spec(conn, sheet)
        # off: same spec as before the option existed, so old builds stay "current"
        assert "backprint" not in plain["options"] and "qr_base" not in plain
        assert all("id" not in it for it in plain["items"])
        sheet = services.get_sheet(conn, sheet["id"])
        services.save_sheet_items(
            conn, alice, sheet["id"], [{"sticker": s["id"], "size": 40}], {"backprint": True}
        )
        spec = services.export_spec(conn, services.get_sheet(conn, sheet["id"]))
    assert spec["options"]["backprint"] is True and spec["qr_base"]
    assert [it["id"] for it in spec["items"]] == [s["id"]]


def test_migration_to_autoincrement_keeps_data_and_triggers(client):
    alice = make_user()
    login_as(client, alice)
    s = upload(client, ("cat.png", png_bytes()))["added"][0]
    # turn the database back into v6: a plain-rowid stickers table, no description column
    raw = sqlite3.connect(settings.db_path)
    raw.execute("PRAGMA foreign_keys=OFF")
    plain = db.STICKERS_TABLE.format(name="stickers_plain").replace(" AUTOINCREMENT", "")
    plain = "\n".join(line for line in plain.splitlines() if "description" not in line)
    raw.execute(plain.replace(" IF NOT EXISTS", ""))
    cols = "id, owner_id, image_sha, name, tags, source_url, credit, license, status, created_at"
    raw.execute(f"INSERT INTO stickers_plain ({cols}) SELECT {cols} FROM stickers")
    for (name,) in raw.execute(  # the same triggers the migration has to cope with
        "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name != 'stickers'"
        " AND sql LIKE '%stickers%'"
    ).fetchall():
        raw.execute(f'DROP TRIGGER "{name}"')
    raw.execute("DROP TABLE stickers")
    raw.execute("ALTER TABLE stickers_plain RENAME TO stickers")
    raw.executescript(db.SCHEMA_POST)  # back on the new table, as a real v6 database has them
    raw.execute("PRAGMA user_version = 6")
    raw.commit()
    raw.close()

    db.init_db()
    with db.connect() as conn:
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'stickers'").fetchone()
        assert "AUTOINCREMENT" in sql["sql"]
        triggers = {
            r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        }
        assert {"stickers_fts_ai", "cdn_sticker_delete", "cdn_home_change"} <= triggers
        assert services.get_sticker(conn, s["id"])["description"] == ""
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM stickers_fts WHERE stickers_fts MATCH 'cat'"
            ).fetchone()["n"]
            == 1
        )
