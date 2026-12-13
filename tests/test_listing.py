"""Public homes are link-only unless an admin approves a directory listing."""

import sqlite3

from conftest import csrf, login_as, logout, make_user, png_bytes, upload

from sticker_homes import db, services
from sticker_homes.config import settings

HOME = "/user/alice@example.social/home/cats"
NOINDEX = '<meta name="robots" content="noindex" />'


def _in_directories(client) -> dict[str, bool]:
    """Is alice's Cats home in each place homes are listed? (asked anonymously)"""
    return {
        "houses": HOME in client.get("/houses").text,
        "liked": HOME in client.get("/houses?sort=liked").text,
        "profile": HOME in client.get("/user/alice@example.social").text,
        "front": HOME in client.get("/").text,
        "sitemap": HOME in client.get("/sitemap.xml").text,
    }


def _settings(client, home_id: int, visibility: str):
    return client.post(
        f"/homes/{home_id}/settings",
        data={
            "_csrf_token": csrf(client, HOME + "/edit"),
            "title": "Cats",
            "theme": "kraft",
            "visibility": visibility,
        },
    )


def _home():
    with db.read() as conn:
        return services.get_home_by_path(conn, "alice@example.social", "cats")


def test_listing_needs_admin_approval_and_unlisted_stays_shareable(client):
    alice, admin = make_user(), make_user("root@example.social", admin=True)
    login_as(client, alice)
    mine = upload(client, ("cat.png", png_bytes()))["added"][0]
    lib = upload(client, ("dog.png", png_bytes((0, 0, 200, 255))))["added"][0]
    with db.connect() as conn:
        conn.execute("UPDATE stickers SET status = 'public' WHERE id = ?", (lib["id"],))

    # the new-home form offers the choice; private is the default
    form = client.get("/homes").text
    assert (
        'name="visibility" value="private" class="radio radio-sm radio-primary mt-0.5" checked'
        in (form)
    )
    r = client.post(
        "/homes",
        data={"_csrf_token": csrf(client, "/homes"), "title": "Cats", "visibility": "unlisted"},
        follow_redirects=False,
    )
    assert r.headers["location"] == HOME + "/edit"
    home = _home()
    assert home["is_public"] and home["listing"] == "unlisted"
    hdr = {"x-csrftoken": csrf(client, HOME + "/edit")}
    client.post(f"/api/homes/{home['id']}/stickers", json={"add": [mine["id"]]}, headers=hdr)
    assert "link only" in client.get("/homes").text

    # link only: anyone with the link sees it (and its images), no directory lists it,
    # and search engines are asked not to index it
    logout(client)
    page = client.get(HOME)
    assert page.status_code == 200 and NOINDEX in page.text
    assert client.get(f"/img/{mine['sha']}.webp").status_code == 200
    assert not any(_in_directories(client).values())

    # asking to be listed queues it; still unlisted until an admin decides
    login_as(client, alice)
    _settings(client, home["id"], "listed")
    assert _home()["listing"] == "pending"
    assert "Waiting for an admin" in client.get(HOME + "/edit").text
    logout(client)
    assert not any(_in_directories(client).values())
    assert NOINDEX in client.get(HOME).text

    # only admins can decide (the admin area 404s for everyone else)
    login_as(client, alice)
    r = client.post(
        f"/admin/listings/{home['id']}",
        data={"_csrf_token": csrf(client, "/"), "decision": "approve"},
    )
    assert r.status_code == 404 and _home()["listing"] == "pending"

    # the admin queue shows the owner's own (unreviewed) stickers, not library ones
    login_as(client, admin)
    dash = client.get("/admin").text
    assert f'action="/admin/listings/{home["id"]}"' in dash
    queue = dash.split('id="listings"')[1].split('id="claims"')[0]
    assert "1 not in the public library" in queue and mine["sha"] in queue

    # declined: note reaches the owner; saving other settings doesn't re-ask
    client.post(
        f"/admin/listings/{home['id']}",
        data={"_csrf_token": csrf(client, "/admin"), "decision": "reject", "note": "fan art"},
    )
    assert _home()["listing"] == "rejected" and _home()["listing_note"] == "fan art"
    login_as(client, alice)
    edit = client.get(HOME + "/edit").text
    assert "fan art" in edit
    assert 'value="unlisted" class="radio radio-sm radio-primary mt-0.5" checked' in edit
    _settings(client, home["id"], "unlisted")
    assert _home()["listing"] == "rejected"
    logout(client)
    assert not any(_in_directories(client).values())

    # asking again, then approved: every directory lists it and indexing is allowed
    login_as(client, alice)
    _settings(client, home["id"], "listed")
    assert _home()["listing"] == "pending" and _home()["listing_note"] == ""
    login_as(client, admin)
    client.post(
        f"/admin/listings/{home['id']}",
        data={"_csrf_token": csrf(client, "/admin"), "decision": "approve"},
    )
    home = _home()
    assert home["listing"] == "listed" and home["listing_reviewed_by"] == admin["id"]
    # a decision only applies to a pending request
    r = client.post(
        f"/admin/listings/{home['id']}",
        data={"_csrf_token": csrf(client, "/admin"), "decision": "reject"},
        follow_redirects=True,
    )
    assert "waiting for a listing review" in r.text and _home()["listing"] == "listed"
    logout(client)
    assert all(_in_directories(client).values())
    assert NOINDEX not in client.get(HOME).text

    # adding library stickers keeps the listing; the owner's own sends it back for review
    login_as(client, alice)
    hdr = {"x-csrftoken": csrf(client, HOME + "/edit")}
    r = client.post(f"/api/homes/{home['id']}/stickers", json={"add": [lib["id"]]}, headers=hdr)
    assert not r.json()["problems"] and _home()["listing"] == "listed"
    other = upload(client, ("bird.png", png_bytes((0, 200, 0, 255))))["added"][0]
    r = client.post(f"/api/homes/{home['id']}/stickers", json={"add": [other["id"]]}, headers=hdr)
    assert "admin looks at it again" in r.json()["problems"][0]
    assert _home()["listing"] == "pending"
    logout(client)
    assert not any(_in_directories(client).values())
    assert client.get(HOME).status_code == 200

    # an approval doesn't survive going private: listing again is a fresh request
    with db.connect() as conn:
        services.review_listing(conn, admin, home["id"], True)
    login_as(client, alice)
    _settings(client, home["id"], "private")
    assert not _home()["is_public"] and _home()["listing"] == "unlisted"
    logout(client)
    assert client.get(HOME).status_code == 404
    login_as(client, alice)
    _settings(client, home["id"], "listed")
    assert _home()["listing"] == "pending"

    # a takedown or a ban drops a listed home from every directory
    with db.connect() as conn:
        services.review_listing(conn, admin, home["id"], True)
        services.set_home_hidden(conn, home["id"], True)
    logout(client)
    assert not any(_in_directories(client).values())
    with db.connect() as conn:
        services.set_home_hidden(conn, home["id"], False)
        conn.execute("UPDATE users SET banned = 1 WHERE id = ?", (alice["id"],))
    assert not any(_in_directories(client).values())


def test_front_page_featured_home_must_be_listed(client, monkeypatch):
    alice = make_user()
    login_as(client, alice)
    cat = upload(client, ("cat.png", png_bytes()))["added"][0]
    with db.connect() as conn:
        home = services.create_home(conn, alice, "Cats", visibility="unlisted")
        services.add_home_stickers(conn, alice, home["id"], [cat["id"]])
        assert services.homepage_home(conn, HOME) is None
    logout(client)
    monkeypatch.setattr(settings, "homepage_home", HOME)
    assert cat["sha"] not in client.get("/").text


def test_migration_keeps_library_only_homes_listed(client):
    """v6: public homes made only of library stickers stay listed; ones that show their
    owner's own stickers wait for an admin; private homes start unlisted."""
    alice = make_user()
    login_as(client, alice)
    mine = upload(client, ("cat.png", png_bytes()))["added"][0]
    lib = upload(client, ("dog.png", png_bytes((0, 0, 200, 255))))["added"][0]
    with db.connect() as conn:
        conn.execute("UPDATE stickers SET status = 'public' WHERE id = ?", (lib["id"],))
        ids = {}
        for title, stickers, public in (
            ("Library", [lib], True),
            ("Own", [lib, mine], True),
            ("Private", [lib], False),
        ):
            h = services.create_home(conn, alice, title)
            services.add_home_stickers(conn, alice, h["id"], [s["id"] for s in stickers])
            conn.execute("UPDATE homes SET is_public = ? WHERE id = ?", (public, h["id"]))
            ids[title] = h["id"]

    # turn the database back into v5: no listing columns
    raw = sqlite3.connect(settings.db_path)
    raw.execute("DROP INDEX homes_listing")
    for col in (
        "listing",
        "listing_note",
        "listing_requested_at",
        "listing_reviewed_by",
        "listing_reviewed_at",
    ):
        raw.execute(f"ALTER TABLE homes DROP COLUMN {col}")
    raw.execute("PRAGMA user_version = 5")
    raw.commit()
    raw.close()

    db.init_db()
    with db.read() as conn:
        got = {t: services.get_home(conn, i)["listing"] for t, i in ids.items()}
        assert conn.execute("PRAGMA user_version").fetchone()["user_version"] == 6
    assert got == {"Library": "listed", "Own": "pending", "Private": "unlisted"}
