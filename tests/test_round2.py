"""Regression tests for the second 0.3.x bug check, and its new features."""

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import SimFleet, make_gcode
from tests.test_farm import add_job, ready_printer, tick
from u1farm.api import create_app, public_printer
from u1farm.db import Database
from u1farm.farm import Farm
from u1farm.metrics import summary


@pytest.fixture
def app_client(tmp_path: Path, fleet: SimFleet):
    fleet.add("u1-a", speed=1e6)
    app = create_app(tmp_path / "data", client_factory=fleet.factory, run_farm=False)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        yield app, client


def upload(client: TestClient, name: str = "part.gcode") -> dict:
    resp = client.post("/api/files", files={"file": (name, make_gcode().encode())})
    assert resp.status_code == 201, resp.text
    return resp.json()


# A disabled printer that is still printing keeps its controls --------------


async def test_disabled_printer_mid_print_shows_its_real_state(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)  # real time: the print keeps running
    add_job(farm)
    await tick(farm)
    db.update_printer(printer["id"], {"enabled": 0})
    await tick(farm)  # still polled: its farm print is not over

    shown = public_printer(farm, db.get_printer(printer["id"]))
    assert shown["farm_state"] == "printing"  # so Pause, Cancel and E-stop stay
    assert shown["enabled"] is False
    assert summary(farm)["printing"] == 1 and summary(farm)["disabled"] == 0


def test_idle_disabled_printer_is_shown_disabled(app_client):
    _, client = app_client
    pid = client.post("/api/printers", json={"name": "A", "host": "u1-a"}).json()["id"]
    shown = client.patch(f"/api/printers/{pid}", json={"enabled": False}).json()
    assert shown["farm_state"] == "disabled"


# A saved API key can be removed --------------------------------------------


def test_api_key_can_be_cleared(app_client):
    _, client = app_client
    pid = client.post("/api/printers", json={"name": "A", "host": "u1-a", "api_key": "k"}).json()["id"]
    assert client.patch(f"/api/printers/{pid}", json={"name": "A2"}).json()["has_api_key"] is True
    cleared = client.patch(f"/api/printers/{pid}", json={"api_key": ""}).json()
    assert cleared["has_api_key"] is False


# Feature: the activity log survives a restart ------------------------------


def test_activity_log_survives_a_restart(tmp_path: Path, fleet: SimFleet):
    data = tmp_path / "data"
    app = create_app(data, client_factory=fleet.factory, run_farm=False)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        client.post("/api/printers", json={"name": "Kept", "host": "u1-a"})
    again = create_app(data, client_factory=fleet.factory, run_farm=False)
    with TestClient(again, base_url="http://127.0.0.1:8420") as client:
        events = client.get("/api/state").json()["events"]
        assert any(e["kind"] == "printer_added" and "Kept" in e["message"] for e in events)


def test_stored_events_are_capped(db: Database):
    for i in range(db.MAX_STORED_EVENTS + 20):
        db.add_event({"time": float(i), "kind": "k", "message": str(i), "printer_id": None})
    events = db.recent_events(10_000)
    assert len(events) == db.MAX_STORED_EVENTS
    assert events[0]["message"] == str(db.MAX_STORED_EVENTS + 19)  # newest first


# Feature: maintenance reminders ---------------------------------------------


def finished_on(db: Database, printer_id: int, hours: float) -> None:
    fid = db.add_file("a.gcode", f"a{time.monotonic_ns()}.stored", 1, {}, False)["id"]
    job_id = db.add_jobs(fid, 1, None)[0]
    db.claim_job(job_id, printer_id, "r.gcode")
    db.mark_job_started(job_id, printer_id, "r.gcode")
    with db._lock, db._conn:
        db._conn.execute("UPDATE jobs SET started_at = ? WHERE id = ?",
                         (time.time() - hours * 3600, job_id))
    db.finish_job(job_id, "done")


def test_maintenance_hours_and_reset(app_client):
    app, client = app_client
    db: Database = app.state.farm.db
    pid = client.post("/api/printers", json={"name": "A", "host": "u1-a"}).json()["id"]
    shown = client.patch(f"/api/printers/{pid}", json={"maintenance_hours": 100}).json()
    assert shown["maintenance"] == {"interval_hours": 100, "hours": 0.0, "due": False}

    finished_on(db, pid, 60)
    finished_on(db, pid, 45)
    shown = client.get("/api/state").json()["printers"][0]
    assert shown["maintenance"]["hours"] == pytest.approx(105, abs=0.1)
    assert shown["maintenance"]["due"] is True

    done = client.post(f"/api/printers/{pid}/maintenance-done")
    assert done.status_code == 200
    assert done.json()["maintenance"]["hours"] == 0.0 and done.json()["maintenance"]["due"] is False


def test_maintenance_off_by_default(app_client):
    _, client = app_client
    shown = client.post("/api/printers", json={"name": "A", "host": "u1-a"}).json()
    assert shown["maintenance"]["interval_hours"] == 0 and shown["maintenance"]["due"] is False


async def test_maintenance_due_event_when_a_job_crosses_the_interval(farm: Farm, fleet: SimFleet,
                                                                     db: Database):
    printer = ready_printer(farm, fleet, speed=1e6)
    db.update_printer(printer["id"], {"maintenance_hours": 1})
    finished_on(db, printer["id"], 0.99)
    add_job(farm)
    await tick(farm)
    with db._lock, db._conn:
        db._conn.execute("UPDATE jobs SET started_at = ? WHERE status = 'printing'", (time.time() - 600,))
    await tick(farm)
    kinds = [e["kind"] for e in farm.events]
    assert "maintenance_due" in kinds
    assert kinds.count("maintenance_due") == 1
    await tick(farm)
    assert [e["kind"] for e in farm.events].count("maintenance_due") == 1


# Feature: notify when a job starts ------------------------------------------


def test_dispatched_can_be_notified(app_client):
    _, client = app_client
    resp = client.patch("/api/settings", json={"notify_events": ["dispatched", "maintenance_due"]})
    assert resp.status_code == 200
    assert resp.json()["notify_events"] == ["dispatched", "maintenance_due"]


# Feature: queue-wide actions -------------------------------------------------


def test_hold_and_release_the_whole_queue(app_client):
    _, client = app_client
    row = upload(client)
    client.post("/api/jobs", json={"file_id": row["id"], "copies": 3})
    held = client.post("/api/queue/hold", json={"held": True})
    assert held.status_code == 200 and held.json() == {"changed": 3}
    assert all(j["held"] for j in client.get("/api/state").json()["queue"])
    assert client.post("/api/queue/hold", json={"held": False}).json() == {"changed": 3}
    assert not any(j["held"] for j in client.get("/api/state").json()["queue"])


async def test_clearing_the_queue_leaves_running_jobs(farm: Farm, fleet: SimFleet, db: Database):
    ready_printer(farm, fleet)
    running = add_job(farm)
    await tick(farm)
    waiting = [add_job(farm), add_job(farm)]
    assert db.clear_queue() == 2
    assert db.get_job(running)["status"] == "printing"
    assert all(db.get_job(j) is None for j in waiting)


def test_clear_queue_route(app_client):
    _, client = app_client
    row = upload(client)
    client.post("/api/jobs", json={"file_id": row["id"], "copies": 2})
    resp = client.delete("/api/queue")
    assert resp.status_code == 200 and resp.json() == {"removed": 2}
    assert client.get("/api/state").json()["queue"] == []


async def test_print_lost_after_a_restart_is_not_called_never_started(
    farm: Farm, fleet: SimFleet, db: Database
):
    ready_printer(farm, fleet)
    job_id = add_job(farm)
    await tick(farm)
    await tick(farm)  # seen printing
    sim = fleet.printers["u1-a"]
    sim.history.clear()  # restarted, and its history is gone too
    sim.state, sim.filename = "standby", ""
    await tick(farm)  # the print is gone; the farm waits for the start timeout
    assert db.get_job(job_id)["status"] == "printing"
    with db._lock, db._conn:
        db._conn.execute("UPDATE jobs SET started_at = ? WHERE id = ?", (time.time() - 700, job_id))
    await tick(farm)
    job = db.get_job(job_id)
    assert job["status"] == "failed"
    assert "result is unknown" in job["last_error"]
    assert job["started_at"] is not None  # it did print for a while


def test_dashboard_files_are_revalidated(app_client):
    """After an upgrade the browser must not mix new HTML with old cached scripts."""
    _, client = app_client
    for path in ("/", "/js/main.js", "/app.css"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.headers["cache-control"] == "no-cache", path


def test_service_during_a_print_counts_only_the_hours_after_it(db: Database):
    printer = db.add_printer("U1", "h", 80, None)
    db.update_printer(printer["id"], {"maintenance_hours": 10})
    fid = db.add_file("a.gcode", "a.stored", 1, {}, False)["id"]
    job_id = db.add_jobs(fid, 1, None)[0]
    db.claim_job(job_id, printer["id"], "r.gcode")
    db.mark_job_started(job_id, printer["id"], "r.gcode")
    with db._lock, db._conn:  # a 20 hour print, serviced 2 hours before it ended
        db._conn.execute("UPDATE jobs SET started_at = ? WHERE id = ?", (time.time() - 20 * 3600, job_id))
        db._conn.execute("UPDATE printers SET maintenance_reset_at = ? WHERE id = ?",
                         (time.time() - 2 * 3600, printer["id"]))
    db.finish_job(job_id, "done")
    shown = db.maintenance(db.get_printer(printer["id"]))
    assert shown["hours"] == pytest.approx(2, abs=0.1) and shown["due"] is False
