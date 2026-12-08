"""Turn a Moonraker ``/printer/objects/query`` reply into a printer snapshot."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

TOOLHEADS = 4
EXTRUDER_KEYS = tuple("extruder" if i == 0 else f"extruder{i}" for i in range(TOOLHEADS))
QUERY_OBJECTS = (
    "webhooks",
    "print_stats",
    "virtual_sdcard",
    "display_status",
    "heater_bed",
    "print_task_config",
    *EXTRUDER_KEYS,
)

ACTIVE_STATES = frozenset({"printing", "paused"})
FINISHED_STATES = frozenset({"complete", "cancelled", "error"})


@dataclass(frozen=True)
class Heater:
    temperature: float | None = None
    target: float | None = None


@dataclass(frozen=True)
class FilamentSlot:
    index: int
    material: str | None = None
    color: str | None = None
    loaded: bool = False


@dataclass(frozen=True)
class PrinterStatus:
    online: bool = False
    klippy_state: str | None = None
    print_state: str | None = None
    filename: str | None = None
    progress: float = 0.0
    print_seconds: float = 0.0
    current_layer: int | None = None
    total_layers: int | None = None
    message: str | None = None
    bed: Heater = Heater()
    nozzles: tuple[Heater, ...] = ()
    slots: tuple[FilamentSlot, ...] = ()
    error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def has_filament_info(self) -> bool:
        return any(s.material or s.loaded for s in self.slots)

    @property
    def eta_seconds(self) -> int | None:
        if self.print_state != "printing" or self.progress <= 0.01:
            return None
        return int(self.print_seconds / self.progress - self.print_seconds)


OFFLINE = PrinterStatus()


def _num(value: Any) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    return float(value) if math.isfinite(value) else None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _heater(obj: Any) -> Heater:
    if not isinstance(obj, dict):
        return Heater()
    return Heater(_num(obj.get("temperature")), _num(obj.get("target")))


def _known(value: Any) -> str | None:
    # Snapmaker writes the literal "NONE" for unknown values
    if not isinstance(value, str) or not value.strip() or value.strip().upper() == "NONE":
        return None
    return value.strip()


def _color(value: Any) -> str | None:
    text = str(value or "").strip().lstrip("#")
    return f"#{text[:6].upper()}" if re.fullmatch(r"[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?", text) else None


def _slots(config: Any) -> tuple[FilamentSlot, ...]:
    if not isinstance(config, dict):
        return ()

    def item(name: str, i: int) -> Any:
        values = config.get(name)
        return values[i] if isinstance(values, list) and i < len(values) else None

    return tuple(
        FilamentSlot(
            index=i,
            material=_known(item("filament_type", i)),
            color=_color(item("filament_color_rgba", i)),
            loaded=bool(item("filament_exist", i)),
        )
        for i in range(TOOLHEADS)
    )


def parse_status(status: Any) -> PrinterStatus:
    """Parse a status reply; malformed parts are treated as unknown, never raised."""
    status = _dict(status)
    webhooks = _dict(status.get("webhooks"))
    stats = _dict(status.get("print_stats"))
    info = _dict(stats.get("info"))
    display = _dict(status.get("display_status"))
    sdcard = _dict(status.get("virtual_sdcard"))
    progress = _num(display.get("progress")) or _num(sdcard.get("progress")) or 0.0

    def layer(key: str) -> int | None:
        value = _num(info.get(key))
        return int(value) if value is not None else None

    return PrinterStatus(
        online=True,
        klippy_state=_text(webhooks.get("state")),
        print_state=_text(stats.get("state")),
        filename=_text(stats.get("filename")),
        progress=max(0.0, min(1.0, progress)),
        print_seconds=_num(stats.get("print_duration")) or 0.0,
        current_layer=layer("current_layer"),
        total_layers=layer("total_layer"),
        message=_text(display.get("message")) or _text(stats.get("message")),
        bed=_heater(status.get("heater_bed")),
        nozzles=tuple(_heater(status.get(k)) for k in EXTRUDER_KEYS if k in status),
        slots=_slots(status.get("print_task_config")),
    )


def farm_state(status: PrinterStatus, bed_clear: bool) -> str:
    """The farm's view of a printer; see docs/DESIGN.md."""
    if not status.online:
        return "offline"
    if status.klippy_state in ("shutdown", "error"):
        return "error"
    if status.print_state == "printing":
        return "printing"
    if status.print_state == "paused":
        return "paused"
    if status.klippy_state not in (None, "ready"):
        return "offline"
    return "ready" if bed_clear else "needs_clear"


def shown_state(status: PrinterStatus, bed_clear: bool, enabled: bool) -> str:
    """The state to show for a printer. A disabled printer is shown as such only
    when idle: while it still prints (or has failed) its real state, and with
    it the controls to pause, cancel or stop it, must stay visible."""
    state = farm_state(status, bed_clear)
    if enabled or state in ("printing", "paused", "error"):
        return state
    return "disabled"


def status_to_dict(status: PrinterStatus) -> dict[str, Any]:
    return {
        "online": status.online,
        "klippy_state": status.klippy_state,
        "print_state": status.print_state,
        "filename": status.filename,
        "progress": round(status.progress, 4),
        "print_seconds": int(status.print_seconds),
        "eta_seconds": status.eta_seconds,
        "current_layer": status.current_layer,
        "total_layers": status.total_layers,
        "message": status.message,
        "bed": {"temperature": status.bed.temperature, "target": status.bed.target},
        "nozzles": [{"temperature": n.temperature, "target": n.target} for n in status.nozzles],
        "slots": [
            {"index": s.index, "material": s.material, "color": s.color, "loaded": s.loaded}
            for s in status.slots
        ],
        "error": status.error,
    }
