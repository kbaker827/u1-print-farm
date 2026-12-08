"""HTTP API and web dashboard."""

from __future__ import annotations

import csv
import hmac
import io
import mimetypes
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import __version__, api_extras, schedule
from .db import Database, DuplicatePrinterError
from .discovery import Prober, probe
from .farm import ClientFactory, Farm, default_client_factory
from .gcode import parse_file
from .matching import material_problems, target_allows
from .moonraker import PrinterError
from .notify import Notifier
from .schemas import (
    BedClearIn,
    BulkBedClearIn,
    JobIn,
    JobPatch,
    QueueHoldIn,
    PrinterIn,
    PrinterPatch,
    SettingsIn,
    valid_host,
)
from .spoolman import Spoolman
from .status import shown_state, status_to_dict

__all__ = ["create_app", "valid_host"]

STATIC_DIR = Path(__file__).parent / "static"
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
# Room for the multipart envelope around the file itself
UPLOAD_ENVELOPE_BYTES = 1024 * 1024
ALLOWED_SUFFIXES = (".gcode", ".gco", ".g")
CHUNK = 1024 * 1024
LOCAL_HOST_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})
PROTECTED_PREFIXES = ("/api/", "/metrics")
OPEN_PATHS = frozenset({"/api/info"})
MAX_EXPORT_ROWS = 100_000
# A spreadsheet runs a cell that starts with one of these as a formula
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
CSV_COLUMNS = (
    "id", "file", "printer", "status", "started", "finished", "duration_s", "filament_g",
    "attempts", "error",
)

# Some Windows set-ups map .js to text/plain, which browsers refuse to run with nosniff
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("image/svg+xml", ".svg")


def _host_name(host_header: str) -> str:
    """The name part of a Host header or URL netloc, without the port."""
    if host_header.startswith("["):
        return host_header[1:].split("]", 1)[0]
    return host_header.rsplit(":", 1)[0] if host_header.count(":") == 1 else host_header


def _supplied_token(request: Request) -> str:
    """The token from an Authorization bearer header, or OctoPrint's X-Api-Key."""
    bearer = request.headers.get("authorization", "")
    if bearer.lower().startswith("bearer "):
        return bearer[7:].strip()
    return request.headers.get("x-api-key", "").strip()


def _csv_text(value: Any) -> str:
    """A cell value that a spreadsheet will not run as a formula."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(FORMULA_STARTS) else text


def _iso(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds") if ts else ""


def history_csv(rows: list[dict[str, Any]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for r in rows:
        started, finished = r["started_at"], r["finished_at"]
        writer.writerow([
            r["id"], _csv_text(r["file_name"]), _csv_text(r["printer_name"]), r["status"],
            _iso(started), _iso(finished),
            int(finished - started) if started and finished else "",
            "" if r["filament_grams"] is None else r["filament_grams"],
            r["attempts"], _csv_text(r["last_error"]),
        ])
    return out.getvalue()


def public_printer(farm: Farm, printer: dict[str, Any]) -> dict[str, Any]:
    status = farm.status(printer["id"])
    job = farm.db.active_job_for(printer["id"])
    return {
        "id": printer["id"],
        "name": printer["name"],
        "host": printer["host"],
        "port": printer["port"],
        "has_api_key": bool(printer["api_key"]),
        "enabled": bool(printer["enabled"]),
        "bed_clear": bool(printer["bed_clear"]),
        "tags": printer["tags"],
        "spools": printer["spools"],
        "farm_state": shown_state(status, bool(printer["bed_clear"]), bool(printer["enabled"])),
        "maintenance": farm.db.maintenance(printer),
        "status": status_to_dict(status),
        "job_id": job["id"] if job else None,
    }


def _queue_with_fit(farm: Farm, printers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each queued job, with which printers its filament suits."""
    settings = farm.db.settings()
    result = []
    for job in farm.db.queued_jobs():
        fits = []
        for p in printers:
            status = farm.status(p["id"])
            if not p["enabled"] or not status.online or not target_allows(job, p):
                continue
            problems = material_problems(job["meta"].get("tools", []), status,
                                         settings["match_colors"])
            if not settings["match_materials"] or not problems:
                fits.append(p["id"])
        result.append({**job, "fits": fits})
    return result


def create_app(
    data_dir: Path,
    token: str | None = None,
    client_factory: ClientFactory = default_client_factory,
    poll_interval: float = 3.0,
    run_farm: bool = True,
    http_transport: httpx.AsyncBaseTransport | None = None,
    prober: Prober = probe,
    on_quit: Callable[[], None] | None = None,
) -> FastAPI:
    """The farm's web app. on_quit, when given, lets the dashboard stop the
    server (the desktop app has no terminal to stop it from)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    files_dir = data_dir / "files"
    files_dir.mkdir(exist_ok=True)
    db = Database(data_dir / "u1farm.db")
    farm = Farm(db, files_dir, client_factory, poll_interval)
    notifier = Notifier(farm, http_transport)
    spoolman = Spoolman(farm, http_transport)
    farm.listeners.extend([notifier, spoolman])

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if run_farm:
            await farm.start()
        yield
        await farm.stop()
        await notifier.close()
        await spoolman.close()
        db.close()

    app = FastAPI(title="U1 Farm", version=__version__, lifespan=lifespan)
    app.state.farm = farm

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        protected = path.startswith(PROTECTED_PREFIXES)
        host_header = request.headers.get("host", "")
        # Without a token only this computer may connect: reject other Host
        # names, which stops DNS-rebinding pages from reaching the API.
        if not token and _host_name(host_header) not in LOCAL_HOST_NAMES:
            return JSONResponse({"detail": "set an access token to allow network access"}, 403)
        # Another site's page may not drive the API (e-stop, cancel, upload)
        origin = request.headers.get("origin")
        if protected and origin and urlsplit(origin).netloc != host_header:
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
        if (token and protected and path not in OPEN_PATHS
                and not hmac.compare_digest(_supplied_token(request).encode(), token.encode())):
            return JSONResponse({"detail": "access token required"}, status_code=401)
        # Refuse an oversized upload before its body is read and spooled to disk
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > MAX_UPLOAD_BYTES + UPLOAD_ENVELOPE_BYTES:
            return JSONResponse({"detail": "file is larger than 1 GiB"}, status_code=413)
        response = await call_next(request)
        if not protected:
            # Dashboard files are checked again on every load (a cheap ETag
            # check): after an upgrade a browser must not run old cached scripts
            # against the new page
            response.headers.setdefault("Cache-Control", "no-cache")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    def get_printer_or_404(printer_id: int) -> dict[str, Any]:
        printer = db.get_printer(printer_id)
        if printer is None:
            raise HTTPException(404, "printer not found")
        return printer

    async def save_upload(file: UploadFile) -> dict[str, Any]:
        """Store an uploaded G-code file and read its metadata."""
        name = Path((file.filename or "").replace("\\", "/")).name
        if not name.lower().endswith(ALLOWED_SUFFIXES):
            raise HTTPException(400, "upload a sliced .gcode file")
        stored = f"{uuid.uuid4().hex}.gcode"
        path = files_dir / stored
        size = 0
        try:
            with path.open("wb") as out:
                while chunk := await file.read(CHUNK):
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        raise HTTPException(413, "file is larger than 1 GiB")
                    await run_in_threadpool(out.write, chunk)
            parsed = await run_in_threadpool(parse_file, path)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        if parsed.thumbnail_png:
            (files_dir / f"{stored}.png").write_bytes(parsed.thumbnail_png)
        meta = {
            "estimated_seconds": parsed.estimated_seconds,
            "tools": [asdict(t) for t in parsed.tools],
            "layer_height": parsed.layer_height,
            "slicer": parsed.slicer,
        }
        row = db.add_file(name[:200], stored, size, meta, parsed.thumbnail_png is not None)
        farm.log("file_uploaded", f"{row['name']}")
        return row

    # Info and state -----------------------------------------------------

    @app.get("/api/info")
    def info() -> dict[str, Any]:
        return {"version": __version__, "token_required": bool(token), "can_quit": on_quit is not None}

    @app.post("/api/quit", status_code=202)
    def quit_app() -> dict[str, Any]:
        if on_quit is None:
            raise HTTPException(404, "this farm is not running as a desktop app")
        farm.log("quit", "U1 Farm is stopping (quit from the dashboard)")
        on_quit()
        return {"stopping": True}

    @app.get("/api/state")
    def state() -> dict[str, Any]:
        printers = db.list_printers()
        settings = db.settings()
        return {
            "printers": [public_printer(farm, p) for p in printers],
            "queue": _queue_with_fit(farm, printers),
            "active": db.active_jobs(),
            "settings": settings,
            "quiet": schedule.quiet_state(settings),
            "events": list(farm.events)[:50],
        }

    # Printers -----------------------------------------------------------

    @app.post("/api/printers", status_code=201)
    def add_printer(body: PrinterIn) -> dict[str, Any]:
        try:
            printer = db.add_printer(body.name, body.host, body.port, body.api_key, body.tags)
        except DuplicatePrinterError as err:
            raise HTTPException(409, str(err)) from err
        farm.log("printer_added", f"{printer['name']} ({printer['host']})", printer["id"])
        return public_printer(farm, printer)

    @app.post("/api/printers/bed-clear")
    def bulk_bed_clear(body: BulkBedClearIn) -> dict[str, Any]:
        """Mark several beds clear; only printers waiting for exactly that are changed."""
        wanted = None if body.printer_ids is None else set(body.printer_ids)
        cleared = []
        for printer in db.list_printers():
            if wanted is not None and printer["id"] not in wanted:
                continue
            if public_printer(farm, printer)["farm_state"] == "needs_clear":
                db.set_bed_clear(printer["id"], True)
                cleared.append(printer["id"])
        if cleared:
            farm.log("bed_clear", f"{len(cleared)} beds marked clear")
        return {"cleared": cleared}

    @app.patch("/api/printers/{printer_id}")
    def update_printer(printer_id: int, body: PrinterPatch) -> dict[str, Any]:
        changes = body.model_dump(exclude_none=True)
        if "api_key" in changes and not changes["api_key"]:
            changes["api_key"] = None
        if "enabled" in changes:
            changes["enabled"] = int(changes["enabled"])
        before = get_printer_or_404(printer_id)
        try:
            printer = db.update_printer(printer_id, changes)
        except DuplicatePrinterError as err:
            raise HTTPException(409, str(err)) from err
        # While disabled, or at another address, the farm could not see the bed:
        # a person must confirm it again
        if printer and any(k in changes and changes[k] != before[k] for k in ("enabled", "host", "port")):
            db.set_bed_clear(printer_id, False)
            printer = db.get_printer(printer_id)
        return public_printer(farm, printer)  # type: ignore[arg-type]

    @app.delete("/api/printers/{printer_id}", status_code=204)
    async def delete_printer(printer_id: int) -> Response:
        # async: forgetting the printer touches the farm, which lives on the event loop
        get_printer_or_404(printer_id)
        db.delete_printer(printer_id)
        farm.forget_printer(printer_id)
        return Response(status_code=204)

    @app.post("/api/printers/{printer_id}/bed-clear")
    def bed_clear(printer_id: int, body: BedClearIn) -> dict[str, Any]:
        printer = get_printer_or_404(printer_id)
        db.set_bed_clear(printer_id, body.clear)
        if body.clear:
            farm.log("bed_clear", f"{printer['name']}: bed marked clear", printer_id)
        return public_printer(farm, db.get_printer(printer_id))  # type: ignore[arg-type]

    @app.post("/api/printers/{printer_id}/maintenance-done")
    def maintenance_done(printer_id: int) -> dict[str, Any]:
        printer = get_printer_or_404(printer_id)
        db.reset_maintenance(printer_id)
        farm.log("maintenance", f"{printer['name']}: maintenance done, hours counted from now",
                 printer_id)
        return public_printer(farm, db.get_printer(printer_id))  # type: ignore[arg-type]

    @app.post("/api/printers/{printer_id}/{action}")
    async def printer_action(
        printer_id: int, action: Literal["pause", "resume", "cancel", "estop", "restart"]
    ) -> dict[str, str]:
        printer = get_printer_or_404(printer_id)
        client = farm.client(printer)
        calls = {
            "pause": client.pause,
            "resume": client.resume,
            "cancel": client.cancel,
            "estop": client.emergency_stop,
            "restart": client.firmware_restart,
        }
        try:
            await calls[action]()
        except PrinterError as err:
            raise HTTPException(502, str(err)) from err
        farm.log(action, f"{printer['name']}: {action}", printer_id)
        return {"result": "ok"}

    @app.get("/api/printers/{printer_id}/snapshot")
    async def snapshot(printer_id: int) -> Response:
        printer = get_printer_or_404(printer_id)
        try:
            image = await farm.client(printer).snapshot()
        except PrinterError as err:
            raise HTTPException(502, str(err)) from err
        return Response(image, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    # Files --------------------------------------------------------------

    @app.get("/api/files")
    def list_files() -> list[dict[str, Any]]:
        return db.list_files()

    @app.post("/api/files", status_code=201)
    async def upload_file(file: UploadFile = File(...)) -> dict[str, Any]:  # noqa: B008
        return await save_upload(file)

    @app.get("/api/files/{file_id}/thumbnail")
    def thumbnail(file_id: int) -> FileResponse:
        row = db.get_file(file_id)
        if row is None or not row["has_thumbnail"]:
            raise HTTPException(404, "no thumbnail")
        return FileResponse(files_dir / f"{row['stored_name']}.png", media_type="image/png")

    @app.delete("/api/files/{file_id}", status_code=204)
    def delete_file(file_id: int) -> Response:
        row = db.get_file(file_id)
        if row is None:
            raise HTTPException(404, "file not found")
        if db.file_in_use(file_id):
            raise HTTPException(409, "the file is queued or printing")
        db.delete_file(file_id)
        (files_dir / row["stored_name"]).unlink(missing_ok=True)
        (files_dir / f"{row['stored_name']}.png").unlink(missing_ok=True)
        return Response(status_code=204)

    # Jobs ---------------------------------------------------------------

    @app.post("/api/jobs", status_code=201)
    def add_jobs(body: JobIn) -> dict[str, Any]:
        row = db.get_file(body.file_id)
        if row is None:
            raise HTTPException(404, "file not found")
        if body.target_printer_id is not None:
            get_printer_or_404(body.target_printer_id)
        ids = db.add_jobs(body.file_id, body.copies, body.target_printer_id,
                          body.target_tag, body.priority)
        farm.log("queued", f"{row['name']} × {body.copies}")
        return {"job_ids": ids}

    @app.patch("/api/jobs/{job_id}")
    def update_job(job_id: int, body: JobPatch) -> dict[str, Any]:
        job = db.get_job(job_id)
        if job is None or job["status"] != "queued":
            raise HTTPException(404, "queued job not found")
        if body.set_target:
            if body.target_printer_id is not None:
                get_printer_or_404(body.target_printer_id)
            db.set_job_target(job_id, body.target_printer_id, body.target_tag)
        if body.priority is not None:
            db.set_job_priority(job_id, body.priority)
        if body.held is not None:
            db.set_job_held(job_id, body.held)
        if body.move:
            try:
                db.move_job(job_id, body.before_job_id)
            except KeyError as err:
                raise HTTPException(404, "job to move before not found") from err
        return db.get_job(job_id)  # type: ignore[return-value]

    @app.delete("/api/jobs/{job_id}", status_code=204)
    def delete_job(job_id: int) -> Response:
        if db.get_job(job_id) is None:
            raise HTTPException(404, "job not found")
        # Checked in the same statement as the delete, so a dispatch cannot slip in between
        if not db.delete_job(job_id):
            raise HTTPException(409, "the job is on a printer: cancel the print there first")
        return Response(status_code=204)

    @app.post("/api/jobs/{job_id}/requeue")
    def requeue_job(job_id: int) -> dict[str, Any]:
        job = db.get_job(job_id)
        if job is None or job["status"] in ("queued", "starting", "printing"):
            raise HTTPException(404, "finished job not found")
        if job["file_deleted"]:
            raise HTTPException(409, "its file was deleted: upload it again to print it")
        db.requeue_job(job_id)
        db.move_job(job_id, None)
        return db.get_job(job_id)  # type: ignore[return-value]

    @app.post("/api/queue/hold")
    def hold_queue(body: QueueHoldIn) -> dict[str, int]:
        changed = db.hold_queue(body.held)
        if changed:
            farm.log("queue", f"{changed} queued jobs {'held' if body.held else 'released'}")
        return {"changed": changed}

    @app.delete("/api/queue")
    def clear_queue() -> dict[str, int]:
        removed = db.clear_queue()
        if removed:
            farm.log("queue", f"{removed} queued jobs removed")
        return {"removed": removed}

    @app.get("/api/history")
    def history(limit: int = 100) -> list[dict[str, Any]]:
        return db.history(max(1, min(limit, 1000)))

    @app.get("/api/history.csv")
    def history_export() -> Response:
        stamp = datetime.now().strftime("%Y-%m-%d")
        return Response(
            history_csv(db.history_with_printers(MAX_EXPORT_ROWS)),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="u1farm-history-{stamp}.csv"',
                     "Cache-Control": "no-store"},
        )

    @app.delete("/api/history", status_code=204)
    def clear_history() -> Response:
        db.clear_history()
        return Response(status_code=204)

    # Settings and dispatch ----------------------------------------------

    @app.get("/api/settings")
    def get_settings() -> dict[str, Any]:
        return db.settings()

    @app.patch("/api/settings")
    def update_settings(body: SettingsIn) -> dict[str, Any]:
        return db.update_settings(body.model_dump(exclude_none=True))

    @app.post("/api/dispatch")
    async def dispatch_now() -> dict[str, str]:
        await farm.dispatch()  # starts the uploads; they finish in the background
        return {"result": "ok"}

    api_extras.register(app, farm, notifier, spoolman, save_upload, prober)
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app
