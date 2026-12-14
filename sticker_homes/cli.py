"""`homes` command line: run the server, manage admins, review the library, read claims."""

from __future__ import annotations

import sys
from pathlib import Path

from cyclopts import App

from . import db, services
from .config import settings

app = App(name="homes", help="sticker.homes administration.")
admin = App(name="admin", help="Admin and ban flags on user accounts.")
library = App(name="library", help="Public-library review queue and sticker takedowns.")
claims = App(name="claims", help="Copyright / trademark / abuse claims inbox.")
homes_app = App(name="home", help="Home takedowns.")
for sub in (admin, library, claims, homes_app):
    app.command(sub)


def _conn():
    db.init_db()
    return db.connect()


@app.command
def serve(
    host: str = "127.0.0.1",
    port: int = 8000,
    reload: bool = False,
    debug: bool = False,
) -> None:
    """Run the web server (uvicorn). Always one worker: the export queue lives in-process."""
    import os

    import uvicorn

    if debug:
        os.environ["HOMES_DEBUG"] = "1"
        settings.debug = True
    db.init_db()
    uvicorn.run(
        "sticker_homes.app:app",
        host=host,
        port=port,
        reload=reload,
        workers=1,
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("HOMES_TRUSTED_PROXIES", "127.0.0.1"),
        reload_dirs=[str(Path(__file__).parent)] if reload else None,
    )


@app.command
def init_db() -> None:
    """Create the database and tables if missing."""
    db.init_db()
    print(f"database ready at {settings.db_path}")


@app.command
def backup(dest: Path | None = None, keep: int = 48) -> None:
    """Snapshot the database (images are immutable files: copy data/images separately)."""
    if not settings.db_path.exists():
        sys.exit(f"no database at {settings.db_path}")
    print(db.backup(dest, keep=keep))


@app.command
def stats() -> None:
    """Counts of users, stickers, homes, claims and queued exports."""
    with _conn() as conn:
        for k, v in services.stats(conn).items():
            print(f"{k:>15}: {v}")


@app.command
def gc(dry_run: bool = False) -> None:
    """Remove image files with no database row, and image rows with no sticker."""
    with _conn() as conn:
        known = {r["sha"] for r in conn.execute("SELECT sha FROM images").fetchall()}
        orphans_rows = [
            r["sha"]
            for r in conn.execute(
                "SELECT sha FROM images WHERE sha NOT IN (SELECT image_sha FROM stickers)"
            ).fetchall()
        ]
        if not dry_run:
            for sha in orphans_rows:
                services.gc_image(conn, sha)
    files = 0
    if settings.image_dir.exists():
        for p in settings.image_dir.glob("*/*"):
            sha = p.name.split(".", 1)[0]
            if sha not in known or sha in orphans_rows:
                files += 1
                if not dry_run:
                    p.unlink(missing_ok=True)
    print(f"{'would remove' if dry_run else 'removed'}: {len(orphans_rows)} rows, {files} files")


# ---------------------------------------------------------------- admin


@admin.command
def grant(acct: str) -> None:
    """Make user@instance an admin (they must have logged in once)."""
    with _conn() as conn:
        u = services.set_admin(conn, acct, True)
    print(f"{u['acct']} is now an admin" if u else f"no user {acct} (log in once first)")


@admin.command
def revoke(acct: str) -> None:
    """Take admin rights away from user@instance."""
    with _conn() as conn:
        u = services.set_admin(conn, acct, False)
    print(f"{u['acct']} is no longer an admin" if u else f"no user {acct}")


@admin.command
def ban(acct: str, unban: bool = False) -> None:
    """Ban (or --unban) a user: blocks login and hides their stickers and homes."""
    with _conn() as conn:
        u = services.set_banned(conn, acct, not unban)
    print(f"{u['acct']} {'unbanned' if unban else 'banned'}" if u else f"no user {acct}")


@admin.command
def users(limit: int = 100) -> None:
    """List users with usage. Flags: A=admin B=banned."""
    with _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM users ORDER BY last_login_at DESC LIMIT ?", (limit,)
        ).fetchall()
        for u in rows:
            use = services.usage(conn, u)
            flags = ("A" if u["is_admin"] else "-") + ("B" if u["banned"] else "-")
            print(
                f"{u['acct']:<40} {flags} stickers={use['stickers']:<4} "
                f"{use['bytes'] / 2**20:7.1f} MB  last={u['last_login_at']}"
            )


# ---------------------------------------------------------------- library


def _fmt_sticker(s: dict) -> str:
    flags = "H" if s["hidden"] else "-"
    return (
        f"#{s['id']:<6} {s['status']:<8} {flags} {s['owner_acct']:<32} "
        f"{s['name'][:40]!r} credit={s['credit'][:40]!r}"
    )


@library.command
def queue() -> None:
    """Stickers waiting for public-library approval."""
    with _conn() as conn:
        rows = services.review_queue(conn)
    for s in rows:
        print(_fmt_sticker(s) + f"  {settings.url('/img/' + s['image_sha'] + '.png')}")
    print(f"({len(rows)} pending)")


@library.command
def approve(sticker_id: int, note: str = "") -> None:
    """Approve a sticker into the public library."""
    with _conn() as conn:
        print(_fmt_sticker(services.review(conn, None, sticker_id, True, note)))


@library.command
def reject(sticker_id: int, note: str = "") -> None:
    """Reject a submission (it stays the owner's private sticker)."""
    with _conn() as conn:
        print(_fmt_sticker(services.review(conn, None, sticker_id, False, note)))


@library.command
def hide(sticker_id: int, unhide: bool = False) -> None:
    """Take a sticker down everywhere (or --unhide). The owner still sees it, flagged."""
    with _conn() as conn:
        s = services.set_sticker_hidden(conn, sticker_id, not unhide)
    print(_fmt_sticker(s) if s else "not found")


@library.command
def delete(sticker_id: int, yes: bool = False) -> None:
    """Hard-delete a sticker (and its image, if nobody else has it)."""
    if not yes:
        sys.exit("add --yes to really delete")
    with _conn() as conn:
        print("deleted" if services.admin_delete_sticker(conn, sticker_id) else "not found")


@library.command(name="list")
def list_(status: str = "", q: str = "", owner: str = "", limit: int = 50) -> None:
    """List stickers. --status private|pending|public|rejected, --owner user@instance."""
    where, params = ["1=1"], []
    if status:
        where.append("s.status = ?")
        params.append(status)
    if owner:
        where.append("u.acct = ?")
        params.append(owner.lower().lstrip("@"))
    if q:
        where.append("(s.name LIKE ? OR s.tags LIKE ?)")
        params += [f"%{q}%"] * 2
    with _conn() as conn:
        rows = conn.execute(
            services.STICKER_SELECT
            + " WHERE "
            + " AND ".join(where)
            + " ORDER BY s.id DESC LIMIT ?",
            [*params, limit],
        ).fetchall()
    for s in rows:
        print(_fmt_sticker(s))


# ---------------------------------------------------------------- homes


@homes_app.command(name="hide")
def home_hide(home_id: int, unhide: bool = False) -> None:
    """Take a public home down (or --unhide)."""
    with _conn() as conn:
        h = services.set_home_hidden(conn, home_id, not unhide)
    print(f"#{h['id']} {services.home_url(h)} hidden={h['hidden']}" if h else "not found")


@homes_app.command(name="list")
def home_list(public: bool = False, limit: int = 50) -> None:
    """List homes. Flags: P=public H=hidden, then L=listed R=listing in review X=declined."""
    with _conn() as conn:
        rows = conn.execute(
            services.HOME_SELECT
            + (" WHERE h.is_public = 1" if public else "")
            + " ORDER BY h.updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    for h in rows:
        flags = ("P" if h["is_public"] else "-") + ("H" if h["hidden"] else "-")
        flags += {"listed": "L", "pending": "R", "rejected": "X"}.get(h["listing"], "-")
        counts = f"stickers={h['sticker_count']} sheets={h['sheet_count']}"
        print(f"#{h['id']:<5} {flags} {services.home_url(h):<60} {counts}")


# ---------------------------------------------------------------- claims


@claims.command(name="list")
def claims_list(all: bool = False) -> None:
    """Open claims (--all for every status)."""
    with _conn() as conn:
        rows = services.list_claims(conn, None if all else "open")
    for c in rows:
        print(
            f"#{c['id']:<5} {c['status']:<9} {c['kind']:<9} {c['created_at']} "
            f"{c['email']:<30} {c['target_url'][:60]}"
        )
    print(f"({len(rows)} shown)")


@claims.command
def show(claim_id: int) -> None:
    """Everything in one claim."""
    with _conn() as conn:
        c = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
    if not c:
        sys.exit("not found")
    for k, v in c.items():
        if k != "ip_hash":
            print(f"{k:>13}: {v}")


@claims.command
def resolve(claim_id: int, note: str = "", dismiss: bool = False, reopen: bool = False) -> None:
    """Mark a claim resolved (or --dismiss, or --reopen) with an optional note."""
    status = "open" if reopen else "dismissed" if dismiss else "resolved"
    with _conn() as conn:
        ok = services.resolve_claim(conn, claim_id, status, note)
    print(f"#{claim_id} -> {status}" if ok else "not found")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
