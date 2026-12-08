"""Regression tests for the 0.3.0 bug check, and its new features."""

import csv
import io
import time
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import SimFleet, make_gcode
from tests.test_farm import add_job, ready_printer, tick
from u1farm import metrics
from u1farm.api import create_app
from u1farm.db import Database
from u1farm.farm import START_TIMEOUT_SECONDS, Farm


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


def finished_job(db: Database, file_id: int, printer_id: int | None, status: str = "done") -> int:
    job_id = db.add_jobs(file_id, 1, None)[0]
    if printer_id is not None:
        assert db.claim_job(job_id, printer_id, "remote.gcode")
        db.mark_job_started(job_id, printer_id, "remote.gcode")
    db.finish_job(job_id, status, None, 4.5)
    return job_id


def add_job_with_grams(farm: Farm) -> int:
    stored = f"g{time.monotonic_ns()}.gcode"
    (farm.files_dir / stored).write_text(make_gcode(estimate="10m"))
    meta = {"tools": [{"index": 0, "material": "PLA", "grams": 12.5}]}
    fid = farm.db.add_file("part.gcode", stored, 10, meta, False)["id"]
    return farm.db.add_jobs(fid, 1, None)[0]


# A print the farm did not see end is settled from the printer's history -----


async def test_print_that_ended_unseen_is_settled_from_printer_history(
    farm: Farm, fleet: SimFleet, db: Database
):
    printer = ready_printer(farm, fleet)  # real-time speed: the print keeps running
    job_id = add_job_with_grams(farm)
    await tick(farm)
    assert db.get_job(job_id)["status"] == "printing"
    await tick(farm)  # the farm sees it printing, so was_printing is stored

    # It finished while the farm was not looking, then the printer was
    # restarted: its status now shows nothing about the print
    sim = fleet.printers["u1-a"]
    sim.state, sim.elapsed = "complete", sim.duration
    sim.finish_history("completed")
    sim.state, sim.filename = "standby", ""

    await tick(farm)
    job = db.get_job(job_id)
    assert job["status"] == "done", job
    assert job["filament_grams"] == 12.5  # the whole job, not nothing
    # the printer's own end time, not when the farm noticed
    assert job["finished_at"] == fleet.printers["u1-a"].history[0]["end_time"]
    assert db.get_printer(printer["id"])["bed_clear"] == 0


async def test_cancelled_in_printer_history_counts_its_printed_share(
    farm: Farm, fleet: SimFleet, db: Database
):
    ready_printer(farm, fleet)
    job_id = add_job_with_grams(farm)
    await tick(farm)
    await tick(farm)
    sim = fleet.printers["u1-a"]
    sim.finish_history("cancelled", filament_fraction=0.5)
    sim.state, sim.filename = "standby", ""

    await tick(farm)
    job = db.get_job(job_id)
    assert job["status"] == "cancelled"
    assert job["filament_grams"] == 6.25


async def test_job_not_in_printer_history_still_fails_after_the_start_timeout(
    farm: Farm, fleet: SimFleet, db: Database
):
    ready_printer(farm, fleet)
    job_id = add_job(farm)
    await tick(farm)
    sim = fleet.printers["u1-a"]
    sim.history.clear()
    sim.state, sim.filename = "standby", ""
    with db._lock, db._conn:  # sent longer ago than the start timeout
        db._conn.execute("UPDATE jobs SET started_at = ? WHERE id = ?",
                         (time.time() - START_TIMEOUT_SECONDS - 5, job_id))

    await tick(farm)
    job = db.get_job(job_id)
    assert job["status"] == "failed"
    assert job["last_error"] == "the printer did not start the job"
    # it never printed, so it adds no printing time to the statistics
    assert job["started_at"] is None
    assert metrics.farm_stats(farm, 7)["totals"]["print_seconds"] == 0


# Deleting a file keeps its print history ----------------------------------


def test_deleting_a_file_keeps_its_history_and_stats(app_client):
    app, client = app_client
    db: Database = app.state.farm.db
    pid = client.post("/api/printers", json={"name": "A", "host": "u1-a"}).json()["id"]
    row = upload(client)
    job_id = finished_job(db, row["id"], pid)

    assert client.delete(f"/api/files/{row['id']}").status_code == 204
    assert client.get("/api/files").json() == []
    history = client.get("/api/history").json()
    assert [j["id"] for j in history] == [job_id]
    assert history[0]["file_name"] == "part.gcode" and history[0]["file_deleted"] is True
    assert history[0]["has_thumbnail"] is False
    assert client.get("/api/stats?days=7").json()["totals"]["done"] == 1
    # the file is gone, so it cannot be printed again or queued
    again = client.post(f"/api/jobs/{job_id}/requeue")
    assert again.status_code == 409 and "deleted" in again.json()["detail"]
    assert client.post("/api/jobs", json={"file_id": row["id"]}).status_code == 404
    assert client.get(f"/api/files/{row['id']}/thumbnail").status_code == 404


def test_clearing_history_drops_deleted_files(app_client):
    app, client = app_client
    db: Database = app.state.farm.db
    row = upload(client)
    finished_job(db, row["id"], None, "cancelled")
    client.delete(f"/api/files/{row['id']}")
    assert client.delete("/api/history").status_code == 204
    assert db._one("SELECT COUNT(*) AS n FROM files")["n"] == 0


# Statistics days across a daylight saving change ---------------------------


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs time.tzset")
def test_stats_days_are_consecutive_across_a_dst_change(db: Database, monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        # 00:30 the day after clocks went forward (8 March 2026, a 23 hour day)
        now = datetime(2026, 3, 9, 0, 30).timestamp()

        class FakeFarm:
            pass

        fake = FakeFarm()
        fake.db = db
        stats = metrics.farm_stats(fake, 3, now=now)
        assert [d["date"] for d in stats["daily"]] == ["2026-03-07", "2026-03-08", "2026-03-09"]
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_stats_daily_has_one_entry_per_day(db: Database):
    class FakeFarm:
        pass

    fake = FakeFarm()
    fake.db = db
    dates = [d["date"] for d in metrics.farm_stats(fake, 60)["daily"]]
    assert len(dates) == len(set(dates)) == 60
    assert dates == sorted(dates)


# A job's group is checked like a printer's group --------------------------


def test_job_group_must_be_a_valid_group_name(app_client):
    _, client = app_client
    row = upload(client)
    bad = client.post("/api/jobs", json={"file_id": row["id"], "target_tag": "no!good"})
    assert bad.status_code == 422
    ok = client.post("/api/jobs", json={"file_id": row["id"], "target_tag": " shelf 1 "})
    assert ok.status_code == 201
    job_id = ok.json()["job_ids"][0]
    patch = client.patch(f"/api/jobs/{job_id}", json={"set_target": True, "target_tag": "a/b"})
    assert patch.status_code == 422


# Feature: restart Klipper from the dashboard -------------------------------


async def test_restart_klipper_after_an_emergency_stop(app_client, fleet: SimFleet):
    _, client = app_client
    pid = client.post("/api/printers", json={"name": "A", "host": "u1-a"}).json()["id"]
    assert client.post(f"/api/printers/{pid}/estop").status_code == 200
    assert fleet.printers["u1-a"].klippy == "shutdown"
    resp = client.post(f"/api/printers/{pid}/restart")
    assert resp.status_code == 200
    assert fleet.printers["u1-a"].klippy == "ready"
    assert fleet.printers["u1-a"].state == "standby"


# Feature: hold a queued job -------------------------------------------------


async def test_held_job_is_not_dispatched_until_released(farm: Farm, fleet: SimFleet, db: Database):
    ready_printer(farm, fleet, speed=1e6)
    held = add_job(farm)
    db.set_job_held(held, True)
    await tick(farm)
    assert db.get_job(held)["status"] == "queued"

    db.set_job_held(held, False)
    await tick(farm)
    assert db.get_job(held)["status"] in ("printing", "done")


async def test_held_job_is_skipped_for_the_next_one(farm: Farm, fleet: SimFleet, db: Database):
    ready_printer(farm, fleet, speed=1e6)
    first, second = add_job(farm), add_job(farm)
    db.set_job_held(first, True)
    await tick(farm)
    assert db.get_job(first)["status"] == "queued"
    assert db.get_job(second)["status"] in ("printing", "done")


def test_hold_through_the_api(app_client):
    _, client = app_client
    row = upload(client)
    job_id = client.post("/api/jobs", json={"file_id": row["id"]}).json()["job_ids"][0]
    held = client.patch(f"/api/jobs/{job_id}", json={"held": True})
    assert held.status_code == 200 and held.json()["held"] is True
    state = client.get("/api/state").json()
    assert state["queue"][0]["held"] is True
    summary = client.get("/api/summary").json()
    assert summary["queued"] == 1 and summary["held"] == 1
    assert client.patch(f"/api/jobs/{job_id}", json={"held": False}).json()["held"] is False


def test_requeued_job_is_not_held(app_client):
    app, client = app_client
    db: Database = app.state.farm.db
    row = upload(client)
    job_id = finished_job(db, row["id"], None, "failed")
    db.set_job_held(job_id, True)
    assert client.post(f"/api/jobs/{job_id}/requeue").json()["held"] is False


# Feature: history as CSV ------------------------------------------------------


def test_history_csv_export(app_client):
    app, client = app_client
    db: Database = app.state.farm.db
    pid = client.post("/api/printers", json={"name": "Shelf A", "host": "u1-a"}).json()["id"]
    row = upload(client, "=cmd.gcode")  # a name a spreadsheet would run as a formula
    finished_job(db, row["id"], pid)

    resp = client.get("/api/history.csv")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    assert len(rows) == 1
    assert rows[0]["file"] == "'=cmd.gcode"
    assert rows[0]["printer"] == "Shelf A" and rows[0]["status"] == "done"
    assert rows[0]["filament_g"] == "4.5"
    assert rows[0]["started"] and rows[0]["finished"]


def test_history_csv_needs_the_token(tmp_path: Path, fleet: SimFleet):
    app = create_app(tmp_path / "data", token="s3cret", client_factory=fleet.factory, run_farm=False)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        assert client.get("/api/history.csv").status_code == 401
        ok = client.get("/api/history.csv", headers={"Authorization": "Bearer s3cret"})
        assert ok.status_code == 200



@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (None, None),
        ({"status": "in_progress"}, None),
        ({"status": "something_new"}, None),
        ({"status": "completed"}, ("done", 1.0, None)),
        ({"status": "cancelled", "filament_used": 250.0, "metadata": {"filament_total": 1000.0}},
         ("cancelled", 0.25, None)),
        ({"status": "cancelled", "filament_used": 5000.0, "metadata": {"filament_total": 1000.0}},
         ("cancelled", 1.0, None)),
        ({"status": "cancelled", "filament_used": 10.0, "metadata": {"filament_total": 0}},
         ("cancelled", 0.0, None)),
        ({"status": "error", "filament_used": True, "metadata": None},
         ("failed", 0.0, "the printer recorded the print as error")),
        ({"status": "klippy_shutdown"}, ("failed", 0.0, "the printer recorded the print as klippy_shutdown")),
    ],
)
def test_outcome_from_history(entry, expected):
    from u1farm.farm import outcome_from_history

    outcome = outcome_from_history(entry)
    got = None if outcome is None else (outcome.result, outcome.fraction, outcome.error)
    assert got == expected


async def test_history_lookup_failure_leaves_the_job_waiting(farm: Farm, fleet: SimFleet, db: Database):
    from u1farm.moonraker import PrinterError
    from tests.test_fixes import patch_client

    ready_printer(farm, fleet)
    job_id = add_job_with_grams(farm)
    await tick(farm)
    await tick(farm)

    def broken(client, real):
        async def history_entry(name):
            raise PrinterError("history off")
        return history_entry

    patch_client(fleet, farm, history_entry=broken)
    farm.forget_printer(db.get_job(job_id)["printer_id"])
    sim = fleet.printers["u1-a"]
    sim.state, sim.filename = "standby", ""
    await tick(farm)
    # ended but unknown: judged as before (not ours, ended → waits for the start timeout)
    assert db.get_job(job_id)["status"] == "printing"


def test_a_held_job_cannot_be_claimed(db: Database):
    printer = db.add_printer("U1", "h", 80, None)
    fid = db.add_file("a.gcode", "a.stored", 1, {}, False)["id"]
    job_id = db.add_jobs(fid, 1, None)[0]
    db.set_job_held(job_id, True)  # held after dispatch read the queue
    assert not db.claim_job(job_id, printer["id"], "r.gcode")
    assert db.get_job(job_id)["status"] == "queued"
