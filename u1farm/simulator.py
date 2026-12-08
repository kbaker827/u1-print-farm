"""Simulated Snapmaker U1 printers, for trying the farm without hardware.

``python -m u1farm.simulator --count 3`` serves three fake printers on ports
7125, 7126 and 7127 of 127.0.0.1. Add them to the farm as host 127.0.0.1 with
those ports. Prints run sped up (``--speed``, default 60x).
"""

from __future__ import annotations

import argparse
import asyncio
import time
from dataclasses import dataclass, field

from fastapi import FastAPI, File, Form, HTTPException, UploadFile

from .gcode import parse_text

DEFAULT_SLOTS = (
    ("PLA", "FF5A1FFF"),
    ("PLA", "1B1A17FF"),
    ("PETG", "2F5BEAFF"),
    ("PLA", "F3EFE6FF"),
)

# Filament a simulated job uses, in mm (Moonraker reports history in mm)
SIM_FILAMENT_MM = 1000.0

# Extra printers get these loadouts in turn, so a simulated farm looks mixed
EXTRA_SLOTS = (
    (("PLA", "1B1A17FF"), ("PLA", "F3EFE6FF"), ("PLA", "13855BFF"), ("TPU", "8B5CF6FF")),
    (("PETG", "2F5BEAFF"), ("PETG", "F3EFE6FF"), ("PLA", "FF5A1FFF"), ("PLA", "C97A00FF")),
    (("PLA", "D0312DFF"), ("PLA", "FFFFFFFF"), ("PLA", "1B1A17FF"), ("PLA", "2F5BEAFF")),
    (("PLA", "FF5A1FFF"), ("PETG", "1B1A17FF"), ("PLA", "13855BFF"), ("PLA", "F3EFE6FF")),
)


@dataclass
class SimPrinter:  # mutable on purpose: it is a stand-in for a live machine
    speed: float = 60.0
    slots: list[tuple[str, str]] = field(default_factory=lambda: list(DEFAULT_SLOTS))
    files: dict[str, int] = field(default_factory=dict)  # name → estimated seconds
    state: str = "standby"
    filename: str = ""
    elapsed: float = 0.0
    duration: float = 0.0
    last_tick: float = field(default_factory=time.monotonic)
    klippy: str = "ready"
    history: list[dict] = field(default_factory=list)  # newest first, like Moonraker

    def advance(self) -> None:
        now = time.monotonic()
        if self.state == "printing":
            self.elapsed += (now - self.last_tick) * self.speed
            if self.elapsed >= self.duration:
                self.elapsed, self.state = self.duration, "complete"
                self.finish_history("completed")
        self.last_tick = now

    def finish_history(self, status: str, filament_fraction: float = 1.0) -> None:
        """Close the newest history entry the way Moonraker does when a print ends."""
        if not self.history or self.history[0]["status"] != "in_progress":
            return
        self.history[0] = {
            **self.history[0],
            "status": status,
            "end_time": time.time(),
            "print_duration": self.elapsed,
            "filament_used": SIM_FILAMENT_MM * filament_fraction,
        }

    def status(self) -> dict:
        self.advance()
        progress = self.elapsed / self.duration if self.duration else 0.0
        printing = self.state == "printing"
        extruders = {
            ("extruder" if i == 0 else f"extruder{i}"): {
                "temperature": 220.0 if printing and i == 0 else 26.0,
                "target": 220.0 if printing and i == 0 else 0.0,
            }
            for i in range(4)
        }
        return {
            "webhooks": {"state": self.klippy},
            "print_stats": {
                "state": self.state,
                "filename": self.filename,
                "print_duration": self.elapsed,
                "message": "",
                "info": {"current_layer": int(progress * 120), "total_layer": 120},
            },
            "virtual_sdcard": {"progress": progress},
            "display_status": {"progress": progress, "message": None},
            "heater_bed": {"temperature": 60.0 if printing else 25.0, "target": 60.0 if printing else 0.0},
            "print_task_config": {
                "filament_type": [s[0] for s in self.slots],
                "filament_color_rgba": [s[1] for s in self.slots],
                "filament_exist": [True] * len(self.slots),
            },
            **extruders,
        }


def create_simulator(printer: SimPrinter | None = None) -> FastAPI:
    sim = printer or SimPrinter()
    app = FastAPI(title="Simulated Snapmaker U1")
    app.state.sim = sim

    @app.get("/printer/objects/query")
    def query() -> dict:
        return {"result": {"status": sim.status()}}

    @app.get("/server/info")
    def server_info() -> dict:
        return {"result": {"klippy_state": sim.klippy, "moonraker_version": "simulated"}}

    @app.get("/server/history/list")
    def history(limit: int = 50) -> dict:
        return {"result": {"count": len(sim.history), "jobs": sim.history[:limit]}}

    @app.post("/server/files/upload", status_code=201)
    async def upload(
        file: UploadFile = File(...),  # noqa: B008 - FastAPI's way to declare an upload
        root: str = Form("gcodes"),
    ) -> dict:
        data = (await file.read()).decode("utf-8", "replace")
        sim.files[file.filename or "upload.gcode"] = parse_text(data).estimated_seconds or 1800
        return {"result": "success", "item": {"path": file.filename, "root": root}}

    @app.delete("/server/files/gcodes/{filename}")
    def delete_file(filename: str) -> dict:
        if filename not in sim.files:
            raise HTTPException(404, f"File {filename} does not exist")
        if sim.state in ("printing", "paused") and sim.filename == filename:
            raise HTTPException(403, "File is loaded, DELETE not permitted")
        del sim.files[filename]
        return {"result": {"item": {"path": filename, "root": "gcodes"}, "action": "delete_file"}}

    @app.post("/printer/print/start")
    def start(filename: str) -> dict:
        if sim.state in ("printing", "paused"):
            raise HTTPException(400, "Print already in progress")
        if filename not in sim.files:
            raise HTTPException(404, f"File {filename} does not exist")
        sim.advance()
        sim.state, sim.filename, sim.elapsed = "printing", filename, 0.0
        sim.duration = float(sim.files[filename])
        sim.history.insert(0, {
            "filename": filename, "status": "in_progress", "start_time": time.time(),
            "end_time": None, "print_duration": 0.0, "filament_used": 0.0,
            "metadata": {"filament_total": SIM_FILAMENT_MM},
        })
        return {"result": "ok"}

    @app.post("/printer/print/pause")
    def pause() -> dict:
        sim.advance()
        if sim.state == "printing":
            sim.state = "paused"
        return {"result": "ok"}

    @app.post("/printer/print/resume")
    def resume() -> dict:
        sim.advance()
        if sim.state == "paused":
            sim.state = "printing"
        return {"result": "ok"}

    @app.post("/printer/print/cancel")
    def cancel() -> dict:
        sim.advance()
        if sim.state in ("printing", "paused"):
            sim.state = "cancelled"
            sim.finish_history("cancelled", sim.elapsed / sim.duration if sim.duration else 0.0)
        return {"result": "ok"}

    @app.post("/printer/emergency_stop")
    def estop() -> dict:
        sim.advance()
        if sim.state in ("printing", "paused"):
            sim.finish_history("klippy_shutdown", sim.elapsed / sim.duration if sim.duration else 0.0)
        sim.klippy, sim.state = "shutdown", "error"
        return {"result": "ok"}

    @app.post("/printer/firmware_restart")
    def firmware_restart() -> dict:
        sim.klippy, sim.state, sim.filename = "ready", "standby", ""
        sim.elapsed = sim.duration = 0.0
        return {"result": "ok"}

    return app


async def _serve(count: int, base_port: int, speed: float) -> None:
    import uvicorn

    servers = []
    for i in range(count):
        slots = list(DEFAULT_SLOTS if i == 0 else EXTRA_SLOTS[(i - 1) % len(EXTRA_SLOTS)])
        app = create_simulator(SimPrinter(speed=speed, slots=slots))
        config = uvicorn.Config(app, host="127.0.0.1", port=base_port + i, log_level="warning")
        servers.append(uvicorn.Server(config))
    await asyncio.gather(*(s.serve() for s in servers))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m u1farm.simulator")
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--port", type=int, default=7125, help="port of the first printer")
    parser.add_argument("--speed", type=float, default=60.0, help="how much faster than real time")
    args = parser.parse_args(argv)
    ports = ", ".join(str(args.port + i) for i in range(args.count))
    print(f"Simulated U1 printers on 127.0.0.1 ports {ports}")
    asyncio.run(_serve(args.count, args.port, args.speed))


if __name__ == "__main__":
    main()
