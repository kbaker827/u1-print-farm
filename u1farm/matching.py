"""Decide whether a queued job fits a printer."""

from __future__ import annotations

import math
from typing import Any

from .status import PrinterStatus

# How far apart (RGB distance, 0-441) two colours may be and still count as the same
COLOR_TOLERANCE = 80.0


def _rgb(color: str | None) -> tuple[int, int, int] | None:
    text = (color or "").strip().lstrip("#")
    if len(text) < 6:
        return None
    try:
        return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    except ValueError:
        return None


def colors_match(wanted: str | None, loaded: str | None) -> bool:
    """True when the colours are close, or when either one is unknown."""
    a, b = _rgb(wanted), _rgb(loaded)
    if a is None or b is None:
        return True
    return math.dist(a, b) <= COLOR_TOLERANCE


def material_problems(
    tools: list[dict[str, Any]], status: PrinterStatus, match_colors: bool = False
) -> list[str]:
    """Why the printer's loaded filament does not suit the job (empty when it does)."""
    if not status.has_filament_info:
        return []
    slots = {s.index: s for s in status.slots}
    problems = []
    for tool in tools:
        index = tool.get("index", 0)
        wanted = (tool.get("material") or "").strip()
        slot = slots.get(index)
        if slot is None or not slot.loaded:
            problems.append(f"T{index}: no filament loaded")
        elif wanted and (slot.material or "").upper() != wanted.upper():
            problems.append(f"T{index}: needs {wanted}, has {slot.material or 'unknown'}")
        elif match_colors and not colors_match(tool.get("color"), slot.color):
            problems.append(f"T{index}: needs colour {tool.get('color')}, has {slot.color}")
    return problems


def target_allows(job: dict[str, Any], printer: dict[str, Any]) -> bool:
    """The job is pinned to no printer, to this printer, or to a group this printer is in."""
    target = job.get("target_printer_id")
    if target is not None and target != printer["id"]:
        return False
    tag = job.get("target_tag")
    return not tag or tag in printer.get("tags", [])


def job_fits(
    job: dict[str, Any],
    printer: dict[str, Any],
    status: PrinterStatus,
    match_materials: bool,
    match_colors: bool = False,
) -> bool:
    if not target_allows(job, printer):
        return False
    if not match_materials:
        return True
    return not material_problems(job.get("meta", {}).get("tools", []), status, match_colors)
