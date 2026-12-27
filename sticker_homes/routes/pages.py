"""HTML pages: landing, library + uploads, homes, public home pages, claims."""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any

from litestar import Request, Response, Router, get, post
from litestar.datastructures import UploadFile
from litestar.di import NamedDependency
from litestar.enums import RequestEncodingType
from litestar.exceptions import NotFoundException
from litestar.params import Body, FromPath, FromQuery
from litestar.response import Redirect, Template

from .. import cards as card_art
from .. import db, extract, generators, services, storage
from ..config import TERMS_UPDATED, settings
from ..web import GUIDE_CARD, client_ip, flash, render, require_login, write_rate_limit

Form = Annotated[dict[str, str], Body(media_type=RequestEncodingType.URL_ENCODED)]
Multipart = Annotated[dict[str, Any], Body(media_type=RequestEncodingType.MULTI_PART)]
MAX_FILES = 20
# Uploads: up to MAX_FILES files of max_upload_mb each, plus form fields. Every
# other route keeps the app's small default.
UPLOAD_MAX_BODY = (settings.max_upload_mb * MAX_FILES + 1) * 1024 * 1024


@get("/", sync_to_thread=True)
def index(request: Request, user: NamedDependency[dict | None]) -> Template:
    with db.read() as conn:
        homes = services.public_homes(conn, 12)
        covers = services.cover_items(conn, [h["id"] for h in homes])
        example = services.homepage_home(conn, settings.homepage_home)
        stickers, sheet = [], None
        if example:
            stickers = services.cover_items(conn, [example["id"]], 16).get(example["id"], [])
            sheet = services.first_built_export(conn, example["id"])
    return render(
        request,
        "index.html.jinja",
        user=user,
        homes=homes,
        covers=covers,
        example=example,
        stickers=stickers,
        sheet=sheet,
    )


@get("/about", sync_to_thread=True)
def about(request: Request, user: NamedDependency[dict | None]) -> Template:
    return render(request, "about.html.jinja", user=user)


@get("/guide", sync_to_thread=True)
def guide(request: Request, user: NamedDependency[dict | None]) -> Template:
    """How to print stickers at home, with 3D animations (static/guide/)."""
    return render(request, "guide.html.jinja", user=user, card=GUIDE_CARD)


@get("/terms", sync_to_thread=True)
def terms(request: Request, user: NamedDependency[dict | None]) -> Template:
    return render(
        request,
        "terms.html.jinja",
        user=user,
        terms_updated=TERMS_UPDATED,
        contact_email=settings.contact_email,
    )


# --------------------------------------------------------------------- open houses

HOUSES_PER_PAGE = 24


@get("/houses", sync_to_thread=True)
def open_houses(
    request: Request,
    user: NamedDependency[dict | None],
    sort: FromQuery[str] = "new",
    page: FromQuery[int] = 1,
) -> Template:
    sort = sort if sort in services.OPEN_SORTS else "new"
    page = min(max(page, 1), 500)
    with db.read() as conn:
        rows = services.open_houses(conn, sort, HOUSES_PER_PAGE + 1, (page - 1) * HOUSES_PER_PAGE)
        homes = rows[:HOUSES_PER_PAGE]
        covers = services.cover_items(conn, [h["id"] for h in homes])
        liked = services.liked_home_ids(conn, user, [h["id"] for h in homes])
    return render(
        request,
        "houses.html.jinja",
        user=user,
        homes=homes,
        covers=covers,
        liked=liked,
        sort=sort,
        sorts=services.OPEN_SORTS,
        page=page,
        more=len(rows) > HOUSES_PER_PAGE,
    )


# ----------------------------------------------------------------------- library


@get("/s/{sticker_id:int}", sync_to_thread=False)
def sticker_link(sticker_id: FromPath[int]) -> Redirect:
    """The short, permanent address of a sticker (printed as a QR code on sheet backs)."""
    return Redirect(f"/library?sticker={sticker_id}")


def _card(args: tuple | None) -> Response:
    if args is None:
        # Cloudflare keeps a plain 404 for a .jpg; this one ends when the home goes public.
        return Response(
            "Not found",
            status_code=404,
            media_type="text/plain",
            headers={"cache-control": "no-store"},
        )
    return Response(
        card_art.render(*args),
        media_type="image/jpeg",
        headers={"cache-control": card_art.CACHE_CONTROL},
    )


@get("/s/{sticker_id:int}/card.jpg", sync_to_thread=True)
def sticker_card(sticker_id: FromPath[int]) -> Response:
    """The link preview picture of a public library sticker."""
    with db.read() as conn:
        sticker = services.library_sticker(conn, sticker_id)
    return _card(card_art.sticker_args(sticker) if sticker else None)


@get("/library", sync_to_thread=True)
def library_page(
    request: Request,
    user: NamedDependency[dict | None],
    tab: FromQuery[str] = "public",
    q: FromQuery[str] = "",
    sort: FromQuery[str] = "",
    sticker: FromQuery[int] = 0,
) -> Template:
    scope = "mine" if tab == "mine" and user else "public"
    highlight, shared = 0, None
    with db.read() as conn:
        stickers = services.library(conn, user, scope, q, sort=sort)
        # ?sticker=<id> points at one library sticker; show it even if the list doesn't reach it.
        if sticker and scope == "public":
            found = next((s for s in stickers if s["id"] == sticker), None)
            if not found and (found := services.library_sticker(conn, sticker)):
                stickers = [found, *stickers]
            highlight, shared = (sticker, found) if found else (0, None)
            if not found:
                flash(request, "That sticker isn't in the public library (private, or taken down).")
        use = services.usage(conn, user) if user else None
        liked = services.liked_sticker_ids(conn, user, [s["id"] for s in stickers])
    social = {}
    if shared:
        # Search engines should file this under the library; a shared link should show the sticker.
        v = card_art.version(*card_art.sticker_args(shared))
        social = {
            "share_url": settings.url(f"/library?sticker={sticker}"),
            "card": {
                "path": f"/s/{sticker}/card.jpg?v={v}",
                "alt": f"The sticker {shared['name']}",
            },
        }
    return render(
        request,
        "library.html.jinja",
        liked=liked,
        user=user,
        stickers=stickers,
        highlight=highlight,
        shared=shared,
        **social,
        scope=scope,
        q=q,
        usage=use,
        max_upload_mb=settings.max_upload_mb,
        max_files=MAX_FILES,
        licenses=services.LICENSES,
        description_max=services.DESCRIPTION_MAX,
        sorts=services.SORTS,
        sort=sort if sort in services.SORTS else "",
        extract_enabled=settings.extract_enabled,
    )


@get("/build", sync_to_thread=True)
def build_index(request: Request, user: NamedDependency[dict | None]) -> Template:
    return render(
        request,
        "build_index.html.jinja",
        user=user,
        generators=generators.available(),
        licenses=services.LICENSES,
    )


@get("/build/{gen_id:str}", sync_to_thread=True)
def build_page(
    request: Request, user: NamedDependency[dict | None], gen_id: FromPath[str]
) -> Template:
    gen = generators.get(gen_id)
    if gen is None:
        raise NotFoundException()
    meta = {k: gen[k] for k in ("id", "name", "blurb", "credit", "source", "license")}
    return render(request, "build.html.jinja", user=user, gen=meta, licenses=services.LICENSES)


@get("/extract", sync_to_thread=True)
def extract_page(request: Request, user: NamedDependency[dict | None]) -> Template:
    """Cut a subject out of a photo with the image model, then save it as a sticker."""
    if not settings.extract_enabled:
        raise NotFoundException()
    allowance = None
    if user:
        with db.read() as conn:
            allowance = services.extract_allowance(conn, user)
    return render(
        request,
        "extract.html.jinja",
        user=user,
        allowance=allowance,
        byok=settings.extract_byok,
        site_key=bool(settings.gemini_api_key),
        per_day=settings.extract_per_day,
        prompt_max=extract.PROMPT_MAX,
        max_upload_mb=settings.max_upload_mb,
        licenses=services.LICENSES,
    )


# The builder used to be called Generate; keep old links and bookmarks working.
@get("/generate", sync_to_thread=False)
def generate_redirect() -> Redirect:
    return Redirect("/build", status_code=301)


@get("/generate/{gen_id:str}", sync_to_thread=False)
def generate_page_redirect(gen_id: FromPath[str]) -> Redirect:
    return Redirect(f"/build/{gen_id}", status_code=301)


def _files_from(data: dict[str, Any]) -> list[UploadFile]:
    raw = data.get("files")
    files = raw if isinstance(raw, list) else [raw] if raw is not None else []
    return [f for f in files if isinstance(f, UploadFile) and f.filename]


def read_upload(f: UploadFile) -> bytes:
    """Read at most the size limit (+1 byte, to notice an oversize file)."""
    f.file.seek(0)
    return f.file.read(storage.max_bytes() + 1)


def ingest_all(user: dict, files: list[UploadFile], url: str) -> tuple[list[dict], list[str]]:
    """Shared by the library form and the editor's upload button."""
    added: list[dict] = []
    errors: list[str] = []
    if len(files) > MAX_FILES:
        return [], [f"At most {MAX_FILES} files at once."]
    for f in files:
        try:
            img = storage.normalise(read_upload(f))
            with db.connect() as conn:
                s, _ = services.ingest(conn, user, img, f.filename or "sticker")
            added.append(s)
        except storage.UploadError as exc:
            errors.append(f"{(f.filename or 'file')[:60]}: {exc}")
    if url.strip():
        try:
            data, final = storage.fetch_url(url)
            img = storage.normalise(data)
            with db.connect() as conn:
                s, _ = services.ingest(conn, user, img, final, source_url=final)
            added.append(s)
        except storage.UploadError as exc:
            errors.append(f"{url.strip()[:80]}: {exc}")
    return added, errors


@post(
    "/library/upload",
    sync_to_thread=True,
    guards=[require_login],
    middleware=write_rate_limit,
    request_max_body_size=UPLOAD_MAX_BODY,
)
def upload(request: Request, user: NamedDependency[dict | None], data: Multipart) -> Redirect:
    url = data.get("url") if isinstance(data.get("url"), str) else ""
    added, errors = ingest_all(user, _files_from(data), url)
    if added:
        flash(request, f"Added {len(added)} sticker{'s' * (len(added) != 1)}.", "success")
    for e in errors[:6]:
        flash(request, e, "error")
    if not added and not errors:
        flash(request, "Pick a file or paste an image URL.", "warning")
    return Redirect("/library?tab=mine")


def _sticker_action(request: Request, user: dict, sticker_id: int, fn, ok: str) -> Redirect:
    try:
        with db.connect() as conn:
            fn(conn, user, sticker_id)
        flash(request, ok, "success")
    except services.InputError as exc:
        flash(request, str(exc), "error")
    return Redirect("/library?tab=mine")


@post("/stickers/{sticker_id:int}/edit", sync_to_thread=True, guards=[require_login])
def sticker_edit(
    request: Request, user: NamedDependency[dict | None], sticker_id: FromPath[int], data: Form
) -> Redirect:
    return _sticker_action(
        request,
        user,
        sticker_id,
        lambda c, u, i: services.update_sticker(
            c, u, i, data.get("name"), data.get("tags"), data.get("credit"), data.get("license")
        ),
        "Saved.",
    )


@post("/stickers/{sticker_id:int}/submit", sync_to_thread=True, guards=[require_login])
def sticker_submit(
    request: Request, user: NamedDependency[dict | None], sticker_id: FromPath[int]
) -> Redirect:
    return _sticker_action(
        request,
        user,
        sticker_id,
        services.submit_sticker,
        "Submitted to the public library. An admin will take a look.",
    )


@post("/stickers/{sticker_id:int}/withdraw", sync_to_thread=True, guards=[require_login])
def sticker_withdraw(
    request: Request, user: NamedDependency[dict | None], sticker_id: FromPath[int]
) -> Redirect:
    return _sticker_action(
        request, user, sticker_id, services.withdraw_sticker, "It's private again."
    )


@post("/stickers/{sticker_id:int}/delete", sync_to_thread=True, guards=[require_login])
def sticker_delete(
    request: Request, user: NamedDependency[dict | None], sticker_id: FromPath[int]
) -> Redirect:
    return _sticker_action(request, user, sticker_id, services.delete_sticker, "Deleted.")


# ------------------------------------------------------------------------- homes


@get("/homes", sync_to_thread=True, guards=[require_login])
def my_homes(request: Request, user: NamedDependency[dict | None]) -> Template:
    with db.read() as conn:
        homes = services.user_homes(conn, user["id"])
        covers = services.cover_items(conn, [h["id"] for h in homes])
    return render(request, "homes.html.jinja", user=user, homes=homes, covers=covers)


@post("/homes", sync_to_thread=True, guards=[require_login])
def create_home(request: Request, user: NamedDependency[dict | None], data: Form) -> Redirect:
    try:
        with db.connect() as conn:
            home = services.create_home(
                conn,
                user,
                data.get("title", ""),
                data.get("blurb", ""),
                data.get("theme", "meadow"),
                data.get("emoji", ""),
                data.get("visibility", "private"),
            )
    except services.InputError as exc:
        flash(request, str(exc), "error")
        return Redirect("/homes")
    if home["listing"] == "pending":
        flash(request, "Your home is shared by link. Open houses lists it once an admin approves.")
    return Redirect(services.home_url(home) + "/edit")


@post("/homes/{home_id:int}/settings", sync_to_thread=True, guards=[require_login])
def home_settings(
    request: Request, user: NamedDependency[dict | None], home_id: FromPath[int], data: Form
) -> Redirect:
    # older forms only sent is_public=on (link-only, never listed)
    visibility = data.get("visibility") or ("unlisted" if data.get("is_public") == "on" else "")
    try:
        with db.connect() as conn:
            before = services.get_home(conn, home_id)
            home = services.update_home(
                conn,
                user,
                home_id,
                title=data.get("title"),
                blurb=data.get("blurb"),
                theme=data.get("theme"),
                emoji=data.get("emoji"),
                is_public=visibility in ("unlisted", "listed"),
                listed=visibility == "listed",
                slug=data.get("slug"),
            )
        msg = "Home updated."
        if home["listing"] == "pending" and before["listing"] != "pending":
            msg += " Open houses lists it once an admin approves; its link works now."
        flash(request, msg, "success")
        return Redirect(services.home_url(home) + "/edit")
    except services.InputError as exc:
        flash(request, str(exc), "error")
        with db.read() as conn:
            home = services.get_home(conn, home_id)
        if home and home["owner_id"] == user["id"]:
            return Redirect(services.home_url(home) + "/edit")
        return Redirect("/homes")


@post("/homes/{home_id:int}/delete", sync_to_thread=True, guards=[require_login])
def home_delete(
    request: Request, user: NamedDependency[dict | None], home_id: FromPath[int]
) -> Redirect:
    try:
        with db.connect() as conn:
            services.delete_home(conn, user, home_id)
        flash(request, "Home deleted.", "success")
    except services.InputError as exc:
        flash(request, str(exc), "error")
    return Redirect("/homes")


@post("/homes/{home_id:int}/clone", sync_to_thread=True, guards=[require_login])
def home_clone(
    request: Request, user: NamedDependency[dict | None], home_id: FromPath[int]
) -> Redirect:
    try:
        with db.connect() as conn:
            home, skipped = services.clone_home(conn, user, home_id)
    except services.InputError as exc:
        flash(request, str(exc), "error")
        return Redirect("/")
    msg = "Copied into your homes."
    if skipped:
        msg += f" {skipped} private sticker{'s were' if skipped > 1 else ' was'} left out."
    flash(request, msg, "success")
    return Redirect(services.home_url(home) + "/edit")


@get("/user/{acct:str}", sync_to_thread=True)
def profile(request: Request, user: NamedDependency[dict | None], acct: FromPath[str]) -> Template:
    with db.read() as conn:
        owner = services.get_user_by_acct(conn, acct)
        if not owner or owner["banned"]:
            raise NotFoundException()
        homes = services.user_homes(conn, owner["id"], listed_only=True)
        covers = services.cover_items(conn, [h["id"] for h in homes])
    return render(request, "profile.html.jinja", user=user, owner=owner, homes=homes, covers=covers)


@get("/user/{acct:str}/home/{slug:str}", sync_to_thread=True)
def home_page(
    request: Request, user: NamedDependency[dict | None], acct: FromPath[str], slug: FromPath[str]
) -> Template:
    with db.read() as conn:
        home = services.get_home_by_path(conn, acct, slug)
        if not services.can_view_home(home, user):
            raise NotFoundException()
        stickers = [
            s
            for s in services.home_stickers(conn, home["id"])
            if services._sticker_usable_for(s, home["owner_id"])
        ]
        is_owner = bool(user) and user["id"] == home["owner_id"]
        cards = [services.sheet_card(conn, sh) for sh in services.home_sheets(conn, home["id"])]
        liked = bool(services.liked_home_ids(conn, user, [home["id"]]))
        covers = _card_covers(conn, home)
        if not is_owner:  # visitors only see sheets with a PDF that may be shown
            cards = [
                c
                for c in cards
                if c["export"] and services.export_is_shareable(conn, c["export"], home)
            ]
    social = {}
    if covers and services.can_view_home(home, None):
        v = card_art.version(*card_art.home_args(home, covers))
        social["card"] = {
            "path": f"{services.home_url(home)}/card.jpg?v={v}",
            "alt": f"Stickers from {home['title']}, a sticker home by @{home['owner_acct']}",
        }
    # Mastodon names the author under a link; a Bluesky handle has no @ and no such tag.
    acct = home["owner_acct"]
    social["fediverse_creator"] = f"@{acct}" if "@" in acct else ""
    return render(
        request,
        "home.html.jinja",
        user=user,
        home=home,
        stickers=stickers,
        cards=cards,
        liked=liked,
        is_owner=is_owner,
        listed=services.is_listed(home),
        share_url=settings.url(services.home_url(home)),
        **social,
    )


def _card_covers(conn: sqlite3.Connection, home: dict) -> list[dict]:
    return services.cover_items(conn, [home["id"]], card_art.MAX_STICKERS).get(home["id"], [])


@get("/user/{acct:str}/home/{slug:str}/card.jpg", sync_to_thread=True)
def home_card(acct: FromPath[str], slug: FromPath[str]) -> Response:
    """The link preview picture of a public home (link-only ones too: they get shared)."""
    with db.read() as conn:
        home = services.get_home_by_path(conn, acct, slug)
        # as a stranger, whoever asks: the answer is cached for everyone
        covers = _card_covers(conn, home) if services.can_view_home(home, None) else []
    return _card(card_art.home_args(home, covers) if covers else None)


@get("/user/{acct:str}/home/{slug:str}/edit", sync_to_thread=True, guards=[require_login])
def home_edit(
    request: Request, user: NamedDependency[dict | None], acct: FromPath[str], slug: FromPath[str]
) -> Template:
    with db.read() as conn:
        home = services.get_home_by_path(conn, acct, slug)
        if not home or home["owner_id"] != user["id"]:
            raise NotFoundException()
    return render(
        request, "home_edit.html.jinja", user=user, home=home, max_upload_mb=settings.max_upload_mb
    )


@get(
    "/user/{acct:str}/home/{slug:str}/sheet/{sheet_id:int}/edit",
    sync_to_thread=True,
    guards=[require_login],
)
def sheet_edit(
    request: Request,
    user: NamedDependency[dict | None],
    acct: FromPath[str],
    slug: FromPath[str],
    sheet_id: FromPath[int],
) -> Template:
    with db.read() as conn:
        home = services.get_home_by_path(conn, acct, slug)
        if not home or home["owner_id"] != user["id"]:
            raise NotFoundException()
        sheet = services.get_sheet_in_home(conn, home["id"], sheet_id)
        if not sheet:
            raise NotFoundException()
    return render(request, "sheet_edit.html.jinja", user=user, home=home, sheet=sheet)


# ------------------------------------------------------------------------ claims


@get("/claims", sync_to_thread=True)
def claims_form(
    request: Request, user: NamedDependency[dict | None], target: FromQuery[str] = ""
) -> Template:
    return render(
        request,
        "claims.html.jinja",
        user=user,
        form={"target_url": target[:500]},
        contact_email=settings.contact_email,
    )


@post("/claims", sync_to_thread=True, middleware=write_rate_limit)
def claims_submit(request: Request, user: NamedDependency[dict | None], data: Form) -> Template:
    try:
        with db.connect() as conn:
            claim = services.submit_claim(conn, data, client_ip(request), user)
    except services.InputError as exc:
        return render(
            request,
            "claims.html.jinja",
            status_code=400,
            user=user,
            form=data,
            error=str(exc),
            contact_email=settings.contact_email,
        )
    return render(request, "claims_thanks.html.jinja", user=user, claim=claim)


router = Router(
    path="/",
    route_handlers=[
        index,
        about,
        guide,
        terms,
        open_houses,
        library_page,
        sticker_link,
        sticker_card,
        build_index,
        build_page,
        extract_page,
        generate_redirect,
        generate_page_redirect,
        upload,
        sticker_edit,
        sticker_submit,
        sticker_withdraw,
        sticker_delete,
        my_homes,
        create_home,
        home_settings,
        home_delete,
        home_clone,
        profile,
        home_page,
        home_card,
        home_edit,
        sheet_edit,
        claims_form,
        claims_submit,
    ],
)
