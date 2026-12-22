<p align="center">
  <img src="docs/logo.svg" alt="U1 Farm" width="560">
</p>

<p align="center">
  <a href="https://github.com/kbaker827/u1-print-farm/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/kbaker827/u1-print-farm?color=ff5a1f"></a>
  <a href="https://github.com/kbaker827/u1-print-farm/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/kbaker827/u1-print-farm/actions/workflows/tests.yml/badge.svg"></a>
  <a href="https://github.com/kbaker827/u1-print-farm/pkgs/container/u1-print-farm"><img alt="Docker image" src="https://img.shields.io/badge/docker-ghcr.io-1b1a17?logo=docker"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/github/license/kbaker827/u1-print-farm?color=1b1a17"></a>
</p>


[![Buy Me a Coffee](https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png)](https://buymeacoffee.com/goofoo)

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

## What's new in 0.5.0

- **Quiet hours**: no job starts on its own between two times you set (for
  example 22:00 to 07:00). **Dispatch now** still works. Docker users: set
  `TZ` so the times are your local time.
- **Browser alerts**: an optional notification on your computer when a job
  finishes or fails while the dashboard is in a background tab.
- **Steadier camera** on stock firmware: a half-written picture is read
  again instead of shown broken.
- **Calmer errors**: if the farm can't be reached, the dashboard says so once
  instead of on every refresh.
- A dashboard left in a background tab does much less work.

See the [changelog](CHANGELOG.md) for every fix, and for earlier releases.

## Features

- **Live dashboard**: state, progress, layer, time left, bed and all four
  nozzle temperatures, and the filament type and colour in each of the U1's
  four toolheads.
- **Job queue**: drag-and-drop ordering, N copies at once, high/normal/low
  priority, and send a job to one printer, to a group of printers, or to any.
  **Hold** a job (or the whole queue) to keep it without printing it yet. The queue
  shows its total printing time, and each printer card the time its print
  should finish.
- **Send from the slicer**: the farm speaks the OctoPrint upload API, so
  "Upload and print" in Snapmaker Orca puts the file in the queue.
- **Auto-dispatch**: when a printer is idle and its bed is marked clear, the
  next job that fits is uploaded and started. **Quiet hours** (for example
  22:00 to 07:00) stop automatic starts overnight; **Dispatch now** still
  works.
- **Filament matching**: a job only goes to a printer whose loaded filament
  type matches each toolhead the job uses, and optionally whose colours are
  close too. Reads the slicer's settings from the G-code (Snapmaker Orca,
  OrcaSlicer, PrusaSlicer and similar).
- **Bed-clear interlock**: a printer never starts a new job until someone
  confirms that the last print was removed. **Mark beds clear** confirms
  all waiting printers at once.
- **Groups**: tag printers (for example by bay or material) and filter the
  dashboard by group.
- **Find printers**: scans the local network for U1s.
- **Controls**: pause, resume, cancel, emergency stop, and **Restart
  Klipper** after an emergency stop or an error.
- **Service reminders**: a print-hour count per printer, with a reminder
  when its service is due.
- **Camera**: snapshots from the printer's camera. Works with stock firmware
  (`monitor.jpg`) and with Extended Firmware (`/webcam/`).
- **Tidy printers**: files the farm uploads are deleted from the printer
  when their job ends.
- **Library and history**: thumbnails from the G-code, estimated times, and
  a history of finished, failed and cancelled prints with "print again".
  Deleting a file keeps its history and statistics. **Export CSV** downloads
  the history for a spreadsheet.
- **Statistics**: jobs, success rate, printing time, utilisation and
  filament, per day and per printer.
- **Notifications**: ntfy, Discord or any webhook when a job ends, fails or
  a printer has a problem.
- **Spoolman**: filament used by each job is taken off the right spools.
- **Prometheus and Home Assistant**: `/metrics` and `/api/summary`.

## Download

Get the latest release from the
[Releases page](https://github.com/kbaker827/u1-print-farm/releases/latest).
No Python needed:

| System | File | Run it |
|---|---|---|
| Windows 10/11 | `u1farm-…-windows-x64.zip` | Unzip it and double-click `u1farm.exe`. |
| macOS, Apple silicon | `u1farm-…-macos-arm64.dmg` | Open it and drag **U1 Farm** to Applications. See "macOS app" below. |
| macOS, command line | `u1farm-…-macos-arm64.tar.gz` | Unpack it. Run `xattr -d com.apple.quarantine u1farm` once (the app is not signed), then `./u1farm`. |
| Linux x64 | `u1farm-…-linux-x64.tar.gz` | `./u1farm --open` |
| Linux arm64 (Raspberry Pi 4/5) | `u1farm-…-linux-arm64.tar.gz` | `./u1farm --host 0.0.0.0 --token <secret>` |

Started with no options, the app opens the dashboard at
<http://127.0.0.1:8420>. Data (an SQLite database and the uploaded G-code)
is kept in `~/.u1farm`. Change this with `--data-dir`. On Windows,
SmartScreen may warn about the unsigned app: click "More info", then
"Run anyway".

### macOS app

Open the `.dmg` and drag **U1 Farm** onto Applications. The app is not
signed with an Apple developer ID, so the first time macOS says it cannot
check it: click Done, open **System Settings → Privacy & Security**, click
**Open Anyway** next to U1 Farm, then open it again. This is needed once.

U1 Farm then runs in the background (no Dock icon) and opens the dashboard
in your browser. Opening the app again shows the dashboard. To stop it, use
**Settings → Quit U1 Farm**. The log is in `~/.u1farm/u1farm.log`. The app
only serves this Mac; to open the farm to your network, use the command-line
version with `--host` and `--token`.

### Docker (amd64 and arm64)

```bash
docker run -d --name u1farm --restart unless-stopped -p 8420:8420 \
  -v u1farm-data:/data -e U1FARM_TOKEN=change-me -e TZ=America/New_York \
  ghcr.io/kbaker827/u1-print-farm:latest
```

Or use [docker-compose.yml](docker-compose.yml): put
`U1FARM_TOKEN=a-long-random-secret` (and your time zone, such as
`TZ=America/New_York`) in a `.env` file next to it and run
`docker compose up -d`. Without `TZ` the container runs on UTC, so quiet
hours would be off by your UTC offset. Printer discovery cannot see your LAN from inside
Docker's default network, so enter the printers' network (such as
`192.168.1.0/24`) in **Find printers**.

### With Python (any OS, including Intel Macs)

Needs Python 3.11 or newer.

```bash
pip install git+https://github.com/kbaker827/u1-print-farm.git
u1farm --open
```

## Use it

1. **Add printers.** Click **Find printers**, or **+ Printer** and enter each
   U1's IP address (shown on the printer under Settings → Network). The port
   is 80 unless you changed it. Leave the API key empty unless you set one in
   Moonraker.
2. **Upload G-code.** Slice in Snapmaker Orca as usual and export the
   `.gcode`. Drop it on the queue panel, then choose the number of copies and
   the printer.
3. **Mark beds clear.** A printer shows **Clear bed** after every print.
   Remove the part and click **Bed is clear**. The printer then takes the next
   job that fits.

Jobs go out by priority, then in queue order. Turn **Auto-dispatch** off to stop sending new jobs. Prints that are already
running are not affected. **Dispatch now** checks for ready printers
immediately.

## Send from your slicer

In Snapmaker Orca (or OrcaSlicer, PrusaSlicer), add a physical printer:

- **Host type**: OctoPrint
- **Hostname**: the farm's address, such as `http://192.168.1.10:8420`
- **API key**: the farm's access token (anything, if no token is set)

"Upload" adds the file to the library; "Upload and print" also queues one
copy for any printer. Settings in the dashboard shows the exact address.

## Notifications and Home Assistant

In **Settings → Notifications**, add one or more addresses:

- **ntfy**: a topic URL such as `https://ntfy.sh/my-farm`.
- **Discord**: a channel webhook URL.
- **Webhook**: any URL. It gets a JSON `POST` with `event`, `message`,
  `time`, `printer`, `printer_id`, `job_id` and `file`, so a Home Assistant webhook trigger
  (`http://homeassistant:8123/api/webhook/<id>`) works.

Pick which events to send and click **Send a test**.

**Browser alerts**: tick "Also show these as alerts in this browser" to get a
system notification for those events while the dashboard is in a background
tab. Browsers only allow this on https or when the dashboard is opened on the
farm computer itself (`localhost`).

For Home Assistant sensors, a REST sensor can read `/api/summary` (printer
counts by state, queue length). For Prometheus, scrape `/metrics`. Both need
the access token as `Authorization: Bearer <token>` when one is set.

## Spoolman

Set the Spoolman address in **Settings**, then choose a spool for each
toolhead in each printer's settings. When a farm job ends, the filament it
used (from the slicer's estimate, scaled by how far a failed or cancelled
print got) is taken off those spools.

## Network access

By default U1 Farm only listens on this computer. To open it to your LAN,
set an access token:

```bash
u1farm --host 0.0.0.0 --token "a-long-random-secret"
```

The dashboard asks for the token once and keeps it in the browser. Every
`/api` request needs it as `Authorization: Bearer <token>` (or
`X-Api-Key: <token>`, as slicers send it). Do not expose U1
Farm to the internet: it controls heaters and motors. Anyone with the
token can also make the farm send requests to addresses they choose (the
notification test and Spoolman), so only give it to people you trust with
the farm.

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
