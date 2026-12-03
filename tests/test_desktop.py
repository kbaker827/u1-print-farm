"""The desktop-app mode used by the macOS app (--app)."""

import http.server
import json
import logging
import socket
import threading
from pathlib import Path
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient

import u1farm.__main__ as cli
from u1farm import desktop
from u1farm.api import create_app


@pytest.fixture
def info_server():
    """A local HTTP server answering /api/info like a running farm."""
    body = {"version": "9.9.9", "token_required": False}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            data = json.dumps(body).encode()
            self.send_response(200 if self.path == "/api/info" else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, body
    server.shutdown()
    server.server_close()


def test_running_farm_finds_a_farm(info_server):
    server, _ = info_server
    assert desktop.running_farm(f"http://127.0.0.1:{server.server_port}/") == "9.9.9"


def test_running_farm_ignores_other_programs(info_server):
    server, body = info_server
    body.clear()
    body["hello"] = "world"
    assert desktop.running_farm(f"http://127.0.0.1:{server.server_port}/") is None


def test_running_farm_when_nothing_answers():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]  # closed again: nothing listens there
    assert desktop.running_farm(f"http://127.0.0.1:{port}/") is None


def test_log_to_file(tmp_path: Path):
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    try:
        path = desktop.log_to_file(tmp_path / "data")
        logging.getLogger("u1farm.test").info("hello from the app")
        for handler in root.handlers:
            handler.flush()
        assert "hello from the app" in path.read_text(encoding="utf-8")
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers[:], level = saved
        root.setLevel(level)


def test_alert_only_logs_off_macos(monkeypatch, caplog):
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    ran = []
    monkeypatch.setattr(desktop.subprocess, "run", lambda *a, **k: ran.append(a))
    with caplog.at_level(logging.ERROR):
        desktop.alert("something broke")
    assert "something broke" in caplog.text
    assert not ran


def test_alert_shows_a_dialog_on_macos(monkeypatch):
    monkeypatch.setattr(desktop.sys, "platform", "darwin")
    monkeypatch.setattr(desktop.shutil, "which", lambda name: "/usr/bin/osascript")
    ran = []
    monkeypatch.setattr(desktop.subprocess, "run", lambda cmd, **k: ran.append(cmd))
    desktop.alert('Port "8420" is busy')
    assert ran[0][0] == "/usr/bin/osascript"
    assert '"Port \\"8420\\" is busy"' in ran[0][2]


def test_port_free():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        assert not cli.port_free("127.0.0.1", port)
    assert cli.port_free("127.0.0.1", port)


# Quitting from the dashboard ---------------------------------------------------

def test_quit_is_only_offered_by_the_desktop_app(tmp_path: Path):
    app = create_app(tmp_path / "data", run_farm=False)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        assert client.get("/api/info").json()["can_quit"] is False
        assert client.post("/api/quit").status_code == 404


def test_quit_stops_the_desktop_app(tmp_path: Path):
    calls = []
    app = create_app(tmp_path / "data", run_farm=False, on_quit=lambda: calls.append(1))
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        assert client.get("/api/info").json()["can_quit"] is True
        assert client.post("/api/quit").json() == {"stopping": True}
        assert calls == [1]


def test_quit_needs_the_token(tmp_path: Path):
    app = create_app(tmp_path / "data", token="s3cret", run_farm=False, on_quit=lambda: None)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        assert client.post("/api/quit").status_code == 401
        resp = client.post("/api/quit", headers={"Origin": "http://evil.example",
                                                 "Authorization": "Bearer s3cret"})
        assert resp.status_code == 403


# Starting in desktop-app mode --------------------------------------------------

class FakeServer:
    instances: ClassVar[list["FakeServer"]] = []
    can_listen = True

    def __init__(self, config):
        self.config = config
        self.should_exit = False
        self.started = False
        FakeServer.instances.append(self)

    def run(self):
        if not FakeServer.can_listen:
            raise SystemExit(3)  # what uvicorn does when the port is taken
        self.started = True


@pytest.fixture
def no_server(monkeypatch):
    FakeServer.instances.clear()
    FakeServer.can_listen = True
    monkeypatch.setattr(cli.uvicorn, "Server", FakeServer)
    opened = []
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    monkeypatch.setattr(cli.threading, "Timer", lambda delay, fn, args: type(
        "T", (), {"start": lambda self: fn(*args), "cancel": lambda self: None})())
    monkeypatch.setattr(cli.desktop, "log_to_file", lambda data_dir: data_dir / "u1farm.log")
    return opened


def test_app_mode_starts_and_can_quit(tmp_path: Path, no_server):
    cli.main(["--app", "--port", "8499", "--data-dir", str(tmp_path / "d")])
    server = FakeServer.instances[0]
    assert no_server == ["http://127.0.0.1:8499/"]
    app = server.config.app
    with TestClient(app, base_url="http://127.0.0.1:8499") as client:
        client.post("/api/quit")
    assert server.should_exit is True


def test_app_mode_hands_over_to_a_running_farm(tmp_path: Path, no_server, monkeypatch):
    monkeypatch.setattr(cli, "port_free", lambda host, port: False)
    monkeypatch.setattr(cli.desktop, "running_farm", lambda url: "0.2.0")
    cli.main(["--app", "--port", "8499", "--data-dir", str(tmp_path / "d")])
    assert no_server == ["http://127.0.0.1:8499/"]
    assert FakeServer.instances == []


def test_app_mode_reports_a_busy_port(tmp_path: Path, no_server, monkeypatch):
    monkeypatch.setattr(cli, "port_free", lambda host, port: False)
    monkeypatch.setattr(cli.desktop, "running_farm", lambda url: None)
    alerts = []
    monkeypatch.setattr(cli.desktop, "alert", alerts.append)
    with pytest.raises(SystemExit):
        cli.main(["--app", "--port", "8499", "--data-dir", str(tmp_path / "d")])
    assert "in use" in alerts[0]


def test_app_mode_reports_a_start_failure(tmp_path: Path, no_server, monkeypatch):
    def broken(*args, **kwargs):
        raise PermissionError("no access to the data folder")

    monkeypatch.setattr(cli, "create_app", broken)
    alerts = []
    monkeypatch.setattr(cli.desktop, "alert", alerts.append)
    with pytest.raises(SystemExit):
        cli.main(["--app", "--port", "8499", "--data-dir", str(tmp_path / "d")])
    assert "no access" in alerts[0]


def test_terminal_mode_cannot_quit(tmp_path: Path, no_server):
    cli.main(["--port", "8499", "--data-dir", str(tmp_path / "d")])
    app = FakeServer.instances[0].config.app
    with TestClient(app, base_url="http://127.0.0.1:8499") as client:
        assert client.post("/api/quit").status_code == 404
    assert no_server == []  # no --open: no browser


def test_app_mode_reports_a_port_taken_while_starting(tmp_path: Path, no_server, monkeypatch):
    FakeServer.can_listen = False
    alerts = []
    monkeypatch.setattr(cli.desktop, "alert", alerts.append)
    with pytest.raises(SystemExit):
        cli.main(["--app", "--port", "8499", "--data-dir", str(tmp_path / "d")])
    assert "could not listen" in alerts[0]


def test_package_data_covers_every_dashboard_file():
    """pip installs (and the Docker image) get only what package-data lists."""
    import fnmatch
    import tomllib

    root = Path(__file__).parent.parent
    patterns = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]["u1farm"]
    static = root / "u1farm" / "static"
    files = [p.relative_to(root / "u1farm").as_posix() for p in static.rglob("*") if p.is_file()]
    assert files
    missing = [f for f in files if not any(fnmatch.fnmatch(f, pat) and f.count("/") == pat.count("/")
                                           for pat in patterns)]
    assert missing == []
