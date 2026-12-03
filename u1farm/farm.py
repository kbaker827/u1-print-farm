"""The farm: polls printers, tracks prints and dispatches queued jobs."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from collections.abc import Callable, Coroutine
from dataclasses import replace
from pathlib import Path
from typing import Any

from .db import Database
from .matching import job_fits
from .moonraker import MoonrakerClient, PrinterError
from .status import ACTIVE_STATES, FINISHED_STATES, OFFLINE, PrinterStatus, farm_state

_LOGGER = logging.getLogger(__name__)

POLL_INTERVAL = 3.0
DISPATCH_HOLD_SECONDS = 60.0
# How long a sent job may take to show up on the printer before it counts as failed
START_TIMEOUT_SECONDS = 600.0
MAX_EVENTS = 200
END_STATE_TO_JOB = {"complete": "done", "cancelled": "cancelled", "error": "failed"}

ClientFactory = Callable[[dict[str, Any]], MoonrakerClient]


def default_client_factory(printer: dict[str, Any]) -> MoonrakerClient:
    return MoonrakerClient(printer["host"], printer["port"], printer.get("api_key"))


def remote_file_name(job_id: int, name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).stem).strip("._") or "job"
    return f"u1farm_{job_id}_{stem[:60]}.gcode"


class Farm:
    def __init__(
        self,
        db: Database,
        files_dir: Path,
        client_factory: ClientFactory = default_client_factory,
        poll_interval: float = POLL_INTERVAL,
    ) -> None:
        self.db = db
        self.files_dir = files_dir
        self._client_factory = client_factory
        self._poll_interval = poll_interval
        self._clients: dict[int, tuple[tuple, MoonrakerClient]] = {}
        self._status: dict[int, PrinterStatus] = {}
        self._hold_until: dict[int, float] = {}
        self._dispatching: set[int] = set()
        self._dispatch_lock = asyncio.Lock()
        self._background: set[asyncio.Task] = set()
        self._task: asyncio.Task | None = None
        self.events: deque[dict[str, Any]] = deque(maxlen=MAX_EVENTS)

    # Lifecycle ----------------------------------------------------------

    async def start(self) -> None:
        # Jobs claimed when the farm last stopped may or may not have started;
        # tracking decides once the printer reports in.
        self.db.recover_claimed_jobs()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self.wait_for_background()
        for _, client in self._clients.values():
            await client.close()
        self._clients.clear()

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # keep the loop alive whatever one tick does
                _LOGGER.exception("farm tick failed")
            await asyncio.sleep(self._poll_interval)

    def log(self, kind: str, message: str, printer_id: int | None = None) -> None:
        self.events.appendleft(
            {"time": time.time(), "kind": kind, "message": message, "printer_id": printer_id}
        )
        _LOGGER.info("%s: %s", kind, message)

    # Clients ------------------------------------------------------------

    def client(self, printer: dict[str, Any]) -> MoonrakerClient:
        key = (printer["host"], printer["port"], printer.get("api_key"))
        cached = self._clients.get(printer["id"])
        if cached and cached[0] == key:
            return cached[1]
        if cached:
            asyncio.ensure_future(cached[1].close())
        client = self._client_factory(printer)
        self._clients[printer["id"]] = (key, client)
        return client

    def forget_printer(self, printer_id: int) -> None:
        cached = self._clients.pop(printer_id, None)
        if cached:
            asyncio.ensure_future(cached[1].close())
        self._status.pop(printer_id, None)
        self._hold_until.pop(printer_id, None)

    def status(self, printer_id: int) -> PrinterStatus:
        return self._status.get(printer_id, OFFLINE)

    # Polling ------------------------------------------------------------

    async def tick(self) -> None:
        # A disabled printer is still watched until its farm print is over
        printers = [
            p for p in self.db.list_printers()
            if p["enabled"] or self.db.active_job_for(p["id"]) is not None
        ]
        await asyncio.gather(*(self._poll(p) for p in printers))
        if self.db.settings()["auto_dispatch"]:
            await self.dispatch()

    async def _poll(self, printer: dict[str, Any]) -> None:
        pid = printer["id"]
        try:
            new = await self.client(printer).query_status()
        except PrinterError as err:
            new = replace(OFFLINE, error=str(err))
        self._status[pid] = new
        if new.online:
            self._track_print(printer, new)

    def _track_print(self, printer: dict[str, Any], new: PrinterStatus) -> None:
        pid = printer["id"]
        # was_printing is stored, so a print that ends while the printer is
        # unreachable or the farm is stopped is still noticed afterwards.
        active = new.print_state in ACTIVE_STATES
        ended = bool(printer["was_printing"]) and not active
        if active != bool(printer["was_printing"]):
            self.db.set_was_printing(pid, active)
        if ended:
            self.db.set_bed_clear(pid, False)
            self.log("print_end", f"{printer['name']}: print {new.print_state}", pid)

        job = self.db.active_job_for(pid)
        if job is None or job["status"] != "printing" or active:
            return
        result = self._job_result(job, new, ended)
        if result is None:
            return
        error = None
        if result == "failed":
            error = new.message or ("the printer did not start the job"
                                    if new.filename != job["remote_name"] else None)
        self.db.finish_job(job["id"], result, error)
        self.db.set_bed_clear(pid, False)
        self.log("job_" + result, f"{job['file_name']} on {printer['name']}: {result}", pid)
        if job["remote_name"]:
            self._spawn(self._remove_remote(printer, job["remote_name"]))

    @staticmethod
    def _job_result(job: dict[str, Any], new: PrinterStatus, ended: bool) -> str | None:
        """How a farm job ended, or None while that is not known yet."""
        if new.klippy_state in ("shutdown", "error"):
            return "failed"
        if new.klippy_state not in (None, "ready"):
            return None  # Klipper is still starting
        if new.filename == job["remote_name"]:
            if new.print_state in FINISHED_STATES:
                return END_STATE_TO_JOB[new.print_state]
            if ended:
                return "cancelled"
        # Our file is not on the printer's status: it never started, or the
        # printer was reset. Wait long enough for a slow start first.
        if time.time() - (job["started_at"] or 0) > START_TIMEOUT_SECONDS:
            return "failed"
        return None

    # Dispatch -----------------------------------------------------------

    def _can_take_job(self, printer: dict[str, Any]) -> bool:
        pid = printer["id"]
        return (
            bool(printer["enabled"])
            and pid not in self._dispatching
            and self._hold_until.get(pid, 0) <= time.time()
            and farm_state(self.status(pid), bool(printer["bed_clear"])) == "ready"
            and self.db.active_job_for(pid) is None
        )

    async def dispatch(self) -> None:
        """Claim a job for each ready printer and send it in the background."""
        async with self._dispatch_lock:
            match_materials = self.db.settings()["match_materials"]
            queue = self.db.queued_jobs()
            for printer in self.db.list_printers():
                if not queue or not self._can_take_job(printer):
                    continue
                status = self.status(printer["id"])
                job = next(
                    (j for j in queue if job_fits(j, printer["id"], status, match_materials)), None
                )
                if job is None:
                    continue
                queue.remove(job)
                # Claim the job and the bed in the database before any upload,
                # so no other dispatch can pick either of them.
                self.db.claim_job(job["id"], printer["id"], remote_file_name(job["id"], job["file_name"]))
                self.db.set_bed_clear(printer["id"], False)
                self._dispatching.add(printer["id"])
                self._spawn(self._send(printer, job))

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        """Run an upload or clean-up without holding up polling."""
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def wait_for_background(self) -> None:
        while self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)

    async def _remove_remote(self, printer: dict[str, Any], remote: str) -> None:
        """Delete a farm-uploaded file from the printer, so its storage does not fill up."""
        try:
            await self.client(printer).delete_file(remote)
        except PrinterError as err:
            self.log("cleanup_error", f"{printer['name']}: could not delete {remote}: {err}",
                     printer["id"])

    async def _started_anyway(self, client: MoonrakerClient, remote: str) -> bool:
        """After a failed start command: did the printer start the file anyway?"""
        try:
            status = await client.query_status()
        except PrinterError:
            return False
        return status.filename == remote and status.print_state in ACTIVE_STATES

    async def _send(self, printer: dict[str, Any], job: dict[str, Any]) -> None:
        pid = printer["id"]
        remote = remote_file_name(job["id"], job["file_name"])
        client = self.client(printer)
        uploaded = False
        try:
            file_row = self.db.get_file(job["file_id"])
            if file_row is None:
                raise PrinterError("the job's file is gone")
            await client.upload(self.files_dir / file_row["stored_name"], remote)
            uploaded = True
            await client.start_print(remote)
        except (PrinterError, OSError) as err:
            if uploaded and await self._started_anyway(client, remote):
                self._mark_started(printer, job, remote)
            else:
                self.db.set_bed_clear(pid, True)
                self.db.mark_job_failed_to_start(job["id"], str(err))
                if uploaded:
                    self._spawn(self._remove_remote(printer, remote))
                self._hold_until[pid] = time.time() + DISPATCH_HOLD_SECONDS
                self.log("dispatch_error", f"{job['file_name']} \u2192 {printer['name']}: {err}", pid)
        else:
            self._mark_started(printer, job, remote)
            try:  # show the new print now rather than at the next poll
                self._status[pid] = await client.query_status()
            except PrinterError:
                pass
        finally:
            self._dispatching.discard(pid)

    def _mark_started(self, printer: dict[str, Any], job: dict[str, Any], remote: str) -> None:
        self.db.mark_job_started(job["id"], printer["id"], remote)
        self.log("dispatched", f"{job['file_name']} \u2192 {printer['name']}", printer["id"])
