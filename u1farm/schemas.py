"""Request bodies for the HTTP API, with their validation."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from .db import NOTIFY_EVENTS
from .schedule import normalize_clock

_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_TAG = re.compile(r"[\w .-]{1,24}")
MAX_TAGS = 8
MAX_NOTIFY_TARGETS = 10
TOOLHEAD_KEYS = ("0", "1", "2", "3")


def valid_host(value: str) -> bool:
    """An IP address or a DNS host name (checked label by label, no backtracking)."""
    try:
        ipaddress.ip_address(value.strip("[]"))
        return True
    except ValueError:
        pass
    labels = value.removesuffix(".").split(".")
    return len(value) <= 253 and all(_LABEL.fullmatch(label) for label in labels)


def _name(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        raise ValueError("enter a name")
    return value


def _host(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not valid_host(value):
        raise ValueError("enter a host name or IP address, without http:// or a path")
    return value.strip("[]")


def _tags(value: list[str] | None) -> list[str] | None:
    if value is None:
        return None
    tags: list[str] = []
    for tag in value:
        tag = tag.strip()
        if not tag:
            continue
        if not _TAG.fullmatch(tag):
            raise ValueError("group names use letters, digits, spaces, . _ - (up to 24)")
        if tag not in tags:
            tags.append(tag)
    if len(tags) > MAX_TAGS:
        raise ValueError(f"at most {MAX_TAGS} groups per printer")
    return tags


def _group(value: str | None) -> str | None:
    """A job's target group: blank means none; otherwise named like a printer's group."""
    if value is None or not value.strip():
        return None
    tags = _tags([value])
    return tags[0] if tags else None


def _http_url(value: str) -> str:
    value = value.strip()
    if value and not re.fullmatch(r"https?://[^\s/?#]+[^\s]*", value):
        raise ValueError("enter an http:// or https:// address")
    if value:
        try:
            parts = urlsplit(value)
            parts.port  # noqa: B018 - raises ValueError for a bad port
        except ValueError as err:
            raise ValueError("that address is not valid") from err
        if not parts.hostname:
            raise ValueError("that address has no host name")
    return value.rstrip("/")


class PrinterIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=80, ge=1, le=65535)
    api_key: str | None = Field(default=None, max_length=200)
    tags: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str | None:
        return _name(value)

    @field_validator("host")
    @classmethod
    def _check_host(cls, value: str) -> str | None:
        return _host(value)

    @field_validator("tags")
    @classmethod
    def _check_tags(cls, value: list[str]) -> list[str] | None:
        return _tags(value)


class PrinterPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    host: str | None = Field(default=None, min_length=1, max_length=253)
    port: int | None = Field(default=None, ge=1, le=65535)
    api_key: str | None = Field(default=None, max_length=200)
    enabled: bool | None = None
    tags: list[str] | None = Field(default=None, max_length=20)
    # Toolhead index ("0"-"3") → Spoolman spool id; null clears the toolhead
    spools: dict[str, int | None] | None = None
    # Print hours between services; 0 turns the reminder off
    maintenance_hours: float | None = Field(default=None, ge=0, le=100_000)

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str | None) -> str | None:
        return _name(value)

    @field_validator("host")
    @classmethod
    def _check_host(cls, value: str | None) -> str | None:
        return _host(value)

    @field_validator("tags")
    @classmethod
    def _check_tags(cls, value: list[str] | None) -> list[str] | None:
        return _tags(value)

    @field_validator("spools")
    @classmethod
    def _spools(cls, value: dict[str, int | None] | None) -> dict[str, int] | None:
        if value is None:
            return None
        if any(k not in TOOLHEAD_KEYS for k in value):
            raise ValueError("spools are keyed by toolhead 0-3")
        if any(v is not None and v < 1 for v in value.values()):
            raise ValueError("a spool id is a positive number")
        return {k: v for k, v in value.items() if v is not None}


class BedClearIn(BaseModel):
    clear: bool


class BulkBedClearIn(BaseModel):
    # None: every printer that is waiting for its bed to be cleared
    printer_ids: list[int] | None = Field(default=None, max_length=500)


class JobIn(BaseModel):
    file_id: int
    copies: int = Field(default=1, ge=1, le=100)
    target_printer_id: int | None = None
    target_tag: str | None = Field(default=None, max_length=24)
    priority: int = Field(default=0, ge=-1, le=1)

    @field_validator("target_tag")
    @classmethod
    def _check_tag(cls, value: str | None) -> str | None:
        return _group(value)


class JobPatch(BaseModel):
    target_printer_id: int | None = None
    target_tag: str | None = Field(default=None, max_length=24)
    set_target: bool = False
    before_job_id: int | None = None
    move: bool = False
    priority: int | None = Field(default=None, ge=-1, le=1)
    # A held job stays queued but is not sent to a printer
    held: bool | None = None

    @field_validator("target_tag")
    @classmethod
    def _check_tag(cls, value: str | None) -> str | None:
        return _group(value)


class QueueHoldIn(BaseModel):
    held: bool


class NotifyTarget(BaseModel):
    type: Literal["webhook", "ntfy", "discord"]
    url: str = Field(min_length=8, max_length=500)

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        value = _http_url(value)
        if not value:
            raise ValueError("enter the address to send to")
        return value


class SettingsIn(BaseModel):
    auto_dispatch: bool | None = None
    match_materials: bool | None = None
    match_colors: bool | None = None
    notifications: list[NotifyTarget] | None = Field(default=None, max_length=MAX_NOTIFY_TARGETS)
    notify_events: list[Literal[NOTIFY_EVENTS]] | None = None  # type: ignore[valid-type]
    spoolman_url: str | None = Field(default=None, max_length=300)
    quiet_start: str | None = Field(default=None, max_length=5)
    quiet_end: str | None = Field(default=None, max_length=5)

    @field_validator("spoolman_url")
    @classmethod
    def _check_spoolman(cls, value: str | None) -> str | None:
        return None if value is None else _http_url(value)

    @field_validator("quiet_start", "quiet_end")
    @classmethod
    def _check_clock(cls, value: str | None) -> str | None:
        return None if value is None else normalize_clock(value)


class NotifyTestIn(BaseModel):
    notifications: list[NotifyTarget] = Field(min_length=1, max_length=MAX_NOTIFY_TARGETS)


class DiscoverIn(BaseModel):
    network: str | None = Field(default=None, max_length=43)
