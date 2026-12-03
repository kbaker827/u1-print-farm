"""API routes for the integrations: OctoPrint-style upload, notifications,
Spoolman, printer discovery, statistics and Prometheus metrics."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import PlainTextResponse

from . import __version__
from .discovery import Prober, local_networks, parse_network, scan
from .farm import Farm
from .metrics import farm_stats, prometheus, summary
from .notify import Notifier
from .schemas import DiscoverIn, NotifyTestIn
from .spoolman import Spoolman, SpoolmanError

# Slicers check for an OctoPrint version they support
OCTOPRINT_VERSION = "1.10.0"
TRUE_WORDS = frozenset({"true", "1", "yes", "on"})
MAX_STATS_DAYS = 365

SaveUpload = Callable[[UploadFile], Awaitable[dict[str, Any]]]


def register(
    app: FastAPI,
    farm: Farm,
    notifier: Notifier,
    spoolman: Spoolman,
    save_upload: SaveUpload,
    prober: Prober,
) -> None:
    db = farm.db

    # OctoPrint-compatible upload, for "send to printer" in Snapmaker Orca and
    # other slicers. The access token goes in the slicer's API key field.

    @app.get("/api/version")
    def octoprint_version() -> dict[str, str]:
        return {"api": "0.1", "server": OCTOPRINT_VERSION,
                "text": f"OctoPrint {OCTOPRINT_VERSION} (U1 Farm {__version__})"}

    @app.get("/api/server")
    def octoprint_server() -> dict[str, Any]:
        return {"version": OCTOPRINT_VERSION, "safemode": None}

    @app.post("/api/files/local", status_code=201)
    async def octoprint_upload(
        file: UploadFile = File(...),  # noqa: B008
        print_: str = Form("false", alias="print"),
    ) -> dict[str, Any]:
        row = await save_upload(file)
        queued = print_.strip().lower() in TRUE_WORDS
        if queued:
            db.add_jobs(row["id"], 1, None)
            farm.log("queued", f"{row['name']} × 1 (from a slicer)")
        return {
            "done": True,
            "files": {"local": {"name": row["name"], "origin": "local",
                                "refs": {"resource": f"/api/files/{row['id']}"}}},
            "queued": queued,
        }

    # Notifications ------------------------------------------------------

    @app.post("/api/notifications/test")
    async def test_notifications(body: NotifyTestIn) -> dict[str, Any]:
        results = await notifier.test([t.model_dump() for t in body.notifications])
        return {"results": results}

    # Spoolman -----------------------------------------------------------

    @app.get("/api/spoolman/spools")
    async def spoolman_spools() -> list[dict[str, Any]]:
        url = db.settings()["spoolman_url"]
        if not url:
            raise HTTPException(400, "set the Spoolman address in Settings first")
        try:
            return await spoolman.spools(url)
        except SpoolmanError as err:
            raise HTTPException(502, f"Spoolman: {err}") from err

    # Discovery ----------------------------------------------------------

    @app.post("/api/discover")
    async def discover(body: DiscoverIn) -> dict[str, Any]:
        try:
            networks = [parse_network(body.network)] if body.network else local_networks()
        except ValueError as err:
            raise HTTPException(400, str(err)) from err
        if not networks:
            raise HTTPException(400, "no local network found: enter one, e.g. 192.168.1.0/24")
        known = frozenset(p["host"] for p in db.list_printers())
        found = await scan(networks, prober=prober, skip=known)
        return {"networks": [str(n) for n in networks], "found": found}

    # Statistics and monitoring ------------------------------------------

    @app.get("/api/stats")
    def stats(days: int = 30) -> dict[str, Any]:
        return farm_stats(farm, max(1, min(days, MAX_STATS_DAYS)))

    @app.get("/api/summary")
    def farm_summary() -> dict[str, Any]:
        return summary(farm)

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics() -> PlainTextResponse:
        return PlainTextResponse(prometheus(farm), media_type="text/plain; version=0.0.4")
