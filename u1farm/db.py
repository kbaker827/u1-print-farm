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
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    stored_name TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    has_thumbnail INTEGER NOT NULL DEFAULT 0,
    uploaded_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    status TEXT NOT NULL DEFAULT 'queued',
    position REAL NOT NULL,
    target_printer_id INTEGER REFERENCES printers(id) ON DELETE SET NULL,
    printer_id INTEGER REFERENCES printers(id) ON DELETE SET NULL,
    remote_name TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# starting: claimed by a printer, being uploaded and started
JOB_STATUSES = ("queued", "starting", "printing", "done", "failed", "cancelled")
IN_PROGRESS = "('starting', 'printing')"
DEFAULT_SETTINGS: dict[str, Any] = {"auto_dispatch": True, "match_materials": True}
PRINTER_FIELDS = ("name", "host", "port", "api_key", "enabled")


class Database:
    def __init__(self, path: Path | str) -> None:
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            columns = {r[1] for r in self._conn.execute("PRAGMA table_info(printers)")}
            if "was_printing" not in columns:  # databases from 0.1.0 development builds
                self._conn.execute(
                    "ALTER TABLE printers ADD COLUMN was_printing INTEGER NOT NULL DEFAULT 0"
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
        with self._lock, self._conn:
            return self._conn.execute(sql, args).lastrowid or 0

    # Printers -----------------------------------------------------------

    def list_printers(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM printers ORDER BY name COLLATE NOCASE, id")

    def get_printer(self, printer_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM printers WHERE id = ?", (printer_id,))

    def add_printer(self, name: str, host: str, port: int, api_key: str | None) -> dict[str, Any]:
        new_id = self._write(
            "INSERT INTO printers (name, host, port, api_key, created_at) VALUES (?, ?, ?, ?, ?)",
            (name, host, port, api_key or None, time.time()),
        )
        return self.get_printer(new_id)  # type: ignore[return-value]

    def update_printer(self, printer_id: int, changes: dict[str, Any]) -> dict[str, Any] | None:
        fields = {k: v for k, v in changes.items() if k in PRINTER_FIELDS}
        if fields:
            assignments = ", ".join(f"{k} = ?" for k in fields)
            self._write(
                f"UPDATE printers SET {assignments} WHERE id = ?",  # noqa: S608 - keys whitelisted
                (*fields.values(), printer_id),
            )
        return self.get_printer(printer_id)

    def set_bed_clear(self, printer_id: int, clear: bool) -> None:
        self._write("UPDATE printers SET bed_clear = ? WHERE id = ?", (int(clear), printer_id))

    def set_was_printing(self, printer_id: int, printing: bool) -> None:
        self._write("UPDATE printers SET was_printing = ? WHERE id = ?", (int(printing), printer_id))

    def delete_printer(self, printer_id: int) -> None:
        # The print may still be running on the machine, so it is not requeued
        self._write(
            "UPDATE jobs SET status = 'failed', finished_at = ?, "
            "last_error = 'printer removed from the farm' "
            f"WHERE printer_id = ? AND status IN {IN_PROGRESS}",
            (time.time(), printer_id),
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
        return self._file_row(self._one("SELECT * FROM files WHERE id = ?", (file_id,)))

    def list_files(self) -> list[dict[str, Any]]:
        rows = self._all("SELECT * FROM files ORDER BY uploaded_at DESC")
        return [self._file_row(r) for r in rows]  # type: ignore[misc]

    def file_in_use(self, file_id: int) -> bool:
        row = self._one(
            f"SELECT COUNT(*) AS n FROM jobs WHERE file_id = ? AND status IN ('queued', 'starting', 'printing')",
            (file_id,),
        )
        return bool(row and row["n"])

    def delete_file(self, file_id: int) -> None:
        self._write("DELETE FROM jobs WHERE file_id = ?", (file_id,))
        self._write("DELETE FROM files WHERE id = ?", (file_id,))

    # Jobs ---------------------------------------------------------------

    _JOB_SELECT = (
        "SELECT jobs.*, files.name AS file_name, files.meta AS file_meta, "
        "files.has_thumbnail AS has_thumbnail FROM jobs JOIN files ON files.id = jobs.file_id"
    )

    @staticmethod
    def _job_row(row: dict[str, Any]) -> dict[str, Any]:
        meta = json.loads(row.pop("file_meta") or "{}")
        return {**row, "meta": meta, "has_thumbnail": bool(row["has_thumbnail"])}

    def add_jobs(self, file_id: int, copies: int, target_printer_id: int | None) -> list[int]:
        top = self._one("SELECT COALESCE(MAX(position), 0) AS p FROM jobs")
        start = (top["p"] if top else 0) + 1
        now = time.time()
        return [
            self._write(
                "INSERT INTO jobs (file_id, position, target_printer_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                (file_id, start + i, target_printer_id, now),
            )
            for i in range(copies)
        ]

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        row = self._one(f"{self._JOB_SELECT} WHERE jobs.id = ?", (job_id,))
        return self._job_row(row) if row else None

    def queued_jobs(self) -> list[dict[str, Any]]:
        rows = self._all(f"{self._JOB_SELECT} WHERE status = 'queued' ORDER BY position, jobs.id")
        return [self._job_row(r) for r in rows]

    def active_jobs(self) -> list[dict[str, Any]]:
        rows = self._all(f"{self._JOB_SELECT} WHERE status IN {IN_PROGRESS} ORDER BY started_at")
        return [self._job_row(r) for r in rows]

    def history(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._all(
            f"{self._JOB_SELECT} WHERE status IN ('done', 'failed', 'cancelled') "
            "ORDER BY finished_at DESC LIMIT ?",
            (limit,),
        )
        return [self._job_row(r) for r in rows]

    def active_job_for(self, printer_id: int) -> dict[str, Any] | None:
        row = self._one(
            f"{self._JOB_SELECT} WHERE printer_id = ? AND status IN {IN_PROGRESS}", (printer_id,)
        )
        return self._job_row(row) if row else None

    def claim_job(self, job_id: int, printer_id: int, remote_name: str) -> None:
        self._write(
            "UPDATE jobs SET status = 'starting', printer_id = ?, remote_name = ?, started_at = ? "
            "WHERE id = ? AND status = 'queued'",
            (printer_id, remote_name, time.time(), job_id),
        )

    def recover_claimed_jobs(self) -> None:
        """After a restart: treat interrupted sends as started; tracking settles them."""
        self._write(
            "UPDATE jobs SET status = 'printing', started_at = COALESCE(started_at, ?) "
            "WHERE status = 'starting'",
            (time.time(),),
        )

    def mark_job_started(self, job_id: int, printer_id: int, remote_name: str) -> None:
        self._write(
            "UPDATE jobs SET status = 'printing', printer_id = ?, remote_name = ?, "
            "started_at = ?, attempts = attempts + 1, last_error = NULL WHERE id = ?",
            (printer_id, remote_name, time.time(), job_id),
        )

    def mark_job_failed_to_start(self, job_id: int, error: str) -> None:
        self._write(
            "UPDATE jobs SET status = 'queued', printer_id = NULL, attempts = attempts + 1, "
            "last_error = ? WHERE id = ?",
            (error[:500], job_id),
        )

    def finish_job(self, job_id: int, status: str, error: str | None = None) -> None:
        if status not in JOB_STATUSES:
            raise ValueError(f"unknown job status {status!r}")
        self._write(
            "UPDATE jobs SET status = ?, finished_at = ?, last_error = COALESCE(?, last_error) "
            "WHERE id = ?",
            (status, time.time(), error, job_id),
        )

    def requeue_job(self, job_id: int) -> None:
        self._write(
            "UPDATE jobs SET status = 'queued', printer_id = NULL, finished_at = NULL, "
            "started_at = NULL WHERE id = ?",
            (job_id,),
        )

    def set_job_target(self, job_id: int, printer_id: int | None) -> None:
        self._write("UPDATE jobs SET target_printer_id = ? WHERE id = ?", (printer_id, job_id))

    def move_job(self, job_id: int, before_job_id: int | None) -> None:
        """Put a queued job before another one, or at the end when None."""
        if before_job_id is None:
            top = self._one("SELECT COALESCE(MAX(position), 0) AS p FROM jobs")
            new_pos = (top["p"] if top else 0) + 1
        else:
            target = self._one("SELECT position FROM jobs WHERE id = ?", (before_job_id,))
            if target is None:
                raise KeyError(before_job_id)
            prev = self._one(
                "SELECT MAX(position) AS p FROM jobs WHERE status = 'queued' AND position < ? "
                "AND id != ?",
                (target["position"], job_id),
            )
            low = prev["p"] if prev and prev["p"] is not None else target["position"] - 1
            new_pos = (low + target["position"]) / 2
        self._write("UPDATE jobs SET position = ? WHERE id = ?", (new_pos, job_id))

    def delete_job(self, job_id: int) -> None:
        self._write("DELETE FROM jobs WHERE id = ?", (job_id,))

    def clear_history(self) -> None:
        self._write("DELETE FROM jobs WHERE status IN ('done', 'failed', 'cancelled')")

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
