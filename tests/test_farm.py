import time
from pathlib import Path

from tests.conftest import SimFleet, make_gcode
from u1farm.db import Database
from u1farm.farm import Farm, remote_file_name
from u1farm.moonraker import PrinterError


async def tick(farm: Farm) -> None:
    await farm.tick()
    await farm.wait_for_background()


def add_job(farm: Farm, materials: str = "PLA;PLA;PETG;PLA", target: int | None = None) -> int:
    stored = f"f{time.monotonic_ns()}.gcode"
    (farm.files_dir / stored).write_text(make_gcode(materials=materials, estimate="10m"))
    meta = {"tools": [{"index": 0, "material": materials.split(";")[0]}]}
    fid = farm.db.add_file("part.gcode", stored, 10, meta, False)["id"]
    return farm.db.add_jobs(fid, 1, target)[0]


def ready_printer(farm: Farm, fleet: SimFleet, host: str = "u1-a", **sim) -> dict:
    fleet.add(host, **sim)
    printer = farm.db.add_printer(host, host, 80, None)
    farm.db.set_bed_clear(printer["id"], True)
    return printer


def test_remote_file_name_is_safe():
    assert remote_file_name(7, 1, "../My Part (v2).gcode") == "u1farm_7-1-0000_My_Part_v2.gcode"
    assert remote_file_name(1, 2, "***.gcode", 0.1) == "u1farm_1-2-0001_job.gcode"
    # a reused job id (history cleared) gets a different name
    assert remote_file_name(3, 1, "a.gcode", 1000.0) != remote_file_name(3, 1, "a.gcode", 2000.0)


async def test_dispatches_to_a_ready_printer_and_finishes(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet, speed=1e6)
    job_id = add_job(farm)

    await tick(farm)
    job = db.get_job(job_id)
    assert job["status"] == "printing" and job["printer_id"] == printer["id"]
    assert fleet.printers["u1-a"].state in ("printing", "complete")
    assert db.get_printer(printer["id"])["bed_clear"] == 0

    await tick(farm)  # sped-up print has finished by now
    assert db.get_job(job_id)["status"] == "done"
    assert db.get_printer(printer["id"])["bed_clear"] == 0
    assert any(e["kind"] == "job_done" for e in farm.events)


async def test_waits_for_bed_clear(farm: Farm, fleet: SimFleet, db: Database):
    fleet.add("u1-a")
    db.add_printer("u1-a", "u1-a", 80, None)
    job_id = add_job(farm)
    await tick(farm)
    assert db.get_job(job_id)["status"] == "queued"


async def test_auto_dispatch_off(farm: Farm, fleet: SimFleet, db: Database):
    ready_printer(farm, fleet)
    db.update_settings({"auto_dispatch": False})
    job_id = add_job(farm)
    await tick(farm)
    assert db.get_job(job_id)["status"] == "queued"
    await farm.dispatch()  # "Dispatch now" still works
    await farm.wait_for_background()
    assert db.get_job(job_id)["status"] == "printing"


async def test_material_mismatch_skips_to_a_job_that_fits(farm: Farm, fleet: SimFleet, db: Database):
    ready_printer(farm, fleet)
    abs_job = add_job(farm, materials="ABS")
    pla_job = add_job(farm, materials="PLA")
    await tick(farm)
    assert db.get_job(abs_job)["status"] == "queued"
    assert db.get_job(pla_job)["status"] == "printing"


async def test_one_job_per_printer(farm: Farm, fleet: SimFleet, db: Database):
    a = ready_printer(farm, fleet, "u1-a")
    b = ready_printer(farm, fleet, "u1-b")
    jobs = [add_job(farm) for _ in range(3)]
    await tick(farm)
    statuses = [db.get_job(j) for j in jobs]
    assert {j["printer_id"] for j in statuses if j["status"] == "printing"} == {a["id"], b["id"]}
    assert statuses[2]["status"] == "queued"


async def test_targeted_job_waits_for_its_printer(farm: Farm, fleet: SimFleet, db: Database):
    ready_printer(farm, fleet, "u1-a")
    other = db.add_printer("u1-b", "u1-b", 80, None)
    job_id = add_job(farm, target=other["id"])
    await tick(farm)
    assert db.get_job(job_id)["status"] == "queued"


async def test_upload_failure_requeues_and_holds_printer(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)
    fleet.fail_upload.add("u1-a")
    job_id = add_job(farm)
    await tick(farm)
    job = db.get_job(job_id)
    assert job["status"] == "queued" and "disk full" in job["last_error"]
    assert db.get_printer(printer["id"])["bed_clear"] == 1
    fleet.fail_upload.clear()
    farm._clients.clear()
    await tick(farm)
    assert db.get_job(job_id)["status"] == "queued"  # held back for a minute


async def test_offline_printer_is_skipped(farm: Farm, db: Database):
    printer = db.add_printer("ghost", "ghost", 80, None)
    db.set_bed_clear(printer["id"], True)
    job_id = add_job(farm)
    await tick(farm)
    assert not farm.status(printer["id"]).online
    assert "unreachable" in farm.status(printer["id"]).error
    assert db.get_job(job_id)["status"] == "queued"


async def test_cancel_marks_job_cancelled(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)
    job_id = add_job(farm)
    await tick(farm)
    await farm.client(printer).cancel()
    await tick(farm)
    assert db.get_job(job_id)["status"] == "cancelled"


async def test_print_started_elsewhere_still_needs_clearing(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)
    sim = fleet.printers["u1-a"]
    sim.state, sim.duration = "printing", 1e9
    await tick(farm)
    assert farm.status(printer["id"]).print_state == "printing"
    sim.state = "complete"
    await tick(farm)
    assert db.get_printer(printer["id"])["bed_clear"] == 0


async def test_shutdown_fails_the_job(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)
    job_id = add_job(farm)
    await tick(farm)
    await farm.client(printer).emergency_stop()
    await tick(farm)
    assert db.get_job(job_id)["status"] == "failed"


async def test_disabled_printer_is_not_polled(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)
    db.update_printer(printer["id"], {"enabled": 0})
    job_id = add_job(farm)
    await tick(farm)
    assert db.get_job(job_id)["status"] == "queued"


async def test_start_and_stop_loop(farm: Farm, fleet: SimFleet, tmp_path: Path):
    ready_printer(farm, fleet)
    await farm.start()
    await farm.stop()


async def test_concurrent_dispatch_never_sends_a_job_twice(farm: Farm, fleet: SimFleet, db: Database):
    import asyncio

    ready_printer(farm, fleet, "u1-a")
    ready_printer(farm, fleet, "u1-b")
    job_id = add_job(farm)
    await farm.tick()
    await asyncio.gather(farm.dispatch(), farm.dispatch())  # e.g. "Dispatch now" mid-upload
    await farm.wait_for_background()
    printing = [s for s in fleet.printers.values() if s.state == "printing"]
    assert len(printing) == 1
    assert db.get_job(job_id)["status"] == "printing"


async def test_start_error_but_printer_started_counts_as_started(
    farm: Farm, fleet: SimFleet, db: Database
):

    printer = ready_printer(farm, fleet)
    real_factory = fleet.factory

    def lossy_factory(p: dict):
        client = real_factory(p)
        real_start = client.start_print

        async def start_then_drop(name: str) -> None:
            await real_start(name)
            raise PrinterError("u1-a: ReadTimeout")

        client.start_print = start_then_drop
        return client

    farm._client_factory = lossy_factory
    job_id = add_job(farm)
    await tick(farm)
    assert db.get_job(job_id)["status"] == "printing"
    assert db.get_printer(printer["id"])["bed_clear"] == 0


async def test_print_ending_while_offline_still_needs_clearing(
    farm: Farm, fleet: SimFleet, db: Database
):
    printer = ready_printer(farm, fleet)
    sim = fleet.printers["u1-a"]
    sim.state, sim.duration = "printing", 1e9
    await tick(farm)
    del fleet.printers["u1-a"]  # Wi-Fi drops
    farm._clients.clear()
    await tick(farm)
    assert not farm.status(printer["id"]).online
    sim.state = "complete"
    fleet.printers["u1-a"] = sim  # back, the print ended in the gap
    farm._clients.clear()
    db.set_bed_clear(printer["id"], True)  # even if someone had marked it clear
    db.set_was_printing(printer["id"], True)
    await tick(farm)
    assert db.get_printer(printer["id"])["bed_clear"] == 0


async def test_stale_complete_from_previous_print_does_not_finish_new_job(
    farm: Farm, fleet: SimFleet, db: Database
):
    printer = ready_printer(farm, fleet)
    job_id = add_job(farm)
    db.claim_job(job_id, printer["id"], "u1farm_x.gcode")
    db.mark_job_started(job_id, printer["id"], "u1farm_x.gcode")
    sim = fleet.printers["u1-a"]
    sim.state, sim.filename = "complete", "someone_elses.gcode"
    await tick(farm)
    assert db.get_job(job_id)["status"] == "printing"  # waits, does not guess


async def test_job_that_never_appears_fails_after_timeout(
    farm: Farm, fleet: SimFleet, db: Database, monkeypatch
):
    import u1farm.farm as farm_module

    printer = ready_printer(farm, fleet)
    job_id = add_job(farm)
    db.claim_job(job_id, printer["id"], "u1farm_x.gcode")
    db.mark_job_started(job_id, printer["id"], "u1farm_x.gcode")
    monkeypatch.setattr(farm_module, "START_TIMEOUT_SECONDS", -1)
    await tick(farm)
    job = db.get_job(job_id)
    assert job["status"] == "failed" and "did not start" in job["last_error"]


async def test_disabled_printer_is_still_tracked_until_its_print_ends(
    farm: Farm, fleet: SimFleet, db: Database
):
    printer = ready_printer(farm, fleet)
    job_id = add_job(farm)
    await tick(farm)
    db.update_printer(printer["id"], {"enabled": 0})
    await farm.client(printer).cancel()
    await tick(farm)
    assert db.get_job(job_id)["status"] == "cancelled"


async def test_finished_job_file_is_deleted_from_the_printer(farm: Farm, fleet: SimFleet, db: Database):
    ready_printer(farm, fleet, speed=1e6)
    job_id = add_job(farm)
    await tick(farm)
    remote = db.get_job(job_id)["remote_name"]
    assert remote in fleet.printers["u1-a"].files
    await tick(farm)  # done
    assert db.get_job(job_id)["status"] == "done"
    assert remote not in fleet.printers["u1-a"].files


async def test_file_is_kept_while_the_job_is_still_printing(farm: Farm, fleet: SimFleet, db: Database):
    ready_printer(farm, fleet)
    job_id = add_job(farm)
    await tick(farm)
    await tick(farm)
    assert db.get_job(job_id)["remote_name"] in fleet.printers["u1-a"].files


async def test_upload_kept_on_printer_is_removed_when_start_fails(
    farm: Farm, fleet: SimFleet, db: Database
):
    ready_printer(farm, fleet)
    sim = fleet.printers["u1-a"]
    real_factory = fleet.factory

    def refusing_start(p: dict):
        client = real_factory(p)

        async def refuse(name: str) -> None:
            raise PrinterError("u1-a: HTTP 400: Klippy not ready")

        client.start_print = refuse
        return client

    farm._client_factory = refusing_start
    job_id = add_job(farm)
    await tick(farm)
    assert db.get_job(job_id)["status"] == "queued"
    assert sim.files == {}


async def test_cleanup_failure_is_reported_not_raised(farm: Farm, fleet: SimFleet, db: Database):
    printer = ready_printer(farm, fleet)
    del fleet.printers["u1-a"]
    farm._clients.clear()
    await farm._remove_remote(printer, "u1farm_1_x.gcode")
    assert farm.events[0]["kind"] == "cleanup_error"


async def test_delete_of_missing_file_is_fine(fleet: SimFleet):
    fleet.add("u1-a")
    client = fleet.factory({"host": "u1-a", "port": 80})
    await client.delete_file("not_there.gcode")  # 404 is not an error
    await client.close()
