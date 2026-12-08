"""The farm: polls printers, tracks prints and dispatches queued jobs."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections import deque
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import schedule
from .db import Database
from .matching import job_fits
from .moonraker import MoonrakerClient, PrinterError
from .status import ACTIVE_STATES, FINISHED_STATES, OFFLINE, PrinterStatus, farm_state

_LOGGER = logging.getLogger(__name__)

POLL_INTERVAL = 3.0
DISPATCH_HOLD_SECONDS = 60.0
# How long a sent job may take to show up on the printer before it counts as failed
START_TIMEOUT_SECONDS = 600.0
# A printer unseen for longer than this is checked for prints the farm missed
UNSEEN_GAP_SECONDS = 60.0
LAST_SEEN_WRITE_SECONDS = 30.0
MAX_EVENTS = 200
END_STATE_TO_JOB = {"complete": "done", "cancelled": "cancelled", "error": "failed"}
# Moonraker's job history statuses; "in_progress" is left out: not settled yet
HISTORY_TO_JOB = {
    "completed": "done",
    "cancelled": "cancelled",
    "error": "failed",
    "klippy_shutdown": "failed",
    "klippy_disconnect": "failed",
    "server_exit": "failed",
    "interrupted": "failed",
}

ClientFactory = Callable[[dict[str, Any]], MoonrakerClient]
Listener = Callable[[dict[str, Any]], None]


def default_client_factory(printer: dict[str, Any]) -> MoonrakerClient:
    return MoonrakerClient(printer["host"], printer["port"], printer.get("api_key"))


def remote_file_name(job_id: int, attempt: int, name: str, created: float = 0.0) -> str:
    """The job's file name on the printer; unique per attempt, so an old status never matches.

    A stamp from the job's creation time keeps a reused job id (after the
    history is cleared) from matching an old job's file.
    """
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).stem).strip("._") or "job"
    stamp = f"{int(created * 10) & 0xFFFF:04x}"
    return f"u1farm_{job_id}-{attempt}-{stamp}_{stem[:60]}.gcode"


@dataclass(frozen=True)
class Outcome:
    """How a farm job ended, as the printer's own job history records it."""

    result: str
    fraction: float
    error: str | None
    ended_at: float | None = None


def outcome_from_history(entry: dict[str, Any] | None) -> Outcome | None:
    """Read a Moonraker history entry; None when it does not say how the job ended."""
    if not entry:
        return None
    result = HISTORY_TO_JOB.get(entry.get("status"))  # type: ignore[arg-type]
    if result is None:
        return None
    fraction = 1.0
    if result != "done":
        used = entry.get("filament_used")
        total = (entry.get("metadata") or {}).get("filament_total")
        ok = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (used, total))
        fraction = max(0.0, min(1.0, used / total)) if ok and total > 0 else 0.0
    error = None if result != "failed" else f"the printer recorded the print as {entry['status']}"
    end = entry.get("end_time")
    ended_at = float(end) if isinstance(end, (int, float)) and not isinstance(end, bool) else None
    return Outcome(result, fraction, error, ended_at)


def filament_used(job: dict[str, Any], fraction: float) -> dict[int, float]:
    """Grams per toolhead for the part of the job that printed."""
    used = {}
    for tool in job.get("meta", {}).get("tools", []):
        grams = tool.get("grams")
        if isinstance(grams, (int, float)) and grams > 0:
            used[int(tool.get("index", 0))] = round(grams * fraction, 2)
    return used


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
        self._retired: list[MoonrakerClient] = []
        self._status: dict[int, PrinterStatus] = {}
        self._state: dict[int, str] = {}
        self._checked_gap: set[int] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._hold_until: dict[int, float] = {}
        self._dispatching: set[int] = set()
        self._dispatch_lock = asyncio.Lock()
        self._background: set[asyncio.Task] = set()
        self._task: asyncio.Task | None = None
        # Newest first; the activity log is kept in the database across restarts
        self.events: deque[dict[str, Any]] = deque(db.recent_events(MAX_EVENTS), maxlen=MAX_EVENTS)
        self.listeners: list[Listener] = []

    # Lifecycle ----------------------------------------------------------

    async def start(self) -> None:
        # Jobs claimed when the farm last stopped may or may not have started;
        # tracking decides once the printer reports in.
        self.db.recover_claimed_jobs()
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        await self.wait_for_background()
        for _, client in self._clients.values():
            await client.close()
        self._clients.clear()
        await self._close_retired()

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # keep the loop alive whatever one tick does
                _LOGGER.exception("farm tick failed")
            await asyncio.sleep(self._poll_interval)

    def log(self, kind: str, message: str, printer_id: int | None = None, **data: Any) -> None:
        """Record an event and tell the listeners (notifications, Spoolman)."""
        event = {"time": time.time(), "kind": kind, "message": message, "printer_id": printer_id}
        self.events.appendleft(event)
        _LOGGER.info("%s: %s", kind, message)
        try:
            self.db.add_event(event)
        except Exception:  # a full disk must not stop the farm
            _LOGGER.exception("could not store the %s event", kind)
        for listener in list(self.listeners):
            try:
                listener({**event, **data})
            except Exception:  # a broken listener must not stop the farm
                _LOGGER.exception("event listener failed for %s", kind)

    # Clients ------------------------------------------------------------

    def client(self, printer: dict[str, Any]) -> MoonrakerClient:
        key = (printer["host"], printer["port"], printer.get("api_key"))
        cached = self._clients.get(printer["id"])
        if cached and cached[0] == key:
            return cached[1]
        if cached:
            self._retired.append(cached[1])  # an upload may still be using it
        client = self._client_factory(printer)
        self._clients[printer["id"]] = (key, client)
        return client

    def forget_printer(self, printer_id: int) -> None:
        cached = self._clients.pop(printer_id, None)
        if cached:
            self._retired.append(cached[1])
        for table in (self._status, self._state, self._hold_until):
            table.pop(printer_id, None)
        self._checked_gap.discard(printer_id)

    async def _close_retired(self) -> None:
        retired, self._retired = self._retired, []
        for client in retired:
            try:
                await client.close()
            except Exception:
                _LOGGER.exception("closing a printer client failed")

    def status(self, printer_id: int) -> PrinterStatus:
        return self._status.get(printer_id, OFFLINE)

    # Polling ------------------------------------------------------------

    async def tick(self) -> None:
        if self._retired and not self._dispatching:
            await self._close_retired()
        self._release_stuck_claims()
        # A disabled printer is still watched until its farm print is over
        printers = [
            p for p in self.db.list_printers()
            if p["enabled"] or self.db.active_job_for(p["id"]) is not None
        ]
        # A printer that is not polled is not watched: forget what was seen, so
        # when it is polled again it starts offline and gets the unseen-gap check
        polled = {p["id"] for p in printers}
        for pid in [pid for pid in self._status if pid not in polled]:
            self._status.pop(pid, None)
            self._state.pop(pid, None)
            self._checked_gap.discard(pid)
        results = await asyncio.gather(*(self._poll(p) for p in printers), return_exceptions=True)
        for printer, result in zip(printers, results, strict=True):
            if isinstance(result, BaseException):
                _LOGGER.error("polling %s failed", printer["name"], exc_info=result)
        settings = self.db.settings()
        if settings["auto_dispatch"] and not schedule.is_quiet(
            settings["quiet_start"], settings["quiet_end"]
        ):
            await self.dispatch()

    def _release_stuck_claims(self) -> None:
        """A claimed job whose send is no longer running goes back to the queue."""
        for job in self.db.active_jobs():
            stuck = job["status"] == "starting" and job["printer_id"] not in self._dispatching
            if stuck and self.db.mark_job_failed_to_start(job["id"], "sending was interrupted"):
                self.log("dispatch_error", f"{job['file_name']}: sending was interrupted",
                         job["printer_id"])

    async def _poll(self, printer: dict[str, Any]) -> None:
        pid = printer["id"]
        try:
            new = await self.client(printer).query_status()
        except PrinterError as err:
            new = replace(OFFLINE, error=str(err))
        except Exception as err:  # a bad reply from one printer must not stop the farm
            _LOGGER.exception("unexpected error polling %s", printer["name"])
            new = replace(OFFLINE, error=f"unexpected reply: {err.__class__.__name__}")
        if new.online and pid not in self._checked_gap:
            # Before the status is published, so no dispatch sees the printer
            # ready while the check is still running
            await self._check_unseen_gap(printer)
            self._checked_gap.add(pid)
        self._status[pid] = new
        self._note_state(printer, new)
        if not new.online:
            self._checked_gap.discard(pid)
            return
        current = self.db.get_printer(pid) or printer
        recorded = await self._recorded_outcome(current, new)
        self._track_print(current, new, recorded)
        self._touch_last_seen(printer)

    def _note_state(self, printer: dict[str, Any], new: PrinterStatus) -> None:
        """Log a printer going into error or offline (these can be notified)."""
        pid = printer["id"]
        state = farm_state(new, bool(printer["bed_clear"]))
        previous = self._state.get(pid)
        self._state[pid] = state
        if previous is None or previous == state:
            return
        if state == "error":
            self.log("printer_error", f"{printer['name']}: {new.message or new.klippy_state}", pid)
        elif state == "offline" and previous != "error":
            self.log("printer_offline", f"{printer['name']}: offline ({new.error or 'no reply'})", pid)

    def _touch_last_seen(self, printer: dict[str, Any]) -> None:
        now = time.time()
        if now - (printer.get("last_seen") or 0) >= LAST_SEEN_WRITE_SECONDS:
            self.db.set_last_seen(printer["id"], now)

    async def _check_unseen_gap(self, printer: dict[str, Any]) -> None:
        """After a gap, find prints that began and ended while the farm was not looking."""
        last_seen = printer.get("last_seen")
        if not printer["bed_clear"] or not last_seen:
            return
        gap = time.time() - last_seen
        if gap < UNSEEN_GAP_SECONDS:
            return
        pid = printer["id"]
        try:
            started = await self.client(printer).last_job_start()
        except PrinterError:
            # Cannot tell whether it printed meanwhile: a person must check
            self.db.set_bed_clear(pid, False)
            self.log("print_end", f"{printer['name']}: unseen for {int(gap // 60)} min, "
                     "check the bed and mark it clear again", pid)
            return
        if started is not None and started >= last_seen - LAST_SEEN_WRITE_SECONDS:
            self.db.set_bed_clear(pid, False)
            self.log("print_end", f"{printer['name']}: printed while the farm was not watching", pid)

    async def _recorded_outcome(self, printer: dict[str, Any], new: PrinterStatus) -> Outcome | None:
        """Look up a farm job's end in the printer's history when its status no longer shows it.

        A print can end while the farm is not looking, and a printer restarted
        afterwards reports nothing about it. Only asked once the job would
        otherwise be judged (its print ended, or the start timeout passed).
        """
        job = self.db.active_job_for(printer["id"])
        if (job is None or job["status"] != "printing" or not job["remote_name"]
                or new.print_state in ACTIVE_STATES or new.filename == job["remote_name"]
                or new.klippy_state not in (None, "ready")):
            return None
        ended = bool(printer["was_printing"])
        timed_out = time.time() - (job["started_at"] or 0) > START_TIMEOUT_SECONDS
        if not (ended or timed_out):
            return None
        try:
            entry = await self.client(printer).history_entry(job["remote_name"])
        except PrinterError as err:
            _LOGGER.warning("%s: could not read the job history: %s", printer["name"], err)
            return None
        return outcome_from_history(entry)

    def _track_print(self, printer: dict[str, Any], new: PrinterStatus,
                     recorded: Outcome | None = None) -> None:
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
        if job is not None and active and new.filename == job["remote_name"] and not job["seen_printing"]:
            self.db.mark_job_seen(job["id"])
        if job is None or job["status"] != "printing" or active:
            return
        if recorded is not None:
            self._finish(printer, job, new, recorded.result, recorded)
            return
        result = self._job_result(job, new, ended)
        if result is not None:
            self._finish(printer, job, new, result)

    def _finish(self, printer: dict[str, Any], job: dict[str, Any], new: PrinterStatus,
                result: str, recorded: Outcome | None = None) -> None:
        pid = printer["id"]
        ours = new.filename == job["remote_name"]
        error, ended_at, started = None, None, True
        if recorded is not None:
            error, fraction = recorded.error, recorded.fraction
            # The printer's own end time, unless its clock puts it before the
            # send or in the future
            if recorded.ended_at and (job["started_at"] or 0) <= recorded.ended_at <= time.time():
                ended_at = recorded.ended_at
        else:
            # Never seen printing: the time since it was sent is not printing time
            started = ours or bool(job["seen_printing"]) or bool(printer["was_printing"])
            if result == "failed" and not ours:
                error = new.message or (
                    "the printer no longer reports this print (restarted?), so its result is unknown"
                    if started else "the printer did not start the job")
            elif result == "failed":
                error = new.message
            fraction = 1.0 if result == "done" else (new.progress if ours else 0.0)
        used = filament_used(job, fraction)
        self.db.finish_job(job["id"], result, error, round(sum(used.values()), 2) if used else None,
                           ended_at, started)
        self.db.set_bed_clear(pid, False)
        self.log("job_" + result, f"{job['file_name']} on {printer['name']}: {result}", pid,
                 job=job, printer=printer, tool_grams=used)
        self._check_maintenance(printer, job["id"])
        if job["remote_name"]:
            self.spawn(self._remove_remote(printer, job["remote_name"]))

    def _check_maintenance(self, printer: dict[str, Any], job_id: int) -> None:
        """Log maintenance_due once: when the job just finished took the printer past its interval."""
        interval = float(printer.get("maintenance_hours") or 0)
        if not interval:
            return
        hours = self.db.printing_hours(printer["id"], printer.get("maintenance_reset_at"))
        job = self.db.get_job(job_id)
        took = 0.0
        if job and job["started_at"] and job["finished_at"]:
            counted_from = max(job["started_at"], printer.get("maintenance_reset_at") or 0)
            took = max(0.0, job["finished_at"] - counted_from) / 3600
        if hours >= interval > hours - took:
            self.log("maintenance_due", f"{printer['name']}: {hours:.0f} print hours since its "
                     f"last service (every {interval:g} h)", printer["id"], printer=printer)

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
            settings = self.db.settings()
            queue = [j for j in self.db.queued_jobs() if not j["held"]]
            for printer in self.db.list_printers():
                if not queue or not self._can_take_job(printer):
                    continue
                status = self.status(printer["id"])
                fits = [
                    j for j in queue
                    if job_fits(j, printer, status, settings["match_materials"],
                                settings["match_colors"])
                ]
                for job in fits:
                    queue.remove(job)
                    remote = remote_file_name(job["id"], job["attempts"] + 1, job["file_name"],
                                              job["created_at"])
                    # Claim the job and the bed in the database before any upload,
                    # so no other dispatch can pick either of them. A job deleted
                    # since the queue was read cannot be claimed: try the next one.
                    if self.db.claim_job(job["id"], printer["id"], remote):
                        self.db.set_bed_clear(printer["id"], False)
                        self._dispatching.add(printer["id"])
                        self.spawn(self._send(printer, {**job, "remote_name": remote}))
                        break

    def spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        """Run work (an upload, a clean-up, a notification) without holding up polling."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:  # called from a worker thread (a sync API route)
            if self._loop is None or self._loop.is_closed():
                coro.close()
                _LOGGER.warning("background work dropped: the farm is not running")
                return
            self._loop.call_soon_threadsafe(self._spawn_now, coro)
            return
        self._spawn_now(coro)

    def _spawn_now(self, coro: Coroutine[Any, Any, None]) -> None:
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

    async def _status_after_error(self, client: MoonrakerClient) -> PrinterStatus | None:
        try:
            return await client.query_status()
        except Exception:
            return None

    async def _send(self, printer: dict[str, Any], job: dict[str, Any]) -> None:
        pid = printer["id"]
        remote = job["remote_name"]
        client = self.client(printer)
        uploaded = False
        try:
            file_row = self.db.get_file(job["file_id"])
            if file_row is None:
                raise PrinterError("the job's file is gone")
            await client.upload(self.files_dir / file_row["stored_name"], remote)
            uploaded = True
            await client.start_print(remote)
        except Exception as err:  # every failure must release the claim
            await self._send_failed(printer, job, client, err, uploaded)
        else:
            self._mark_started(printer, job, remote)
            status = await self._status_after_error(client)
            if status is not None:  # show the new print now rather than at the next poll
                self._status[pid] = status
        finally:
            self._dispatching.discard(pid)

    async def _send_failed(self, printer: dict[str, Any], job: dict[str, Any],
                           client: MoonrakerClient, err: Exception, uploaded: bool) -> None:
        pid = printer["id"]
        remote = job["remote_name"]
        known = isinstance(err, (PrinterError, OSError))
        if not known:
            _LOGGER.exception("sending %s to %s failed", job["file_name"], printer["name"])
        status = await self._status_after_error(client) if uploaded else None
        if status and status.filename == remote and status.print_state in ACTIVE_STATES:
            self._mark_started(printer, job, remote)
            return
        if uploaded and (not known or getattr(err, "ambiguous", False)):
            # The start command may have arrived: count the job as started and
            # let tracking settle it, rather than risk printing it twice.
            self._mark_started(printer, job, remote, unconfirmed=str(err))
            return
        self.db.mark_job_failed_to_start(job["id"], str(err))
        # The printer refused the job, so its bed is as clear as before;
        # unless something else is printing or it did not answer.
        busy = status is not None and status.print_state in ACTIVE_STATES
        if not busy and (status is not None or not uploaded):
            self.db.set_bed_clear(pid, True)
        if uploaded:
            self.spawn(self._remove_remote(printer, remote))
        self._hold_until[pid] = time.time() + DISPATCH_HOLD_SECONDS
        self.log("dispatch_error", f"{job['file_name']} → {printer['name']}: {err}", pid)

    def _mark_started(self, printer: dict[str, Any], job: dict[str, Any], remote: str,
                      unconfirmed: str | None = None) -> None:
        self.db.mark_job_started(job["id"], printer["id"], remote)
        if unconfirmed:
            self.log("dispatch_unconfirmed", f"{job['file_name']} → {printer['name']}: "
                     f"no answer to the start command ({unconfirmed}); watching for it", printer["id"])
        else:
            self.log("dispatched", f"{job['file_name']} → {printer['name']}", printer["id"])
