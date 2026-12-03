<p align="center">
  <img src="docs/logo.svg" alt="U1 Farm" width="560">
</p>

<p align="center">
  <a href="https://github.com/kbaker827/u1-print-farm/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/kbaker827/u1-print-farm?color=ff5a1f"></a>
  <a href="https://github.com/kbaker827/u1-print-farm/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/kbaker827/u1-print-farm/actions/workflows/tests.yml/badge.svg"></a>
  <a href="https://github.com/kbaker827/u1-print-farm/pkgs/container/u1-print-farm"><img alt="Docker image" src="https://img.shields.io/badge/docker-ghcr.io-1b1a17?logo=docker"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/github/license/kbaker827/u1-print-farm?color=1b1a17"></a>
</p>


A print farm manager for **Snapmaker U1** printers. Watch every printer on
one screen, keep a queue of jobs, and send the next job to the next free U1
that has the right filament loaded.

It runs on **Windows, macOS and Linux** as a small local web app. You can
also run it headless in **Docker** on a Raspberry Pi or a home server, then
open the dashboard from any browser on your network.

<p align="center">
  <img src="docs/screenshot.png" alt="The U1 Farm dashboard: six printers printing, paused, waiting for the bed to be cleared, ready and offline, with the job queue on the right" width="900">
</p>

> Not affiliated with or endorsed by Snapmaker. It has been tested against a
> simulated U1, not yet against real hardware. Watch your first prints.

## Features

- **Live dashboard**: state, progress, layer, time left, bed and all four
  nozzle temperatures, and the filament type and colour in each of the U1's
  four toolheads.
- **Job queue**: drag-and-drop ordering, N copies at once, pin a job to one
  printer or let it go to any printer.
- **Auto-dispatch**: when a printer is idle and its bed is marked clear, the
  next job that fits is uploaded and started.
- **Filament matching**: a job only goes to a printer whose loaded filament
  type matches each toolhead the job uses. Reads the slicer's settings from
  the G-code (Snapmaker Orca, OrcaSlicer, PrusaSlicer and similar).
- **Bed-clear interlock**: a printer never starts a new job until someone
  confirms that the last print was removed.
- **Controls**: pause, resume, cancel and emergency stop.
- **Camera**: snapshots from the printer's camera. Works with stock firmware
  (`monitor.jpg`) and with Extended Firmware (`/webcam/`).
- **Tidy printers**: files the farm uploads are deleted from the printer
  when their job ends.
- **Library and history**: thumbnails from the G-code, estimated times, and
  a history of finished, failed and cancelled prints with "print again".

## Download

Get the latest release from the
[Releases page](https://github.com/kbaker827/u1-print-farm/releases/latest).
No Python needed:

| System | File | Run it |
|---|---|---|
| Windows 10/11 | `u1farm-…-windows-x64.zip` | Unzip it and double-click `u1farm.exe`. |
| macOS, Apple silicon | `u1farm-…-macos-arm64.tar.gz` | Unpack it. Run `xattr -d com.apple.quarantine u1farm` once (the app is not signed), then `./u1farm`. |
| Linux x64 | `u1farm-…-linux-x64.tar.gz` | `./u1farm --open` |
| Linux arm64 (Raspberry Pi 4/5) | `u1farm-…-linux-arm64.tar.gz` | `./u1farm --host 0.0.0.0 --token <secret>` |

Started with no options, the app opens the dashboard at
<http://127.0.0.1:8420>. Data (an SQLite database and the uploaded G-code)
is kept in `~/.u1farm`. Change this with `--data-dir`. On Windows,
SmartScreen may warn about the unsigned app: click "More info", then
"Run anyway".

### Docker (amd64 and arm64)

```bash
docker run -d --name u1farm --restart unless-stopped -p 8420:8420 \
  -v u1farm-data:/data -e U1FARM_TOKEN=change-me \
  ghcr.io/kbaker827/u1-print-farm:latest
```

Or set the token in [docker-compose.yml](docker-compose.yml) and run
`docker compose up -d`.

### With Python (any OS, including Intel Macs)

Needs Python 3.11 or newer.

```bash
pip install git+https://github.com/kbaker827/u1-print-farm.git
u1farm --open
```

## Use it

1. **Add printers.** Click **+ Printer** and enter each U1's IP address
   (shown on the printer under Settings → Network). The port is 80 unless you
   changed it. Leave the API key empty unless you set one in Moonraker.
2. **Upload G-code.** Slice in Snapmaker Orca as usual and export the
   `.gcode`. Drop it on the queue panel, then choose the number of copies and
   the printer.
3. **Mark beds clear.** A printer shows **Clear bed** after every print.
   Remove the part and click **Bed is clear**. The printer then takes the next
   job that fits.

Turn **Auto-dispatch** off to stop sending new jobs. Prints that are already
running are not affected. **Dispatch now** checks for ready printers
immediately.

## Network access

By default U1 Farm only listens on this computer. To open it to your LAN,
set an access token:

```bash
u1farm --host 0.0.0.0 --token "a-long-random-secret"
```

The dashboard asks for the token once and keeps it in the browser. Every
`/api` request needs it as `Authorization: Bearer <token>`. Do not expose U1
Farm to the internet: it controls heaters and motors.

| Option       | Variable       | Default        |
|--------------|----------------|----------------|
| `--host`     | `U1FARM_HOST`  | `127.0.0.1`    |
| `--port`     | `U1FARM_PORT`  | `8420`         |
| `--data-dir` | `U1FARM_DATA`  | `~/.u1farm`    |
| `--token`    | `U1FARM_TOKEN` | none           |

## Try it without printers

A simulator serves fake U1s that print sped up:

```bash
python -m u1farm.simulator --count 3     # printers on 127.0.0.1:7125-7127
u1farm --open                            # add them with host 127.0.0.1
```

## Releasing

Set the version in `pyproject.toml` and `u1farm/__init__.py`, add a section
to `CHANGELOG.md`, then push a tag such as `v0.2.0`. The release workflow
tests everything, builds the Windows, macOS and Linux apps, the Python
package and the Docker image, and publishes the release.

## Development

```bash
git clone https://github.com/kbaker827/u1-print-farm.git
cd u1-print-farm
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[test]"
pytest --cov=u1farm
```

How it works is in [docs/DESIGN.md](docs/DESIGN.md). The dashboard is plain
HTML, CSS and JavaScript in `u1farm/static`, with no build step.

## Related

- [ha-snapmaker-u1](https://github.com/kbaker827/ha-snapmaker-u1): Home
  Assistant integration for the U1.

## License

MIT
