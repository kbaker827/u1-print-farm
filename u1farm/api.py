"""HTTP API and web dashboard."""

from __future__ import annotations

import hmac
import ipaddress
import re
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator

from . import __version__
from .db import Database
from .farm import ClientFactory, Farm, default_client_factory
from .gcode import parse_file
from .matching import material_problems
from .moonraker import PrinterError
from .status import farm_state, status_to_dict

STATIC_DIR = Path(__file__).parent / "static"
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
ALLOWED_SUFFIXES = (".gcode", ".gco", ".g")
CHUNK = 1024 * 1024
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
LOCAL_HOST_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def valid_host(value: str) -> bool:
    """An IP address or a DNS host name (checked label by label, no backtracking)."""
    try:
        ipaddress.ip_address(value.strip("[]"))
        return True
    except ValueError:
        pass
    labels = value.removesuffix(".").split(".")
    return len(value) <= 253 and all(_LABEL.fullmatch(label) for label in labels)


def _host_name(host_header: str) -> str:
    """The name part of a Host header or URL netloc, without the port."""
    if host_header.startswith("["):
        return host_header[1:].split("]", 1)[0]
    return host_header.rsplit(":", 1)[0] if host_header.count(":") == 1 else host_header


class PrinterIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=80, ge=1, le=65535)
    api_key: str | None = Field(default=None, max_length=200)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return value.strip()

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        value = value.strip()
        if not valid_host(value):
            raise ValueError("enter a host name or IP address, without http:// or a path")
        return value.strip("[]")


class PrinterPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    host: str | None = Field(default=None, min_length=1, max_length=253)
    port: int | None = Field(default=None, ge=1, le=65535)
    api_key: str | None = Field(default=None, max_length=200)
    enabled: bool | None = None

    @field_validator("host")
    @classmethod
    def _host(cls, value: str | None) -> str | None:
        return None if value is None else PrinterIn._host(value)


class BedClearIn(BaseModel):
    clear: bool


class JobIn(BaseModel):
    file_id: int
    copies: int = Field(default=1, ge=1, le=100)
    target_printer_id: int | None = None


class JobPatch(BaseModel):
    target_printer_id: int | None = None
    set_target: bool = False
    before_job_id: int | None = None
    move: bool = False


class SettingsIn(BaseModel):
    auto_dispatch: bool | None = None
    match_materials: bool | None = None


def _public_printer(farm: Farm, printer: dict[str, Any]) -> dict[str, Any]:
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
        "farm_state": farm_state(status, bool(printer["bed_clear"])) if printer["enabled"]
        else "disabled",
        "status": status_to_dict(status),
        "job_id": job["id"] if job else None,
    }


def _queue_with_fit(farm: Farm, printers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each queued job, with which printers its filament suits."""
    match = farm.db.settings()["match_materials"]
    result = []
    for job in farm.db.queued_jobs():
        fits = []
        for p in printers:
            status = farm.status(p["id"])
            if not p["enabled"] or not status.online:
                continue
            if job["target_printer_id"] not in (None, p["id"]):
                continue
            problems = material_problems(job["meta"].get("tools", []), status)
            if not match or not problems:
                fits.append(p["id"])
        result.append({**job, "fits": fits})
    return result


def create_app(
    data_dir: Path,
    token: str | None = None,
    client_factory: ClientFactory = default_client_factory,
    poll_interval: float = 3.0,
    run_farm: bool = True,
) -> FastAPI:
    data_dir.mkdir(parents=True, exist_ok=True)
    files_dir = data_dir / "files"
    files_dir.mkdir(exist_ok=True)
    db = Database(data_dir / "u1farm.db")
    farm = Farm(db, files_dir, client_factory, poll_interval)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if run_farm:
            await farm.start()
        yield
        await farm.stop()
        db.close()

    app = FastAPI(title="U1 Farm", version=__version__, lifespan=lifespan)
    app.state.farm = farm

    @app.middleware("http")
    async def require_token(request: Request, call_next):
        is_api = request.url.path.startswith("/api/")
        host_header = request.headers.get("host", "")
        # Without a token only this computer may connect: reject other Host
        # names, which stops DNS-rebinding pages from reaching the API.
        if not token and _host_name(host_header) not in LOCAL_HOST_NAMES:
            return JSONResponse({"detail": "set an access token to allow network access"}, 403)
        # Another site's page may not drive the API (e-stop, cancel, upload)
        origin = request.headers.get("origin")
        if is_api and origin and urlsplit(origin).netloc != host_header:
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
        if token and is_api and request.url.path != "/api/info":
            supplied = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
            supplied = supplied or request.query_params.get("token", "")
            if not hmac.compare_digest(supplied.encode(), token.encode()):
                return JSONResponse({"detail": "access token required"}, status_code=401)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    def get_printer_or_404(printer_id: int) -> dict[str, Any]:
        printer = db.get_printer(printer_id)
        if printer is None:
            raise HTTPException(404, "printer not found")
        return printer

    # Info and state -----------------------------------------------------

    @app.get("/api/info")
    def info() -> dict[str, Any]:
        return {"version": __version__, "token_required": bool(token)}

    @app.get("/api/state")
    def state() -> dict[str, Any]:
        printers = db.list_printers()
        return {
            "printers": [_public_printer(farm, p) for p in printers],
            "queue": _queue_with_fit(farm, printers),
            "active": db.active_jobs(),
            "settings": db.settings(),
            "events": list(farm.events)[:50],
        }

    # Printers -----------------------------------------------------------

    @app.post("/api/printers", status_code=201)
    def add_printer(body: PrinterIn) -> dict[str, Any]:
        printer = db.add_printer(body.name, body.host, body.port, body.api_key)
        farm.log("printer_added", f"{printer['name']} ({printer['host']})", printer["id"])
        return _public_printer(farm, printer)

    @app.patch("/api/printers/{printer_id}")
    def update_printer(printer_id: int, body: PrinterPatch) -> dict[str, Any]:
        get_printer_or_404(printer_id)
        changes = body.model_dump(exclude_none=True)
        if "api_key" in changes and not changes["api_key"]:
            changes["api_key"] = None
        if "enabled" in changes:
            changes["enabled"] = int(changes["enabled"])
        printer = db.update_printer(printer_id, changes)
        return _public_printer(farm, printer)  # type: ignore[arg-type]

    @app.delete("/api/printers/{printer_id}", status_code=204)
    def delete_printer(printer_id: int) -> Response:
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
        return _public_printer(farm, db.get_printer(printer_id))  # type: ignore[arg-type]

    @app.post("/api/printers/{printer_id}/{action}")
    async def printer_action(
        printer_id: int, action: Literal["pause", "resume", "cancel", "estop"]
    ) -> dict[str, str]:
        printer = get_printer_or_404(printer_id)
        client = farm.client(printer)
        calls = {
            "pause": client.pause,
            "resume": client.resume,
            "cancel": client.cancel,
            "estop": client.emergency_stop,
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
    async def upload_file(file: UploadFile = File(...)) -> dict[str, Any]:
        name = Path(file.filename or "").name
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
                    out.write(chunk)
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
        ids = db.add_jobs(body.file_id, body.copies, body.target_printer_id)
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
            db.set_job_target(job_id, body.target_printer_id)
        if body.move:
            try:
                db.move_job(job_id, body.before_job_id)
            except KeyError as err:
                raise HTTPException(404, "job to move before not found") from err
        return db.get_job(job_id)  # type: ignore[return-value]

    @app.delete("/api/jobs/{job_id}", status_code=204)
    def delete_job(job_id: int) -> Response:
        job = db.get_job(job_id)
        if job is None:
            raise HTTPException(404, "job not found")
        if job["status"] in ("starting", "printing"):
            raise HTTPException(409, "cancel the print on the printer first")
        db.delete_job(job_id)
        return Response(status_code=204)

    @app.post("/api/jobs/{job_id}/requeue")
    def requeue_job(job_id: int) -> dict[str, Any]:
        job = db.get_job(job_id)
        if job is None or job["status"] in ("queued", "starting", "printing"):
            raise HTTPException(404, "finished job not found")
        db.requeue_job(job_id)
        db.move_job(job_id, None)
        return db.get_job(job_id)  # type: ignore[return-value]

    @app.get("/api/history")
    def history(limit: int = 100) -> list[dict[str, Any]]:
        return db.history(max(1, min(limit, 1000)))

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

    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app
