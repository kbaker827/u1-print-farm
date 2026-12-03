import pytest

from u1farm.db import Database


def add_file(db: Database, name: str = "a.gcode") -> int:
    return db.add_file(name, f"{name}.stored", 10, {"tools": []}, False)["id"]


def test_printer_crud(db: Database):
    printer = db.add_printer("U1 A", "10.0.0.5", 80, "")
    assert printer["api_key"] is None and printer["bed_clear"] == 0
    db.update_printer(printer["id"], {"name": "U1 B", "bogus": 1})
    assert db.get_printer(printer["id"])["name"] == "U1 B"
    db.set_bed_clear(printer["id"], True)
    assert db.get_printer(printer["id"])["bed_clear"] == 1
    db.delete_printer(printer["id"])
    assert db.list_printers() == []


def test_copies_queue_in_order_and_move(db: Database):
    fid = add_file(db)
    a, b, c = db.add_jobs(fid, 3, None)
    assert [j["id"] for j in db.queued_jobs()] == [a, b, c]
    db.move_job(c, a)
    assert [j["id"] for j in db.queued_jobs()] == [c, a, b]
    db.move_job(c, None)
    assert [j["id"] for j in db.queued_jobs()] == [a, b, c]
    db.move_job(c, b)
    assert [j["id"] for j in db.queued_jobs()] == [a, c, b]
    with pytest.raises(KeyError):
        db.move_job(a, 999)


def test_job_lifecycle(db: Database):
    printer = db.add_printer("U1", "h", 80, None)
    (job_id,) = db.add_jobs(add_file(db), 1, None)
    assert db.claim_job(job_id, printer["id"], "remote.gcode")
    assert db.mark_job_failed_to_start(job_id, "boom")
    job = db.get_job(job_id)
    assert job["status"] == "queued" and job["last_error"] == "boom" and job["attempts"] == 1
    assert not db.mark_job_started(job_id, printer["id"], "remote.gcode")  # not claimed
    assert db.claim_job(job_id, printer["id"], "remote.gcode")
    assert db.mark_job_started(job_id, printer["id"], "remote.gcode")
    assert db.active_job_for(printer["id"])["id"] == job_id
    assert db.get_job(job_id)["last_error"] is None
    db.finish_job(job_id, "done", grams=4.5)
    assert db.history()[0]["status"] == "done"
    assert db.filament_total() == 4.5 and db.job_counts()["done"] == 1
    db.requeue_job(job_id)
    assert db.queued_jobs()[0]["id"] == job_id
    with pytest.raises(ValueError):
        db.finish_job(job_id, "exploded")


def test_deleting_printer_fails_its_print_instead_of_requeueing(db: Database):
    printer = db.add_printer("U1", "h", 80, None)
    (job_id,) = db.add_jobs(add_file(db), 1, None)
    db.claim_job(job_id, printer["id"], "r.gcode")
    db.mark_job_started(job_id, printer["id"], "r.gcode")
    db.delete_printer(printer["id"])
    job = db.get_job(job_id)
    assert job["status"] == "failed" and "removed" in job["last_error"]


def test_claimed_job_leaves_the_queue_and_recovers(db: Database):
    printer = db.add_printer("U1", "h", 80, None)
    (job_id,) = db.add_jobs(add_file(db), 1, None)
    db.claim_job(job_id, printer["id"], "r.gcode")
    assert db.queued_jobs() == []
    assert db.active_job_for(printer["id"])["status"] == "starting"
    assert not db.claim_job(job_id, 99, "other.gcode")  # only a queued job can be claimed
    assert db.get_job(job_id)["printer_id"] == printer["id"]
    db.recover_claimed_jobs()
    job = db.get_job(job_id)
    assert job["status"] == "printing" and job["remote_name"] == "r.gcode"


def test_file_in_use_and_delete(db: Database):
    fid = add_file(db)
    assert not db.file_in_use(fid)
    db.add_jobs(fid, 1, None)
    assert db.file_in_use(fid)
    db.delete_file(fid)
    assert db.list_files() == [] and db.queued_jobs() == []


def test_settings_defaults_and_unknown_keys(db: Database):
    settings = db.settings()
    assert settings["auto_dispatch"] is True and settings["match_materials"] is True
    assert settings["match_colors"] is False and settings["notifications"] == []
    assert db.update_settings({"auto_dispatch": False, "nope": 1})["auto_dispatch"] is False
    assert "nope" not in db.settings()
