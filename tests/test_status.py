from dataclasses import replace

from u1farm.matching import job_fits, material_problems
from u1farm.simulator import SimPrinter
from u1farm.status import OFFLINE, farm_state, parse_status, status_to_dict


def sim_status(**kwargs):
    return parse_status(SimPrinter(**kwargs).status())


def test_parse_simulated_idle_printer():
    status = sim_status()
    assert status.online
    assert status.print_state == "standby"
    assert len(status.nozzles) == 4
    assert [s.material for s in status.slots] == ["PLA", "PLA", "PETG", "PLA"]
    assert status.slots[0].color == "#FF5A1F"
    assert status.has_filament_info


def test_unknown_filament_values_are_none():
    status = parse_status({
        "print_task_config": {
            "filament_type": ["NONE", "PLA"],
            "filament_color_rgba": ["bad", "00FF00"],
            "filament_exist": [False, True],
        }
    })
    assert status.slots[0].material is None
    assert status.slots[0].color is None
    assert status.slots[1].color == "#00FF00"
    assert status.slots[2].loaded is False


def test_eta_only_while_printing():
    status = parse_status({"print_stats": {"state": "printing", "print_duration": 600},
                           "display_status": {"progress": 0.25}})
    assert status.eta_seconds == 1800
    assert replace(status, print_state="paused").eta_seconds is None


def test_progress_is_clamped():
    assert parse_status({"virtual_sdcard": {"progress": 3}}).progress == 1.0


def test_farm_states():
    idle = sim_status()
    assert farm_state(OFFLINE, True) == "offline"
    assert farm_state(idle, False) == "needs_clear"
    assert farm_state(idle, True) == "ready"
    assert farm_state(replace(idle, print_state="printing"), True) == "printing"
    assert farm_state(replace(idle, print_state="paused"), True) == "paused"
    assert farm_state(replace(idle, klippy_state="shutdown"), True) == "error"
    assert farm_state(replace(idle, klippy_state="startup"), True) == "offline"


def test_status_to_dict_is_json_friendly():
    data = status_to_dict(sim_status())
    assert data["slots"][2] == {"index": 2, "material": "PETG", "color": "#2F5BEA", "loaded": True}
    assert data["bed"]["target"] == 0.0


def test_material_problems():
    status = sim_status()
    assert material_problems([{"index": 2, "material": "petg"}], status) == []
    assert material_problems([{"index": 0, "material": "ABS"}], status) == ["T0: needs ABS, has PLA"]
    empty = replace(status, slots=(replace(status.slots[0], loaded=False), *status.slots[1:]))
    assert material_problems([{"index": 0, "material": "PLA"}], empty) == ["T0: no filament loaded"]


def test_material_check_skipped_without_filament_info():
    assert material_problems([{"index": 0, "material": "ABS"}], parse_status({})) == []


def test_job_fits_respects_target_and_setting():
    status = sim_status()
    job = {"target_printer_id": None, "meta": {"tools": [{"index": 0, "material": "ABS"}]}}
    printer = {"id": 1, "tags": ["left"]}
    assert not job_fits(job, printer, status, match_materials=True)
    assert job_fits(job, printer, status, match_materials=False)
    assert not job_fits({**job, "target_printer_id": 2}, printer, status, match_materials=False)
    assert job_fits({**job, "target_tag": "left"}, printer, status, match_materials=False)
    assert not job_fits({**job, "target_tag": "right"}, printer, status, match_materials=False)
