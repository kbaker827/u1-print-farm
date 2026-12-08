"""Farm statistics and Prometheus metrics."""

from __future__ import annotations

import time
from collections import defaultdict
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from . import __version__
from .status import farm_state

if TYPE_CHECKING:
    from .farm import Farm

DAY = 86400
FARM_STATES = ("printing", "paused", "needs_clear", "ready", "error", "offline", "disabled")


def _summary(rows: list[dict[str, Any]], window: float) -> dict[str, Any]:
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in ("done", "failed", "cancelled")}
    ended = sum(counts.values())
    seconds = sum(
        r["finished_at"] - r["started_at"] for r in rows if r["started_at"] and r["finished_at"]
    )
    return {
        **counts,
        "jobs": ended,
        "success_rate": round(counts["done"] / ended, 3) if ended else None,
        "print_seconds": int(seconds),
        "utilisation": round(min(1.0, seconds / window), 3) if window else None,
        "filament_grams": round(sum(r["filament_grams"] or 0 for r in rows), 1),
    }


def farm_stats(farm: Farm, days: int, now: float | None = None) -> dict[str, Any]:
    """Jobs, success rate, printing time and filament per printer over the last days."""
    now = time.time() if now is None else now
    window = days * DAY
    rows = farm.db.ended_jobs_since(now - window)
    by_printer: dict[int | None, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_printer[row["printer_id"]].append(row)
    printers = [
        {"printer_id": p["id"], "name": p["name"], **_summary(by_printer.get(p["id"], []), window)}
        for p in farm.db.list_printers()
    ]
    # Counted in calendar days, not 24 hour steps: a daylight saving day is 23
    # or 25 hours long, and stepping by 24 hours could skip or repeat a date
    today = datetime.fromtimestamp(now).date()
    daily: dict[str, dict[str, int]] = {
        (today - timedelta(days=offset)).isoformat(): {"done": 0, "failed": 0, "cancelled": 0}
        for offset in range(days - 1, -1, -1)
    }
    for row in rows:
        day = datetime.fromtimestamp(row["finished_at"]).strftime("%Y-%m-%d")
        if day in daily:
            daily[day][row["status"]] += 1
    return {
        "days": days,
        "totals": _summary(rows, window * max(1, len(printers))),
        "printers": printers,
        "daily": [{"date": d, **c} for d, c in daily.items()],
    }


def _label(value: Any) -> str:
    text = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{text}"'


def prometheus(farm: Farm) -> str:
    """Current farm state in the Prometheus text format."""
    lines: list[str] = []

    def metric(name: str, kind: str, help_text: str, samples: list[tuple[dict, float]]) -> None:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} {kind}")
        for labels, value in samples:
            text = ",".join(f"{k}={_label(v)}" for k, v in labels.items())
            lines.append(f"{name}{{{text}}} {value}" if text else f"{name} {value}")

    printers = farm.db.list_printers()
    up, states, progress, bed, nozzle = [], [], [], [], []
    for p in printers:
        status = farm.status(p["id"])
        name = {"printer": p["name"], "printer_id": p["id"]}
        state = farm_state(status, bool(p["bed_clear"])) if p["enabled"] else "disabled"
        up.append((name, int(status.online)))
        states.extend(({**name, "state": s}, int(s == state)) for s in FARM_STATES)
        progress.append((name, round(status.progress, 4)))
        if status.bed.temperature is not None:
            bed.append((name, status.bed.temperature))
        nozzle.extend(({**name, "tool": f"T{i}"}, n.temperature)
                      for i, n in enumerate(status.nozzles) if n.temperature is not None)

    counts = farm.db.job_counts()
    metric("u1farm_info", "gauge", "U1 Farm version.", [({"version": __version__}, 1)])
    metric("u1farm_printer_up", "gauge", "1 when the printer answers.", up)
    metric("u1farm_printer_state", "gauge", "The printer's farm state (1 for the current one).",
           states)
    metric("u1farm_printer_progress_ratio", "gauge", "Progress of the current print.", progress)
    metric("u1farm_printer_bed_celsius", "gauge", "Bed temperature.", bed)
    metric("u1farm_printer_nozzle_celsius", "gauge", "Nozzle temperature per toolhead.", nozzle)
    metric("u1farm_jobs", "gauge", "Jobs in the farm by status.",
           [({"status": s}, n) for s, n in counts.items()])
    metric("u1farm_filament_used_grams", "gauge", "Filament used by recorded farm jobs.",
           [({}, round(farm.db.filament_total(), 2))])
    return "\n".join(lines) + "\n"


def summary(farm: Farm) -> dict[str, Any]:
    """A small state summary for Home Assistant REST sensors and similar."""
    counts: dict[str, int] = dict.fromkeys(FARM_STATES, 0)
    for p in farm.db.list_printers():
        state = farm_state(farm.status(p["id"]), bool(p["bed_clear"])) if p["enabled"] else "disabled"
        counts[state] += 1
    queue = farm.db.queued_jobs()
    return {**counts, "queued": len(queue), "held": sum(1 for j in queue if j["held"]),
            "printers": sum(counts.values())}
