"""Regression tests for the bugs found in the 0.1.0 review."""

import time
from email.utils import formatdate
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.conftest import SimFleet, make_gcode
from tests.test_farm import add_job, ready_printer, tick
from u1farm.__main__ import dashboard_url
from u1farm.api import create_app
from u1farm.db import Database
from u1farm.farm import Farm
from u1farm.moonraker import MoonrakerClient, PrinterError
from u1farm.status import parse_status


def patch_client(fleet: SimFleet, farm: Farm, **methods):
    """Make the farm's clients use replacement methods (name → async function)."""
    real_factory = fleet.factory

    def factory(p: dict) -> MoonrakerClient:
        client = real_factory(p)
        for name, make in methods.items():
            setattr(client, name, make(client, getattr(client, name)))
        return client

    farm._client_factory = factory


# Deleting a printer ------------------------------------------------------

def test_deleting_a_polled_printer_works(tmp_path: Path, fleet: SimFleet):
    fleet.add("u1-a")
    app = create_app(tmp_path / "data", client_factory=fleet.factory, run_farm=False)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        pid = client.post("/api/printers", json={"name": "A", "host": "u1-a"}).json()["id"]
        assert client.post(f"/api/printers/{pid}/pause").status_code == 200  # client cached
        assert client.delete(f"/api/printers/{pid}").status_code == 204
        assert client.get("/api/state").json()["printers"] == []
        assert app.state.farm._retired  # closed on the next tick, not mid-request


def test_deleting_a_printer_cancels_jobs_pinned_to_it(db: Database):
    printer = db.add_printer("U1", "h", 80, None)
    fid = db.add_file("a.gcode", "a.stored", 1, {}, False)["id"]
    pinned, free = db.add_jobs(fid, 1, printer["id"])[0], db.add_jobs(fid, 1, None)[0]
    db.delete_printer(printer["id"])
    assert db.get_job(pinned)["status"] == "cancelled"
    assert db.get_job(free)["status"] == "queued"


# Sends that go wrong ------------------------------------------------------

async def test_unexpected_upload_error_requeues_the_job(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)

    def broken_upload(client, real):
        async def upload(*_):
            raise RuntimeError("client has been closed")
        return upload

    patch_client(fleet, farm, upload=broken_upload)
    job_id = add_job(farm)
    await tick(farm)
    job = db.get_job(job_id)
    assert job["status"] == "queued" and "closed" in job["last_error"]
    assert db.get_printer(printer["id"])["bed_clear"] == 1  # nothing reached the printer


async def test_unanswered_start_is_watched_not_requeued(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)

    def silent_start(client, real):
        async def start(name):
            raise PrinterError("u1-a: ReadTimeout", ambiguous=True)
        return start

    patch_client(fleet, farm, start_print=silent_start)
    job_id = add_job(farm)
    await tick(farm)
    job = db.get_job(job_id)
    assert job["status"] == "printing"  # tracking settles it; never printed twice
    assert db.get_printer(printer["id"])["bed_clear"] == 0
    assert farm.events[0]["kind"] == "dispatch_unconfirmed"


async def test_refused_start_while_printer_busy_keeps_bed_unconfirmed(
    farm: Farm, fleet: SimFleet, db: Database
):
    printer = ready_printer(farm, fleet)
    sim = fleet.printers["u1-a"]

    def busy_start(client, real):
        async def start(name):
            sim.state, sim.filename, sim.duration = "printing", "someone_else.gcode", 1e9
            raise PrinterError("u1-a: HTTP 400: busy", 400)
        return start

    patch_client(fleet, farm, start_print=busy_start)
    job_id = add_job(farm)
    await tick(farm)
    assert db.get_job(job_id)["status"] == "queued"
    assert db.get_printer(printer["id"])["bed_clear"] == 0


async def test_stuck_claim_goes_back_to_the_queue(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)
    job_id = add_job(farm)
    db.claim_job(job_id, printer["id"], "u1farm_1-1_x.gcode")  # its send task died
    db.update_settings({"auto_dispatch": False})
    await tick(farm)
    assert db.get_job(job_id)["status"] == "queued"


async def test_job_deleted_while_dispatching_is_not_sent(farm: Farm, fleet: SimFleet, db: Database):
    ready_printer(farm, fleet)
    first, second = add_job(farm), add_job(farm)
    real_claim = db.claim_job

    def claim(job_id, printer_id, remote):
        if job_id == first:
            db.delete_job(first)  # the user removed it a moment before
        return real_claim(job_id, printer_id, remote)

    db.claim_job = claim
    await tick(farm)
    assert db.get_job(first) is None
    assert db.get_job(second)["status"] == "printing"
    assert len(fleet.printers["u1-a"].files) == 1


async def test_each_attempt_has_its_own_file_name(farm: Farm, fleet: SimFleet, db: Database):
    ready_printer(farm, fleet)
    job_id = add_job(farm)
    await tick(farm)
    first = db.get_job(job_id)["remote_name"]
    await farm.client(db.list_printers()[0]).cancel()
    await tick(farm)
    db.requeue_job(job_id)
    db.set_bed_clear(db.list_printers()[0]["id"], True)
    await tick(farm)
    second = db.get_job(job_id)["remote_name"]
    assert first != second and db.get_job(job_id)["status"] == "printing"


# Polling ------------------------------------------------------------------

def test_malformed_status_parts_are_ignored():
    status = parse_status({"print_stats": "bad", "webhooks": [], "display_status": {
        "progress": float("nan")}, "heater_bed": {"temperature": float("inf")}})
    assert status.online and status.print_state is None and status.progress == 0.0
    assert status.bed.temperature is None
    assert parse_status({"print_stats": {"info": {"current_layer": float("nan")}}}).current_layer is None
    assert parse_status(["not", "a", "dict"]).online


async def test_one_broken_printer_does_not_stop_dispatch(farm: Farm, fleet: SimFleet, db: Database):
    ready_printer(farm, fleet, "u1-a")
    good = ready_printer(farm, fleet, "u1-b")
    real_factory = fleet.factory

    def factory(p: dict) -> MoonrakerClient:
        client = real_factory(p)
        if p["host"] == "u1-a":
            async def explode():
                raise RuntimeError("bad reply")
            client.query_status = explode
        return client

    farm._client_factory = factory
    job_id = add_job(farm)
    await tick(farm)
    assert db.get_job(job_id)["printer_id"] == good["id"]
    assert "unexpected" in farm.status(db.list_printers()[0]["id"]).error


async def test_printer_going_offline_and_into_error_is_logged(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)
    await tick(farm)
    fleet.printers["u1-a"].klippy = "shutdown"
    await tick(farm)
    assert farm.events[0]["kind"] == "printer_error"
    del fleet.printers["u1-a"]
    farm._clients.clear()
    fleet.add("u1-b")
    db.update_printer(printer["id"], {"host": "gone"})
    await tick(farm)
    assert not any(e["kind"] == "printer_offline" for e in farm.events)  # error → offline is quiet
    db.update_printer(printer["id"], {"host": "u1-b"})
    await tick(farm)
    db.update_printer(printer["id"], {"host": "gone"})
    await tick(farm)
    assert farm.events[0]["kind"] == "printer_offline"


async def test_print_missed_while_unseen_clears_the_bed(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)
    db.set_last_seen(printer["id"], time.time() - 3600)
    fleet.printers["u1-a"].history.insert(0, {"filename": "x.gcode", "start_time": time.time() - 600})
    await tick(farm)
    assert db.get_printer(printer["id"])["bed_clear"] == 0
    assert "not watching" in farm.events[0]["message"]


async def test_no_print_while_unseen_keeps_the_bed(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)
    db.set_last_seen(printer["id"], time.time() - 3600)
    fleet.printers["u1-a"].history.insert(0, {"filename": "x.gcode", "start_time": time.time() - 7200})
    db.update_settings({"auto_dispatch": False})
    await tick(farm)
    assert db.get_printer(printer["id"])["bed_clear"] == 1
    assert db.get_printer(printer["id"])["last_seen"] > time.time() - 60


async def test_long_unseen_gap_without_history_unconfirms_the_bed(
    farm: Farm, fleet: SimFleet, db: Database
):
    printer = ready_printer(farm, fleet)
    db.set_last_seen(printer["id"], time.time() - 3600)

    def no_history(client, real):
        async def last_job_start():
            raise PrinterError("u1-a: HTTP 404: history not enabled", 404)
        return last_job_start

    patch_client(fleet, farm, last_job_start=no_history)
    await tick(farm)
    assert db.get_printer(printer["id"])["bed_clear"] == 0


async def test_short_unseen_gap_without_history_unconfirms_the_bed(
    farm: Farm, fleet: SimFleet, db: Database
):
    printer = ready_printer(farm, fleet)
    db.set_last_seen(printer["id"], time.time() - 120)

    def failing(client, real):
        async def last_job_start():
            raise PrinterError("u1-a: timed out")
        return last_job_start

    patch_client(fleet, farm, last_job_start=failing)
    await tick(farm)
    assert db.get_printer(printer["id"])["bed_clear"] == 0


async def test_gap_check_runs_before_the_printer_shows_ready(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)
    db.set_last_seen(printer["id"], time.time() - 3600)
    seen = []

    def slow(client, real):
        async def last_job_start():
            seen.append(farm.status(printer["id"]).online)  # what a dispatch would see now
            return await real()
        return last_job_start

    patch_client(fleet, farm, last_job_start=slow)
    await tick(farm)
    assert seen == [False]


async def test_unpolled_printer_is_checked_again_when_it_returns(
    farm: Farm, fleet: SimFleet, db: Database
):
    printer = ready_printer(farm, fleet)
    db.update_settings({"auto_dispatch": False})
    await tick(farm)
    db.update_printer(printer["id"], {"enabled": 0})
    await tick(farm)
    assert not farm.status(printer["id"]).online
    assert printer["id"] not in farm._checked_gap


def test_disabling_or_moving_a_printer_unconfirms_its_bed(tmp_path: Path, fleet: SimFleet):
    fleet.add("u1-a")
    app = create_app(tmp_path / "data", client_factory=fleet.factory, run_farm=False)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        pid = client.post("/api/printers", json={"name": "A", "host": "u1-a"}).json()["id"]
        db = app.state.farm.db
        for change in ({"enabled": False}, {"enabled": True}, {"port": 7125}, {"host": "u1-b"}):
            db.set_bed_clear(pid, True)
            assert client.patch(f"/api/printers/{pid}", json=change).status_code == 200
            assert db.get_printer(pid)["bed_clear"] == 0, change
        db.set_bed_clear(pid, True)
        client.patch(f"/api/printers/{pid}", json={"name": "A2"})
        assert db.get_printer(pid)["bed_clear"] == 1


def test_upgrade_from_0_1_unconfirms_beds(tmp_path: Path):
    import sqlite3
    path = tmp_path / "farm.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE printers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, host TEXT NOT NULL, "
                 "port INTEGER NOT NULL DEFAULT 80, api_key TEXT, enabled INTEGER NOT NULL DEFAULT 1, "
                 "bed_clear INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL)")
    conn.execute("INSERT INTO printers (name, host, bed_clear, created_at) VALUES ('A', 'a', 1, 0)")
    conn.commit()
    conn.close()
    db = Database(path)
    assert db.list_printers()[0]["bed_clear"] == 0
    db.set_bed_clear(1, True)
    db.close()
    assert Database(path).list_printers()[0]["bed_clear"] == 1  # only once


async def test_spawn_from_a_worker_thread(farm: Farm):
    import asyncio
    await farm.start()
    ran = asyncio.Event()

    async def work():
        ran.set()

    await asyncio.to_thread(farm.spawn, work())
    await asyncio.wait_for(ran.wait(), 2)
    await farm.stop()


# Camera, uploads, CLI, validation ----------------------------------------

async def test_camera_age_uses_the_printers_clock():
    printer_now = time.time() - 7200  # the printer's clock is two hours behind

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={
            "date": formatdate(printer_now, usegmt=True),
            "last-modified": formatdate(printer_now - 2, usegmt=True),
        })

    client = MoonrakerClient("u1", transport=httpx.MockTransport(handler))
    age = await client._monitor_age()
    await client.close()
    assert age is not None and 0 <= age < 5


def test_oversized_upload_is_refused_before_reading(tmp_path: Path, fleet: SimFleet):
    app = create_app(tmp_path / "data", client_factory=fleet.factory, run_farm=False)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        resp = client.post("/api/files", content=b"x",
                           headers={"content-length": str(3 * 1024**3)})
        assert resp.status_code == 413


def test_whitespace_names_are_refused(tmp_path: Path, fleet: SimFleet):
    app = create_app(tmp_path / "data", client_factory=fleet.factory, run_farm=False)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        assert client.post("/api/printers", json={"name": "   ", "host": "u1"}).status_code == 422
        pid = client.post("/api/printers", json={"name": "A", "host": "u1"}).json()["id"]
        assert client.patch(f"/api/printers/{pid}", json={"name": "  "}).status_code == 422
        upload = client.post("/api/files", files={"file": ("C:\\slices\\part.gcode", make_gcode().encode())})
        assert upload.json()["name"] == "part.gcode"


@pytest.mark.parametrize(("host", "url"), [
    ("127.0.0.1", "http://127.0.0.1:8420/"),
    ("0.0.0.0", "http://127.0.0.1:8420/"),
    ("::1", "http://[::1]:8420/"),
    ("::", "http://127.0.0.1:8420/"),
])
def test_dashboard_url(host: str, url: str):
    assert dashboard_url(host, 8420) == url
