from conftest import login_as, logout, make_user, png_bytes, upload

from sticker_homes import cdn, db, services
from sticker_homes.config import settings


def _public_sticker(client, user, color=(220, 60, 60, 255), name="cat.png"):
    login_as(client, user)
    s = upload(client, (name, png_bytes(color)))["added"][0]
    with db.connect() as conn:
        conn.execute("UPDATE stickers SET status = 'public' WHERE id = ?", (s["id"],))
        conn.execute("DELETE FROM cdn_purge")
    return s


def _set_public(conn, user, home, on):
    services.update_home(
        conn, user, home["id"], title="Show", blurb="", theme="meadow", emoji="", is_public=on
    )


def _queued() -> set[str]:
    with db.read() as conn:
        return {r["sha"] for r in conn.execute("SELECT sha FROM cdn_purge")}


def test_public_image_is_edge_cacheable_and_cookie_free(client):
    s = _public_sticker(client, make_user())
    # logged in: the session middleware would re-set its cookie on every response
    resp = client.get(f"/img/{s['sha']}.png")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "public, max-age=3600, s-maxage=3600"
    assert resp.headers["etag"] == f'"{s["sha"]}.png"'
    assert "set-cookie" not in resp.headers
    # a first-time anonymous visitor would get the CSRF cookie
    logout(client)
    client.cookies.clear()
    resp = client.get(f"/img/{s['sha']}.webp")
    assert resp.status_code == 200 and "set-cookie" not in resp.headers
    # revalidation
    resp = client.get(f"/img/{s['sha']}.webp", headers={"if-none-match": f'"{s["sha"]}.webp"'})
    assert resp.status_code == 304 and resp.content == b""
    assert resp.headers["cache-control"].startswith("public")
    # pages still set their cookies
    assert "set-cookie" in client.get("/").headers


def test_private_and_missing_images_stay_out_of_shared_caches(client):
    alice = make_user()
    login_as(client, alice)
    s = upload(client, ("secret.png", png_bytes()))["added"][0]
    resp = client.get(f"/img/{s['sha']}.png")
    assert resp.status_code == 200 and resp.headers["cache-control"] == "private, max-age=3600"
    logout(client)
    for path in (f"/img/{s['sha']}.png", "/img/nope.png", f"/img/{'0' * 64}.png"):
        resp = client.get(path)
        assert resp.status_code == 404 and resp.headers["cache-control"] == "no-store", path


def test_download_names_the_file_and_keeps_access_rules(client):
    alice, bob = make_user(), make_user("bob@example.social")
    s = _public_sticker(client, alice)
    resp = client.get(f"/img/{s['sha']}.png", params={"dl": 'Grumpy Cat! "x"\r\nX: y'})
    assert resp.status_code == 200 and resp.content[:4] == b"\x89PNG"
    assert resp.headers["content-disposition"] == 'attachment; filename="grumpy-cat-x-x-y.png"'
    assert resp.headers["cache-control"].startswith("private")
    assert (
        client.get(f"/img/{s['sha']}.png?dl=")
        .headers["content-disposition"]
        .endswith('filename="sticker.png"')
    )
    # a private image downloads for its owner only
    login_as(client, alice)
    mine = upload(client, ("mine.png", png_bytes((0, 0, 255, 255))))["added"][0]
    assert client.get(f"/img/{mine['sha']}.png?dl=mine").status_code == 200
    login_as(client, bob)
    assert client.get(f"/img/{mine['sha']}.png?dl=mine").status_code == 404


def test_download_button_in_sticker_popup(client):
    s = _public_sticker(client, make_user())
    page = client.get(f"/library?sticker={s['id']}").text
    assert 'data-sd="download" download' in page


def test_visibility_drops_are_queued(client):
    alice, bob = make_user(), make_user("bob@example.social")
    shared = _public_sticker(client, alice)
    login_as(client, alice)
    mine = upload(client, ("mine.png", png_bytes((0, 0, 255, 255))))["added"][0]
    with db.connect() as conn:
        home = services.create_home(conn, alice, "Show")
        services.add_home_stickers(conn, alice, home["id"], [shared["id"], mine["id"]])
        _set_public(conn, alice, home, True)
        conn.execute("DELETE FROM cdn_purge")
        # going private queues everything in the home
        _set_public(conn, alice, home, False)
    assert _queued() == {shared["sha"], mine["sha"]}

    with db.connect() as conn:
        conn.execute("DELETE FROM cdn_purge")
        services.set_sticker_hidden(conn, shared["id"], True)
    assert _queued() == {shared["sha"]}

    with db.connect() as conn:
        conn.execute("DELETE FROM cdn_purge")
        services.set_banned(conn, "alice@example.social", True)
    assert _queued() == {shared["sha"], mine["sha"]}

    with db.connect() as conn:
        conn.execute("DELETE FROM cdn_purge")
        services.set_banned(conn, "alice@example.social", False)
        conn.execute("UPDATE stickers SET hidden = 0")
        # unrelated edits queue nothing
        conn.execute("UPDATE stickers SET name = 'renamed'")
    assert _queued() == set()

    # removing a sticker from a public home, and deleting a home (cascade)
    with db.connect() as conn:
        _set_public(conn, alice, home, True)
        services.remove_home_stickers(conn, alice, home["id"], [mine["id"]])
    assert _queued() == {mine["sha"]}
    with db.connect() as conn:
        conn.execute("DELETE FROM cdn_purge")
        services.delete_home(conn, alice, home["id"])
    assert _queued() == {shared["sha"]}
    assert bob  # bob never touches anything


def test_flush_purges_only_images_that_are_no_longer_public(client, monkeypatch):
    alice = make_user()
    gone = _public_sticker(client, alice)
    kept = _public_sticker(client, alice, (0, 200, 0, 255), "green.png")
    with db.connect() as conn:
        services.set_sticker_hidden(conn, gone["id"], True)
        conn.execute("INSERT INTO cdn_purge (sha) VALUES (?)", (kept["sha"],))
    calls = []
    monkeypatch.setattr(cdn, "purge_urls", calls.append)

    # without purge settings the queue is just emptied
    assert cdn.flush() == 0 and calls == [] and _queued() == set()

    monkeypatch.setattr(settings, "cdn_zone_id", "zone")
    monkeypatch.setattr(settings, "cdn_api_token", "token")
    with db.connect() as conn:
        services.set_sticker_hidden(conn, gone["id"], False)
        services.set_sticker_hidden(conn, gone["id"], True)
        conn.execute("INSERT INTO cdn_purge (sha) VALUES (?)", (kept["sha"],))
    assert cdn.flush() == 1
    assert calls == [
        [f"http://testserver/img/{gone['sha']}.png", f"http://testserver/img/{gone['sha']}.webp"]
    ]
    assert _queued() == set()


def test_failed_purge_keeps_the_queue(client, monkeypatch):
    alice = make_user()
    s = _public_sticker(client, alice)
    monkeypatch.setattr(settings, "cdn_zone_id", "zone")
    monkeypatch.setattr(settings, "cdn_api_token", "token")
    monkeypatch.setattr(cdn, "_retry_at", 0.0)
    replies = []

    def fake_request(method, url, **kw):
        replies.append((url, kw["json"], kw["headers"]))
        return cdn.outbound.Reply(403, cdn.httpx.Headers(), b'{"success":false}')

    monkeypatch.setattr(cdn.outbound, "request", fake_request)
    with db.connect() as conn:
        services.set_sticker_hidden(conn, s["id"], True)
    assert cdn.flush() == 0
    assert replies[0][0] == "https://api.cloudflare.com/client/v4/zones/zone/purge_cache"
    assert replies[0][2] == {"Authorization": "Bearer token"}
    assert _queued() == {s["sha"]}
    # backs off instead of hammering the API every loop
    assert cdn.flush() == 0 and len(replies) == 1

    monkeypatch.setattr(cdn, "_retry_at", 0.0)
    monkeypatch.setattr(
        cdn.outbound,
        "request",
        lambda *a, **kw: cdn.outbound.Reply(200, cdn.httpx.Headers(), b'{"success": true}'),
    )
    assert cdn.flush() == 1 and _queued() == set()


def test_edge_ttl_is_capped_without_purge(client, monkeypatch):
    monkeypatch.setattr(settings, "cdn_edge_ttl", 604800)
    assert settings.image_edge_ttl == 3600
    monkeypatch.setattr(settings, "cdn_zone_id", "zone")
    monkeypatch.setattr(settings, "cdn_api_token", "token")
    assert settings.image_edge_ttl == 604800
    s = _public_sticker(client, make_user())
    resp = client.get(f"/img/{s['sha']}.png")
    assert resp.headers["cache-control"] == "public, max-age=3600, s-maxage=604800"
