"""Read slicer metadata and the thumbnail from a G-code file.

Snapmaker Orca, OrcaSlicer, PrusaSlicer and similar write their settings as
``; key = value`` comments, mostly at the end of the file, and the thumbnail
as base64 comment lines near the start. Only the head and tail are read.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from pathlib import Path

HEAD_BYTES = 1024 * 1024
TAIL_BYTES = 512 * 1024
MAX_TOOLHEADS = 4

_SETTING = re.compile(r"^;\s*([A-Za-z_][\w \[\]()]*?)\s*[=:]\s*(.*?)\s*$")
_THUMB_BEGIN = re.compile(r"^;\s*thumbnail(?:_PNG)?\s+begin\s+(\d+)x(\d+)", re.I)
_THUMB_END = re.compile(r"^;\s*thumbnail(?:_PNG)?\s+end", re.I)
_DURATION_PART = re.compile(r"(\d+)\s*([dhms])")
_TOOL_CHANGE = re.compile(r"^T([0-3])\b", re.M)


@dataclass(frozen=True)
class ToolUse:
    """What the job needs in one toolhead."""

    index: int
    material: str | None
    color: str | None
    grams: float | None


@dataclass(frozen=True)
class GcodeInfo:
    estimated_seconds: int | None = None
    tools: tuple[ToolUse, ...] = ()
    layer_height: float | None = None
    slicer: str | None = None
    thumbnail_png: bytes | None = field(default=None, repr=False)

    @property
    def materials(self) -> list[str]:
        return [t.material for t in self.tools if t.material]


def parse_duration(text: str) -> int | None:
    """``1d 2h 3m 4s`` → seconds. None when nothing parses."""
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    parts = _DURATION_PART.findall(text)
    if not parts:
        return None
    return sum(int(n) * units[u] for n, u in parts)


def _split_list(value: str) -> list[str]:
    return [v.strip() for v in re.split(r"[;,]", value)] if value else []


def _to_float(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _normalize_color(value: str) -> str | None:
    match = re.fullmatch(r"#?([0-9A-Fa-f]{6})(?:[0-9A-Fa-f]{2})?", value.strip())
    return f"#{match.group(1).upper()}" if match else None


def _read_settings(lines: list[str]) -> dict[str, str]:
    settings: dict[str, str] = {}
    for line in lines:
        if not line.startswith(";"):
            continue
        # Orca writes "; model printing time: 1h; total estimated time: 2h"
        for chunk in line.split("; "):
            match = _SETTING.match(chunk if chunk.startswith(";") else f"; {chunk}")
            if match:
                settings.setdefault(match.group(1).strip().lower(), match.group(2))
    return settings


def _read_thumbnail(lines: list[str]) -> bytes | None:
    best: tuple[int, bytes] | None = None
    collecting: list[str] | None = None
    size = 0
    for line in lines:
        begin = _THUMB_BEGIN.match(line)
        if begin:
            collecting, size = [], int(begin.group(1)) * int(begin.group(2))
            continue
        if collecting is None:
            continue
        if _THUMB_END.match(line):
            try:
                data = base64.b64decode("".join(collecting), validate=True)
            except (binascii.Error, ValueError):
                data = b""
            if data.startswith(b"\x89PNG") and (best is None or size > best[0]):
                best = (size, data)
            collecting = None
        else:
            collecting.append(line.lstrip("; ").strip())
    return best[1] if best else None


def _estimated_seconds(settings: dict[str, str]) -> int | None:
    for key in (
        "total estimated time",
        "estimated printing time (normal mode)",
        "estimated printing time",
        "model printing time",
    ):
        if key in settings and (seconds := parse_duration(settings[key])) is not None:
            return seconds
    return None


def _tools(settings: dict[str, str], body: str) -> tuple[ToolUse, ...]:
    materials = _split_list(settings.get("filament_type", ""))
    colors = _split_list(settings.get("filament_colour", "") or settings.get("filament_color", ""))
    grams = [_to_float(g) for g in _split_list(settings.get("filament used [g]", ""))]
    count = min(max(len(materials), len(grams)), MAX_TOOLHEADS)

    if grams and any(g for g in grams if g):
        used = [i for i in range(count) if i < len(grams) and grams[i]]
    else:
        changes = sorted({int(t) for t in _TOOL_CHANGE.findall(body)})
        used = [i for i in changes if i < count] or list(range(min(count, 1)))

    def pick(values: list, i: int):
        return values[i] if i < len(values) else None

    return tuple(
        ToolUse(
            index=i,
            material=(pick(materials, i) or None),
            color=_normalize_color(pick(colors, i) or ""),
            grams=pick(grams, i),
        )
        for i in used
    )


def parse_text(head: str, tail: str = "") -> GcodeInfo:
    head_lines = head.splitlines()
    lines = head_lines + tail.splitlines()
    settings = _read_settings(lines)
    slicer = None
    first = head_lines[0] if head_lines else ""
    if "generated by" in first.lower():
        slicer = first.split("generated by", 1)[1].strip(" ;") or None
    return GcodeInfo(
        estimated_seconds=_estimated_seconds(settings),
        tools=_tools(settings, head + tail),
        layer_height=_to_float(settings.get("layer_height", "")),
        slicer=slicer,
        thumbnail_png=_read_thumbnail(head_lines),
    )


def parse_file(path: Path) -> GcodeInfo:
    size = path.stat().st_size
    with path.open("rb") as fh:
        head = fh.read(HEAD_BYTES)
        tail = b""
        if size > HEAD_BYTES:
            fh.seek(max(HEAD_BYTES, size - TAIL_BYTES))
            tail = fh.read()
    return parse_text(head.decode("utf-8", "replace"), tail.decode("utf-8", "replace"))
