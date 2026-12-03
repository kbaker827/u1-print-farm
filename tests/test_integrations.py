"""Tests for the 0.2.0 features: slicer upload, notifications, Spoolman,
discovery, groups, priority, colour matching, statistics and metrics."""

import ipaddress
import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import u1farm.discovery as discovery
from tests.conftest import SimFleet, make_gcode
from tests.test_farm import ready_printer, tick
from u1farm.api import create_app
from u1farm.db import Database
from u1farm.farm import Farm, filament_used
from u1farm.matching import colors_match, material_problems
from u1farm.notify import Notifier, build_request
from u1farm.spoolman import Spoolman
from u1farm.status import parse_status
from u1farm.simulator import SimPrinter


class Recorder:
    """An HTTP transport that records requests and answers from a table."""

    def __init__(self, answers: dict[str, httpx.Response] | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.answers = answers or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for prefix, response in self.answers.items():
            if str(request.url).startswith(prefix):
                return response
        return httpx.Response(200, json={})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def add_job_with_grams(farm: Farm, **kwargs) -> int:
    stored = f"f{time.monotonic_ns()}.gcode"
    (farm.files_dir / stored).write_text(make_gcode(estimate="10m"))
    meta = {"tools": [{"index": 0, "material": "PLA", "color": "#FF5A1F", "grams": 12.5},
                      {"index": 2, "material": "PETG", "color": "#2F5BEA", "grams": 3.1}]}
    fid = farm.db.add_file("part.gcode", stored, 10, meta, False)["id"]
    return farm.db.add_jobs(fid, 1, None, **kwargs)[0]


@pytest.fixture
def app_client(tmp_path: Path, fleet: SimFleet):
    recorder = Recorder()
    found = [{"host": "10.0.0.9", "port": 80, "klippy_state": "ready", "is_u1": True}]

    async def prober(host: str, port: int):
        return next((f for f in found if f["host"] == host), None)

    app = create_app(tmp_path / "data", client_factory=fleet.factory, run_farm=False,
                     http_transport=recorder.transport, prober=prober)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        client.recorder = recorder
        client.farm = app.state.farm
        yield client


# Slicer upload ------------------------------------------------------------

def test_octoprint_upload_and_print(app_client: TestClient):
    assert "OctoPrint" in app_client.get("/api/version").json()["text"]
    resp = app_client.post("/api/files/local", files={"file": ("cube.gcode", make_gcode().encode())},
                           data={"print": "true"})
    assert resp.status_code == 201 and resp.json()["done"] and resp.json()["queued"]
    assert [j["file_name"] for j in app_client.get("/api/state").json()["queue"]] == ["cube.gcode"]
    resp = app_client.post("/api/files/local", files={"file": ("lib.gcode", make_gcode().encode())})
    assert resp.json()["queued"] is False and len(app_client.get("/api/files").json()) == 2


def test_octoprint_api_key_is_the_token(tmp_path: Path, fleet: SimFleet):
    app = create_app(tmp_path / "data", token="s3cret", client_factory=fleet.factory, run_farm=False)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        assert client.get("/api/version").status_code == 401
        assert client.get("/api/version", headers={"X-Api-Key": "s3cret"}).status_code == 200
        assert client.get("/metrics").status_code == 401
        assert client.get("/metrics", headers={"Authorization": "Bearer s3cret"}).status_code == 200


# Notifications ------------------------------------------------------------

def test_notification_formats():
    event = {"kind": "job_failed", "message": "part on A: failed", "printer_id": 1,
             "printer": {"name": "A"}, "job": {"id": 3, "file_name": "part.gcode"}}
    webhook = build_request({"type": "webhook", "url": "u"}, event)["json"]
    assert webhook["event"] == "job_failed" and webhook["printer"] == "A" and webhook["job_id"] == 3
    ntfy = build_request({"type": "ntfy", "url": "u"}, event)
    assert ntfy["content"] == b"part on A: failed" and ntfy["headers"]["Priority"] == "high"
    assert "part on A" in build_request({"type": "discord", "url": "u"}, event)["json"]["content"]


async def test_notifier_sends_chosen_events(farm: Farm, db: Database):
    recorder = Recorder({"https://bad.example": httpx.Response(500)})
    notifier = Notifier(farm, recorder.transport)
    farm.listeners.append(notifier)
    db.update_settings({"notifications": [
        {"type": "webhook", "url": "https://hooks.example/x"},
        {"type": "ntfy", "url": "https://ntfy.example/farm"},
        {"type": "discord", "url": "https://bad.example/hook"},
    ], "notify_events": ["job_done"]})
    farm.log("job_done", "part on A: done", 1)
    farm.log("queued", "not notified")
    await farm.wait_for_background()
    await notifier.close()
    assert [r.url.host for r in recorder.requests] == ["hooks.example", "ntfy.example", "bad.example"]
    assert json.loads(recorder.requests[0].content)["event"] == "job_done"


def test_notification_settings_and_test_button(app_client: TestClient):
    bad = app_client.patch("/api/settings", json={"notifications": [{"type": "webhook", "url": "ftp://x"}]})
    assert bad.status_code == 422
    targets = [{"type": "ntfy", "url": "https://ntfy.example/farm/"}]
    saved = app_client.patch("/api/settings", json={"notifications": targets,
                                                    "notify_events": ["job_done", "print_end"]})
    assert saved.json()["notifications"][0]["url"] == "https://ntfy.example/farm"
    assert app_client.patch("/api/settings", json={"notify_events": ["nope"]}).status_code == 422
    result = app_client.post("/api/notifications/test", json={"notifications": targets}).json()
    assert result["results"][0]["error"] is None
    assert app_client.recorder.requests[-1].content == b"Test notification from U1 Farm"


# Spoolman -----------------------------------------------------------------

def test_filament_used_scales_by_progress():
    job = {"meta": {"tools": [{"index": 0, "grams": 10}, {"index": 1, "grams": None}]}}
    assert filament_used(job, 0.5) == {0: 5.0}


async def test_finished_job_books_filament_in_spoolman(farm: Farm, fleet: SimFleet, db: Database):
    recorder = Recorder()
    farm.listeners.append(Spoolman(farm, recorder.transport))
    db.update_settings({"spoolman_url": "http://spoolman.local:7912", "match_materials": False})
    printer = ready_printer(farm, fleet, speed=1e6)
    db.update_printer(printer["id"], {"spools": {"0": 5, "2": 7}})
    job_id = add_job_with_grams(farm)
    await tick(farm)
    await tick(farm)
    assert db.get_job(job_id)["status"] == "done" and db.get_job(job_id)["filament_grams"] == 15.6
    puts = {(r.url.path, json.loads(r.content)["use_weight"]) for r in recorder.requests}
    assert puts == {("/api/v1/spool/5/use", 12.5), ("/api/v1/spool/7/use", 3.1)}


async def test_spoolman_failure_is_logged(farm: Farm, db: Database):
    recorder = Recorder({"http://sm": httpx.Response(404, text="no spool")})
    spoolman = Spoolman(farm, recorder.transport)
    farm.listeners.append(spoolman)
    db.update_settings({"spoolman_url": "http://sm"})
    farm.log("job_done", "x", 1, printer={"id": 1, "name": "A", "spools": {"0": 9}},
             tool_grams={0: 2.0})
    await farm.wait_for_background()
    await spoolman.close()
    assert farm.events[0]["kind"] == "spoolman_error"


def test_spoolman_spool_list(app_client: TestClient):
    assert app_client.get("/api/spoolman/spools").status_code == 400
    app_client.patch("/api/settings", json={"spoolman_url": "http://sm:7912/"})
    app_client.recorder.answers["http://sm:7912/api/v1/spool"] = httpx.Response(200, json=[{
        "id": 4, "remaining_weight": 800.5,
        "filament": {"name": "Basic", "material": "PLA", "color_hex": "ff5a1f",
                     "vendor": {"name": "Acme"}},
    }])
    spools = app_client.get("/api/spoolman/spools").json()
    assert spools == [{"id": 4, "name": "Acme Basic", "material": "PLA", "color": "#FF5A1F",
                       "remaining_weight": 800.5}]
    pid = app_client.post("/api/printers", json={"name": "A", "host": "u1-a"}).json()["id"]
    saved = app_client.patch(f"/api/printers/{pid}", json={"spools": {"0": 4, "1": None}})
    assert saved.json()["spools"] == {"0": 4}
    assert app_client.patch(f"/api/printers/{pid}", json={"spools": {"7": 1}}).status_code == 422


# Discovery ----------------------------------------------------------------

def test_parse_network():
    assert str(discovery.parse_network("192.168.1.77/24")) == "192.168.1.0/24"
    for bad in ("8.8.8.0/24", "10.0.0.0/8", "nonsense"):
        with pytest.raises(ValueError):
            discovery.parse_network(bad)


async def test_scan_skips_known_printers_and_sorts_u1_first():
    async def prober(host: str, port: int):
        if host.endswith((".5", ".7", ".9")):
            return {"host": host, "port": port, "klippy_state": "ready", "is_u1": host != "10.1.2.5"}
        return None

    found = await discovery.scan([ipaddress.ip_network("10.1.2.0/28")], prober=prober,
                                 skip=frozenset({"10.1.2.9"}))
    # each host once, on the first port that answered
    assert [(f["host"], f["port"]) for f in found] == [("10.1.2.7", 80), ("10.1.2.5", 80)]


async def test_probe_recognises_a_u1(monkeypatch):
    from u1farm.moonraker import MoonrakerClient
    from u1farm.simulator import create_simulator

    def client(host, port, timeout):
        return MoonrakerClient(host, port, transport=httpx.ASGITransport(app=create_simulator()))

    monkeypatch.setattr(discovery, "MoonrakerClient", client)
    result = await discovery.probe("10.0.0.3", 80)
    assert result == {"host": "10.0.0.3", "port": 80, "klippy_state": "ready", "is_u1": True}


def test_local_networks_are_private_slash_24s():
    for network in discovery.local_networks():
        assert network.prefixlen == 24 and network.is_private


def test_discover_endpoint(app_client: TestClient):
    found = app_client.post("/api/discover", json={"network": "10.0.0.0/28"}).json()
    assert found["networks"] == ["10.0.0.0/28"] and found["found"][0]["host"] == "10.0.0.9"
    assert app_client.post("/api/discover", json={"network": "1.2.3.0/24"}).status_code == 400


# Groups, priority, bulk clear, colours ---------------------------------------

def test_priority_orders_the_queue(db: Database):
    fid = db.add_file("a.gcode", "a.stored", 1, {}, False)["id"]
    low = db.add_jobs(fid, 1, None, priority=-1)[0]
    normal = db.add_jobs(fid, 1, None)[0]
    high = db.add_jobs(fid, 1, None, priority=1)[0]
    assert [j["id"] for j in db.queued_jobs()] == [high, normal, low]
    db.move_job(low, high)  # dragging a job above another takes its priority
    assert [j["id"] for j in db.queued_jobs()] == [low, high, normal]
    assert db.get_job(low)["priority"] == 1


async def test_group_job_goes_to_a_printer_in_the_group(farm: Farm, fleet: SimFleet, db: Database):
    ready_printer(farm, fleet, "u1-a")
    right = ready_printer(farm, fleet, "u1-b")
    db.update_printer(right["id"], {"tags": ["right bay"]})
    job_id = add_job_with_grams(farm, target_tag="right bay")
    db.update_settings({"match_materials": False})
    await tick(farm)
    assert db.get_job(job_id)["printer_id"] == right["id"]


def test_groups_priority_and_bulk_clear_over_the_api(app_client: TestClient, fleet: SimFleet):
    fleet.add("u1-a")
    fleet.add("u1-b")
    a = app_client.post("/api/printers", json={"name": "A", "host": "u1-a", "tags": ["left", " left"]})
    assert a.json()["tags"] == ["left"]
    assert app_client.post("/api/printers", json={"name": "C", "host": "c", "tags": ["<b>"]}).status_code == 422
    b = app_client.post("/api/printers", json={"name": "B", "host": "u1-b"}).json()
    app_client.portal.call(app_client.farm.tick)
    states = {p["name"]: p["farm_state"] for p in app_client.get("/api/state").json()["printers"]}
    assert states == {"A": "needs_clear", "B": "needs_clear"}
    assert app_client.post("/api/printers/bed-clear", json={"printer_ids": [b["id"]]}).json() == {
        "cleared": [b["id"]]}
    assert app_client.post("/api/printers/bed-clear", json={}).json() == {"cleared": [a.json()["id"]]}

    fid = app_client.post("/api/files", files={"file": ("p.gcode", make_gcode().encode())}).json()["id"]
    job = app_client.post("/api/jobs", json={"file_id": fid, "target_tag": "left", "priority": 1})
    job_id = job.json()["job_ids"][0]
    queued = app_client.get("/api/state").json()["queue"][0]
    assert queued["target_tag"] == "left" and queued["priority"] == 1
    assert queued["fits"] in ([], [a.json()["id"]])
    patched = app_client.patch(f"/api/jobs/{job_id}", json={"priority": -1, "set_target": True,
                                                             "target_tag": None})
    assert patched.json()["priority"] == -1 and patched.json()["target_tag"] is None
    assert app_client.patch(f"/api/jobs/{job_id}", json={"priority": 5}).status_code == 422


def test_colour_matching():
    assert colors_match("#FF5A1F", "#FF5A20") and colors_match(None, "#000000")
    assert not colors_match("#FF0000", "#0000FF")
    status = parse_status(SimPrinter().status())  # T0 is orange PLA
    tools = [{"index": 0, "material": "PLA", "color": "#1B1A17"}]
    assert material_problems(tools, status) == []
    assert "colour" in material_problems(tools, status, match_colors=True)[0]


# Statistics and metrics ---------------------------------------------------

async def test_stats_metrics_and_summary(tmp_path: Path, fleet: SimFleet):
    fleet.add("u1-a", speed=1e6)
    app = create_app(tmp_path / "data", client_factory=fleet.factory, run_farm=False)
    farm: Farm = app.state.farm
    printer = farm.db.add_printer("A", "u1-a", 80, None)
    farm.db.set_bed_clear(printer["id"], True)
    farm.db.update_settings({"match_materials": False})
    add_job_with_grams(farm)
    await tick(farm)
    await tick(farm)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        stats = client.get("/api/stats?days=7").json()
        assert stats["totals"]["done"] == 1 and stats["totals"]["success_rate"] == 1.0
        assert stats["printers"][0]["filament_grams"] == 15.6 and len(stats["daily"]) == 7
        assert stats["daily"][-1]["done"] == 1
        text = client.get("/metrics").text
        assert 'u1farm_printer_up{printer="A",printer_id="1"} 1' in text
        assert 'u1farm_jobs{status="done"} 1' in text
        assert "u1farm_filament_used_grams 15.6" in text
        assert client.get("/api/summary").json()["needs_clear"] == 1
    await farm.stop()


def test_bad_addresses_are_refused(app_client: TestClient):
    for url in ("http://[", "http://a:99999999", "http://:80/x"):
        resp = app_client.patch("/api/settings", json={"spoolman_url": url})
        assert resp.status_code == 422, url
        resp = app_client.post("/api/notifications/test",
                               json={"notifications": [{"type": "webhook", "url": url}]})
        assert resp.status_code == 422, url


async def test_send_reports_an_invalid_url_instead_of_raising():
    from u1farm.notify import Notifier
    from u1farm.spoolman import Spoolman, SpoolmanError

    farm = type("F", (), {})()
    error = await Notifier(farm).send({"type": "webhook", "url": "http://["},
                                      {"kind": "test", "message": "x"})
    assert error
    with pytest.raises(SpoolmanError):
        await Spoolman(farm).spools("http://[")


def test_discovery_refuses_loopback_and_link_local():
    for bad in ("127.0.0.0/24", "169.254.1.0/24", "0.0.0.0/24", "100.64.0.0/24"):
        with pytest.raises(ValueError):
            discovery.parse_network(bad)
    assert str(discovery.parse_network("172.20.1.0/24")) == "172.20.1.0/24"
