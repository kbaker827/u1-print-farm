"""Send farm events to webhooks, ntfy and Discord.

A generic webhook receives JSON, so it also works as a Home Assistant
webhook trigger.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from .farm import Farm

_LOGGER = logging.getLogger(__name__)

TIMEOUT = 10.0
TARGET_TYPES = ("webhook", "ntfy", "discord")
NTFY_TAGS = {
    "job_done": "white_check_mark",
    "job_failed": "x",
    "job_cancelled": "no_entry_sign",
    "dispatch_error": "warning",
    "printer_error": "rotating_light",
    "printer_offline": "electric_plug",
    "print_end": "broom",
    "spoolman_error": "warning",
    "dispatched": "arrow_forward",
    "maintenance_due": "wrench",
    "test": "bell",
}


def build_request(target: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
    """The httpx request arguments for one target and event."""
    kind = target.get("type", "webhook")
    message = event["message"]
    if kind == "discord":
        return {"json": {"content": f"**U1 Farm** · {message}"}}
    if kind == "ntfy":
        headers = {"Title": "U1 Farm", "Tags": NTFY_TAGS.get(event["kind"], "printer")}
        if event["kind"] in ("job_failed", "printer_error", "dispatch_error"):
            headers["Priority"] = "high"
        return {"content": message.encode("utf-8"), "headers": headers}
    printer = event.get("printer") or {}
    job = event.get("job") or {}
    return {"json": {
        "event": event["kind"],
        "message": message,
        "time": event.get("time", time.time()),
        "printer_id": event.get("printer_id"),
        "printer": printer.get("name"),
        "job_id": job.get("id"),
        "file": job.get("file_name"),
    }}


class Notifier:
    """A farm listener that posts the events the user picked to each target."""

    def __init__(self, farm: Farm, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._farm = farm
        self._http = httpx.AsyncClient(timeout=TIMEOUT, transport=transport)

    async def close(self) -> None:
        await self._http.aclose()

    def __call__(self, event: dict[str, Any]) -> None:
        settings = self._farm.db.settings()
        if event["kind"] not in settings["notify_events"]:
            return
        for target in settings["notifications"]:
            self._farm.spawn(self._deliver(target, event))

    async def _deliver(self, target: dict[str, Any], event: dict[str, Any]) -> None:
        error = await self.send(target, event)
        if error:
            # Logged only: an event about a failed notification would notify again
            _LOGGER.warning("notification to %s failed: %s", target.get("type"), error)

    async def send(self, target: dict[str, Any], event: dict[str, Any]) -> str | None:
        """Post one event; returns an error message, or None when it was delivered."""
        try:
            resp = await self._http.post(target["url"], **build_request(target, event))
        except (httpx.HTTPError, httpx.InvalidURL) as err:
            return f"{err.__class__.__name__}: {err}"
        if resp.status_code >= 400:
            return f"HTTP {resp.status_code}"
        return None

    async def test(self, targets: list[dict[str, Any]]) -> list[dict[str, Any]]:
        event = {"kind": "test", "message": "Test notification from U1 Farm", "time": time.time(),
                 "printer_id": None}
        return [
            {"type": t.get("type"), "url": t.get("url"), "error": await self.send(t, event)}
            for t in targets
        ]
