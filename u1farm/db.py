"""SQLite storage for printers, files, jobs and settings."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS printers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    host TEXT NOT NULL,
    port INTEGER NOT NULL DEFAULT 80,
    api_key TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    bed_clear INTEGER NOT NULL DEFAULT 0,
    was_printing INTEGER NOT NULL DEFAULT 0,
    tags TEXT NOT NULL DEFAULT '[]',
    spools TEXT NOT NULL DEFAULT '{}',
    last_seen REAL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    stored_name TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    has_thumbnail INTEGER NOT NULL DEFAULT 0,
    uploaded_at REAL NOT NULL,
    deleted_at REAL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    status TEXT NOT NULL DEFAULT 'queued',
    position REAL NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0,
    target_printer_id INTEGER REFERENCES printers(id) ON DELETE SET NULL,
    target_tag TEXT,
    printer_id INTEGER REFERENCES printers(id) ON DELETE SET NULL,
    remote_name TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    filament_grams REAL,
    held INTEGER NOT NULL DEFAULT 0,
    seen_printing INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    time REAL NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    printer_id INTEGER
);
"""

# Columns added after the first release: (table, column, definition)
MIGRATIONS = (
    ("printers", "was_printing", "INTEGER NOT NULL DEFAULT 0"),
    ("printers", "tags", "TEXT NOT NULL DEFAULT '[]'"),
    ("printers", "spools", "TEXT NOT NULL DEFAULT '{}'"),
    ("printers", "last_seen", "REAL"),
    ("jobs", "priority", "INTEGER NOT NULL DEFAULT 0"),
    ("jobs", "target_tag", "TEXT"),
    ("jobs", "filament_grams", "REAL"),
    ("jobs", "held", "INTEGER NOT NULL DEFAULT 0"),
    # A deleted file keeps its row, so the history and statistics of its jobs remain
    ("files", "deleted_at", "REAL"),
    # Print hours between services (0: no reminder), and when it was last serviced
    ("printers", "maintenance_hours", "REAL NOT NULL DEFAULT 0"),
    ("printers", "maintenance_reset_at", "REAL"),
    # The farm saw the job's own file printing: it did start
    ("jobs", "seen_printing", "INTEGER NOT NULL DEFAULT 0"),
)

# starting: claimed by a printer, being uploaded and started
JOB_STATUSES = ("queued", "starting", "printing", "done", "failed", "cancelled")
IN_PROGRESS = "('starting', 'printing')"
ENDED = "('done', 'failed', 'cancelled')"
NOTIFY_EVENTS = (
    "job_done", "job_failed", "job_cancelled", "dispatch_error", "printer_error",
    "printer_offline", "print_end", "spoolman_error", "dispatched", "maintenance_due",
)
DEFAULT_NOTIFY_EVENTS = (
    "job_done", "job_failed", "job_cancelled", "dispatch_error", "printer_error", "printer_offline",
)
DEFAULT_SETTINGS: dict[str, Any] = {
    "auto_dispatch": True,
    "match_materials": True,
    "match_colors": False,
    "notifications": [],
    "notify_events": list(DEFAULT_NOTIFY_EVENTS),
    "spoolman_url": "",
    # No automatic starts between these times ("HH:MM"; empty = off)
    "quiet_start": "",
    "quiet_end": "",
}
PRINTER_FIELDS = ("name", "host", "port", "api_key", "enabled", "tags", "spools", "maintenance_hours")
JSON_PRINTER_FIELDS = ("tags", "spools")


class DuplicatePrinterError(ValueError):
    """A printer with the same host and port is already in the farm."""


class Database:
    MAX_STORED_EVENTS = 500

    def __init__(self, path: Path | str) -> None:
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        for table, column, definition in MIGRATIONS:
            columns = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                if column == "last_seen":
                    # Upgrading from 0.1.0: when each printer was last seen is
                    # unknown, so beds must be confirmed again once
                    self._conn.execute("UPDATE printers SET bed_clear = 0")
        self._unique_printer_addresses()
        # The dashboard sums each printer's jobs on every poll
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS jobs_printer_status ON jobs (printer_id, status)"
        )
        self._conn.commit()

    def _unique_printer_addresses(self) -> None:
        """One farm entry per printer address (host, port), enforced by an index.

        Two entries for one machine would both poll it and could each be sent
        a job. Databases from before the index may already hold duplicates:
        keep the oldest entry, point its jobs at the survivor and drop the
        rest, so creating the index cannot fail.
        """
        duplicates = self._conn.execute(
            "SELECT host, port, MIN(id) AS keep_id FROM printers "
            "GROUP BY host, port HAVING COUNT(*) > 1"
        ).fetchall()
        for host, port, keep_id in duplicates:
            self._conn.execute(
                "UPDATE jobs SET printer_id = ? WHERE printer_id IN "
                "(SELECT id FROM printers WHERE host = ? AND port = ? AND id != ?)",
                (keep_id, host, port, keep_id),
            )
            self._conn.execute(
                "UPDATE jobs SET target_printer_id = ? WHERE target_printer_id IN "
                "(SELECT id FROM printers WHERE host = ? AND port = ? AND id != ?)",
                (keep_id, host, port, keep_id),
            )
            self._conn.execute(
                "DELETE FROM printers WHERE host = ? AND port = ? AND id != ?",
                (host, port, keep_id),
            )
        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS printers_host_port ON printers (host, port)"
        )

    def close(self) -> None:
        self._conn.close()

    def _all(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    def _one(self, sql: str, args: tuple = ()) -> dict[str, Any] | None:
        rows = self._all(sql, args)
        return rows[0] if rows else None

    def _write(self, sql: str, args: tuple = ()) -> int:
        """Run a statement; returns the new row id."""
        with self._lock, self._conn:
            return self._conn.execute(sql, args).lastrowid or 0

    def _change(self, sql: str, args: tuple = ()) -> int:
        """Run a statement; returns how many rows it changed."""
        with self._lock, self._conn:
            return self._conn.execute(sql, args).rowcount

    # Printers -----------------------------------------------------------

    @staticmethod
    def _printer_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {**row, "tags": json.loads(row["tags"] or "[]"),
                "spools": json.loads(row["spools"] or "{}")}

    def list_printers(self) -> list[dict[str, Any]]:
        rows = self._all("SELECT * FROM printers ORDER BY name COLLATE NOCASE, id")
        return [self._printer_row(r) for r in rows]  # type: ignore[misc]

    def get_printer(self, printer_id: int) -> dict[str, Any] | None:
        return self._printer_row(self._one("SELECT * FROM printers WHERE id = ?", (printer_id,)))

    def add_printer(
        self, name: str, host: str, port: int, api_key: str | None, tags: list[str] | None = None
    ) -> dict[str, Any]:
        existing = self._one(
            "SELECT id FROM printers WHERE host = ? AND port = ?", (host, port)
        )
        if existing is not None:
            raise DuplicatePrinterError(f"A printer at {host}:{port} is already added")
        try:
            new_id = self._write(
                "INSERT INTO printers (name, host, port, api_key, tags, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (name, host, port, api_key or None, json.dumps(tags or []), time.time()),
            )
        except sqlite3.IntegrityError as err:  # the unique index caught a race
            raise DuplicatePrinterError(
                f"A printer at {host}:{port} is already added"
            ) from err
        return self.get_printer(new_id)  # type: ignore[return-value]

    def update_printer(self, printer_id: int, changes: dict[str, Any]) -> dict[str, Any] | None:
        fields = {
            k: json.dumps(v) if k in JSON_PRINTER_FIELDS else v
            for k, v in changes.items() if k in PRINTER_FIELDS
        }
        if fields:
            address = self._updated_address(printer_id, fields)
            if address is not None:
                host, port = address
                existing = self._one(
                    "SELECT id FROM printers WHERE host = ? AND port = ? AND id != ?",
                    (host, port, printer_id),
                )
                if existing is not None:
                    raise DuplicatePrinterError(
                        f"A printer at {host}:{port} is already added"
                    )
            assignments = ", ".join(f"{k} = ?" for k in fields)
            try:
                self._write(
                    f"UPDATE printers SET {assignments} WHERE id = ?",
                    (*fields.values(), printer_id),
                )
            except sqlite3.IntegrityError as err:  # the unique index caught a race
                if address is None:
                    raise
                host, port = address
                raise DuplicatePrinterError(
                    f"A printer at {host}:{port} is already added"
                ) from err
        return self.get_printer(printer_id)

    def _updated_address(
        self, printer_id: int, fields: dict[str, Any]
    ) -> tuple[str, int] | None:
        """The (host, port) an update would leave a printer at, or None when the
        update does not touch the address or the printer does not exist."""
        if "host" not in fields and "port" not in fields:
            return None
        current = self.get_printer(printer_id)
        if current is None:
            return None
        return (fields.get("host", current["host"]), fields.get("port", current["port"]))

    def set_bed_clear(self, printer_id: int, clear: bool) -> None:
        self._write("UPDATE printers SET bed_clear = ? WHERE id = ?", (int(clear), printer_id))

    def set_was_printing(self, printer_id: int, printing: bool) -> None:
        self._write("UPDATE printers SET was_printing = ? WHERE id = ?", (int(printing), printer_id))

    def set_last_seen(self, printer_id: int, when: float) -> None:
        self._write("UPDATE printers SET last_seen = ? WHERE id = ?", (when, printer_id))

    def printing_hours(self, printer_id: int, since: float | None) -> float:
        """Hours of farm printing a printer has finished since a time (None: ever)."""
        row = self._one(
            # A job running when the printer was serviced counts only from then
            "SELECT COALESCE(SUM(finished_at - MAX(started_at, ?)), 0) AS s FROM jobs "
            f"WHERE printer_id = ? AND status IN {ENDED} AND started_at IS NOT NULL "
            "AND finished_at >= ?",
            (since or 0, printer_id, since or 0),
        )
        return float(row["s"]) / 3600 if row else 0.0

    def maintenance(self, printer: dict[str, Any]) -> dict[str, Any]:
        """Print hours since the last service, against the printer's interval."""
        interval = float(printer.get("maintenance_hours") or 0)
        hours = self.printing_hours(printer["id"], printer.get("maintenance_reset_at"))
        return {
            "interval_hours": int(interval) if interval.is_integer() else interval,
            "hours": round(hours, 1),
            "due": bool(interval) and hours >= interval,
        }

    def reset_maintenance(self, printer_id: int) -> None:
        self._write("UPDATE printers SET maintenance_reset_at = ? WHERE id = ?",
                    (time.time(), printer_id))

    def delete_printer(self, printer_id: int) -> None:
        now = time.time()
        # The print may still be running on the machine, so it is not requeued
        self._write(
            "UPDATE jobs SET status = 'failed', finished_at = ?, "
            "last_error = 'printer removed from the farm' "
            f"WHERE printer_id = ? AND status IN {IN_PROGRESS}",
            (now, printer_id),
        )
        # Jobs pinned to this printer must not fall back to "any printer"
        self._write(
            "UPDATE jobs SET status = 'cancelled', finished_at = ?, "
            "last_error = 'its printer was removed from the farm' "
            "WHERE target_printer_id = ? AND status = 'queued'",
            (now, printer_id),
        )
        self._write("DELETE FROM printers WHERE id = ?", (printer_id,))

    # Files --------------------------------------------------------------

    def add_file(
        self, name: str, stored_name: str, size: int, meta: dict[str, Any], has_thumbnail: bool
    ) -> dict[str, Any]:
        new_id = self._write(
            "INSERT INTO files (name, stored_name, size, meta, has_thumbnail, uploaded_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (name, stored_name, size, json.dumps(meta), int(has_thumbnail), time.time()),
        )
        return self.get_file(new_id)  # type: ignore[return-value]

    @staticmethod
    def _file_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {**row, "meta": json.loads(row["meta"]), "has_thumbnail": bool(row["has_thumbnail"])}

    def get_file(self, file_id: int) -> dict[str, Any] | None:
        """A file in the library; a deleted one counts as gone."""
        return self._file_row(
            self._one("SELECT * FROM files WHERE id = ? AND deleted_at IS NULL", (file_id,))
        )

    def list_files(self) -> list[dict[str, Any]]:
        rows = self._all("SELECT * FROM files WHERE deleted_at IS NULL ORDER BY uploaded_at DESC")
        return [self._file_row(r) for r in rows]  # type: ignore[misc]

    def file_in_use(self, file_id: int) -> bool:
        row = self._one(
            "SELECT COUNT(*) AS n FROM jobs WHERE file_id = ? "
            "AND status IN ('queued', 'starting', 'printing')",
            (file_id,),
        )
        return bool(row and row["n"])

    def delete_file(self, file_id: int) -> None:
        """Take a file out of the library. Its finished jobs stay in the history."""
        with self._lock, self._conn:
            # Queued copies cannot print without the file (the API refuses first)
            self._conn.execute("DELETE FROM jobs WHERE file_id = ? AND status = 'queued'", (file_id,))
            remaining = self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE file_id = ?", (file_id,)
            ).fetchone()[0]
            if remaining:
                self._conn.execute(
                    "UPDATE files SET deleted_at = ?, has_thumbnail = 0 WHERE id = ?",
                    (time.time(), file_id),
                )
            else:
                self._conn.execute("DELETE FROM files WHERE id = ?", (file_id,))

    # Jobs ---------------------------------------------------------------

    _JOB_SELECT = (
        "SELECT jobs.*, files.name AS file_name, files.meta AS file_meta, "
        "files.has_thumbnail AS has_thumbnail, files.deleted_at IS NOT NULL AS file_deleted "
        "FROM jobs JOIN files ON files.id = jobs.file_id"
    )

    @staticmethod
    def _job_row(row: dict[str, Any]) -> dict[str, Any]:
        meta = json.loads(row.pop("file_meta") or "{}")
        return {**row, "meta": meta, "has_thumbnail": bool(row["has_thumbnail"]),
                "file_deleted": bool(row["file_deleted"]), "held": bool(row["held"])}

    def add_jobs(
        self,
        file_id: int,
        copies: int,
        target_printer_id: int | None,
        target_tag: str | None = None,
        priority: int = 0,
    ) -> list[int]:
        top = self._one("SELECT COALESCE(MAX(position), 0) AS p FROM jobs")
        start = (top["p"] if top else 0) + 1
        now = time.time()
        return [
            self._write(
                "INSERT INTO jobs (file_id, position, priority, target_printer_id, target_tag, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (file_id, start + i, priority, target_printer_id, target_tag, now),
            )
            for i in range(copies)
        ]

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        row = self._one(f"{self._JOB_SELECT} WHERE jobs.id = ?", (job_id,))
        return self._job_row(row) if row else None

    def queued_jobs(self) -> list[dict[str, Any]]:
        rows = self._all(
            f"{self._JOB_SELECT} WHERE status = 'queued' ORDER BY priority DESC, position, jobs.id"
        )
        return [self._job_row(r) for r in rows]

    def active_jobs(self) -> list[dict[str, Any]]:
        rows = self._all(f"{self._JOB_SELECT} WHERE status IN {IN_PROGRESS} ORDER BY started_at")
        return [self._job_row(r) for r in rows]

    def history(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._all(
            f"{self._JOB_SELECT} WHERE status IN {ENDED} ORDER BY finished_at DESC LIMIT ?",
            (limit,),
        )
        return [self._job_row(r) for r in rows]

    def history_with_printers(self, limit: int) -> list[dict[str, Any]]:
        """Finished jobs, newest first, with the printer's name (for export)."""
        rows = self._all(
            "SELECT jobs.id, files.name AS file_name, printers.name AS printer_name, jobs.status, "
            "jobs.started_at, jobs.finished_at, jobs.filament_grams, jobs.attempts, jobs.last_error "
            "FROM jobs JOIN files ON files.id = jobs.file_id "
            "LEFT JOIN printers ON printers.id = jobs.printer_id "
            f"WHERE jobs.status IN {ENDED} ORDER BY jobs.finished_at DESC LIMIT ?",
            (limit,),
        )
        return rows

    def ended_jobs_since(self, since: float) -> list[dict[str, Any]]:
        """Finished jobs, for statistics."""
        return self._all(
            "SELECT id, printer_id, status, started_at, finished_at, filament_grams FROM jobs "
            f"WHERE status IN {ENDED} AND finished_at >= ?",
            (since,),
        )

    def job_counts(self) -> dict[str, int]:
        rows = self._all("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")
        return {status: 0 for status in JOB_STATUSES} | {r["status"]: r["n"] for r in rows}

    def filament_total(self) -> float:
        row = self._one("SELECT COALESCE(SUM(filament_grams), 0) AS g FROM jobs")
        return float(row["g"]) if row else 0.0

    def active_job_for(self, printer_id: int) -> dict[str, Any] | None:
        row = self._one(
            f"{self._JOB_SELECT} WHERE printer_id = ? AND status IN {IN_PROGRESS}", (printer_id,)
        )
        return self._job_row(row) if row else None

    def claim_job(self, job_id: int, printer_id: int, remote_name: str) -> bool:
        """Take a queued job for a printer; False when it is no longer queued, or held."""
        return bool(self._change(
            "UPDATE jobs SET status = 'starting', printer_id = ?, remote_name = ?, started_at = ? "
            "WHERE id = ? AND status = 'queued' AND held = 0",
            (printer_id, remote_name, time.time(), job_id),
        ))

    def recover_claimed_jobs(self) -> None:
        """After a restart: treat interrupted sends as started; tracking settles them."""
        self._write(
            "UPDATE jobs SET status = 'printing', started_at = COALESCE(started_at, ?) "
            "WHERE status = 'starting'",
            (time.time(),),
        )

    def mark_job_started(self, job_id: int, printer_id: int, remote_name: str) -> bool:
        return bool(self._change(
            "UPDATE jobs SET status = 'printing', printer_id = ?, remote_name = ?, "
            "started_at = ?, attempts = attempts + 1, last_error = NULL "
            "WHERE id = ? AND status = 'starting'",
            (printer_id, remote_name, time.time(), job_id),
        ))

    def mark_job_failed_to_start(self, job_id: int, error: str) -> bool:
        return bool(self._change(
            "UPDATE jobs SET status = 'queued', printer_id = NULL, started_at = NULL, "
            "attempts = attempts + 1, last_error = ? WHERE id = ? AND status = 'starting'",
            (error[:500], job_id),
        ))

    def finish_job(
        self,
        job_id: int,
        status: str,
        error: str | None = None,
        grams: float | None = None,
        finished_at: float | None = None,
        started: bool = True,
    ) -> None:
        """Record how a job ended. started=False: it never printed, so it has no start
        time and adds no printing time to the statistics."""
        if status not in JOB_STATUSES:
            raise ValueError(f"unknown job status {status!r}")
        self._write(
            "UPDATE jobs SET status = ?, finished_at = ?, last_error = COALESCE(?, last_error), "
            "filament_grams = ?, started_at = CASE WHEN ? THEN started_at END WHERE id = ?",
            (status, finished_at or time.time(), error, grams, int(started), job_id),
        )

    def requeue_job(self, job_id: int) -> None:
        self._write(
            "UPDATE jobs SET status = 'queued', printer_id = NULL, finished_at = NULL, "
            "started_at = NULL, filament_grams = NULL, held = 0, seen_printing = 0 WHERE id = ?",
            (job_id,),
        )

    def set_job_target(self, job_id: int, printer_id: int | None, tag: str | None = None) -> None:
        self._write(
            "UPDATE jobs SET target_printer_id = ?, target_tag = ? WHERE id = ?",
            (printer_id, tag, job_id),
        )

    def mark_job_seen(self, job_id: int) -> None:
        self._write("UPDATE jobs SET seen_printing = 1 WHERE id = ? AND seen_printing = 0", (job_id,))

    def set_job_held(self, job_id: int, held: bool) -> None:
        """A held job stays in the queue but is not sent to any printer."""
        self._write("UPDATE jobs SET held = ? WHERE id = ?", (int(held), job_id))

    def hold_queue(self, held: bool) -> int:
        """Hold or release every queued job; returns how many changed."""
        return self._change(
            "UPDATE jobs SET held = ? WHERE status = 'queued' AND held != ?", (int(held), int(held))
        )

    def clear_queue(self) -> int:
        """Remove every queued job (not ones on a printer); returns how many."""
        return self._change("DELETE FROM jobs WHERE status = 'queued'")

    def set_job_priority(self, job_id: int, priority: int) -> None:
        self._write("UPDATE jobs SET priority = ? WHERE id = ?", (priority, job_id))

    def move_job(self, job_id: int, before_job_id: int | None) -> None:
        """Put a queued job before another one (taking its priority), or at the end when None."""
        if before_job_id is None:
            top = self._one("SELECT COALESCE(MAX(position), 0) AS p FROM jobs")
            self._write(
                "UPDATE jobs SET position = ? WHERE id = ?", ((top["p"] if top else 0) + 1, job_id)
            )
            return
        target = self._one("SELECT position, priority FROM jobs WHERE id = ?", (before_job_id,))
        if target is None:
            raise KeyError(before_job_id)
        prev = self._one(
            "SELECT MAX(position) AS p FROM jobs WHERE status = 'queued' AND priority = ? "
            "AND position < ? AND id != ?",
            (target["priority"], target["position"], job_id),
        )
        low = prev["p"] if prev and prev["p"] is not None else target["position"] - 1
        self._write(
            "UPDATE jobs SET position = ?, priority = ? WHERE id = ?",
            ((low + target["position"]) / 2, target["priority"], job_id),
        )

    def delete_job(self, job_id: int) -> bool:
        """Delete a job that is not on a printer; False when it is (or is gone)."""
        return bool(self._change(
            f"DELETE FROM jobs WHERE id = ? AND status NOT IN {IN_PROGRESS}",
            (job_id,),
        ))

    def clear_history(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(f"DELETE FROM jobs WHERE status IN {ENDED}")
            # Deleted files were only kept for their history
            self._conn.execute(
                "DELETE FROM files WHERE deleted_at IS NOT NULL "
                "AND id NOT IN (SELECT file_id FROM jobs)"
            )

    # Events -------------------------------------------------------------

    def add_event(self, event: dict[str, Any]) -> None:
        """Keep an activity-log entry; only the newest MAX_STORED_EVENTS are kept."""
        with self._lock, self._conn:
            new_id = self._conn.execute(
                "INSERT INTO events (time, kind, message, printer_id) VALUES (?, ?, ?, ?)",
                (event["time"], event["kind"], event["message"][:500], event.get("printer_id")),
            ).lastrowid or 0
            self._conn.execute("DELETE FROM events WHERE id <= ?", (new_id - self.MAX_STORED_EVENTS,))

    def recent_events(self, limit: int) -> list[dict[str, Any]]:
        """The newest events first."""
        return self._all(
            "SELECT time, kind, message, printer_id FROM events ORDER BY id DESC LIMIT ?", (limit,)
        )

    # Settings -----------------------------------------------------------

    def settings(self) -> dict[str, Any]:
        stored = {r["key"]: json.loads(r["value"]) for r in self._all("SELECT * FROM settings")}
        return {**DEFAULT_SETTINGS, **{k: v for k, v in stored.items() if k in DEFAULT_SETTINGS}}

    def update_settings(self, changes: dict[str, Any]) -> dict[str, Any]:
        for key, value in changes.items():
            if key in DEFAULT_SETTINGS:
                self._write(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(value)),
                )
        return self.settings()
