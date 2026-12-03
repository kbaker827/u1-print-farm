"""Decide whether a queued job fits a printer."""

from __future__ import annotations

from typing import Any

from .status import PrinterStatus


def material_problems(tools: list[dict[str, Any]], status: PrinterStatus) -> list[str]:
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
    return problems


def job_fits(
    job: dict[str, Any], printer_id: int, status: PrinterStatus, match_materials: bool
) -> bool:
    target = job.get("target_printer_id")
    if target is not None and target != printer_id:
        return False
    if not match_materials:
        return True
    return not material_problems(job.get("meta", {}).get("tools", []), status)
