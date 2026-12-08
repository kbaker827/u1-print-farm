"""Quiet hours: a daily time window in which the farm starts no job on its own.

Times are "HH:MM" on the farm computer's clock. A window may run past
midnight (22:00 to 07:00). An empty start or end, or start equal to end,
turns quiet hours off. "Dispatch now" still works: a person is there.
"""

from __future__ import annotations

import re
from datetime import datetime

_CLOCK = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_clock(text: str) -> int | None:
    """``"7:05"`` → minutes after midnight; None for an empty or malformed time."""
    match = _CLOCK.match(text.strip()) if text else None
    return int(match.group(1)) * 60 + int(match.group(2)) if match else None


def normalize_clock(text: str) -> str:
    """``"7:05"`` → ``"07:05"``; ``""`` stays empty. Raises ValueError for anything else."""
    if not text.strip():
        return ""
    minutes = parse_clock(text)
    if minutes is None:
        raise ValueError("enter a time such as 22:00")
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def local_now() -> datetime:
    return datetime.now()


def is_quiet(start: str, end: str, now: datetime | None = None) -> bool:
    begin, finish = parse_clock(start), parse_clock(end)
    if begin is None or finish is None or begin == finish:
        return False
    now = now or local_now()
    minute = now.hour * 60 + now.minute
    if begin < finish:
        return begin <= minute < finish
    return minute >= begin or minute < finish  # runs past midnight


def quiet_until(start: str, end: str, now: datetime | None = None) -> str | None:
    """When the current quiet hours end, or None when it is not quiet now."""
    return normalize_clock(end) if is_quiet(start, end, now) else None


def quiet_state(settings: dict) -> dict:
    now = local_now()
    start, end = settings.get("quiet_start", ""), settings.get("quiet_end", "")
    return {
        "active": is_quiet(start, end, now),
        "until": quiet_until(start, end, now),
        # The times are on this clock: a Docker container without TZ runs on UTC
        "clock": f"{now.hour:02d}:{now.minute:02d}",
    }
