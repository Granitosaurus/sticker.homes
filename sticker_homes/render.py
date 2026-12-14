"""Sheet builds and live sticker previews.

PDF builds run in a child process (`python -m sticker_homes.render <dir>`),
one at a time, driven by the background loop in app.py. The layout step forks
a pool of workers, and forking a threaded web server can deadlock on locks
other threads hold; the child is single-threaded, so it can fork safely. A
child also gets a hard timeout and can't leak memory into the server.

The child reads <dir>/job.json and writes sheet.pdf, p<N>.png, p<N>.jpg and
result.json into <dir>.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import resource
import shutil
import signal
import sys
import threading
import time
from collections import deque
from pathlib import Path

from PIL import Image

from . import db, pipeline, services, storage
from .config import settings

log = logging.getLogger("sticker_homes.render")
JOB_TIMEOUT_SECONDS = 240
CHILD_MEMORY_BYTES = 6 * 1024**3
PREVIEW_JPEG_PX = (1100, 1600)


# ---------------------------------------------------------------- child side


def run_job(job_dir: Path) -> dict:
    job = json.loads((job_dir / "job.json").read_text())
    opts = pipeline.Options(**job["options"])
    specs = []
    for it in job["items"]:
        specs.append(
            pipeline.Spec(
                path=Path(it["path"]),
                name=it["name"],
                size_mm=float(it["size"]),
                count=int(it["count"]),
                fx=pipeline.clean_fx(it.get("fx")) if it.get("fx") else None,
                border=it.get("border") or {},
                sticker_id=int(it.get("id") or 0),
            )
        )
    logs: list[str] = []
    pipeline.LOG_SINK = logs
    try:
        pages, pngs = pipeline.build(specs, opts, job_dir / "sheet.pdf")
    except pipeline.LayoutError as exc:
        return {"error": str(exc), "log": logs}
    for i, p in enumerate(pngs, 1):
        target = job_dir / f"p{i}.png"
        if p != target:
            p.rename(target)
        im = Image.open(target)
        im.thumbnail(PREVIEW_JPEG_PX, Image.LANCZOS)
        im.convert("RGB").save(job_dir / f"p{i}.jpg", "JPEG", quality=86)
    chosen = next((line.split("using:", 1)[1].strip() for line in logs if "using:" in line), "")
    return {
        "pages": len(pages),
        "placed": sum(len(pg) for pg in pages),
        "strategy": chosen,
        "log": logs,
    }


def child_main(job_dir: str) -> None:
    d = Path(job_dir)
    try:
        resource.setrlimit(resource.RLIMIT_AS, (CHILD_MEMORY_BYTES, CHILD_MEMORY_BYTES))
    except (ValueError, OSError):
        pass
    try:
        result = run_job(d)
    except MemoryError:
        result = {"error": "The sheet needed too much memory; try fewer or smaller stickers."}
    except Exception as exc:  # noqa: BLE001
        result = {"error": f"Build failed ({type(exc).__name__})."}
        import traceback

        traceback.print_exc()
    (d / "result.json").write_text(json.dumps(result))


# ---------------------------------------------------------------- server side


def _job_payload(spec: dict) -> dict:
    base = pipeline.Options()
    o = spec["options"]
    options = {
        "gap": o["gap"],
        "margin": o["margin"],
        "angle_step": o["angle_step"],
        "rotate": o["rotate"],
        "fill": o["fill"],
        "backprint": bool(o.get("backprint")),
        "qr_base": spec.get("qr_base", ""),
        "dpi": base.dpi,
        "workers": settings.render_workers,
    }
    items = [{**it, "path": str(storage.image_path(it["sha"]))} for it in spec["items"]]
    return {"items": items, "options": options}


async def run_next_export() -> int | None:
    """Build the oldest queued export, if any. Returns its id."""
    import anyio

    def claim():
        with db.connect() as conn:
            return services.claim_next_export(conn)

    got = await anyio.to_thread.run_sync(claim)
    if not got:
        return None
    export, spec = got
    job_dir = settings.export_dir / str(export["id"])
    shutil.rmtree(job_dir, ignore_errors=True)
    job_dir.mkdir(parents=True)
    if not spec["items"]:
        result = {"error": "Nothing printable left in this home."}
    elif not storage.disk_has_room():
        result = {"error": "The site is out of storage space right now. Sorry!"}
    else:
        (job_dir / "job.json").write_text(json.dumps(_job_payload(spec)))
        result = await _run_child(job_dir)

    if result.get("error"):
        shutil.rmtree(job_dir, ignore_errors=True)

    def finish():
        with db.connect() as conn:
            services.finish_export(conn, export["id"], result)
            services.trim_exports(conn, export["user_id"])

    await anyio.to_thread.run_sync(finish)
    if result.get("error"):
        log.warning("export %s failed: %s", export["id"], result["error"])
    return export["id"]


async def _run_child(job_dir: Path) -> dict:
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "sticker_homes.render",
        str(job_dir),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,  # its own process group, workers included
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), JOB_TIMEOUT_SECONDS)
    except TimeoutError:
        return {"error": "Building took too long; try fewer copies or turn off 'fill'."}
    finally:
        # Killing only the child would leave its forked layout workers running.
        _kill_group(proc.pid)
        await proc.wait()
    if err:
        log.info("render %s stderr: %s", job_dir.name, err.decode(errors="replace")[-2000:])
    try:
        return json.loads((job_dir / "result.json").read_text())
    except (OSError, ValueError):
        return {"error": "Build failed."}


def _kill_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # everything already exited


# ---------------------------------------------------------------- previews

PREVIEW_PX = 450  # long side of the art in a preview; the editor turns px back into mm
# Border padding is a fixed number of mm, so without a cap on px/mm a 5 mm
# sticker would be rendered on a canvas dozens of times the size of its art
# (20 s and 1 GB). Small stickers get fewer than PREVIEW_PX pixels instead.
PREVIEW_MAX_PX_PER_MM = 30
PREVIEW_RENDERS_PER_MINUTE = 300  # per user; cached previews don't count
PREVIEW_MAX_WAITING = 24  # handler threads allowed to queue for a render slot
PREVIEW_WAIT_SECONDS = 20
_preview_cache: dict[str, bytes] = {}
_preview_lock = threading.Lock()
_preview_slots = threading.BoundedSemaphore(2)  # CPU guard: at most two renders at once


class PreviewBusy(Exception):
    """Refused for now; the client may retry."""


_preview_recent: dict[int, deque[float]] = {}
_preview_waiting = 0


def _preview_admit(user_id: int) -> None:
    """Count a render against the user's budget and the queue. Caller holds the lock."""
    global _preview_waiting
    now = time.monotonic()
    recent = _preview_recent.setdefault(user_id, deque())
    while recent and now - recent[0] > 60:
        recent.popleft()
    if len(recent) >= PREVIEW_RENDERS_PER_MINUTE:
        raise PreviewBusy("That's a lot of previews; give it a minute.")
    if _preview_waiting >= PREVIEW_MAX_WAITING:
        raise PreviewBusy("Busy rendering; try again in a moment.")
    recent.append(now)
    _preview_waiting += 1


def sticker_preview(user_id: int, sha: str, size: float, fx: object, border: object) -> bytes:
    """One sticker exactly as it will print (effects + cut line), at low resolution."""
    size = pipeline.clamp(size or 50, 5.0, 270.0, 50.0)
    fx = pipeline.clean_fx(fx if isinstance(fx, dict) else {})
    border = services.clean_border(border)
    key = json.dumps([sha, size, fx, border], sort_keys=True)
    global _preview_waiting
    with _preview_lock:
        if key in _preview_cache:
            return _preview_cache[key]
        _preview_admit(user_id)
    try:
        if not _preview_slots.acquire(timeout=PREVIEW_WAIT_SECONDS):
            raise PreviewBusy("Busy rendering; try again in a moment.")
        try:
            px_per_mm = min(PREVIEW_PX / size, PREVIEW_MAX_PX_PER_MM)
            opts = pipeline.Options(dpi=px_per_mm * 25.4)  # float on purpose: exact px/mm
            spec = pipeline.Spec(storage.image_path(sha), "preview", size, 1, fx, border)
            st = pipeline.prepare(spec, opts, storage.preview_source(sha))
            buf = io.BytesIO()
            st.image.save(buf, "PNG")
        finally:
            _preview_slots.release()
    finally:
        with _preview_lock:
            _preview_waiting -= 1
    data = buf.getvalue()
    with _preview_lock:
        if len(_preview_cache) > 600:
            _preview_cache.clear()
        _preview_cache[key] = data
    return data


if __name__ == "__main__":
    child_main(sys.argv[1])
