"""Domain logic. Every function takes an open connection first; handlers stay thin."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import shutil
import sqlite3
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote

from . import bluesky, db, extract, generators, mastodon, pipeline, storage
from .config import settings

# ----------------------------------------------------------------------- users


def upsert_user(conn: sqlite3.Connection, instance: str, account: mastodon.RemoteAccount) -> dict:
    """Create or refresh a user from their profile. The OAuth token is deliberately not kept."""
    ts = db.iso(db.now())
    # Mastodon: user@server. Bluesky: the handle, which is already a domain name.
    acct = account.username if instance == bluesky.INSTANCE else f"{account.username}@{instance}"
    acct = acct.lower()
    # The acct is unique: a stale row that held this name (the account was renamed
    # or deleted and re-registered) gives it up.
    conn.execute(
        "UPDATE users SET acct = acct || '~' || id"
        " WHERE acct = ? AND NOT (instance = ? AND remote_id = ?)",
        (acct, instance, account.remote_id),
    )
    if account.partial:
        known = conn.execute(
            "SELECT display_name, avatar_url, account_created_at FROM users"
            " WHERE instance = ? AND remote_id = ?",
            (instance, account.remote_id),
        ).fetchone()
        if known:
            account = replace(
                account,
                display_name=known["display_name"],
                avatar_url=known["avatar_url"],
                created_at=known["account_created_at"],
            )
    conn.execute(
        """INSERT INTO users (instance, remote_id, acct, username, display_name, avatar_url,
                              profile_url, account_created_at, created_at, last_login_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(instance, remote_id) DO UPDATE SET
             acct=excluded.acct, username=excluded.username, display_name=excluded.display_name,
             avatar_url=excluded.avatar_url, profile_url=excluded.profile_url,
             account_created_at=excluded.account_created_at,
             last_login_at=excluded.last_login_at""",
        (
            instance,
            account.remote_id,
            acct,
            account.username,
            account.display_name,
            account.avatar_url,
            account.profile_url,
            account.created_at,
            ts,
            ts,
        ),
    )
    return conn.execute(
        "SELECT * FROM users WHERE instance = ? AND remote_id = ?", (instance, account.remote_id)
    ).fetchone()


def get_user(conn: sqlite3.Connection, user_id: int) -> dict | None:
    return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def get_user_by_acct(conn: sqlite3.Connection, acct: str) -> dict | None:
    acct = acct.strip().lstrip("@").lower()
    return conn.execute("SELECT * FROM users WHERE acct = ?", (acct,)).fetchone()


def is_admin(user: dict | None) -> bool:
    return bool(user) and bool(user["is_admin"]) and not user["banned"]


def set_admin(conn: sqlite3.Connection, acct: str, on: bool) -> dict | None:
    user = get_user_by_acct(conn, acct)
    if user:
        conn.execute("UPDATE users SET is_admin = ? WHERE id = ?", (int(on), user["id"]))
    return user


def set_banned(conn: sqlite3.Connection, acct: str, on: bool) -> dict | None:
    """Banning also takes the user's public stickers and homes off the site."""
    user = get_user_by_acct(conn, acct)
    if user:
        conn.execute("UPDATE users SET banned = ? WHERE id = ?", (int(on), user["id"]))
    return user


# Admins seed the public library in bulk, so their caps are this many times the normal ones
# (and they skip the hourly upload cap). The free-disk floor still applies to everyone.
ADMIN_LIMIT_FACTOR = 100


def usage(conn: sqlite3.Connection, user: dict) -> dict:
    factor = ADMIN_LIMIT_FACTOR if is_admin(user) else 1
    row = conn.execute(
        """SELECT COUNT(*) AS stickers, COALESCE(SUM(i.bytes), 0) AS bytes
           FROM stickers s JOIN images i ON i.sha = s.image_sha WHERE s.owner_id = ?""",
        (user["id"],),
    ).fetchone()
    return {
        "stickers": row["stickers"],
        "bytes": row["bytes"],
        "max_stickers": settings.user_max_stickers * factor,
        "max_bytes": settings.user_quota_mb * 1024 * 1024 * factor,
    }


# ------------------------------------------------------------- photo cut-outs
#
# Calls on the site's own Gemini key cost the site money, so they are counted per user
# and for the whole site over a rolling 24 hours (extractions table). A call is counted
# from the moment it starts, so parallel requests can't slip past the limit; one that
# never got an answer from the model is taken back. Calls on the user's own key are
# recorded (own_key = 1) but not limited here; the write rate limit still applies.

EXTRACT_WINDOW = timedelta(hours=24)


def _extractions_since(conn: sqlite3.Connection, user_id: int | None) -> list[str]:
    """Calls on the site's key in the window: one user's, or everyone's but admins'.

    Admins are never limited, and their calls don't use up the site-wide allowance
    either, so testing by an admin can't lock other people out. They are still priced.
    """
    since = db.iso(db.now() - EXTRACT_WINDOW)
    sql = "SELECT e.created_at FROM extractions e WHERE e.own_key = 0 AND e.created_at > ?"
    args: tuple = (since,)
    if user_id is not None:
        sql += " AND e.user_id = ?"
        args = (since, user_id)
    else:
        sql += (
            " AND NOT EXISTS (SELECT 1 FROM users u WHERE u.id = e.user_id"
            " AND u.is_admin = 1 AND u.banned = 0)"
        )
    return [r["created_at"] for r in conn.execute(sql + " ORDER BY e.created_at", args)]


def _frees_up(times: list[str], limit: int) -> str:
    """When the oldest counted call leaves the window, as 'about N hours'."""
    oldest = db.parse_iso(times[len(times) - limit]) if len(times) >= limit > 0 else None
    if oldest is None:
        return "later"
    hours = max(1, round((oldest + EXTRACT_WINDOW - db.now()).total_seconds() / 3600))
    return f"in about {hours} hour{'s' * (hours != 1)}"


def extract_allowance(conn: sqlite3.Connection, user: dict) -> dict:
    """How many cut-outs this user has left on the site's key (None: no limit)."""
    if not settings.gemini_api_key:
        return {"site_key": False, "left": 0, "limit": 0}
    if is_admin(user):
        return {"site_key": True, "left": None, "limit": None}
    mine = len(_extractions_since(conn, user["id"]))
    site = len(_extractions_since(conn, None))
    left = max(0, min(settings.extract_per_day - mine, settings.extract_site_per_day - site))
    return {"site_key": True, "left": left, "limit": settings.extract_per_day}


def start_extraction(conn: sqlite3.Connection, user: dict, own_key: bool) -> int:
    """Count a cut-out before calling the model; raises InputError past the limits."""
    if not own_key:
        if not settings.gemini_api_key:
            raise InputError("Cut-outs need your own Gemini API key here.")
        if not is_admin(user):
            mine = _extractions_since(conn, user["id"])
            if len(mine) >= settings.extract_per_day:
                raise InputError(
                    f"You've used your {settings.extract_per_day} free cut-outs for the last "
                    f"24 hours. The next one frees up "
                    f"{_frees_up(mine, settings.extract_per_day)}, or add your own Gemini key."
                )
            site = _extractions_since(conn, None)
            if len(site) >= settings.extract_site_per_day:
                raise InputError(
                    "The site's free cut-outs are used up for now. Try again "
                    f"{_frees_up(site, settings.extract_site_per_day)}, or add your own Gemini key."
                )
    cur = conn.execute(
        "INSERT INTO extractions (user_id, own_key, created_at) VALUES (?, ?, ?)",
        (user["id"], int(own_key), db.iso(db.now())),
    )
    return cur.lastrowid


def finish_extraction(
    conn: sqlite3.Connection,
    extraction_id: int,
    status: str,
    usage: extract.Usage | None = None,
) -> None:
    """`done` or `empty` (the model answered: it counts, and is priced), `refund` (no
    answer: it doesn't count and cost nothing)."""
    if status == "refund":
        conn.execute("DELETE FROM extractions WHERE id = ?", (extraction_id,))
        return
    size = extract.requested_size() or "1K"
    cost, guessed = extract.estimate_cost(usage, size)
    conn.execute(
        "UPDATE extractions SET status = ?, model = ?, image_size = ?, input_tokens = ?,"
        " output_tokens = ?, thought_tokens = ?, cost_usd = ?, cost_estimated = ?"
        " WHERE id = ?",
        (
            status,
            settings.gemini_model,
            size,
            usage.input if usage else None,
            usage.output if usage else None,
            usage.thought if usage else None,
            cost,
            int(guessed),
            extraction_id,
        ),
    )


def extract_costs(conn: sqlite3.Connection, top: int = 10) -> dict:
    """Cut-out spending on the site's key, for the admin dashboard (UTC days and months).

    Calls made with a user's own key cost the site nothing: they're only counted.
    """
    now = db.now()
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month = day.replace(day=1)
    periods = [
        ("today", "Today", db.iso(day)),
        ("week", "Last 7 days", db.iso(now - timedelta(days=7))),
        ("month", "This month", db.iso(month)),
        ("all", "All time", ""),
    ]
    totals = []
    for key, label, since in periods:
        row = conn.execute(
            "SELECT COUNT(*) AS calls, COALESCE(SUM(cost_usd), 0) AS cost,"
            " COALESCE(SUM(cost_estimated), 0) AS guessed"
            " FROM extractions WHERE own_key = 0 AND status != 'running' AND created_at >= ?",
            (since,),
        ).fetchone()
        totals.append(
            {
                "key": key,
                "label": label,
                "calls": row["calls"],
                "cost": row["cost"],
                "guessed": row["guessed"],
            }
        )
    users = conn.execute(
        "SELECT COALESCE(u.acct, '(deleted)') AS acct, COUNT(*) AS calls,"
        " COALESCE(SUM(e.cost_usd), 0) AS cost FROM extractions e"
        " LEFT JOIN users u ON u.id = e.user_id"
        " WHERE e.own_key = 0 AND e.status != 'running' AND e.created_at >= ?"
        " GROUP BY e.user_id ORDER BY cost DESC, calls DESC LIMIT ?",
        (db.iso(month), top),
    ).fetchall()
    own = conn.execute(
        "SELECT COUNT(*) AS n FROM extractions WHERE own_key = 1 AND created_at >= ?",
        (db.iso(month),),
    ).fetchone()["n"]
    return {
        "totals": totals,
        "users": [dict(r) for r in users],
        "own_key_calls": own,
        "per_call": extract.estimate_cost(None, extract.requested_size() or "1K")[0],
        "image_size": extract.requested_size() or "1K",
    }


# --------------------------------------------------------------------- stickers

STICKER_STATUSES = ("private", "pending", "public", "rejected")
NAME_MAX = 60
TAGS_MAX = 120
CREDIT_MAX = 200
DESCRIPTION_MAX = 280
# key: (short label, what it allows). The default is the most permissive one.
LICENSES = {
    "cc0": ("CC0", "Public domain: anyone can use it for anything"),
    "cc-by": ("CC BY 4.0", "Anyone can use it, crediting the artist"),
    "cc-by-sa": ("CC BY-SA 4.0", "Credit the artist, share adaptations alike"),
    "cc-by-nc": ("CC BY-NC 4.0", "Credit the artist, no commercial use"),
    "arr": ("All rights reserved", "Private use only; can't be shared in the public library"),
}
DEFAULT_LICENSE = "cc0"
# Licences whose terms require attributing the artist, so a credit is needed to share.
CREDIT_LICENSES = {"cc-by", "cc-by-sa", "cc-by-nc"}
# key: (label, ORDER BY). Static strings only, never user input.
SORTS = {
    "new": ("Newest", "s.created_at DESC, s.id DESC"),
    "old": ("Oldest", "s.created_at, s.id"),
    "name": ("Name A-Z", "lower(s.name), s.id"),
    "name-desc": ("Name Z-A", "lower(s.name) DESC, s.id"),
    "status": (
        "Status",
        "CASE s.status WHEN 'public' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END, s.created_at DESC",
    ),
    "license": ("Licence", "s.license, lower(s.name)"),
    "liked": ("Most liked", "like_count DESC, s.created_at DESC, s.id DESC"),
    "untagged": ("Needs tags first", "(s.tags = '') DESC, (s.credit = '') DESC, s.created_at DESC"),
}

STICKER_SELECT = """
SELECT s.*, i.width, i.height, i.bytes, u.acct AS owner_acct, u.banned AS owner_banned,
       (SELECT COUNT(*) FROM sticker_likes sl WHERE sl.sticker_id = s.id) AS like_count
FROM stickers s JOIN images i ON i.sha = s.image_sha JOIN users u ON u.id = s.owner_id
"""


class InputError(Exception):
    """A user-facing validation error."""


def clean_text(value: object, limit: int) -> str:
    text = value if isinstance(value, str) else ""
    text = "".join(c for c in text if c.isprintable() or c == " ")
    return " ".join(text.split())[:limit]


def clean_tags(value: object) -> str:
    words = re.findall(r"[a-z0-9][a-z0-9-]{0,23}", clean_text(value, 400).lower())
    return " ".join(dict.fromkeys(words))[:TAGS_MAX]


# Licence URL prefix (scheme and www stripped) -> key of LICENSES.
LICENSE_URLS = {
    "creativecommons.org/publicdomain/zero/": "cc0",
    "creativecommons.org/licenses/by/": "cc-by",
    "creativecommons.org/licenses/by-sa/": "cc-by-sa",
    "creativecommons.org/licenses/by-nc/": "cc-by-nc",
}


def embedded_fields(meta: dict[str, str]) -> dict[str, str]:
    """Sticker fields from the PNG text chunks of an upload (see storage.EMBED_KEYS).

    Title -> name, Author -> credit, License (a creativecommons.org URL) ->
    licence key, Source (http/https URL) -> source_url, Keywords -> tags.
    Anything missing or unrecognised is simply left out.
    """
    out: dict[str, str] = {}
    if name := clean_text(meta.get("Title"), NAME_MAX):
        out["name"] = name
    if credit := clean_text(meta.get("Author"), CREDIT_MAX):
        out["credit"] = credit
    if tags := clean_tags(meta.get("Keywords")):
        out["tags"] = tags
    lic = re.sub(r"^https?://(www\.)?", "", meta.get("License", "").strip().lower())
    for prefix, key in LICENSE_URLS.items():
        if lic.startswith(prefix):
            out["license"] = key
    src = meta.get("Source", "").strip()
    if re.match(r"https?://[^\s]+$", src, re.I):
        out["source_url"] = src[:2048]
    return out


def get_sticker(conn: sqlite3.Connection, sticker_id: int) -> dict | None:
    return conn.execute(STICKER_SELECT + " WHERE s.id = ?", (sticker_id,)).fetchone()


def library_sticker(conn: sqlite3.Connection, sticker_id: int) -> dict | None:
    """The sticker, if it's in the public library."""
    return conn.execute(
        STICKER_SELECT
        + " WHERE s.id = ? AND s.status = 'public' AND s.hidden = 0 AND u.banned = 0",
        (sticker_id,),
    ).fetchone()


def can_use(sticker: dict | None, user: dict | None) -> bool:
    """May `user` put this sticker in their home / build it into a sheet?"""
    if not sticker or not user or sticker["hidden"] or sticker["owner_banned"]:
        return False
    return sticker["owner_id"] == user["id"] or sticker["status"] == "public"


def can_view_image(conn: sqlite3.Connection, sha: str, user: dict | None) -> bool:
    """Images are served only to someone who can see a sticker that uses them."""
    if is_admin(user):
        return True
    if (
        user
        and conn.execute(
            "SELECT 1 FROM stickers WHERE image_sha = ? AND owner_id = ?", (sha, user["id"])
        ).fetchone()
    ):
        return True
    return bool(
        conn.execute(
            """SELECT 1 FROM stickers s JOIN users u ON u.id = s.owner_id
               WHERE s.image_sha = ? AND s.hidden = 0 AND u.banned = 0 AND (
                 s.status = 'public' OR EXISTS (
                   SELECT 1 FROM home_stickers hs JOIN homes h ON h.id = hs.home_id
                   JOIN users hu ON hu.id = h.owner_id
                   WHERE hs.sticker_id = s.id AND h.owner_id = s.owner_id
                     AND h.is_public = 1 AND h.hidden = 0 AND hu.banned = 0))
               LIMIT 1""",
            (sha,),
        ).fetchone()
    )


def image_is_public(conn: sqlite3.Connection, sha: str) -> bool:
    """Visible to anyone (used to pick the cache policy)."""
    return can_view_image(conn, sha, None)


def add_sticker(
    conn: sqlite3.Connection,
    user: dict,
    img: storage.Normalised,
    name: str,
    source_url: str = "",
) -> tuple[dict, bool]:
    """Store an already-normalised image as the user's sticker. Returns (sticker, created).

    Enforces the per-user count, byte quota and hourly upload cap, and the
    site-wide free-disk floor. Re-uploading an image the user already has
    returns the existing sticker.
    """
    existing = conn.execute(
        STICKER_SELECT + " WHERE s.owner_id = ? AND s.image_sha = ?", (user["id"], img.sha)
    ).fetchone()
    if existing:
        return existing, False
    use = usage(conn, user)
    if use["stickers"] >= use["max_stickers"]:
        raise storage.UploadError(f"You've reached the limit of {use['max_stickers']} stickers.")
    shared = conn.execute("SELECT 1 FROM images WHERE sha = ?", (img.sha,)).fetchone()
    if use["bytes"] + len(img.png) > use["max_bytes"]:
        raise storage.UploadError(
            f"That would go over your {use['max_bytes'] // 1024 // 1024} MB storage. "
            "Delete some stickers first."
        )
    hour_ago = db.iso(db.now() - timedelta(hours=1))
    recent = conn.execute(
        "SELECT COUNT(*) AS n FROM stickers WHERE owner_id = ? AND created_at > ?",
        (user["id"], hour_ago),
    ).fetchone()["n"]
    if recent >= settings.uploads_per_hour and not is_admin(user):
        raise storage.UploadError("That's a lot of uploads in one hour; try again a bit later.")
    if not shared and not storage.disk_has_room():
        raise storage.UploadError("The site is out of storage space right now. Sorry!")

    ts = db.iso(db.now())
    if not shared:
        storage.store(img)
        conn.execute(
            "INSERT INTO images (sha, width, height, bytes, created_at) VALUES (?, ?, ?, ?, ?)",
            (img.sha, img.width, img.height, len(img.png), ts),
        )
    cur = conn.execute(
        """INSERT INTO stickers (owner_id, image_sha, name, source_url, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (user["id"], img.sha, clean_text(name, NAME_MAX) or "sticker", source_url[:2048], ts),
    )
    return get_sticker(conn, cur.lastrowid), True


def ingest(
    conn: sqlite3.Connection,
    user: dict,
    img: storage.Normalised,
    filename: str,
    source_url: str = "",
) -> tuple[dict, bool]:
    """Add a `storage.normalise`d upload, with the metadata it carried."""
    fields = embedded_fields(img.meta)
    sticker, created = add_sticker(
        conn,
        user,
        img,
        fields.get("name") or storage.name_from(filename),
        source_url or fields.get("source_url", ""),
    )
    if created and {"credit", "tags", "license"} & fields.keys():
        # New stickers are private, so update_sticker can't trip the shared-sticker rules.
        sticker = update_sticker(
            conn,
            user,
            sticker["id"],
            tags=fields.get("tags"),
            credit=fields.get("credit"),
            license=fields.get("license"),
        )
    return sticker, created


def render_generator(gen_id: str, data: object) -> storage.Normalised:
    """Render a combination-generator selection, ready for `ingest`.

    Slow, so it is separate: call it outside any database transaction. Going
    through `ingest` afterwards means quotas, dedup and the metadata chunks
    (credit, licence, source, tags) behave as for any upload.
    """
    gen = generators.get(gen_id)
    if gen is None:
        raise InputError("Unknown generator.")
    try:
        sel = generators.clean_selection(gen, data)
        name = clean_text(data.get("name"), NAME_MAX) if isinstance(data, dict) else ""
        png = generators.render_png(gen, sel, name)
    except generators.GeneratorError as exc:
        raise InputError(str(exc)) from exc
    return storage.normalise(png)


def update_sticker(
    conn: sqlite3.Connection,
    user: dict,
    sticker_id: int,
    name: str | None = None,
    tags: str | None = None,
    credit: str | None = None,
    license: str | None = None,
    description: str | None = None,
) -> dict:
    """Partial update: fields left as None keep their value."""
    s = owned_sticker(conn, user, sticker_id)
    if license is not None and license not in LICENSES:
        raise InputError("Unknown licence.")
    if license == "arr" and s["status"] in ("pending", "public"):
        raise InputError("Make it private before choosing 'All rights reserved'.")
    new = (
        (clean_text(name, NAME_MAX) or s["name"]) if name is not None else s["name"],
        clean_tags(tags) if tags is not None else s["tags"],
        clean_text(credit, CREDIT_MAX) if credit is not None else s["credit"],
        license if license is not None else s["license"],
        clean_text(re.sub(r"[\r\n\t]+", " ", description), DESCRIPTION_MAX)
        if description is not None
        else s["description"],
    )
    changed = new != (s["name"], s["tags"], s["credit"], s["license"], s["description"])
    shared = s["status"] in ("pending", "public")
    if shared and new[3] in CREDIT_LICENSES and not new[2]:
        raise InputError(f"{LICENSES[new[3]][0]} needs a credit: add who made it.")
    # Edits to a sticker in the public library are reviewed again.
    status = "pending" if changed and s["status"] == "public" else s["status"]
    conn.execute(
        "UPDATE stickers SET name = ?, tags = ?, credit = ?, license = ?, description = ?,"
        " status = ?, submitted_at = CASE WHEN ? != status THEN ? ELSE submitted_at END"
        " WHERE id = ?",
        (*new, status, status, db.iso(db.now()), s["id"]),
    )
    return get_sticker(conn, s["id"])


BULK_MAX = 600


def bulk_sticker_action(
    conn: sqlite3.Connection, user: dict, ids: list, action: str, value: str = ""
) -> tuple[list[dict], list[int], list[str]]:
    """Apply one action to many of the user's stickers.

    Returns (updated stickers, deleted ids, problems). A sticker that can't take
    the action (e.g. submit without a credit) is skipped and reported; the rest
    still go through.
    """
    clean_ids = list(
        dict.fromkeys(i for i in ids if isinstance(i, int) and not isinstance(i, bool))
    )
    if not clean_ids or len(clean_ids) > BULK_MAX:
        raise InputError(f"Pick between 1 and {BULK_MAX} stickers.")
    if action not in ("tag_add", "tag_remove", "license", "submit", "withdraw", "delete"):
        raise InputError("Unknown action.")
    if action == "license" and value not in LICENSES:
        raise InputError("Unknown licence.")
    new_tags = clean_tags(value).split() if action in ("tag_add", "tag_remove") else []
    if action in ("tag_add", "tag_remove") and not new_tags:
        raise InputError("Type a tag first.")
    updated, deleted, problems = [], [], []
    for sid in clean_ids:
        try:
            s = owned_sticker(conn, user, sid)
            if action == "delete":
                _delete_sticker_row(conn, s)
                deleted.append(sid)
                continue
            if action in ("tag_add", "tag_remove"):
                have = s["tags"].split()
                tags = (
                    [*have, *new_tags]
                    if action == "tag_add"
                    else [t for t in have if t not in new_tags]
                )
                update_sticker(conn, user, sid, tags=" ".join(tags))
            elif action == "license":
                update_sticker(conn, user, sid, license=value)
            elif action == "submit":
                submit_sticker(conn, user, sid)
            else:
                withdraw_sticker(conn, user, sid)
            updated.append(get_sticker(conn, sid))
        except InputError as exc:
            problems.append(f"{s['name'] if 's' in locals() and s else sid}: {exc}")
    return updated, deleted, problems


def owned_sticker(conn: sqlite3.Connection, user: dict, sticker_id: int) -> dict:
    s = get_sticker(conn, sticker_id)
    if not s or s["owner_id"] != user["id"]:
        raise InputError("No such sticker.")
    return s


def submit_sticker(conn: sqlite3.Connection, user: dict, sticker_id: int) -> dict:
    """Ask for a sticker to join the public library (an admin approves it)."""
    s = owned_sticker(conn, user, sticker_id)
    if s["hidden"]:
        raise InputError("This sticker was taken down and can't be submitted.")
    if s["status"] in ("pending", "public"):
        return s
    if s["license"] == "arr":
        raise InputError("Pick a sharing licence (CC0, CC BY...) before submitting to the library.")
    if s["license"] in CREDIT_LICENSES and not s["credit"]:
        raise InputError(
            f"{LICENSES[s['license']][0]} needs a credit: add who made it "
            "(or 'my own art'), or pick CC0."
        )
    conn.execute(
        "UPDATE stickers SET status = 'pending', submitted_at = ?, review_note = '' WHERE id = ?",
        (db.iso(db.now()), s["id"]),
    )
    return get_sticker(conn, s["id"])


def withdraw_sticker(conn: sqlite3.Connection, user: dict, sticker_id: int) -> dict:
    """Pending -> private, or take a public sticker back out of the public library."""
    s = owned_sticker(conn, user, sticker_id)
    if s["status"] in ("pending", "public"):
        conn.execute("UPDATE stickers SET status = 'private' WHERE id = ?", (s["id"],))
    return get_sticker(conn, s["id"])


def other_homes_using(conn: sqlite3.Connection, sticker_id: int, owner_id: int) -> int:
    return conn.execute(
        """SELECT COUNT(DISTINCT hs.home_id) AS n FROM home_stickers hs
           JOIN homes h ON h.id = hs.home_id WHERE hs.sticker_id = ? AND h.owner_id != ?""",
        (sticker_id, owner_id),
    ).fetchone()["n"]


def delete_sticker(conn: sqlite3.Connection, user: dict, sticker_id: int) -> None:
    s = owned_sticker(conn, user, sticker_id)
    _delete_sticker_row(conn, s)


def _delete_sticker_row(conn: sqlite3.Connection, s: dict) -> None:
    conn.execute("DELETE FROM stickers WHERE id = ?", (s["id"],))
    gc_image(conn, s["image_sha"])


def gc_image(conn: sqlite3.Connection, sha: str) -> bool:
    """Drop an image row + files once no sticker refers to it."""
    if conn.execute("SELECT 1 FROM stickers WHERE image_sha = ?", (sha,)).fetchone():
        return False
    conn.execute("DELETE FROM images WHERE sha = ?", (sha,))
    storage.remove(sha)
    return True


def library(
    conn: sqlite3.Connection,
    user: dict | None,
    scope: str = "public",
    q: str = "",
    limit: int = 600,
    sort: str = "",
    offset: int = 0,
) -> list[dict]:
    """`mine`: the user's own stickers (any status). `public`: the approved library.

    `q` searches name, tags and credit: through the FTS index (substring match
    inside words) when every word has 3+ letters, else a plain LIKE scan.
    """
    where, params = [], []
    if scope == "mine":
        if not user:
            return []
        where.append("s.owner_id = ?")
        params.append(user["id"])
    else:
        where.append("s.status = 'public' AND s.hidden = 0 AND u.banned = 0")
    q = clean_text(q, 60).lower()
    words = re.findall(r"\w+", q)
    if words and all(len(w) >= 3 for w in words):
        where.append("s.id IN (SELECT rowid FROM stickers_fts WHERE stickers_fts MATCH ?)")
        params.append(" ".join(f'"{w}"' for w in words))
    elif q:
        where.append("(lower(s.name) LIKE ? OR s.tags LIKE ? OR lower(s.credit) LIKE ?)")
        params += [f"%{q}%"] * 3
    order = SORTS.get(sort, SORTS["new"])[1]
    if scope != "mine" and sort not in SORTS:
        order = "s.reviewed_at DESC, s.id DESC"
    return conn.execute(
        STICKER_SELECT + " WHERE " + " AND ".join(where) + f" ORDER BY {order} LIMIT ? OFFSET ?",
        [*params, limit, max(offset, 0)],
    ).fetchall()


def review_queue(conn: sqlite3.Connection) -> list[dict]:
    return conn.execute(
        STICKER_SELECT + " WHERE s.status = 'pending' ORDER BY s.submitted_at"
    ).fetchall()


def review(
    conn: sqlite3.Connection, admin: dict | None, sticker_id: int, approve: bool, note: str = ""
) -> dict:
    s = get_sticker(conn, sticker_id)
    if not s:
        raise InputError("No such sticker.")
    conn.execute(
        """UPDATE stickers SET status = ?, review_note = ?, reviewed_by = ?, reviewed_at = ?
           WHERE id = ?""",
        (
            "public" if approve else "rejected",
            clean_text(note, 300),
            admin["id"] if admin else None,
            db.iso(db.now()),
            s["id"],
        ),
    )
    return get_sticker(conn, s["id"])


def review_pending(
    conn: sqlite3.Connection, admin: dict | None, ids: list[int], approve: bool, note: str = ""
) -> int:
    """Review several at once. One withdrawn or decided meanwhile is left alone."""
    done = 0
    for sid in dict.fromkeys(ids):
        s = get_sticker(conn, sid)
        if s and s["status"] == "pending":
            review(conn, admin, sid, approve, note if not approve else "")
            done += 1
    return done


def set_sticker_hidden(conn: sqlite3.Connection, sticker_id: int, hidden: bool) -> dict | None:
    conn.execute("UPDATE stickers SET hidden = ? WHERE id = ?", (int(hidden), sticker_id))
    return get_sticker(conn, sticker_id)


def admin_delete_sticker(conn: sqlite3.Connection, sticker_id: int) -> bool:
    s = get_sticker(conn, sticker_id)
    if not s:
        return False
    _delete_sticker_row(conn, s)
    return True


def sticker_json(s: dict, user: dict | None) -> dict:
    return {
        "id": s["id"],
        "name": s["name"],
        "sha": s["image_sha"],
        "w": s["width"],
        "h": s["height"],
        "status": s["status"],
        "hidden": bool(s["hidden"]),
        "tags": s["tags"],
        "credit": s["credit"],
        "description": s["description"],
        "license": s["license"],
        "owner": s["owner_acct"],
        "likes": s["like_count"],
        "mine": bool(user) and s["owner_id"] == user["id"],
    }


def sticker_detail(s: dict) -> dict:
    """What the sticker popup shows. Embedded in public pages, so nothing private."""
    public = s["status"] == "public" and not s["hidden"] and not s["owner_banned"]
    # A licence is only an offer to others once the sticker is shared in the library.
    label, terms = LICENSES.get(s["license"], ("", "")) if public else ("", "")
    return {
        "id": s["id"],
        "name": s["name"],
        "sha": s["image_sha"],
        "w": s["width"],
        "h": s["height"],
        "credit": s["credit"],
        "description": s["description"],
        "owner": s["owner_acct"],
        "tags": s["tags"].split(),
        "license": label,
        "terms": terms,
        "public": public,
    }


# ----------------------------------------------------------------------- homes

THEMES = {
    # key: (label, short description) - the look itself is CSS (.home-theme-<key>)
    "meadow": ("Meadow", "fresh greens on cream"),
    "candy": ("Candy", "bubblegum pink and mint"),
    "midnight": ("Midnight", "deep blue with stars"),
    "kraft": ("Kraft", "brown paper and ink"),
    "ocean": ("Ocean", "sea glass blues"),
    "sunset": ("Sunset", "warm orange to plum"),
    "arcade": ("Arcade", "neon on black grid"),
    "notebook": ("Notebook", "ruled paper and doodles"),
}
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
TITLE_MAX = 60
BLURB_MAX = 500
MAX_ITEMS = 80
MAX_TOTAL_COPIES = 300
MAX_HOMES = 100

OPTION_LIMITS = {
    # key: (default, min, max)
    "gap": (5.0, 2.0, 20.0),
    "margin": (10.0, 5.0, 30.0),
    "angle_step": (15.0, 5.0, 90.0),
}
BOOL_OPTIONS = {"rotate": True, "fill": False, "backprint": False}

HOME_SELECT = """
SELECT h.*, u.acct AS owner_acct, u.display_name AS owner_name, u.avatar_url AS owner_avatar,
       u.banned AS owner_banned,
       (SELECT COUNT(*) FROM home_stickers hs WHERE hs.home_id = h.id) AS sticker_count,
       (SELECT COUNT(*) FROM sheets sh WHERE sh.home_id = h.id) AS sheet_count,
       (SELECT COUNT(*) FROM home_likes hl WHERE hl.home_id = h.id) AS like_count
FROM homes h JOIN users u ON u.id = h.owner_id
"""


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:40].strip("-") or "home"


def clean_options(raw: object) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    out: dict = {}
    for k, (d, lo, hi) in OPTION_LIMITS.items():
        out[k] = pipeline.clamp(raw.get(k, d), lo, hi, d)
    for k, d in BOOL_OPTIONS.items():
        out[k] = bool(raw.get(k, d))
    return out


def sheet_options(sheet: dict) -> dict:
    try:
        return clean_options(json.loads(sheet["options"] or "{}"))
    except ValueError:
        return clean_options({})


VISIBILITIES = ("private", "unlisted", "listed")
# Homes that may appear in directories: open houses, profiles, the front page, the sitemap.
LISTED_SQL = "h.is_public = 1 AND h.hidden = 0 AND u.banned = 0 AND h.listing = 'listed'"


def is_listed(home: dict | None) -> bool:
    """Shown in directories (see LISTED_SQL). Public but unlisted homes are link-only."""
    return bool(
        home
        and home["is_public"]
        and not home["hidden"]
        and not home["owner_banned"]
        and home["listing"] == "listed"
    )


def home_visibility(home: dict) -> str:
    """What the owner chose: private, unlisted (link only) or listed (asked for or approved)."""
    if not home["is_public"]:
        return "private"
    return "listed" if home["listing"] in ("pending", "listed") else "unlisted"


def _set_visibility(conn: sqlite3.Connection, home: dict, visibility: str) -> None:
    """Apply private/unlisted/listed. Asking to be listed queues the home for an admin;
    an approval is kept while the owner keeps asking, a rejection until they ask again."""
    if visibility not in VISIBILITIES:
        visibility = "private"
    listing = home["listing"]
    if visibility == "private":
        listing = "unlisted"
    elif visibility == "unlisted":
        listing = "rejected" if listing == "rejected" else "unlisted"
    elif listing not in ("pending", "listed"):
        conn.execute(
            """UPDATE homes SET listing = 'pending', listing_note = '', listing_requested_at = ?
               WHERE id = ?""",
            (db.iso(db.now()), home["id"]),
        )
        listing = "pending"
    conn.execute(
        "UPDATE homes SET is_public = ?, listing = ? WHERE id = ?",
        (int(visibility != "private"), listing, home["id"]),
    )


def can_view_home(home: dict | None, user: dict | None) -> bool:
    if not home:
        return False
    if user and (home["owner_id"] == user["id"] or is_admin(user)):
        return True
    return bool(home["is_public"]) and not home["hidden"] and not home["owner_banned"]


def get_home(conn: sqlite3.Connection, home_id: int) -> dict | None:
    return conn.execute(HOME_SELECT + " WHERE h.id = ?", (home_id,)).fetchone()


def get_home_by_path(conn: sqlite3.Connection, acct: str, slug: str) -> dict | None:
    return conn.execute(
        HOME_SELECT + " WHERE u.acct = ? AND h.slug = ?", (acct.lower().lstrip("@"), slug)
    ).fetchone()


def home_url(home: dict) -> str:
    return f"/user/{home['owner_acct']}/home/{home['slug']}"


def owned_home(conn: sqlite3.Connection, user: dict, home_id: int) -> dict:
    home = get_home(conn, home_id)
    if not home or home["owner_id"] != user["id"]:
        raise InputError("No such home.")
    return home


def _unique_slug(conn: sqlite3.Connection, owner_id: int, base: str, skip_id: int = 0) -> str:
    slug, n = base, 2
    while conn.execute(
        "SELECT 1 FROM homes WHERE owner_id = ? AND slug = ? AND id != ?", (owner_id, slug, skip_id)
    ).fetchone():
        slug = f"{base[:36]}-{n}"
        n += 1
    return slug


def _clean_meta(title: object, blurb: object, theme: object, emoji: object) -> tuple:
    title = clean_text(title, TITLE_MAX)
    if not title:
        raise InputError("Give your home a name.")
    theme = theme if theme in THEMES else "meadow"
    emoji = clean_text(emoji, 8)
    blurb = blurb if isinstance(blurb, str) else ""
    blurb = "\n".join(clean_text(line, BLURB_MAX) for line in blurb.splitlines())[:BLURB_MAX]
    return title, blurb.strip(), theme, emoji


def create_home(
    conn: sqlite3.Connection,
    user: dict,
    title: str,
    blurb: str = "",
    theme: str = "meadow",
    emoji: str = "",
    visibility: str = "private",
) -> dict:
    n = conn.execute(
        "SELECT COUNT(*) AS n FROM homes WHERE owner_id = ?", (user["id"],)
    ).fetchone()["n"]
    if n >= MAX_HOMES:
        raise InputError(f"You can have at most {MAX_HOMES} homes.")
    title, blurb, theme, emoji = _clean_meta(title, blurb, theme, emoji)
    ts = db.iso(db.now())
    cur = conn.execute(
        """INSERT INTO homes (owner_id, slug, title, blurb, theme, emoji, options,
                              created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            user["id"],
            _unique_slug(conn, user["id"], slugify(title)),
            title,
            blurb,
            theme,
            emoji,
            json.dumps(clean_options({})),
            ts,
            ts,
        ),
    )
    if visibility != "private":
        _set_visibility(conn, get_home(conn, cur.lastrowid), visibility)
    return get_home(conn, cur.lastrowid)


def update_home(
    conn: sqlite3.Connection,
    user: dict,
    home_id: int,
    *,
    title: object,
    blurb: object,
    theme: object,
    emoji: object,
    is_public: bool,
    listed: bool = False,
    slug: object = None,
) -> dict:
    """`is_public` alone makes the home link-only; `listed` also asks for a directory listing."""
    home = owned_home(conn, user, home_id)
    title, blurb, theme, emoji = _clean_meta(title, blurb, theme, emoji)
    new_slug = home["slug"]
    if isinstance(slug, str) and slug.strip() and slug.strip() != home["slug"]:
        cand = slug.strip().lower()
        if not SLUG_RE.match(cand) or len(cand) > 40:
            raise InputError("The URL name can use a-z, 0-9 and dashes (max 40).")
        if conn.execute(
            "SELECT 1 FROM homes WHERE owner_id = ? AND slug = ? AND id != ?",
            (user["id"], cand, home["id"]),
        ).fetchone():
            raise InputError("You already have a home with that URL name.")
        new_slug = cand
    conn.execute(
        """UPDATE homes SET title = ?, blurb = ?, theme = ?, emoji = ?, slug = ?,
                            updated_at = ? WHERE id = ?""",
        (title, blurb, theme, emoji, new_slug, db.iso(db.now()), home["id"]),
    )
    _set_visibility(
        conn, home, "listed" if is_public and listed else "unlisted" if is_public else "private"
    )
    return get_home(conn, home["id"])


def delete_home(conn: sqlite3.Connection, user: dict, home_id: int) -> None:
    home = owned_home(conn, user, home_id)
    for e in conn.execute(
        "SELECT e.id FROM exports e JOIN sheets sh ON sh.id = e.sheet_id WHERE sh.home_id = ?",
        (home["id"],),
    ).fetchall():
        shutil.rmtree(settings.export_dir / str(e["id"]), ignore_errors=True)
    conn.execute("DELETE FROM homes WHERE id = ?", (home["id"],))


def listing_queue(conn: sqlite3.Connection) -> list[dict]:
    """Public homes waiting for a listing decision, oldest request first."""
    return conn.execute(
        HOME_SELECT
        + """ WHERE h.listing = 'pending' AND h.is_public = 1 AND h.hidden = 0 AND u.banned = 0
              ORDER BY h.listing_requested_at, h.id"""
    ).fetchall()


def unreviewed_items(conn: sqlite3.Connection, home_ids: list[int], per_home: int = 12) -> dict:
    """Per home: the stickers that aren't in the public library (what a listing review is
    about), and how many there are in all."""
    if not home_ids:
        return {}
    marks = ",".join("?" * len(home_ids))
    rows = conn.execute(
        f"""SELECT hs.home_id, s.id, s.image_sha, s.name, s.status FROM home_stickers hs
            JOIN stickers s ON s.id = hs.sticker_id JOIN homes h ON h.id = hs.home_id
            WHERE hs.home_id IN ({marks}) AND s.status != 'public' AND s.hidden = 0
              AND s.owner_id = h.owner_id
            ORDER BY hs.home_id, hs.pos""",
        home_ids,
    ).fetchall()
    out: dict[int, dict] = {}
    for r in rows:
        d = out.setdefault(r["home_id"], {"items": [], "count": 0})
        d["count"] += 1
        if len(d["items"]) < per_home:
            d["items"].append(r)
    return out


def review_listing(
    conn: sqlite3.Connection, admin: dict | None, home_id: int, approve: bool, note: str = ""
) -> dict:
    """Approve or reject a home's request to be listed."""
    home = get_home(conn, home_id)
    if not home or home["listing"] != "pending" or not home["is_public"]:
        raise InputError("That home isn't waiting for a listing review.")
    conn.execute(
        """UPDATE homes SET listing = ?, listing_note = ?, listing_reviewed_by = ?,
                            listing_reviewed_at = ? WHERE id = ?""",
        (
            "listed" if approve else "rejected",
            "" if approve else clean_text(note, 300),
            admin["id"] if admin else None,
            db.iso(db.now()),
            home["id"],
        ),
    )
    return get_home(conn, home["id"])


def set_home_hidden(conn: sqlite3.Connection, home_id: int, hidden: bool) -> dict | None:
    conn.execute("UPDATE homes SET hidden = ? WHERE id = ?", (int(hidden), home_id))
    return get_home(conn, home_id)


def user_homes(conn: sqlite3.Connection, user_id: int, listed_only: bool = False) -> list[dict]:
    where = "h.owner_id = ?" + (f" AND {LISTED_SQL}" if listed_only else "")
    return conn.execute(
        HOME_SELECT + f" WHERE {where} ORDER BY h.updated_at DESC", (user_id,)
    ).fetchall()


def public_homes(conn: sqlite3.Connection, limit: int = 24) -> list[dict]:
    """Listed homes with at least one sticker (front page, sitemap)."""
    return conn.execute(
        HOME_SELECT
        + f""" WHERE {LISTED_SQL}
              AND EXISTS (SELECT 1 FROM home_stickers hs WHERE hs.home_id = h.id)
              ORDER BY h.updated_at DESC LIMIT ?""",
        (limit,),
    ).fetchall()


MAX_HOME_STICKERS = 300
MAX_SHEETS = 20
SHEET_DEFAULT_SIZE = 50.0


def _sticker_usable_for(s: dict, owner_id: int) -> bool:
    """Can a home owned by `owner_id` still use this sticker (own it, or it's public)?"""
    if s["hidden"] or s["owner_banned"]:
        return False
    return s["owner_id"] == owner_id or s["status"] == "public"


OPEN_SORTS = {
    "new": ("Newest", "h.updated_at DESC, h.id DESC"),
    "liked": ("Most liked", "like_count DESC, h.updated_at DESC, h.id DESC"),
}


def open_houses(
    conn: sqlite3.Connection, sort: str = "new", limit: int = 24, offset: int = 0
) -> list[dict]:
    """Listed homes with at least one sticker, for the Open houses page."""
    order = OPEN_SORTS.get(sort, OPEN_SORTS["new"])[1]
    return conn.execute(
        HOME_SELECT
        + f""" WHERE {LISTED_SQL}
               AND EXISTS (SELECT 1 FROM home_stickers hs WHERE hs.home_id = h.id)
               ORDER BY {order} LIMIT ? OFFSET ?""",
        (limit, max(offset, 0)),
    ).fetchall()


def homepage_home(conn: sqlite3.Connection, ref: str = "") -> dict | None:
    """The home the front page shows off: `ref` (a home's URL or path) if it names a listed,
    non-empty home, else the most liked one."""
    m = re.search(r"/user/([^/]+)/home/([^/?#]+)/?$", unquote(ref))
    if m:
        home = get_home_by_path(conn, m[1], m[2])
        # the front page is a directory too: never a private or link-only home
        if is_listed(home) and home["sticker_count"]:
            return home
    return next(iter(open_houses(conn, "liked", 1)), None)


def first_built_export(conn: sqlite3.Connection, home_id: int) -> dict | None:
    """The newest PDF of the home's first sheet that has one fit to show anyone."""
    home = get_home(conn, home_id)
    exports = (newest_done_export(conn, sh["id"]) for sh in home_sheets(conn, home_id))
    return next((e for e in exports if e and export_is_shareable(conn, e, home)), None)


def liked_home_ids(conn: sqlite3.Connection, user: dict | None, home_ids: list[int]) -> set[int]:
    if not user or not home_ids:
        return set()
    marks = ",".join("?" * len(home_ids))
    rows = conn.execute(
        f"SELECT home_id FROM home_likes WHERE user_id = ? AND home_id IN ({marks})",
        [user["id"], *home_ids],
    ).fetchall()
    return {r["home_id"] for r in rows}


def set_home_like(conn: sqlite3.Connection, user: dict, home_id: int, liked: bool) -> dict:
    """Like or unlike a public home (not your own). Returns {liked, count}."""
    home = get_home(conn, home_id)
    if not home or not (home["is_public"] and not home["hidden"] and not home["owner_banned"]):
        raise InputError("No such home.")
    if home["owner_id"] == user["id"]:
        raise InputError("You can't like your own home.")
    if liked:
        conn.execute(
            "INSERT OR IGNORE INTO home_likes (home_id, user_id, created_at) VALUES (?, ?, ?)",
            (home_id, user["id"], db.iso(db.now())),
        )
    else:
        conn.execute(
            "DELETE FROM home_likes WHERE home_id = ? AND user_id = ?", (home_id, user["id"])
        )
    n = conn.execute(
        "SELECT COUNT(*) AS n FROM home_likes WHERE home_id = ?", (home_id,)
    ).fetchone()["n"]
    return {"liked": liked, "count": n}


def liked_sticker_ids(
    conn: sqlite3.Connection, user: dict | None, sticker_ids: list[int]
) -> set[int]:
    if not user or not sticker_ids:
        return set()
    marks = ",".join("?" * len(sticker_ids))
    rows = conn.execute(
        f"SELECT sticker_id FROM sticker_likes WHERE user_id = ? AND sticker_id IN ({marks})",
        [user["id"], *sticker_ids],
    ).fetchall()
    return {r["sticker_id"] for r in rows}


def set_sticker_like(conn: sqlite3.Connection, user: dict, sticker_id: int, liked: bool) -> dict:
    """Like or unlike a public library sticker (not your own). Returns {liked, count}."""
    s = get_sticker(conn, sticker_id)
    if not s or s["status"] != "public" or s["hidden"] or s["owner_banned"]:
        raise InputError("No such sticker.")
    if s["owner_id"] == user["id"]:
        raise InputError("You can't like your own sticker.")
    if liked:
        conn.execute(
            "INSERT OR IGNORE INTO sticker_likes (sticker_id, user_id, created_at)"
            " VALUES (?, ?, ?)",
            (sticker_id, user["id"], db.iso(db.now())),
        )
    else:
        conn.execute(
            "DELETE FROM sticker_likes WHERE sticker_id = ? AND user_id = ?",
            (sticker_id, user["id"]),
        )
    n = conn.execute(
        "SELECT COUNT(*) AS n FROM sticker_likes WHERE sticker_id = ?", (sticker_id,)
    ).fetchone()["n"]
    return {"liked": liked, "count": n}


def home_stickers(conn: sqlite3.Connection, home_id: int) -> list[dict]:
    """The designs in a home, in the owner's order (new ones go at the end)."""
    return conn.execute(
        STICKER_SELECT
        + " JOIN home_stickers hs ON hs.sticker_id = s.id WHERE hs.home_id = ?"
        + " ORDER BY hs.pos, s.id",
        (home_id,),
    ).fetchall()


def add_home_stickers(
    conn: sqlite3.Connection, user: dict, home_id: int, ids: object
) -> tuple[int, list[str]]:
    """Add stickers the user can use. Returns (added, problems)."""
    home = owned_home(conn, user, home_id)
    if not isinstance(ids, list):
        raise InputError("Bad request.")
    have = {
        r["sticker_id"]
        for r in conn.execute(
            "SELECT sticker_id FROM home_stickers WHERE home_id = ?", (home["id"],)
        ).fetchall()
    }
    pos = conn.execute(
        "SELECT COALESCE(MAX(pos), -1) + 1 AS n FROM home_stickers WHERE home_id = ?", (home["id"],)
    ).fetchone()["n"]
    added, problems, unreviewed = 0, [], 0
    for sid in dict.fromkeys(i for i in ids if isinstance(i, int) and not isinstance(i, bool)):
        if sid in have:
            continue
        s = get_sticker(conn, sid)
        if not s or not can_use(s, user):
            problems.append(f"#{sid}: not available to you")
            continue
        if len(have) >= MAX_HOME_STICKERS:
            raise InputError(f"A home can hold at most {MAX_HOME_STICKERS} stickers.")
        conn.execute(
            "INSERT INTO home_stickers (home_id, sticker_id, pos) VALUES (?, ?, ?)",
            (home["id"], sid, pos),
        )
        have.add(sid)
        pos += 1
        added += 1
        unreviewed += s["status"] != "public"
    if added:
        _touch_home(conn, home["id"])
    if unreviewed and home["listing"] == "listed":
        # stickers that never went through library review: the listing needs a fresh look
        conn.execute(
            """UPDATE homes SET listing = 'pending', listing_requested_at = ? WHERE id = ?""",
            (db.iso(db.now()), home["id"]),
        )
        problems.append(
            "Stickers that aren't in the public library were added, so this home is out of"
            " Open houses until an admin looks at it again. Its link still works."
        )
    return added, problems


def remove_home_stickers(conn: sqlite3.Connection, user: dict, home_id: int, ids: object) -> int:
    """Take stickers out of a home, and out of that home's sheets too."""
    home = owned_home(conn, user, home_id)
    if not isinstance(ids, list):
        raise InputError("Bad request.")
    n = 0
    for sid in {i for i in ids if isinstance(i, int) and not isinstance(i, bool)}:
        conn.execute(
            """DELETE FROM sheet_items WHERE sticker_id = ?
               AND sheet_id IN (SELECT id FROM sheets WHERE home_id = ?)""",
            (sid, home["id"]),
        )
        n += conn.execute(
            "DELETE FROM home_stickers WHERE home_id = ? AND sticker_id = ?", (home["id"], sid)
        ).rowcount
    if n:
        _touch_home(conn, home["id"])
    return n


def reorder_home_stickers(conn: sqlite3.Connection, user: dict, home_id: int, ids: object) -> None:
    """Put a home's designs in the given order (the home page and new sheets follow it).

    `ids` lists sticker ids in their new order. Ids not in the home are ignored;
    designs it leaves out (e.g. added from another tab meanwhile) keep their
    relative order after the listed ones. Positions are rewritten as 0..n-1.
    """
    home = owned_home(conn, user, home_id)
    if not isinstance(ids, list) or len(ids) > MAX_HOME_STICKERS:
        raise InputError("Bad request.")
    current = [s["id"] for s in home_stickers(conn, home["id"])]
    have = set(current)
    wanted = [i for i in dict.fromkeys(i for i in ids if type(i) is int) if i in have]
    listed = set(wanted)
    order = wanted + [i for i in current if i not in listed]
    if order == current:
        return
    conn.executemany(
        "UPDATE home_stickers SET pos = ? WHERE home_id = ? AND sticker_id = ?",
        [(pos, home["id"], sid) for pos, sid in enumerate(order)],
    )
    _touch_home(conn, home["id"])


def _touch_home(conn: sqlite3.Connection, home_id: int) -> None:
    conn.execute("UPDATE homes SET updated_at = ? WHERE id = ?", (db.iso(db.now()), home_id))


def cover_items(conn: sqlite3.Connection, home_ids: list[int], per_home: int = 6) -> dict:
    """A few distinct stickers per home for the facade cards."""
    if not home_ids:
        return {}
    marks = ",".join("?" * len(home_ids))
    rows = conn.execute(
        f"""SELECT hs.home_id, s.image_sha, s.name FROM home_stickers hs
            JOIN stickers s ON s.id = hs.sticker_id JOIN users u ON u.id = s.owner_id
            JOIN homes h ON h.id = hs.home_id
            WHERE hs.home_id IN ({marks}) AND s.hidden = 0 AND u.banned = 0
              AND (s.owner_id = h.owner_id OR s.status = 'public')
            ORDER BY hs.home_id, hs.pos""",
        home_ids,
    ).fetchall()
    out: dict[int, list] = {}
    for r in rows:
        lst = out.setdefault(r["home_id"], [])
        if len(lst) < per_home and all(x["image_sha"] != r["image_sha"] for x in lst):
            lst.append(r)
    return out


# ----------------------------------------------------------------------- sheets

INSERT_SHEET = (
    "INSERT INTO sheets (home_id, title, options, created_at, updated_at) VALUES (?, ?, ?, ?, ?)"
)

SHEET_SELECT = """
SELECT sh.*, h.owner_id, h.slug AS home_slug,
       (SELECT COUNT(*) FROM sheet_items si WHERE si.sheet_id = sh.id) AS item_count,
       (SELECT COALESCE(SUM(si.count), 0) FROM sheet_items si WHERE si.sheet_id = sh.id) AS copies
FROM sheets sh JOIN homes h ON h.id = sh.home_id
"""


def get_sheet(conn: sqlite3.Connection, sheet_id: int) -> dict | None:
    return conn.execute(SHEET_SELECT + " WHERE sh.id = ?", (sheet_id,)).fetchone()


def home_sheets(conn: sqlite3.Connection, home_id: int) -> list[dict]:
    return conn.execute(
        SHEET_SELECT + " WHERE sh.home_id = ? ORDER BY sh.created_at, sh.id", (home_id,)
    ).fetchall()


def owned_sheet(conn: sqlite3.Connection, user: dict, sheet_id: int) -> dict:
    sheet = get_sheet(conn, sheet_id)
    if not sheet or sheet["owner_id"] != user["id"]:
        raise InputError("No such sheet.")
    return sheet


def get_sheet_in_home(conn: sqlite3.Connection, home_id: int, sheet_id: int) -> dict | None:
    sheet = get_sheet(conn, sheet_id)
    return sheet if sheet and sheet["home_id"] == home_id else None


def sheet_url(home: dict, sheet: dict) -> str:
    return f"{home_url(home)}/sheet/{sheet['id']}"


def _check_sheet_title(title: object, fallback: str = "") -> str:
    t = clean_text(title, TITLE_MAX) or fallback
    if not t:
        raise InputError("Give the sheet a name.")
    return t


def create_sheet(
    conn: sqlite3.Connection, user: dict, home_id: int, title: object = "", only: object = None
) -> dict:
    """A new sheet with the home's stickers laid out at the default size, one copy each.

    `only`: optional list of sticker ids to start from (default: all of them).
    """
    home = owned_home(conn, user, home_id)
    n = conn.execute(
        "SELECT COUNT(*) AS n FROM sheets WHERE home_id = ?", (home["id"],)
    ).fetchone()["n"]
    if n >= MAX_SHEETS:
        raise InputError(f"A home can have at most {MAX_SHEETS} sheets.")
    stickers = [s for s in home_stickers(conn, home["id"]) if _sticker_usable_for(s, user["id"])]
    if isinstance(only, list):
        keep = {i for i in only if isinstance(i, int)}
        stickers = [s for s in stickers if s["id"] in keep]
    ts = db.iso(db.now())
    cur = conn.execute(
        INSERT_SHEET,
        (
            home["id"],
            _check_sheet_title(title, f"Sheet {n + 1}"),
            json.dumps(clean_options({})),
            ts,
            ts,
        ),
    )
    border = json.dumps(clean_border({}))
    fx = json.dumps(pipeline.clean_fx({}))
    conn.executemany(
        """INSERT INTO sheet_items (sheet_id, sticker_id, pos, size_mm, count, fx, border)
           VALUES (?, ?, ?, ?, 1, ?, ?)""",
        [
            (cur.lastrowid, s["id"], i, SHEET_DEFAULT_SIZE, fx, border)
            for i, s in enumerate(stickers[:MAX_ITEMS])
        ],
    )
    return get_sheet(conn, cur.lastrowid)


def rename_sheet(conn: sqlite3.Connection, user: dict, sheet_id: int, title: object) -> dict:
    sheet = owned_sheet(conn, user, sheet_id)
    conn.execute(
        "UPDATE sheets SET title = ?, updated_at = ? WHERE id = ?",
        (_check_sheet_title(title), db.iso(db.now()), sheet["id"]),
    )
    return get_sheet(conn, sheet["id"])


def delete_sheet(conn: sqlite3.Connection, user: dict, sheet_id: int) -> None:
    sheet = owned_sheet(conn, user, sheet_id)
    for e in conn.execute("SELECT id FROM exports WHERE sheet_id = ?", (sheet["id"],)).fetchall():
        shutil.rmtree(settings.export_dir / str(e["id"]), ignore_errors=True)
    conn.execute("DELETE FROM sheets WHERE id = ?", (sheet["id"],))


def duplicate_sheet(conn: sqlite3.Connection, user: dict, sheet_id: int) -> dict:
    src = owned_sheet(conn, user, sheet_id)
    n = conn.execute(
        "SELECT COUNT(*) AS n FROM sheets WHERE home_id = ?", (src["home_id"],)
    ).fetchone()["n"]
    if n >= MAX_SHEETS:
        raise InputError(f"A home can have at most {MAX_SHEETS} sheets.")
    ts = db.iso(db.now())
    cur = conn.execute(
        INSERT_SHEET,
        (src["home_id"], clean_text(f"{src['title']} copy", TITLE_MAX), src["options"], ts, ts),
    )
    conn.execute(
        """INSERT INTO sheet_items (sheet_id, sticker_id, pos, size_mm, count, fx, border)
           SELECT ?, sticker_id, pos, size_mm, count, fx, border
           FROM sheet_items WHERE sheet_id = ?""",
        (cur.lastrowid, src["id"]),
    )
    return get_sheet(conn, cur.lastrowid)


def sheet_items(conn: sqlite3.Connection, sheet_id: int) -> list[dict]:
    return conn.execute(
        """SELECT si.*, s.name, s.image_sha, s.owner_id AS sticker_owner, s.status, s.hidden,
                  s.credit, i.width, i.height, u.acct AS owner_acct, u.banned AS owner_banned
           FROM sheet_items si JOIN stickers s ON s.id = si.sticker_id
           JOIN images i ON i.sha = s.image_sha JOIN users u ON u.id = s.owner_id
           WHERE si.sheet_id = ? ORDER BY si.pos""",
        (sheet_id,),
    ).fetchall()


def _item_usable_for(item: dict, owner_id: int) -> bool:
    if item["hidden"] or item["owner_banned"]:
        return False
    return item["sticker_owner"] == owner_id or item["status"] == "public"


def item_json(item: dict, owner_id: int) -> dict:
    return {
        "id": item["id"],
        "sticker": item["sticker_id"],
        "name": item["name"],
        "sha": item["image_sha"],
        "w": item["width"],
        "h": item["height"],
        "size": item["size_mm"],
        "count": item["count"],
        "fx": pipeline.clean_fx(json.loads(item["fx"] or "{}")),
        "border": json.loads(item["border"] or "{}"),
        "usable": _item_usable_for(item, owner_id),
    }


def clean_border(raw: object) -> dict:
    return pipeline.clean_border(raw if isinstance(raw, dict) else {}, pipeline.Options())


def save_sheet_items(
    conn: sqlite3.Connection, user: dict, sheet_id: int, items: object, options: object
) -> dict:
    """Replace a sheet's entries and page settings (the editor autosaves the whole list)."""
    sheet = owned_sheet(conn, user, sheet_id)
    if not isinstance(items, list):
        raise InputError("Bad request.")
    if len(items) > MAX_ITEMS:
        raise InputError(f"A sheet can hold at most {MAX_ITEMS} entries.")
    in_home = {
        r["sticker_id"]
        for r in conn.execute(
            "SELECT sticker_id FROM home_stickers WHERE home_id = ?", (sheet["home_id"],)
        ).fetchall()
    }
    rows, total = [], 0
    allowed: dict[int, bool] = {}
    for pos, it in enumerate(items):
        if not isinstance(it, dict):
            raise InputError("Bad request.")
        try:
            sid = int(it.get("sticker"))
            size = pipeline.clamp(it.get("size"), 5.0, 270.0, SHEET_DEFAULT_SIZE)
            count = min(max(int(it.get("count", 1)), 1), 99)
        except (TypeError, ValueError) as exc:
            raise InputError("Bad request.") from exc
        if sid not in allowed:
            s = get_sticker(conn, sid)
            # Keep entries the owner already had even if the sticker became
            # unusable (shown greyed out, skipped at export), but never let a
            # new one in that the user can't use.
            had = conn.execute(
                "SELECT 1 FROM sheet_items WHERE sheet_id = ? AND sticker_id = ?",
                (sheet["id"], sid),
            ).fetchone()
            allowed[sid] = sid in in_home and bool(s) and (can_use(s, user) or bool(had))
        if not allowed[sid]:
            raise InputError("That sticker isn't in this home.")
        total += count
        fx = pipeline.clean_fx(it.get("fx") if isinstance(it.get("fx"), dict) else {})
        rows.append(
            (
                sheet["id"],
                sid,
                pos,
                size,
                count,
                json.dumps(fx),
                json.dumps(clean_border(it.get("border"))),
            )
        )
    if total > MAX_TOTAL_COPIES:
        raise InputError(f"A sheet can print at most {MAX_TOTAL_COPIES} stickers.")
    conn.execute("DELETE FROM sheet_items WHERE sheet_id = ?", (sheet["id"],))
    conn.executemany(
        """INSERT INTO sheet_items (sheet_id, sticker_id, pos, size_mm, count, fx, border)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.execute(
        "UPDATE sheets SET options = ?, updated_at = ? WHERE id = ?",
        (json.dumps(clean_options(options)), db.iso(db.now()), sheet["id"]),
    )
    _touch_home(conn, sheet["home_id"])
    return get_sheet(conn, sheet["id"])


def clone_home(conn: sqlite3.Connection, user: dict, home_id: int) -> tuple[dict, int]:
    """Copy someone's public home (stickers and sheets) into your own.

    Returns (new home, stickers skipped). Stickers the cloning user can't use
    (the original owner's private uploads) are left out of the copy, and so are
    their entries on the copied sheets.
    """
    src = get_home(conn, home_id)
    if not can_view_home(src, user):
        raise InputError("No such home.")
    new = create_home(conn, user, src["title"], src["blurb"], src["theme"], src["emoji"])
    skipped, pos, kept = 0, 0, set()
    for s in home_stickers(conn, src["id"]):
        if not can_use(s, user):
            skipped += 1
            continue
        conn.execute(
            "INSERT INTO home_stickers (home_id, sticker_id, pos) VALUES (?, ?, ?)",
            (new["id"], s["id"], pos),
        )
        kept.add(s["id"])
        pos += 1
    ts = db.iso(db.now())
    for sh in home_sheets(conn, src["id"]):
        cur = conn.execute(
            INSERT_SHEET,
            (new["id"], sh["title"], sh["options"], ts, ts),
        )
        for it in sheet_items(conn, sh["id"]):
            if it["sticker_id"] in kept:
                conn.execute(
                    """INSERT INTO sheet_items
                       (sheet_id, sticker_id, pos, size_mm, count, fx, border)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        cur.lastrowid,
                        it["sticker_id"],
                        it["pos"],
                        it["size_mm"],
                        it["count"],
                        it["fx"],
                        it["border"],
                    ),
                )
    return get_home(conn, new["id"]), skipped


# --------------------------------------------------------------------- exports

EXPORT_STALE = timedelta(minutes=10)
EXPORTS_PER_HOUR = 30
KEEP_EXPORT_DAYS = 14


def export_spec(conn: sqlite3.Connection, sheet: dict) -> dict:
    """Everything that determines the PDF, with unusable entries dropped."""
    options = sheet_options(sheet)
    back = options["backprint"]
    if not back:
        del options["backprint"]  # keeps the hash of sheets built before the option existed
    items = []
    for it in sheet_items(conn, sheet["id"]):
        if not _item_usable_for(it, sheet["owner_id"]):
            continue
        items.append(
            {
                **({"id": it["sticker_id"]} if back else {}),
                "sha": it["image_sha"],
                "name": it["name"],
                "size": it["size_mm"],
                "count": it["count"],
                "fx": json.loads(it["fx"] or "{}"),
                "border": json.loads(it["border"] or "{}"),
            }
        )
    spec = {"items": items, "options": options, "v": 1}
    if back:
        spec["qr_base"] = settings.base_url  # the address the back-print codes point at
    return spec


def spec_hash(spec: dict) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:32]


def get_export(conn: sqlite3.Connection, export_id: int) -> dict | None:
    return conn.execute("SELECT * FROM exports WHERE id = ?", (export_id,)).fetchone()


def latest_export(conn: sqlite3.Connection, sheet: dict) -> dict | None:
    """The newest successful build, if it still matches the sheet's contents."""
    h = spec_hash(export_spec(conn, sheet))
    return conn.execute(
        """SELECT * FROM exports WHERE sheet_id = ? AND spec_hash = ? AND status = 'done'
           ORDER BY id DESC LIMIT 1""",
        (sheet["id"], h),
    ).fetchone()


def newest_done_export(conn: sqlite3.Connection, sheet_id: int) -> dict | None:
    """The newest successful build, current or not (what a public page offers)."""
    return conn.execute(
        "SELECT * FROM exports WHERE sheet_id = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
        (sheet_id,),
    ).fetchone()


def sheet_card(conn: sqlite3.Connection, sheet: dict) -> dict:
    """What a list of sheets shows: the newest PDF and whether it's up to date."""
    newest = newest_done_export(conn, sheet["id"])
    current = latest_export(conn, sheet)
    return {
        "sheet": sheet,
        "export": newest,
        "stale": bool(newest) and not current,
    }


def export_is_shareable(conn: sqlite3.Connection, export: dict, home: dict) -> bool:
    """May people other than the owner still be given this built PDF?

    A PDF keeps its images after they are taken down, withdrawn, deleted or
    removed from the home, so every one must still be in the home and usable.
    """
    if export["shas"] is None:  # built before images were recorded
        sheet = get_sheet(conn, export["sheet_id"])
        return export["spec_hash"] == spec_hash(export_spec(conn, sheet))
    allowed = {
        s["image_sha"]
        for s in home_stickers(conn, home["id"])
        if _sticker_usable_for(s, home["owner_id"])
    }
    return set(export["shas"].split()) <= allowed


def export_home(conn: sqlite3.Connection, export: dict) -> dict | None:
    """The home an export belongs to (via its sheet)."""
    sheet = get_sheet(conn, export["sheet_id"])
    return get_home(conn, sheet["home_id"]) if sheet else None


def request_export(conn: sqlite3.Connection, user: dict, sheet_id: int) -> dict:
    sheet = owned_sheet(conn, user, sheet_id)
    spec = export_spec(conn, sheet)
    if not spec["items"]:
        raise InputError("Add at least one sticker first.")
    h = spec_hash(spec)
    # A finished build is never re-used: the same sheet can render differently
    # after a release. Only a repeat click on a pending one gets it back.
    pending = conn.execute(
        """SELECT * FROM exports WHERE sheet_id = ? AND spec_hash = ?
           AND status IN ('queued', 'running') ORDER BY id DESC LIMIT 1""",
        (sheet["id"], h),
    ).fetchone()
    if pending:
        return pending
    active = conn.execute(
        "SELECT COUNT(*) AS n FROM exports WHERE user_id = ? AND status IN ('queued', 'running')",
        (user["id"],),
    ).fetchone()["n"]
    if active:
        raise InputError("Another sheet of yours is still being built; one at a time, please.")
    hour_ago = db.iso(db.now() - timedelta(hours=1))
    recent = conn.execute(
        "SELECT COUNT(*) AS n FROM exports WHERE user_id = ? AND created_at > ?",
        (user["id"], hour_ago),
    ).fetchone()["n"]
    if recent >= EXPORTS_PER_HOUR:
        raise InputError("That's a lot of sheets in one hour; try again a bit later.")
    if not storage.disk_has_room():
        raise InputError("The site is out of storage space right now. Sorry!")
    cur = conn.execute(
        "INSERT INTO exports (sheet_id, user_id, spec_hash, created_at) VALUES (?, ?, ?, ?)",
        (sheet["id"], user["id"], h, db.iso(db.now())),
    )
    return get_export(conn, cur.lastrowid)


def queue_position(conn: sqlite3.Connection, export: dict) -> int:
    if export["status"] != "queued":
        return 0
    return conn.execute(
        "SELECT COUNT(*) AS n FROM exports WHERE status IN ('queued', 'running') AND id < ?",
        (export["id"],),
    ).fetchone()["n"]


def claim_next_export(conn: sqlite3.Connection) -> tuple[dict, dict] | None:
    """Mark the oldest queued export running; return it with its spec."""
    e = conn.execute("SELECT * FROM exports WHERE status = 'queued' ORDER BY id LIMIT 1").fetchone()
    if not e:
        return None
    sheet = get_sheet(conn, e["sheet_id"])
    spec = export_spec(conn, sheet)
    shas = " ".join(sorted({it["sha"] for it in spec["items"]}))
    conn.execute(
        """UPDATE exports SET status = 'running', started_at = ?, attempts = attempts + 1,
                              shas = ? WHERE id = ?""",
        (db.iso(db.now()), shas, e["id"]),
    )
    return get_export(conn, e["id"]), spec


def finish_export(conn: sqlite3.Connection, export_id: int, result: dict) -> None:
    if result.get("error"):
        conn.execute(
            """UPDATE exports SET status = 'failed', error = ?, log = ?, finished_at = ?
               WHERE id = ?""",
            (
                str(result["error"])[:1000],
                "\n".join(result.get("log", []))[-8000:],
                db.iso(db.now()),
                export_id,
            ),
        )
        return
    conn.execute(
        """UPDATE exports SET status = 'done', pages = ?, placed = ?, strategy = ?, log = ?,
                              finished_at = ? WHERE id = ?""",
        (
            int(result["pages"]),
            int(result["placed"]),
            str(result.get("strategy", ""))[:200],
            "\n".join(result.get("log", []))[-8000:],
            db.iso(db.now()),
            export_id,
        ),
    )


MAX_BUILD_ATTEMPTS = 2


def recover_exports(conn: sqlite3.Connection) -> int:
    """After a restart, anything left 'running' never finished: queue it again.

    Unless it has been tried before: a build that takes the server down with it
    must not be retried forever.
    """
    conn.execute(
        """UPDATE exports SET status = 'failed', error = 'Build failed.', finished_at = ?
           WHERE status = 'running' AND attempts >= ?""",
        (db.iso(db.now()), MAX_BUILD_ATTEMPTS),
    )
    return conn.execute(
        "UPDATE exports SET status = 'queued', started_at = NULL WHERE status = 'running'"
    ).rowcount


def _dir_bytes(path: Path) -> int:
    try:
        return sum(f.stat().st_size for f in path.iterdir() if f.is_file())
    except OSError:
        return 0


def trim_exports(conn: sqlite3.Connection, user_id: int | None) -> int:
    """Delete a user's oldest builds beyond their space for them (newest always stays)."""
    user = get_user(conn, user_id) if user_id else None
    if not user:
        return 0
    limit = settings.export_quota_mb * 1024 * 1024 * (ADMIN_LIMIT_FACTOR if is_admin(user) else 1)
    rows = conn.execute(
        "SELECT id FROM exports WHERE user_id = ? AND status = 'done' ORDER BY id DESC",
        (user_id,),
    ).fetchall()
    used, dropped = 0, 0
    for i, r in enumerate(rows):
        path = settings.export_dir / str(r["id"])
        used += _dir_bytes(path)
        if i and used > limit:
            shutil.rmtree(path, ignore_errors=True)
            conn.execute("DELETE FROM exports WHERE id = ?", (r["id"],))
            dropped += 1
    return dropped


def prune_exports(conn: sqlite3.Connection) -> int:
    """Drop failed/old builds, keeping each sheet's newest successful one."""
    cutoff = db.iso(db.now() - timedelta(days=KEEP_EXPORT_DAYS))
    rows = conn.execute(
        """SELECT e.id FROM exports e WHERE
             (e.status = 'failed' AND e.created_at < ?)
             OR (e.status = 'done' AND e.id < (
                 SELECT MAX(id) FROM exports x
                 WHERE x.sheet_id = e.sheet_id AND x.status = 'done'))""",
        (cutoff,),
    ).fetchall()
    for r in rows:
        shutil.rmtree(settings.export_dir / str(r["id"]), ignore_errors=True)
        conn.execute("DELETE FROM exports WHERE id = ?", (r["id"],))
    return len(rows)


def export_json(conn: sqlite3.Connection, e: dict) -> dict:
    out = {
        "id": e["id"],
        "status": e["status"],
        "error": e["error"],
        "pages": e["pages"],
        "placed": e["placed"],
        "strategy": e["strategy"],
        "queue": queue_position(conn, e),
    }
    if e["status"] == "done":
        out["pdf"] = f"/exports/{e['id']}/sheet.pdf"
        out["previews"] = [f"/exports/{e['id']}/p{i}.jpg" for i in range(1, e["pages"] + 1)]
    return out


# ----------------------------------------------------------------------- claims

CLAIM_KINDS = {
    "copyright": "Copyright infringement",
    "trademark": "Trademark infringement",
    "abuse": "Abusive or illegal content",
    "other": "Something else",
}
CLAIMS_PER_IP_PER_DAY = 5
OPEN_CLAIMS_CAP = 500  # stop accepting (and say so) rather than fill the disk
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")


def ip_hash(ip: str) -> str:
    return hmac.new(settings.session_secret, ip.encode(), hashlib.sha256).hexdigest()[:24]


def submit_claim(conn: sqlite3.Connection, form: dict, ip: str, user: dict | None) -> dict:
    kind = form.get("kind") if form.get("kind") in CLAIM_KINDS else ""
    name = clean_text(form.get("name"), 120)
    email = clean_text(form.get("email"), 254)
    org = clean_text(form.get("organization"), 160)
    target = clean_text(form.get("target_url"), 500)
    original = clean_text(form.get("original_url"), 500)
    desc = form.get("description") if isinstance(form.get("description"), str) else ""
    desc = "\n".join(clean_text(line, 4000) for line in desc.splitlines()).strip()[:4000]
    errors = []
    if not kind:
        errors.append("Pick what kind of claim this is.")
    if not name:
        errors.append("Your name is required.")
    if not EMAIL_RE.match(email):
        errors.append("A valid email address is required so we can reply.")
    if not target:
        errors.append("Tell us which page or sticker this is about.")
    if len(desc) < 20:
        errors.append("Please describe the problem (at least a sentence).")
    if kind in ("copyright", "trademark") and form.get("good_faith") not in ("on", "1", True):
        errors.append("Please confirm the good-faith statement.")
    if errors:
        raise InputError(" ".join(errors))
    h = ip_hash(ip)
    day_ago = db.iso(db.now() - timedelta(days=1))
    if (
        conn.execute(
            "SELECT COUNT(*) AS n FROM claims WHERE ip_hash = ? AND created_at > ?", (h, day_ago)
        ).fetchone()["n"]
        >= CLAIMS_PER_IP_PER_DAY
    ):
        raise InputError("We've received several claims from you today; please try tomorrow.")
    if (
        conn.execute("SELECT COUNT(*) AS n FROM claims WHERE status = 'open'").fetchone()["n"]
        >= OPEN_CLAIMS_CAP
    ):
        raise InputError("Our claims inbox is full right now; please email us instead.")
    cur = conn.execute(
        """INSERT INTO claims (kind, name, email, organization, target_url, original_url,
                               description, good_faith, user_id, ip_hash, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            kind,
            name,
            email,
            org,
            target,
            original,
            desc,
            int(form.get("good_faith") in ("on", "1", True)),
            user["id"] if user else None,
            h,
            db.iso(db.now()),
        ),
    )
    return conn.execute("SELECT * FROM claims WHERE id = ?", (cur.lastrowid,)).fetchone()


def list_claims(conn: sqlite3.Connection, status: str | None = "open") -> list[dict]:
    if status:
        return conn.execute(
            "SELECT * FROM claims WHERE status = ? ORDER BY id DESC", (status,)
        ).fetchall()
    return conn.execute("SELECT * FROM claims ORDER BY id DESC LIMIT 500").fetchall()


def resolve_claim(conn: sqlite3.Connection, claim_id: int, status: str, note: str = "") -> bool:
    if status not in ("open", "resolved", "dismissed"):
        raise InputError("Bad status.")
    return bool(
        conn.execute(
            "UPDATE claims SET status = ?, admin_note = ?, resolved_at = ? WHERE id = ?",
            (
                status,
                clean_text(note, 1000),
                None if status == "open" else db.iso(db.now()),
                claim_id,
            ),
        ).rowcount
    )


def stats(conn: sqlite3.Connection) -> dict:
    one = lambda sql: conn.execute(sql).fetchone()["n"]  # noqa: E731
    return {
        "users": one("SELECT COUNT(*) AS n FROM users"),
        "stickers": one("SELECT COUNT(*) AS n FROM stickers"),
        "public": one("SELECT COUNT(*) AS n FROM stickers WHERE status = 'public'"),
        "pending": one("SELECT COUNT(*) AS n FROM stickers WHERE status = 'pending'"),
        "images_mb": round(one("SELECT COALESCE(SUM(bytes), 0) AS n FROM images") / 2**20, 1),
        "homes": one("SELECT COUNT(*) AS n FROM homes"),
        "public_homes": one("SELECT COUNT(*) AS n FROM homes WHERE is_public = 1"),
        "listed_homes": one(
            "SELECT COUNT(*) AS n FROM homes WHERE is_public = 1 AND listing = 'listed'"
        ),
        "pending_listings": one(
            "SELECT COUNT(*) AS n FROM homes WHERE is_public = 1 AND listing = 'pending'"
        ),
        "open_claims": one("SELECT COUNT(*) AS n FROM claims WHERE status = 'open'"),
        "queued_exports": one(
            "SELECT COUNT(*) AS n FROM exports WHERE status IN ('queued', 'running')"
        ),
    }
