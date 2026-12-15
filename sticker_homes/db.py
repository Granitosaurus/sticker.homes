"""Thin sqlite layer: one connection per unit of work, plain SQL, rows as dicts.

Same shape as giveaway.quest's: WAL, explicit BEGIN/COMMIT, `PRAGMA
user_version` migrations appended to `_migrate`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .config import settings

# AUTOINCREMENT: a printed QR code points at a sticker id for good, so a deleted
# sticker's id must never be handed to a new one (plain rowids reuse the top id).
STICKERS_TABLE = """CREATE TABLE IF NOT EXISTS {name} (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    image_sha    TEXT NOT NULL REFERENCES images(sha),
    name         TEXT NOT NULL,
    tags         TEXT NOT NULL DEFAULT '',       -- space separated, lower-case
    source_url   TEXT NOT NULL DEFAULT '',       -- where an URL upload came from
    credit       TEXT NOT NULL DEFAULT '',       -- artist / attribution, shown in the library
    description  TEXT NOT NULL DEFAULT '',       -- short note from the creator, shown in the popup
    license      TEXT NOT NULL DEFAULT 'cc0',    -- key of services.LICENSES
    status       TEXT NOT NULL DEFAULT 'private',
    review_note  TEXT NOT NULL DEFAULT '',
    reviewed_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    reviewed_at  TEXT,
    submitted_at TEXT,
    hidden       INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    UNIQUE (owner_id, image_sha)
);
"""

SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS mastodon_apps (
    instance      TEXT PRIMARY KEY,
    client_id     TEXT NOT NULL,
    client_secret TEXT NOT NULL,
    redirect_uri  TEXT NOT NULL,
    scopes        TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id                 INTEGER PRIMARY KEY,
    instance           TEXT NOT NULL,
    remote_id          TEXT NOT NULL,
    acct               TEXT NOT NULL,   -- username@instance, lower-cased
    username           TEXT NOT NULL,
    display_name       TEXT NOT NULL DEFAULT '',
    avatar_url         TEXT NOT NULL DEFAULT '',
    profile_url        TEXT NOT NULL DEFAULT '',
    account_created_at TEXT,
    is_admin           INTEGER NOT NULL DEFAULT 0,  -- set with `homes admin grant`
    banned             INTEGER NOT NULL DEFAULT 0,
    created_at         TEXT NOT NULL,
    last_login_at      TEXT NOT NULL,
    UNIQUE (instance, remote_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS users_acct ON users (acct);

-- Content-addressed image store: one row per distinct normalised PNG
-- (data/images/<sha[:2]>/<sha>.png + a .webp thumbnail). Several stickers
-- (different owners) may share one image; the file goes when the last does.
CREATE TABLE IF NOT EXISTS images (
    sha        TEXT PRIMARY KEY,
    width      INTEGER NOT NULL,   -- of the stored (already trimmed) PNG
    height     INTEGER NOT NULL,
    bytes      INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

-- A sticker is one user's entry for an image. status:
--   private  only the owner (and admins) can see or use it
--   pending  submitted to the public library, waiting for an admin
--   public   approved: in the public library, anyone can use it
--   rejected the admin said no (review_note says why); still private
-- `hidden` is an admin takedown (claims): unusable and unserved for everyone
-- but the owner and admins, whatever the status.
"""
    + STICKERS_TABLE.format(name="stickers")
    + """CREATE INDEX IF NOT EXISTS stickers_owner ON stickers (owner_id);
CREATE INDEX IF NOT EXISTS stickers_status ON stickers (status);
CREATE INDEX IF NOT EXISTS stickers_image ON stickers (image_sha);

-- Full-text index over name/tags/credit (trigram: matches inside words, so
-- "cat" finds "bugcat-nap"). External-content, kept in sync by triggers.
CREATE VIRTUAL TABLE IF NOT EXISTS stickers_fts USING fts5(
    name, tags, credit, content='stickers', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS stickers_fts_ai AFTER INSERT ON stickers BEGIN
    INSERT INTO stickers_fts (rowid, name, tags, credit)
    VALUES (new.id, new.name, new.tags, new.credit);
END;
CREATE TRIGGER IF NOT EXISTS stickers_fts_ad AFTER DELETE ON stickers BEGIN
    INSERT INTO stickers_fts (stickers_fts, rowid, name, tags, credit)
    VALUES ('delete', old.id, old.name, old.tags, old.credit);
END;
CREATE TRIGGER IF NOT EXISTS stickers_fts_au AFTER UPDATE OF name, tags, credit ON stickers BEGIN
    INSERT INTO stickers_fts (stickers_fts, rowid, name, tags, credit)
    VALUES ('delete', old.id, old.name, old.tags, old.credit);
    INSERT INTO stickers_fts (rowid, name, tags, credit)
    VALUES (new.id, new.name, new.tags, new.credit);
END;

-- A home is a styled sticker collection; its sheets (below) print as cut-ready PDFs.
CREATE TABLE IF NOT EXISTS homes (
    id          INTEGER PRIMARY KEY,
    owner_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    slug        TEXT NOT NULL,
    title       TEXT NOT NULL,
    blurb       TEXT NOT NULL DEFAULT '',
    theme       TEXT NOT NULL DEFAULT 'meadow',
    emoji       TEXT NOT NULL DEFAULT '',
    is_public   INTEGER NOT NULL DEFAULT 0,
    hidden      INTEGER NOT NULL DEFAULT 0,      -- admin takedown
    options     TEXT NOT NULL DEFAULT '{}',      -- unused since v3 (options live on sheets)
    -- Directory listing of a public home (open houses, profiles, front page, sitemap):
    --   unlisted  only reachable by its link (the default)
    --   pending   the owner asked to be listed; waiting for an admin
    --   listed    an admin approved it
    --   rejected  the admin said no (listing_note says why); still unlisted
    listing              TEXT NOT NULL DEFAULT 'unlisted',
    listing_note         TEXT NOT NULL DEFAULT '',
    listing_requested_at TEXT,
    listing_reviewed_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    listing_reviewed_at  TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE (owner_id, slug)
);

-- Likes on public homes: one per (home, user).
CREATE TABLE IF NOT EXISTS home_likes (
    home_id    INTEGER NOT NULL REFERENCES homes(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (home_id, user_id)
);
CREATE INDEX IF NOT EXISTS home_likes_user ON home_likes (user_id);

-- Likes on public library stickers: one per (sticker, user).
CREATE TABLE IF NOT EXISTS sticker_likes (
    sticker_id INTEGER NOT NULL REFERENCES stickers(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (sticker_id, user_id)
);
CREATE INDEX IF NOT EXISTS sticker_likes_user ON sticker_likes (user_id);

-- The designs in a home: which stickers it collects (a sticker can be in many homes).
CREATE TABLE IF NOT EXISTS home_stickers (
    home_id    INTEGER NOT NULL REFERENCES homes(id) ON DELETE CASCADE,
    sticker_id INTEGER NOT NULL REFERENCES stickers(id) ON DELETE CASCADE,
    pos        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (home_id, sticker_id)
);
CREATE INDEX IF NOT EXISTS home_stickers_sticker ON home_stickers (sticker_id);

-- A sheet is one print layout of a home's stickers: its own sizes, copies,
-- filters, cut lines and page settings. A home can have several.
CREATE TABLE IF NOT EXISTS sheets (
    id         INTEGER PRIMARY KEY,
    home_id    INTEGER NOT NULL REFERENCES homes(id) ON DELETE CASCADE,
    title      TEXT NOT NULL,
    options    TEXT NOT NULL DEFAULT '{}',      -- sheet settings JSON (gap, margin, ...)
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sheets_home ON sheets (home_id);

CREATE TABLE IF NOT EXISTS sheet_items (
    id         INTEGER PRIMARY KEY,
    sheet_id   INTEGER NOT NULL REFERENCES sheets(id) ON DELETE CASCADE,
    sticker_id INTEGER NOT NULL REFERENCES stickers(id) ON DELETE CASCADE,
    pos        INTEGER NOT NULL,
    size_mm    REAL NOT NULL,
    count      INTEGER NOT NULL,
    fx         TEXT NOT NULL DEFAULT '{}',
    border     TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS sheet_items_sheet ON sheet_items (sheet_id);
CREATE INDEX IF NOT EXISTS sheet_items_sticker ON sheet_items (sticker_id);

-- PDF builds. Queued by the editor, run one at a time by the background loop
-- in a subprocess (render.py). `spec_hash` is the hash of everything that
-- affects the output, used to tell whether a build is out of date.
CREATE TABLE IF NOT EXISTS exports (
    id          INTEGER PRIMARY KEY,
    sheet_id    INTEGER NOT NULL REFERENCES sheets(id) ON DELETE CASCADE,
    user_id     INTEGER REFERENCES users(id) ON DELETE SET NULL,
    spec_hash   TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'queued',  -- queued | running | done | failed
    pages       INTEGER NOT NULL DEFAULT 0,
    placed      INTEGER NOT NULL DEFAULT 0,
    strategy    TEXT NOT NULL DEFAULT '',
    log         TEXT NOT NULL DEFAULT '',
    error       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0,  -- times a build was started
    shas        TEXT                          -- images in the build, space separated
);

-- Copyright / trademark / abuse claims from the public form. Nothing acts on
-- these automatically: an admin reads them (`homes claims`, /admin) and hides
-- the sticker or home by hand. `ip_hash` is a keyed hash, only for rate limits.
CREATE TABLE IF NOT EXISTS claims (
    id           INTEGER PRIMARY KEY,
    kind         TEXT NOT NULL,          -- copyright | trademark | abuse | other
    name         TEXT NOT NULL,
    email        TEXT NOT NULL,
    organization TEXT NOT NULL DEFAULT '',
    target_url   TEXT NOT NULL,          -- the sticker.homes page in question
    original_url TEXT NOT NULL DEFAULT '',  -- where the original work lives
    description  TEXT NOT NULL,
    good_faith   INTEGER NOT NULL DEFAULT 0,
    user_id      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    ip_hash      TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'open',  -- open | resolved | dismissed
    admin_note   TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    resolved_at  TEXT
);
CREATE INDEX IF NOT EXISTS claims_status ON claims (status);
CREATE INDEX IF NOT EXISTS claims_ip ON claims (ip_hash, created_at);

-- Cut-outs from photos sent to the image model (extract.py), for the daily limits on
-- the site's own API key and the admin dashboard's cost estimate. Nothing about the
-- photo or the prompt is kept. A call that never got an answer from the model is
-- deleted again (it cost nothing).
CREATE TABLE IF NOT EXISTS extractions (
    id             INTEGER PRIMARY KEY,
    user_id        INTEGER REFERENCES users(id) ON DELETE SET NULL,
    own_key        INTEGER NOT NULL DEFAULT 0,      -- 1: the user's own key paid for it
    status         TEXT NOT NULL DEFAULT 'running', -- running | done | empty
    created_at     TEXT NOT NULL,
    model          TEXT NOT NULL DEFAULT '',
    image_size     TEXT NOT NULL DEFAULT '',        -- 1K | 2K | 4K, as asked for
    input_tokens   INTEGER,                         -- from the API's usage, when it sent one
    output_tokens  INTEGER,
    thought_tokens INTEGER,
    cost_usd       REAL,                            -- estimate at the prices of the day
    cost_estimated INTEGER NOT NULL DEFAULT 0       -- 1: no usage sent, cost from image size
);
CREATE INDEX IF NOT EXISTS extractions_time ON extractions (own_key, created_at);
CREATE INDEX IF NOT EXISTS extractions_user ON extractions (user_id, own_key, created_at);
"""
)


def now() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    """Stable, sortable UTC timestamp format used everywhere in the database."""
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _dict_factory(cursor: sqlite3.Cursor, row: tuple) -> dict:
    return {col[0]: row[i] for i, col in enumerate(cursor.description)}


# Indexes on columns that a migration may have just added; run after _migrate.
SCHEMA_POST = """
CREATE INDEX IF NOT EXISTS exports_sheet ON exports (sheet_id);
CREATE INDEX IF NOT EXISTS exports_status ON exports (status);
CREATE INDEX IF NOT EXISTS homes_listing ON homes (listing);

-- Images that may just have stopped being public, for cdn.flush to purge from the
-- Cloudflare edge. Triggers, not calls in services, so the CLI, cascades and any future
-- code path are covered too. cdn.flush re-checks each one and drops the rest.
CREATE TABLE IF NOT EXISTS cdn_purge (
    id  INTEGER PRIMARY KEY,
    sha TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS cdn_sticker_change AFTER UPDATE OF status, hidden ON stickers
WHEN (OLD.hidden = 0 AND NEW.hidden = 1) OR (OLD.status = 'public' AND NEW.status != 'public')
BEGIN INSERT INTO cdn_purge (sha) VALUES (OLD.image_sha); END;
CREATE TRIGGER IF NOT EXISTS cdn_sticker_delete AFTER DELETE ON stickers
BEGIN INSERT INTO cdn_purge (sha) VALUES (OLD.image_sha); END;
CREATE TRIGGER IF NOT EXISTS cdn_home_change AFTER UPDATE OF is_public, hidden ON homes
WHEN OLD.is_public = 1 AND OLD.hidden = 0 AND (NEW.is_public = 0 OR NEW.hidden = 1)
BEGIN
    INSERT INTO cdn_purge (sha) SELECT s.image_sha FROM home_stickers hs
    JOIN stickers s ON s.id = hs.sticker_id WHERE hs.home_id = NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS cdn_home_sticker_delete AFTER DELETE ON home_stickers
BEGIN INSERT INTO cdn_purge (sha) SELECT image_sha FROM stickers WHERE id = OLD.sticker_id; END;
CREATE TRIGGER IF NOT EXISTS cdn_user_banned AFTER UPDATE OF banned ON users
WHEN OLD.banned = 0 AND NEW.banned = 1
BEGIN INSERT INTO cdn_purge (sha) SELECT image_sha FROM stickers WHERE owner_id = NEW.id; END;
"""

SCHEMA_VERSION = 8


def _migrate(conn: sqlite3.Connection, version: int) -> None:
    """Bring an existing database from `version` up to SCHEMA_VERSION, one step at a time."""
    if version < 1:
        pass  # v1: initial schema, created by SCHEMA above
    if version < 2:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(stickers)").fetchall()}
        if "license" not in cols:
            conn.execute("ALTER TABLE stickers ADD COLUMN license TEXT NOT NULL DEFAULT 'cc0'")
    if version < 3:
        _homes_to_sheets(conn)
    if version < 4:
        conn.execute("INSERT INTO stickers_fts (stickers_fts) VALUES ('rebuild')")
    if version < 5:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(exports)")}
        if "attempts" not in cols:
            conn.execute("ALTER TABLE exports ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
        if "shas" not in cols:
            conn.execute("ALTER TABLE exports ADD COLUMN shas TEXT")
    if version < 6:
        _home_listing(conn)
    if version < 7:
        _stickers_autoincrement(conn)
    if version < 8:
        pass  # v8: the extractions table, created by SCHEMA above


def _home_listing(conn: sqlite3.Connection) -> None:
    """v6: public homes are only in directories once an admin approves their listing.

    Homes that are public at upgrade time were already listed, so they stay listed
    (owner's decision, 2026-12-13). Private homes start unlisted.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(homes)")}
    for name, ddl in (
        ("listing", "TEXT NOT NULL DEFAULT 'unlisted'"),
        ("listing_note", "TEXT NOT NULL DEFAULT ''"),
        ("listing_requested_at", "TEXT"),
        ("listing_reviewed_by", "INTEGER REFERENCES users(id) ON DELETE SET NULL"),
        ("listing_reviewed_at", "TEXT"),
    ):
        if name not in cols:
            conn.execute(f"ALTER TABLE homes ADD COLUMN {name} {ddl}")
    conn.execute("UPDATE homes SET listing = 'listed' WHERE is_public = 1")


def _stickers_autoincrement(conn: sqlite3.Connection) -> None:
    """v7: stickers gets AUTOINCREMENT and a `description` column.

    SQLite can't add AUTOINCREMENT in place, so rebuild the table the documented
    way (create, copy, drop, rename) with foreign keys off, then recreate its
    indexes and triggers, which went with the old table. The FTS index is
    keyed by rowid, which the copy keeps. A fresh database already has both.
    """
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'stickers'").fetchone()
    if not sql or "AUTOINCREMENT" in sql[0].upper():
        return
    if conn.in_transaction:  # earlier steps may have left one open
        conn.execute("COMMIT")
    conn.execute("PRAGMA foreign_keys=OFF")
    cols = ", ".join(r[1] for r in conn.execute("PRAGMA table_info(stickers)"))
    conn.execute("BEGIN")  # all or nothing: a half-done rebuild would lose the stickers table
    # Triggers on other tables whose bodies name `stickers` (the CDN purge ones) make the
    # drop/rename fail. SCHEMA_POST, which init_db runs right after, creates them again.
    for (name,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name != 'stickers'"
        " AND sql LIKE '%stickers%'"
    ).fetchall():
        conn.execute(f'DROP TRIGGER "{name}"')
    conn.execute(STICKERS_TABLE.format(name="stickers_new").replace(" IF NOT EXISTS", ""))
    conn.execute(f"INSERT INTO stickers_new ({cols}) SELECT {cols} FROM stickers")
    conn.execute("DROP TABLE stickers")
    conn.execute("ALTER TABLE stickers_new RENAME TO stickers")
    conn.execute("COMMIT")
    conn.executescript(SCHEMA)  # idempotent: puts back the indexes and triggers


def _homes_to_sheets(conn: sqlite3.Connection) -> None:
    """v3: a home's stickers become `home_stickers`; its old layout becomes 'Sheet 1'.

    Before, a home *was* one layout (home_items + homes.options) with its builds
    in exports.home_id. The old tables are rebuilt on the new shape; a fresh
    database already has the new tables and skips all of this.
    """
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "home_items" in tables:
        conn.execute(
            """INSERT OR IGNORE INTO home_stickers (home_id, sticker_id, pos)
               SELECT home_id, sticker_id, MIN(pos) FROM home_items GROUP BY home_id, sticker_id"""
        )
        conn.execute(
            """INSERT INTO sheets (home_id, title, options, created_at, updated_at)
               SELECT id, 'Sheet 1', options, created_at, updated_at FROM homes
               WHERE id IN (SELECT home_id FROM home_items UNION SELECT home_id FROM exports)"""
        )
        conn.execute(
            """INSERT INTO sheet_items (sheet_id, sticker_id, pos, size_mm, count, fx, border)
               SELECT sh.id, hi.sticker_id, hi.pos, hi.size_mm, hi.count, hi.fx, hi.border
               FROM home_items hi JOIN sheets sh ON sh.home_id = hi.home_id ORDER BY hi.id"""
        )
        conn.execute("DROP TABLE home_items")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(exports)")}
    if "home_id" in cols:
        conn.execute("ALTER TABLE exports RENAME TO exports_old")
        conn.execute(
            """CREATE TABLE exports (
                id INTEGER PRIMARY KEY,
                sheet_id INTEGER NOT NULL REFERENCES sheets(id) ON DELETE CASCADE,
                user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                spec_hash TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                pages INTEGER NOT NULL DEFAULT 0,
                placed INTEGER NOT NULL DEFAULT 0,
                strategy TEXT NOT NULL DEFAULT '',
                log TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT)"""
        )
        conn.execute(
            """INSERT INTO exports (id, sheet_id, user_id, spec_hash, status, pages, placed,
                                    strategy, log, error, created_at, started_at, finished_at)
               SELECT e.id, sh.id, e.user_id, e.spec_hash, e.status, e.pages, e.placed,
                      e.strategy, e.log, e.error, e.created_at, e.started_at, e.finished_at
               FROM exports_old e JOIN sheets sh ON sh.home_id = e.home_id"""
        )
        conn.execute("DROP TABLE exports_old")


def init_db(path: Path | None = None) -> None:
    path = path or settings.db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version < SCHEMA_VERSION:
            _migrate(conn, version)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.executescript(SCHEMA_POST)


@contextmanager
def _transaction(path: Path | None, begin: str, read_only: bool) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(path or settings.db_path, timeout=10, isolation_level=None)
    conn.row_factory = _dict_factory
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        if read_only:
            conn.execute("PRAGMA query_only=ON")
        conn.execute(begin)
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:  # BEGIN itself may be what failed
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def connect(path: Path | None = None):
    """One unit of work that may write. Commits on success, rolls back on error.

    Holds the database's only write lock throughout, so never do network
    requests, image work or anything else slow inside it. Use `read` when
    nothing is written.
    """
    # Take the write lock up front: no busy upgrade, no check-then-write races.
    return _transaction(path, "BEGIN IMMEDIATE", read_only=False)


def read(path: Path | None = None):
    """A read-only unit of work: a consistent snapshot that blocks nobody (WAL)."""
    return _transaction(path, "BEGIN", read_only=True)


def backup(dest_dir: Path | None = None, keep: int = 48) -> Path:
    """Consistent online backup of the database via sqlite's backup API.

    Images are content-addressed, immutable files under data/images; back that
    directory up with a plain file copy (rclone copy --immutable), not this.
    """
    dest_dir = dest_dir or settings.backup_dir
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = now().strftime("%Y%m%dT%H%M%SZ")
    dest = dest_dir / f"homes-{stamp}.sqlite3"
    src = sqlite3.connect(settings.db_path)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    backups = sorted(dest_dir.glob("homes-*.sqlite3"))
    for old in backups[:-keep] if keep > 0 else []:
        old.unlink()
    return dest
