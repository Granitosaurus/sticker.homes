"""JSON API for the editor, plus access-checked image and export file serving."""

from __future__ import annotations

import json
import re
from typing import Annotated, Any

from litestar import Request, Response, Router, delete, get, patch, post, put
from litestar.datastructures import UploadFile
from litestar.di import NamedDependency
from litestar.enums import RequestEncodingType
from litestar.exceptions import NotFoundException
from litestar.params import Body, FromPath, FromQuery
from litestar.response import File

from .. import cdn, db, extract, pipeline, render, services, storage
from ..config import settings
from ..web import require_login, write_rate_limit
from .pages import UPLOAD_MAX_BODY, _files_from, ingest_all, read_upload

Multipart = Annotated[dict[str, Any], Body(media_type=RequestEncodingType.MULTI_PART)]
SHA_RE = re.compile(r"^([0-9a-f]{64})\.(png|webp)$")
EXPORT_FILE_RE = re.compile(r"^(sheet\.pdf|p\d{1,2}\.(?:jpg|png))$")


def err(message: str, status: int = 400) -> Response:
    return Response({"error": message}, status_code=status)


# ------------------------------------------------------------------------ images


@get("/img/{name:str}", sync_to_thread=True)
def image(
    request: Request,
    user: NamedDependency[dict | None],
    name: FromPath[str],
    dl: FromQuery[str | None] = None,
) -> Response:
    """An image, if `user` may see it. `?dl=<name>` asks the browser to save it as <name>.png.

    Cloudflare sits in front (see cdn.py), so the answer must not depend on who asks unless
    it says so: 404s are `no-store`, private images `private`.
    """
    m = SHA_RE.match(name)
    if not m:
        return _image_missing()
    sha, ext = m.groups()
    with db.read() as conn:
        if not services.can_view_image(conn, sha, user):
            return _image_missing()
        public = services.image_is_public(conn, sha)
    path = storage.image_path(sha) if ext == "png" else storage.thumb_path(sha)
    if not path.exists():
        return _image_missing()
    # Content-addressed: the bytes behind a name never change, so the name is the ETag.
    headers = {"cache-control": cdn.image_cache_control(public), "etag": f'"{sha}.{ext}"'}
    if dl is not None:
        # A download is a different response for the same path; keep it out of shared
        # caches, so purging the plain URL is all a takedown needs.
        headers["cache-control"] = cdn.image_cache_control(False)
        headers["content-disposition"] = f'attachment; filename="{cdn.download_name(dl)}.{ext}"'
    elif request.headers.get("if-none-match", "") in (headers["etag"], f"W/{headers['etag']}"):
        return Response(b"", status_code=304, headers=headers)
    return Response(
        path.read_bytes(),
        media_type="image/png" if ext == "png" else "image/webp",
        headers=headers,
    )


def _image_missing() -> Response:
    # Whether an image exists depends on who asks; no cache may keep the answer.
    return Response(
        "Not found", status_code=404, media_type="text/plain", headers={"cache-control": "no-store"}
    )


@get("/api/preview", sync_to_thread=True, guards=[require_login])
def preview(user: NamedDependency[dict | None], d: FromQuery[str]) -> Response:
    """One sticker as it will print. d = JSON {sticker, size, fx, border}."""
    try:
        req = json.loads(d)
        sid = int(req["sticker"])
    except (ValueError, KeyError, TypeError):
        return err("bad request")
    with db.read() as conn:
        s = services.get_sticker(conn, sid)
        if not s or not services.can_view_image(conn, s["image_sha"], user):
            raise NotFoundException()
    try:
        png = render.sticker_preview(
            user["id"], s["image_sha"], req.get("size"), req.get("fx"), req.get("border")
        )
    except pipeline.LayoutError as exc:
        return err(str(exc))
    except render.PreviewBusy as exc:
        return err(str(exc), 429)
    return Response(
        png, media_type="image/png", headers={"cache-control": "private, max-age=86400"}
    )


def _like(user: dict, home_id: int, liked: bool) -> Response:
    try:
        with db.connect() as conn:
            return Response(services.set_home_like(conn, user, home_id, liked))
    except services.InputError as exc:
        return err(str(exc))


@post("/api/homes/{home_id:int}/like", sync_to_thread=True, guards=[require_login], status_code=200)
def home_like(user: NamedDependency[dict | None], home_id: FromPath[int]) -> Response:
    return _like(user, home_id, True)


@delete(
    "/api/homes/{home_id:int}/like", sync_to_thread=True, guards=[require_login], status_code=200
)
def home_unlike(user: NamedDependency[dict | None], home_id: FromPath[int]) -> Response:
    return _like(user, home_id, False)


def _like_sticker(user: dict, sticker_id: int, liked: bool) -> Response:
    try:
        with db.connect() as conn:
            return Response(services.set_sticker_like(conn, user, sticker_id, liked))
    except services.InputError as exc:
        return err(str(exc))


@post(
    "/api/stickers/{sticker_id:int}/like",
    sync_to_thread=True,
    guards=[require_login],
    status_code=200,
)
def sticker_like(user: NamedDependency[dict | None], sticker_id: FromPath[int]) -> Response:
    return _like_sticker(user, sticker_id, True)


@delete(
    "/api/stickers/{sticker_id:int}/like",
    sync_to_thread=True,
    guards=[require_login],
    status_code=200,
)
def sticker_unlike(user: NamedDependency[dict | None], sticker_id: FromPath[int]) -> Response:
    return _like_sticker(user, sticker_id, False)


@get("/api/library", sync_to_thread=True, guards=[require_login])
def library_search(
    user: NamedDependency[dict | None],
    q: FromQuery[str] = "",
    offset: FromQuery[int] = 0,
    limit: FromQuery[int] = 48,
) -> Response:
    """The public library, newest approvals first, searched server-side, paged."""
    limit = min(max(limit, 1), 100)
    with db.read() as conn:
        rows = services.library(conn, user, "public", q, limit=limit + 1, offset=offset)
    return Response(
        {
            "stickers": [services.sticker_json(s, user) for s in rows[:limit]],
            "more": len(rows) > limit,
        }
    )


# ----------------------------------------------------- homes (designs) and sheets


def _sheet_card_json(conn, home: dict, card: dict) -> dict:
    sh, e = card["sheet"], card["export"]
    return {
        "id": sh["id"],
        "title": sh["title"],
        "items": sh["item_count"],
        "copies": sh["copies"],
        "url": services.sheet_url(home, sh) + "/edit",
        "export": services.export_json(conn, e) if e else None,
        "stale": card["stale"],
    }


def _home_state(conn, user: dict, home: dict) -> dict:
    in_home = services.home_stickers(conn, home["id"])
    sheets = [services.sheet_card(conn, sh) for sh in services.home_sheets(conn, home["id"])]
    return {
        "home": {
            "id": home["id"],
            "title": home["title"],
            "is_public": bool(home["is_public"]),
            "visibility": services.home_visibility(home),
            "listed": services.is_listed(home),
            "url": services.home_url(home),
        },
        "stickers": [
            {
                **services.sticker_json(s, user),
                "usable": services._sticker_usable_for(s, user["id"]),
            }
            for s in in_home
        ],
        "library": {
            "mine": [services.sticker_json(s, user) for s in services.library(conn, user, "mine")],
        },
        "sheets": [_sheet_card_json(conn, home, c) for c in sheets],
        "limits": {"sheets": services.MAX_SHEETS, "stickers": services.MAX_HOME_STICKERS},
        "usage": services.usage(conn, user),
    }


@get("/api/homes/{home_id:int}", sync_to_thread=True, guards=[require_login])
def home_state(user: NamedDependency[dict | None], home_id: FromPath[int]) -> Response:
    with db.read() as conn:
        try:
            home = services.owned_home(conn, user, home_id)
        except services.InputError as exc:
            raise NotFoundException() from exc
        return Response(_home_state(conn, user, home))


@post("/api/homes/{home_id:int}/stickers", sync_to_thread=True, guards=[require_login])
def home_stickers(
    user: NamedDependency[dict | None],
    home_id: FromPath[int],
    data: Annotated[dict[str, Any], Body()],
) -> Response:
    """Add, remove and/or reorder designs: {add: [ids], remove: [ids], order: [ids]}."""
    try:
        with db.connect() as conn:
            problems: list[str] = []
            if data.get("remove"):
                services.remove_home_stickers(conn, user, home_id, data["remove"])
            if data.get("add"):
                _, problems = services.add_home_stickers(conn, user, home_id, data["add"])
            if "order" in data:
                services.reorder_home_stickers(conn, user, home_id, data["order"])
            home = services.owned_home(conn, user, home_id)
            state = _home_state(conn, user, home)
        return Response({**state, "problems": problems})
    except services.InputError as exc:
        return err(str(exc))


@post("/api/homes/{home_id:int}/sheets", sync_to_thread=True, guards=[require_login])
def sheet_create(
    user: NamedDependency[dict | None],
    home_id: FromPath[int],
    data: Annotated[dict[str, Any], Body()],
) -> Response:
    try:
        with db.connect() as conn:
            home = services.owned_home(conn, user, home_id)
            sheet = services.create_sheet(conn, user, home_id, data.get("title"), data.get("only"))
            return Response({"url": services.sheet_url(home, sheet) + "/edit", "id": sheet["id"]})
    except services.InputError as exc:
        return err(str(exc))


def _sheet_state(conn, user: dict, sheet: dict) -> dict:
    home = services.get_home(conn, sheet["home_id"])
    items = services.sheet_items(conn, sheet["id"])
    latest = services.latest_export(conn, sheet)
    return {
        "home": {"id": home["id"], "title": home["title"], "url": services.home_url(home)},
        "sheet": {"id": sheet["id"], "title": sheet["title"]},
        "items": [services.item_json(i, home["owner_id"]) for i in items],
        "options": services.sheet_options(sheet),
        "library": [
            services.sticker_json(s, user) for s in services.home_stickers(conn, home["id"])
        ],
        "export": services.export_json(conn, latest) if latest else None,
        "limits": {
            "border": {k: list(v) for k, v in pipeline.BORDER_LIMITS.items()},
            "options": services.OPTION_LIMITS,
            "max_items": services.MAX_ITEMS,
            "max_copies": services.MAX_TOTAL_COPIES,
            "dpi": pipeline.Options().dpi,
            "preview_px": render.PREVIEW_PX,
            "preview_max_px_per_mm": render.PREVIEW_MAX_PX_PER_MM,
            "default_size": services.SHEET_DEFAULT_SIZE,
        },
    }


@get("/api/sheets/{sheet_id:int}", sync_to_thread=True, guards=[require_login])
def sheet_state(user: NamedDependency[dict | None], sheet_id: FromPath[int]) -> Response:
    with db.read() as conn:
        try:
            sheet = services.owned_sheet(conn, user, sheet_id)
        except services.InputError as exc:
            raise NotFoundException() from exc
        return Response(_sheet_state(conn, user, sheet))


@put("/api/sheets/{sheet_id:int}/items", sync_to_thread=True, guards=[require_login])
def save_items(
    user: NamedDependency[dict | None],
    sheet_id: FromPath[int],
    data: Annotated[dict[str, Any], Body()],
) -> Response:
    try:
        with db.connect() as conn:
            sheet = services.save_sheet_items(
                conn, user, sheet_id, data.get("items"), data.get("options")
            )
            latest = services.latest_export(conn, sheet)
            return Response(
                {
                    "ok": True,
                    "updated_at": sheet["updated_at"],
                    "export": services.export_json(conn, latest) if latest else None,
                }
            )
    except services.InputError as exc:
        return err(str(exc))


@patch("/api/sheets/{sheet_id:int}", sync_to_thread=True, guards=[require_login])
def sheet_rename(
    user: NamedDependency[dict | None],
    sheet_id: FromPath[int],
    data: Annotated[dict[str, Any], Body()],
) -> Response:
    try:
        with db.connect() as conn:
            sh = services.rename_sheet(conn, user, sheet_id, data.get("title"))
        return Response({"id": sh["id"], "title": sh["title"]})
    except services.InputError as exc:
        return err(str(exc))


@post("/api/sheets/{sheet_id:int}/duplicate", sync_to_thread=True, guards=[require_login])
def sheet_duplicate(user: NamedDependency[dict | None], sheet_id: FromPath[int]) -> Response:
    try:
        with db.connect() as conn:
            sh = services.duplicate_sheet(conn, user, sheet_id)
        return Response({"id": sh["id"]})
    except services.InputError as exc:
        return err(str(exc))


@delete("/api/sheets/{sheet_id:int}", sync_to_thread=True, guards=[require_login], status_code=200)
def sheet_delete(user: NamedDependency[dict | None], sheet_id: FromPath[int]) -> Response:
    try:
        with db.connect() as conn:
            services.delete_sheet(conn, user, sheet_id)
        return Response({"ok": True})
    except services.InputError as exc:
        return err(str(exc), 404)


@post("/api/sheets/{sheet_id:int}/export", sync_to_thread=True, guards=[require_login])
def export(user: NamedDependency[dict | None], sheet_id: FromPath[int]) -> Response:
    try:
        with db.connect() as conn:
            e = services.request_export(conn, user, sheet_id)
            return Response(services.export_json(conn, e), status_code=200)
    except services.InputError as exc:
        return err(str(exc))


@get("/api/exports/{export_id:int}", sync_to_thread=True, guards=[require_login])
def export_status(user: NamedDependency[dict | None], export_id: FromPath[int]) -> Response:
    with db.read() as conn:
        e = services.get_export(conn, export_id)
        home = services.export_home(conn, e) if e else None
        if not home or (home["owner_id"] != user["id"] and not services.is_admin(user)):
            raise NotFoundException()
        return Response(services.export_json(conn, e))


@get("/exports/{export_id:int}/{name:str}", sync_to_thread=True)
def export_file(
    user: NamedDependency[dict | None], export_id: FromPath[int], name: FromPath[str]
) -> File:
    if not EXPORT_FILE_RE.match(name):
        raise NotFoundException()
    with db.read() as conn:
        e = services.get_export(conn, export_id)
        home = services.export_home(conn, e) if e else None
        if not e or e["status"] != "done" or not services.can_view_home(home, user):
            raise NotFoundException()
        insider = user and (user["id"] == home["owner_id"] or services.is_admin(user))
        if not insider and not services.export_is_shareable(conn, e, home):
            raise NotFoundException()
        base = (
            f"{home['slug']}-{services.slugify(services.get_sheet(conn, e['sheet_id'])['title'])}"
        )
    path = settings.export_dir / str(export_id) / name
    if not path.is_file():
        raise NotFoundException()
    media = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}[
        name.rsplit(".")[-1]
    ]
    filename = f"{base}.pdf" if name == "sheet.pdf" else f"{base}-{name}"
    return File(
        path=path,
        filename=filename,
        media_type=media,
        content_disposition_type="inline",
        headers={"cache-control": "private, no-cache"},
    )


@post(
    "/api/stickers",
    sync_to_thread=True,
    guards=[require_login],
    middleware=write_rate_limit,
    request_max_body_size=UPLOAD_MAX_BODY,
)
def upload(user: NamedDependency[dict | None], data: Multipart) -> Response:
    url = data.get("url") if isinstance(data.get("url"), str) else ""
    added, errors = ingest_all(user, _files_from(data), url)
    return Response(
        {"added": [services.sticker_json(s, user) for s in added], "errors": errors},
        status_code=200 if added or not errors else 400,
    )


@post(
    "/api/build/{gen_id:str}",
    sync_to_thread=True,
    guards=[require_login],
    middleware=write_rate_limit,
)
def build(
    user: NamedDependency[dict | None],
    gen_id: FromPath[str],
    data: Annotated[dict[str, Any], Body()],
) -> Response:
    try:
        img = services.render_generator(gen_id, data)
        with db.connect() as conn:
            sticker, created = services.ingest(conn, user, img, f"{gen_id}.png")
    except (services.InputError, storage.UploadError) as exc:
        return err(str(exc))
    return Response(
        {"sticker": services.sticker_json(sticker, user), "created": created}, status_code=200
    )


# One photo (or one cut-out to save) plus a few form fields.
ONE_IMAGE_MAX_BODY = (settings.max_upload_mb + 1) * 1024 * 1024


def _one_file(data: dict[str, Any]) -> UploadFile | None:
    files = _files_from(data)
    return files[0] if len(files) == 1 else None


@post(
    "/api/extract",
    sync_to_thread=True,
    status_code=200,
    guards=[require_login],
    middleware=write_rate_limit,
    request_max_body_size=ONE_IMAGE_MAX_BODY,
)
def extract_cutout(
    request: Request, user: NamedDependency[dict | None], data: Multipart
) -> Response:
    """Cut a subject out of a photo: multipart {files: photo, prompt}. Answers the PNG.

    `x-gemini-key` carries the user's own key, if they brought one. It is used for this
    call only: not stored, not logged, not sent back.
    """
    if not settings.extract_enabled:
        raise NotFoundException()
    f = _one_file(data)
    what = extract.clean_prompt(data.get("prompt"))
    raw_key = request.headers.get("x-gemini-key", "")
    own_key = extract.clean_key(raw_key) if settings.extract_byok else ""
    if f is None:
        return err("Pick one photo.")
    if len(what) < 2:
        return err("Say what to cut out, e.g. “the red umbrella”.")
    if raw_key.strip() and not own_key:
        return err("That doesn't look like a Gemini API key.")
    try:
        photo, mime = storage.photo_for_model(read_upload(f))
    except storage.UploadError as exc:
        return err(str(exc))
    try:
        with db.connect() as conn:
            extraction_id = services.start_extraction(conn, user, bool(own_key))
    except services.InputError as exc:
        return err(str(exc), 429)
    outcome = "refund"
    usage = None
    try:
        png, usage = extract.call_model(
            photo,
            mime,
            what,
            own_key or settings.gemini_api_key,
            bool(own_key),
            admin=services.is_admin(user),
        )
        outcome = "empty"
        img = storage.normalise(png)
        outcome = "done"
    except extract.ExtractError as exc:
        outcome = "empty" if exc.billed else "refund"
        usage = exc.usage
        return err(str(exc), 429 if isinstance(exc, extract.Busy) else 502)
    except storage.UploadError as exc:
        return err(f"The model's image couldn't be used ({exc}). Try again.", 502)
    finally:
        with db.connect() as conn:
            services.finish_extraction(conn, extraction_id, outcome, usage)
            left = services.extract_allowance(conn, user)["left"]
    return Response(
        img.png,
        media_type="image/png",
        headers={
            "cache-control": "no-store",
            "x-cutout-transparent": "1" if extract.has_transparency(img.png) else "0",
            "x-cutouts-left": "" if own_key or left is None else str(left),
        },
    )


@post(
    "/api/extract/save",
    sync_to_thread=True,
    guards=[require_login],
    middleware=write_rate_limit,
    request_max_body_size=ONE_IMAGE_MAX_BODY,
)
def extract_save(user: NamedDependency[dict | None], data: Multipart) -> Response:
    """Save a cut-out as a sticker: multipart {files: png, name, license}.

    An ordinary upload (normalise + ingest: quotas, dedup) that also sets the name and
    licence. Cut-outs default to All rights reserved: the photo is often someone
    else's (a film still), and that licence keeps it out of the public library.
    """
    f = _one_file(data)
    if f is None:
        return err("Nothing to save.")
    name = services.clean_text(data.get("name"), services.NAME_MAX) or "cut-out"
    license = data.get("license") if data.get("license") in services.LICENSES else "arr"
    try:
        img = storage.normalise(read_upload(f))
        with db.connect() as conn:
            sticker, created = services.ingest(conn, user, img, "cut-out.png")
            if created:
                sticker = services.update_sticker(
                    conn, user, sticker["id"], name=name, license=license
                )
    except (services.InputError, storage.UploadError) as exc:
        return err(str(exc))
    return Response(
        {"sticker": services.sticker_json(sticker, user), "created": created}, status_code=200
    )


def _sticker_op(user: dict, sticker_id: int, fn) -> Response:
    try:
        with db.connect() as conn:
            fn(conn, user, sticker_id)
            s = services.get_sticker(conn, sticker_id)
            return Response({"sticker": services.sticker_json(s, user)})
    except services.InputError as exc:
        return err(str(exc))


@post("/api/stickers/bulk", sync_to_thread=True, guards=[require_login])
def sticker_bulk(
    user: NamedDependency[dict | None], data: Annotated[dict[str, Any], Body()]
) -> Response:
    ids = data.get("ids") if isinstance(data.get("ids"), list) else []
    action = data.get("action") if isinstance(data.get("action"), str) else ""
    value = data.get("value") if isinstance(data.get("value"), str) else ""
    try:
        with db.connect() as conn:
            updated, deleted, problems = services.bulk_sticker_action(
                conn, user, ids, action, value
            )
    except services.InputError as exc:
        return err(str(exc))
    return Response(
        {
            "stickers": [services.sticker_json(s, user) for s in updated],
            "deleted": deleted,
            "problems": problems,
        }
    )


@patch("/api/stickers/{sticker_id:int}", sync_to_thread=True, guards=[require_login])
def sticker_patch(
    user: NamedDependency[dict | None],
    sticker_id: FromPath[int],
    data: Annotated[dict[str, Any], Body()],
) -> Response:
    fields = {
        k: data[k]
        for k in ("name", "tags", "credit", "license", "description")
        if isinstance(data.get(k), str)
    }
    return _sticker_op(user, sticker_id, lambda c, u, i: services.update_sticker(c, u, i, **fields))


@post("/api/stickers/{sticker_id:int}/submit", sync_to_thread=True, guards=[require_login])
def sticker_submit(user: NamedDependency[dict | None], sticker_id: FromPath[int]) -> Response:
    return _sticker_op(user, sticker_id, services.submit_sticker)


@post("/api/stickers/{sticker_id:int}/withdraw", sync_to_thread=True, guards=[require_login])
def sticker_withdraw(user: NamedDependency[dict | None], sticker_id: FromPath[int]) -> Response:
    return _sticker_op(user, sticker_id, services.withdraw_sticker)


@delete(
    "/api/stickers/{sticker_id:int}", sync_to_thread=True, guards=[require_login], status_code=200
)
def sticker_delete(user: NamedDependency[dict | None], sticker_id: FromPath[int]) -> Response:
    try:
        with db.connect() as conn:
            services.delete_sticker(conn, user, sticker_id)
        return Response({"ok": True})
    except services.InputError as exc:
        return err(str(exc), 404)


router = Router(
    path="/",
    route_handlers=[
        image,
        preview,
        library_search,
        home_like,
        home_unlike,
        sticker_like,
        sticker_unlike,
        build,
        extract_cutout,
        extract_save,
        home_state,
        home_stickers,
        sheet_create,
        sheet_state,
        save_items,
        sheet_rename,
        sheet_duplicate,
        sheet_delete,
        export,
        export_status,
        export_file,
        upload,
        sticker_bulk,
        sticker_patch,
        sticker_submit,
        sticker_withdraw,
        sticker_delete,
    ],
)
