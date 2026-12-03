from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import SimFleet, make_gcode
from u1farm.api import create_app


@pytest.fixture
def client(tmp_path: Path, fleet: SimFleet) -> TestClient:
    fleet.add("u1-a")
    app = create_app(tmp_path / "data", client_factory=fleet.factory, run_farm=False)
    with TestClient(app, base_url="http://127.0.0.1:8420") as test_client:
        yield test_client


def upload(client: TestClient, name: str = "part.gcode", text: str | None = None) -> dict:
    resp = client.post("/api/files", files={"file": (name, (text or make_gcode()).encode())})
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_dashboard_is_served(client: TestClient):
    resp = client.get("/")
    assert resp.status_code == 200 and "U1 Farm" in resp.text
    script = client.get("/js/main.js")
    assert script.status_code == 200 and "javascript" in script.headers["content-type"]
    assert client.get("/api/info").json()["token_required"] is False


def test_add_printer_validates_host(client: TestClient):
    bad = client.post("/api/printers", json={"name": "x", "host": "http://1.2.3.4/"})
    assert bad.status_code == 422
    good = client.post("/api/printers", json={"name": " U1 A ", "host": "u1-a", "api_key": "k"})
    assert good.status_code == 201
    body = good.json()
    assert body["name"] == "U1 A" and body["has_api_key"] is True and "api_key" not in body
    assert body["farm_state"] == "offline"  # not polled yet


def test_add_printer_rejects_duplicate(client: TestClient):
    first = client.post("/api/printers", json={"name": "a", "host": "u1-b"})
    assert first.status_code == 201
    again = client.post("/api/printers", json={"name": "a again", "host": "u1-b"})
    assert again.status_code == 409
    assert "already added" in again.json()["detail"]
    other_port = client.post("/api/printers", json={"name": "b", "host": "u1-b", "port": 7125})
    assert other_port.status_code == 201


def test_update_printer_rejects_duplicate_address(client: TestClient):
    first = client.post("/api/printers", json={"name": "a", "host": "u1-a"})
    second = client.post("/api/printers", json={"name": "b", "host": "u1-b"})
    assert first.status_code == second.status_code == 201
    first_id, second_id = first.json()["id"], second.json()["id"]

    clash = client.patch(f"/api/printers/{second_id}", json={"host": "u1-a"})
    assert clash.status_code == 409
    assert "already added" in clash.json()["detail"]

    own = client.patch(f"/api/printers/{first_id}", json={"host": "u1-a", "name": "a renamed"})
    assert own.status_code == 200
    assert own.json()["name"] == "a renamed"

    moved = client.patch(f"/api/printers/{second_id}", json={"host": "u1-c"})
    assert moved.status_code == 200
    assert moved.json()["host"] == "u1-c"


def test_update_and_delete_printer(client: TestClient):
    pid = client.post("/api/printers", json={"name": "a", "host": "u1-a"}).json()["id"]
    resp = client.patch(f"/api/printers/{pid}", json={"enabled": False, "port": 7125})
    assert resp.json()["farm_state"] == "disabled" and resp.json()["port"] == 7125
    assert client.delete(f"/api/printers/{pid}").status_code == 204
    assert client.delete(f"/api/printers/{pid}").status_code == 404


def test_upload_reads_metadata_and_thumbnail(client: TestClient):
    row = upload(client)
    assert row["meta"]["estimated_seconds"] == 3723
    assert [t["material"] for t in row["meta"]["tools"]] == ["PLA", "PETG"]
    thumb = client.get(f"/api/files/{row['id']}/thumbnail")
    assert thumb.status_code == 200 and thumb.content.startswith(b"\x89PNG")


def test_upload_rejects_other_files(client: TestClient):
    resp = client.post("/api/files", files={"file": ("model.stl", b"solid")})
    assert resp.status_code == 400


def test_upload_strips_directories_from_names(client: TestClient):
    assert upload(client, name="../../evil.gcode")["name"] == "evil.gcode"


def test_queue_reorder_and_state(client: TestClient):
    pid = client.post("/api/printers", json={"name": "a", "host": "u1-a"}).json()["id"]
    fid = upload(client)["id"]
    ids = client.post("/api/jobs", json={"file_id": fid, "copies": 2}).json()["job_ids"]
    client.patch(f"/api/jobs/{ids[1]}", json={"move": True, "before_job_id": ids[0]})
    client.patch(f"/api/jobs/{ids[0]}", json={"set_target": True, "target_printer_id": pid})
    state = client.get("/api/state").json()
    assert [j["id"] for j in state["queue"]] == [ids[1], ids[0]]
    assert state["queue"][1]["target_printer_id"] == pid
    assert state["queue"][0]["fits"] == []  # not polled yet, so not online
    client.portal.call(client.app.state.farm.tick)  # bed not clear: polls, sends nothing
    assert client.get("/api/state").json()["queue"][0]["fits"] == [pid]
    assert client.delete(f"/api/files/{fid}").status_code == 409
    for job_id in ids:
        assert client.delete(f"/api/jobs/{job_id}").status_code == 204
    assert client.delete(f"/api/files/{fid}").status_code == 204


def test_queue_unknown_file_or_printer(client: TestClient):
    assert client.post("/api/jobs", json={"file_id": 99}).status_code == 404
    fid = upload(client)["id"]
    assert client.post("/api/jobs", json={"file_id": fid, "target_printer_id": 5}).status_code == 404
    assert client.post("/api/jobs", json={"file_id": fid, "copies": 0}).status_code == 422


def test_dispatch_print_and_actions(client: TestClient, fleet: SimFleet):
    pid = client.post("/api/printers", json={"name": "a", "host": "u1-a"}).json()["id"]
    client.post(f"/api/printers/{pid}/bed-clear", json={"clear": True})
    fid = upload(client)["id"]
    (job_id,) = client.post("/api/jobs", json={"file_id": fid}).json()["job_ids"]

    farm = client.app.state.farm
    client.portal.call(farm.tick)
    client.portal.call(farm.wait_for_background)
    state = client.get("/api/state").json()
    assert state["printers"][0]["farm_state"] == "printing"
    assert state["printers"][0]["job_id"] == job_id
    assert state["active"][0]["id"] == job_id
    assert client.delete(f"/api/jobs/{job_id}").status_code == 409

    assert client.post(f"/api/printers/{pid}/pause").status_code == 200
    assert fleet.printers["u1-a"].state == "paused"
    assert client.post(f"/api/printers/{pid}/resume").status_code == 200
    assert client.post(f"/api/printers/{pid}/cancel").status_code == 200
    assert client.post(f"/api/printers/{pid}/explode").status_code == 422

    client.portal.call(farm.tick)
    client.portal.call(farm.wait_for_background)
    history = client.get("/api/history").json()
    assert history[0]["status"] == "cancelled"
    assert client.post(f"/api/jobs/{job_id}/requeue").status_code == 200
    assert client.get("/api/state").json()["queue"][0]["id"] == job_id
    assert client.delete("/api/history").status_code == 204


def test_action_on_unreachable_printer_is_502(client: TestClient):
    pid = client.post("/api/printers", json={"name": "x", "host": "nowhere"}).json()["id"]
    assert client.post(f"/api/printers/{pid}/pause").status_code == 502
    assert client.get(f"/api/printers/{pid}/snapshot").status_code == 502


def test_settings(client: TestClient):
    assert client.patch("/api/settings", json={"match_materials": False}).json()["match_materials"] is False
    settings = client.get("/api/settings").json()
    assert settings["auto_dispatch"] is True and settings["match_materials"] is False
    assert client.post("/api/dispatch").status_code == 200


def test_token_required(tmp_path: Path, fleet: SimFleet):
    app = create_app(tmp_path / "d", token="s3cret", client_factory=fleet.factory, run_farm=False)
    with TestClient(app) as c:
        assert c.get("/").status_code == 200
        assert c.get("/api/info").json()["token_required"] is True
        assert c.get("/api/state").status_code == 401
        assert c.get("/api/state", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert c.get("/api/state", headers={"Authorization": "Bearer s3cret"}).status_code == 200
        # Never in a URL, where it would end up in history and logs
        assert c.get("/api/state?token=s3cret").status_code == 401


def test_host_validator_is_fast_and_strict():
    import time

    from u1farm.api import valid_host

    start = time.perf_counter()
    assert not valid_host("a" * 60 + "_")
    assert time.perf_counter() - start < 0.05
    assert valid_host("192.168.1.50") and valid_host("u1-bay3.local") and valid_host("fe80::1")
    assert not valid_host("http://x") and not valid_host("a/b") and not valid_host("-bad")


def test_cross_site_requests_are_refused(client: TestClient):
    resp = client.post("/api/dispatch", headers={"Origin": "http://evil.example"})
    assert resp.status_code == 403
    same = client.post("/api/dispatch", headers={"Origin": "http://127.0.0.1:8420"})
    assert same.status_code == 200


def test_other_host_names_need_a_token(tmp_path: Path, fleet: SimFleet):
    app = create_app(tmp_path / "d", client_factory=fleet.factory, run_farm=False)
    with TestClient(app, base_url="http://rebound.example") as c:
        assert c.get("/api/state").status_code == 403
        assert c.get("/").status_code == 403
