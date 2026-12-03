"""Report filament use to Spoolman (https://github.com/Donkie/Spoolman).

Each printer maps its toolheads to Spoolman spool ids. When a farm job ends,
the grams it used (all of it when done, the printed share when cancelled or
failed) are taken off those spools.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from .farm import Farm

_LOGGER = logging.getLogger(__name__)

TIMEOUT = 10.0
JOB_END_EVENTS = ("job_done", "job_failed", "job_cancelled")


class SpoolmanError(Exception):
    """Spoolman could not be reached or refused a request."""


def _spool_summary(spool: dict[str, Any]) -> dict[str, Any]:
    filament = spool.get("filament") or {}
    vendor = filament.get("vendor") or {}
    color = filament.get("color_hex")
    return {
        "id": spool.get("id"),
        "name": " ".join(x for x in (vendor.get("name"), filament.get("name")) if x) or None,
        "material": filament.get("material"),
        "color": f"#{color[:6].upper()}" if isinstance(color, str) and len(color) >= 6 else None,
        "remaining_weight": spool.get("remaining_weight"),
    }


class Spoolman:
    """A farm listener that books each finished job's filament against its spools."""

    def __init__(self, farm: Farm, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._farm = farm
        self._http = httpx.AsyncClient(timeout=TIMEOUT, transport=transport)

    async def close(self) -> None:
        await self._http.aclose()

    def __call__(self, event: dict[str, Any]) -> None:
        url = self._farm.db.settings()["spoolman_url"]
        if event["kind"] not in JOB_END_EVENTS or not url:
            return
        printer = event.get("printer") or {}
        spools = printer.get("spools") or {}
        for index, grams in (event.get("tool_grams") or {}).items():
            spool_id = spools.get(str(index))
            if spool_id and grams > 0:
                self._farm.spawn(self._book(url, int(spool_id), grams, printer))

    async def _book(self, url: str, spool_id: int, grams: float, printer: dict[str, Any]) -> None:
        try:
            await self.use(url, spool_id, grams)
        except SpoolmanError as err:
            self._farm.log("spoolman_error", f"Spoolman: {grams} g from spool {spool_id} "
                           f"({printer.get('name')}) not recorded: {err}", printer.get("id"))

    async def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        try:
            resp = await self._http.request(method, url, **kwargs)
        except (httpx.HTTPError, httpx.InvalidURL) as err:
            raise SpoolmanError(f"{err.__class__.__name__}: {err}") from err
        if resp.status_code >= 400:
            raise SpoolmanError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            return resp.json()
        except ValueError as err:
            raise SpoolmanError("not a Spoolman reply") from err

    async def use(self, url: str, spool_id: int, grams: float) -> None:
        await self._request("PUT", f"{url}/api/v1/spool/{spool_id}/use",
                            json={"use_weight": grams})

    async def spools(self, url: str) -> list[dict[str, Any]]:
        data = await self._request("GET", f"{url}/api/v1/spool", params={"allow_archived": "false"})
        if not isinstance(data, list):
            raise SpoolmanError("not a Spoolman spool list")
        return [_spool_summary(s) for s in data if isinstance(s, dict)]
