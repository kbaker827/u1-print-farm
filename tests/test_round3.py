"""Regression tests for the third bug check (0.4.x), and its new features."""

from datetime import datetime
from email.utils import formatdate
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.conftest import SimFleet
from tests.test_farm import add_job, ready_printer, tick
from u1farm import moonraker, schedule
from u1farm.api import create_app
from u1farm.db import Database
from u1farm.farm import Farm
from u1farm.moonraker import MoonrakerClient, PrinterError
from u1farm.notify import build_request

FULL_JPEG = b"\xff\xd8" + b"\x00" * 64 + b"\xff\xd9"
TORN_JPEG = b"\xff\xd8" + b"\x00" * 32


@pytest.fixture
def app_client(tmp_path: Path, fleet: SimFleet):
    fleet.add("u1-a", speed=1e6)
    app = create_app(tmp_path / "data", client_factory=fleet.factory, run_farm=False)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        yield app, client


# The stock-firmware camera can serve a half-written frame -------------------


def camera(frames: list[bytes]) -> tuple[MoonrakerClient, list[int]]:
    """A printer with no /webcam, whose monitor.jpg serves the given frames in turn."""
    served = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == moonraker.SNAPSHOT_PATH:
            return httpx.Response(404)
        if request.method == "HEAD":
            return httpx.Response(200, headers={"last-modified": formatdate(usegmt=True)})
        frame = frames[min(served[0], len(frames) - 1)]
        served[0] += 1
        return httpx.Response(200, content=frame, headers={"content-type": "image/jpeg"})

    return MoonrakerClient("u1", transport=httpx.MockTransport(handler)), served


@pytest.fixture(autouse=True)
def fast_frame_retry(monkeypatch):
    monkeypatch.setattr(moonraker, "FRAME_RETRY_DELAY", 0)


async def test_half_written_camera_frame_is_read_again():
    client, served = camera([TORN_JPEG, FULL_JPEG])
    assert await client.snapshot() == FULL_JPEG
    assert served[0] == 2
    await client.close()


async def test_camera_gives_up_after_repeated_half_frames():
    client, served = camera([TORN_JPEG])
    with pytest.raises(PrinterError, match="incomplete"):
        await client.snapshot()
    assert served[0] == moonraker.FRAME_ATTEMPTS
    await client.close()


def test_whole_jpeg_check():
    assert moonraker.is_whole_jpeg(FULL_JPEG)
    assert not moonraker.is_whole_jpeg(TORN_JPEG)
    assert not moonraker.is_whole_jpeg(b"")
    assert moonraker.is_whole_jpeg(FULL_JPEG + b"\x00\x00")  # padding after the end marker


# Quiet hours: no automatic starts in a time window --------------------------


@pytest.mark.parametrize(("start", "end", "clock", "quiet"), [
    ("22:00", "07:00", "23:30", True),
    ("22:00", "07:00", "06:59", True),
    ("22:00", "07:00", "07:00", False),
    ("22:00", "07:00", "12:00", False),
    ("12:00", "13:30", "12:45", True),
    ("12:00", "13:30", "13:30", False),
    ("", "07:00", "03:00", False),
    ("08:00", "08:00", "08:00", False),
])
def test_quiet_hours_window(start, end, clock, quiet):
    hour, minute = map(int, clock.split(":"))
    assert schedule.is_quiet(start, end, datetime(2026, 12, 8, hour, minute)) is quiet


def test_quiet_hours_end_time():
    assert schedule.quiet_until("22:00", "07:00", datetime(2026, 12, 8, 23, 0)) == "07:00"
    assert schedule.quiet_until("22:00", "07:00", datetime(2026, 12, 8, 9, 0)) is None


def quiet_now(db: Database, monkeypatch, quiet: bool) -> None:
    db.update_settings({"quiet_start": "22:00", "quiet_end": "07:00"})
    hour = 23 if quiet else 12
    monkeypatch.setattr(schedule, "local_now", lambda: datetime(2026, 12, 8, hour, 0))


async def test_no_automatic_start_in_quiet_hours(farm: Farm, fleet: SimFleet, db: Database,
                                                 monkeypatch):
    ready_printer(farm, fleet)
    job_id = add_job(farm)
    quiet_now(db, monkeypatch, quiet=True)
    await tick(farm)
    assert db.get_job(job_id)["status"] == "queued"
    quiet_now(db, monkeypatch, quiet=False)
    await tick(farm)
    assert db.get_job(job_id)["status"] in ("starting", "printing")


async def test_dispatch_now_works_in_quiet_hours(farm: Farm, fleet: SimFleet, db: Database,
                                               monkeypatch):
    ready_printer(farm, fleet)
    job_id = add_job(farm)
    quiet_now(db, monkeypatch, quiet=True)
    await tick(farm)
    assert db.get_job(job_id)["status"] == "queued"
    await farm.dispatch()  # what "Dispatch now" calls: a person is there
    await farm.wait_for_background()
    assert db.get_job(job_id)["status"] in ("starting", "printing")


def test_state_reports_quiet_hours(app_client, monkeypatch):
    app, client = app_client
    quiet_now(app.state.farm.db, monkeypatch, quiet=True)
    body = client.get("/api/state").json()
    assert body["quiet"] | {"clock": None} == {"active": True, "until": "07:00", "clock": None}
    quiet_now(app.state.farm.db, monkeypatch, quiet=False)
    assert client.get("/api/state").json()["quiet"]["active"] is False


@pytest.mark.parametrize("value", ["25:00", "7", "07:60", "ab:cd"])
def test_quiet_hours_must_be_a_clock_time(app_client, value):
    _, client = app_client
    resp = client.patch("/api/settings", json={"quiet_start": value})
    assert resp.status_code == 422


def test_quiet_hours_can_be_set_and_turned_off(app_client):
    _, client = app_client
    saved = client.patch("/api/settings", json={"quiet_start": "7:05", "quiet_end": "08:00"}).json()
    assert (saved["quiet_start"], saved["quiet_end"]) == ("07:05", "08:00")
    saved = client.patch("/api/settings", json={"quiet_start": "", "quiet_end": ""}).json()
    assert (saved["quiet_start"], saved["quiet_end"]) == ("", "")


# ntfy tags for the newer events ---------------------------------------------


@pytest.mark.parametrize(("kind", "tag"), [("dispatched", "arrow_forward"),
                                           ("maintenance_due", "wrench")])
def test_ntfy_tags_for_newer_events(kind, tag):
    request = build_request({"type": "ntfy", "url": "https://ntfy.sh/x"},
                            {"kind": kind, "message": "m"})
    assert request["headers"]["Tags"] == tag


# Review follow-ups ------------------------------------------------------------


def test_jpeg_end_may_be_followed_by_a_longer_tail():
    assert moonraker.is_whole_jpeg(FULL_JPEG + b"\x00" * 500)


async def test_dropped_camera_read_is_tried_again():
    calls = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == moonraker.SNAPSHOT_PATH:
            return httpx.Response(404)
        if request.method == "HEAD":
            return httpx.Response(200, headers={"last-modified": formatdate(usegmt=True)})
        calls[0] += 1
        if calls[0] == 1:
            raise httpx.ReadError("connection dropped")
        return httpx.Response(200, content=FULL_JPEG)

    client = MoonrakerClient("u1", transport=httpx.MockTransport(handler))
    assert await client.snapshot() == FULL_JPEG
    await client.close()


async def test_refused_camera_read_is_not_retried():
    calls = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == moonraker.SNAPSHOT_PATH:
            return httpx.Response(404)
        if request.method == "HEAD":
            return httpx.Response(200, headers={"last-modified": formatdate(usegmt=True)})
        calls[0] += 1
        return httpx.Response(403)

    client = MoonrakerClient("u1", transport=httpx.MockTransport(handler))
    with pytest.raises(PrinterError, match="403"):
        await client.snapshot()
    assert calls[0] == 1
    await client.close()


def test_only_one_quiet_time_means_no_quiet_hours(app_client, monkeypatch):
    _, client = app_client
    client.patch("/api/settings", json={"quiet_start": "00:00", "quiet_end": ""})
    monkeypatch.setattr(schedule, "local_now", lambda: datetime(2026, 12, 8, 3, 0))
    assert client.get("/api/state").json()["quiet"]["active"] is False


def test_state_reports_the_farm_clock(app_client, monkeypatch):
    _, client = app_client
    monkeypatch.setattr(schedule, "local_now", lambda: datetime(2026, 12, 8, 9, 5))
    assert client.get("/api/state").json()["quiet"]["clock"] == "09:05"


def test_dockerfile_commands_are_well_formed():
    """A literal backslash-n broke the 0.5.0 image build: apt-get looked for a package "n"."""
    dockerfile = (Path(__file__).parent.parent / "Dockerfile").read_text(encoding="utf-8")
    assert "\\n" not in dockerfile
    lines = dockerfile.splitlines()
    for line, following in zip(lines, [*lines[1:], ""], strict=True):
        if line.rstrip().endswith("\\"):  # a continued command goes on, indented
            assert following.startswith("    "), following
