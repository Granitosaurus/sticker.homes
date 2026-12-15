"""Admin area: library and open-house listing review queues, claims inbox, takedowns.

Guarded by `require_admin` (a 404 for everyone else). Admins are set in the
database with `homes admin grant user@instance`.
"""

from __future__ import annotations

import re
from typing import Annotated

from litestar import Request, Router, get, post
from litestar.di import NamedDependency
from litestar.enums import RequestEncodingType
from litestar.params import Body, FromPath, FromQuery
from litestar.response import Redirect, Template

from .. import db, services
from ..config import settings
from ..web import flash, render, require_admin

Form = Annotated[dict[str, str], Body(media_type=RequestEncodingType.URL_ENCODED)]


@get("/", sync_to_thread=True)
def dashboard(
    request: Request, user: NamedDependency[dict | None], claims: FromQuery[str] = "open"
) -> Template:
    with db.read() as conn:
        queue = services.review_queue(conn)
        listings = services.listing_queue(conn)
        unreviewed = services.unreviewed_items(conn, [h["id"] for h in listings])
        covers = services.cover_items(conn, [h["id"] for h in listings])
        claim_rows = services.list_claims(conn, None if claims == "all" else claims)
        stats = services.stats(conn)
        cutouts = services.extract_costs(conn) if settings.gemini_api_key else None
    return render(
        request,
        "admin.html.jinja",
        user=user,
        queue=queue,
        listings=listings,
        unreviewed=unreviewed,
        covers=covers,
        claims=claim_rows,
        claims_filter=claims,
        stats=stats,
        cutouts=cutouts,
        licenses=services.LICENSES,
    )


@post("/review", sync_to_thread=True)
def review_bulk(request: Request, user: NamedDependency[dict | None], data: Form) -> Redirect:
    """The queue's ticked cards, each sent as a `sticker_<id>` field."""
    decision = data.get("decision")
    ids = [int(m[1]) for k in data if (m := re.fullmatch(r"sticker_(\d{1,18})", k))]
    if decision not in ("approve", "reject") or not ids:
        flash(request, "Select at least one sticker first.", "error")
        return Redirect("/admin")
    with db.connect() as conn:
        done = services.review_pending(conn, user, ids, decision == "approve", data.get("note", ""))
    word = "approved" if decision == "approve" else "rejected"
    skipped = f" {len(ids) - done} no longer waiting, skipped." if done < len(ids) else ""
    flash(request, f"{done} sticker{'' if done == 1 else 's'} {word}.{skipped}", "success")
    return Redirect("/admin")


@post("/stickers/{sticker_id:int}/review", sync_to_thread=True)
def review(
    request: Request, user: NamedDependency[dict | None], sticker_id: FromPath[int], data: Form
) -> Redirect:
    approve = data.get("decision") == "approve"
    with db.connect() as conn:
        services.review(conn, user, sticker_id, approve, data.get("note", ""))
    flash(request, f"Sticker #{sticker_id} {'approved' if approve else 'rejected'}.", "success")
    return Redirect("/admin")


@post("/stickers/{sticker_id:int}/{action:str}", sync_to_thread=True)
def sticker_action(
    request: Request,
    user: NamedDependency[dict | None],
    sticker_id: FromPath[int],
    action: FromPath[str],
) -> Redirect:
    with db.connect() as conn:
        if action in ("hide", "unhide"):
            services.set_sticker_hidden(conn, sticker_id, action == "hide")
        elif action == "delete":
            services.admin_delete_sticker(conn, sticker_id)
        else:
            flash(request, "Unknown action.", "error")
            return Redirect("/admin")
    flash(request, f"Sticker #{sticker_id}: {action} done.", "success")
    return Redirect(request.headers.get("referer") or "/admin")


@post("/homes/{home_id:int}/{action:str}", sync_to_thread=True)
def home_action(
    request: Request,
    user: NamedDependency[dict | None],
    home_id: FromPath[int],
    action: FromPath[str],
) -> Redirect:
    if action not in ("hide", "unhide"):
        flash(request, "Unknown action.", "error")
        return Redirect("/admin")
    with db.connect() as conn:
        services.set_home_hidden(conn, home_id, action == "hide")
    flash(request, f"Home #{home_id}: {action} done.", "success")
    return Redirect(request.headers.get("referer") or "/admin")


@post("/listings/{home_id:int}", sync_to_thread=True)
def listing_review(
    request: Request, user: NamedDependency[dict | None], home_id: FromPath[int], data: Form
) -> Redirect:
    """Approve or decline a public home's request to appear in open houses and profiles."""
    approve = data.get("decision") == "approve"
    try:
        with db.connect() as conn:
            services.review_listing(conn, user, home_id, approve, data.get("note", ""))
        word = "listed" if approve else "declined"
        flash(request, f"Home #{home_id} {word}.", "success")
    except services.InputError as exc:
        flash(request, str(exc), "error")
    return Redirect("/admin#listings")


@post("/claims/{claim_id:int}", sync_to_thread=True)
def claim_update(
    request: Request, user: NamedDependency[dict | None], claim_id: FromPath[int], data: Form
) -> Redirect:
    try:
        with db.connect() as conn:
            services.resolve_claim(conn, claim_id, data.get("status", ""), data.get("note", ""))
        flash(request, f"Claim #{claim_id} updated.", "success")
    except services.InputError as exc:
        flash(request, str(exc), "error")
    return Redirect("/admin#claims")


router = Router(
    path="/admin",
    guards=[require_admin],
    route_handlers=[
        dashboard,
        review_bulk,
        review,
        sticker_action,
        home_action,
        listing_review,
        claim_update,
    ],
)
