# Changelog

## 0.5.0

Quiet hours, browser alerts, and fixes from a fourth bug check.

### Downloads

| System | File | How to run |
|---|---|---|
| Windows 10/11 (64-bit) | `u1farm-0.5.0-windows-x64.zip` | Unzip and double-click `u1farm.exe`. |
| macOS (Apple silicon) | `u1farm-0.5.0-macos-arm64.dmg` | Drag **U1 Farm** to Applications, then open it. |
| macOS, command line | `u1farm-0.5.0-macos-arm64.tar.gz` | Run `xattr -d com.apple.quarantine u1farm` once, then `./u1farm`. |
| Linux (x64) | `u1farm-0.5.0-linux-x64.tar.gz` | `./u1farm --open` |
| Linux (arm64, Raspberry Pi 4/5 64-bit) | `u1farm-0.5.0-linux-arm64.tar.gz` | `./u1farm --host 0.0.0.0 --token <secret>` |
| Docker (amd64 + arm64) | `ghcr.io/kbaker827/u1-print-farm:0.5.0` | See `docker-compose.yml` |
| Python 3.11+ (any OS) | `u1farm-0.5.0-py3-none-any.whl` | `pip install u1farm-0.5.0-py3-none-any.whl` |

Check downloads against `SHA256SUMS.txt`. The data folder is upgraded on
first start. **Docker:** add `TZ=<your time zone>` (for example
`TZ=America/New_York`) to your `.env` so quiet hours use your local time.

### Fixed

- **Stock-firmware camera could show a broken picture**: the U1 rewrites
  `monitor.jpg` in place, so a read could catch half a frame. A frame
  without its JPEG end is now read again (up to three tries).
- **A farm that could not be reached filled the screen with errors**: every
  poll showed "Failed to fetch". The dashboard now says "Lost contact with
  the farm" once, and "Back in touch" when it answers again.
- ntfy notifications for **job started** and **service due** had no icon.

### New

- **Quiet hours**: no job starts on its own between two times you set (for
  example 22:00 to 07:00). The queue shows when they end. **Dispatch now**
  still starts jobs.
  They follow the farm server's clock, which Settings shows. **Docker:** set
  `TZ` (for example `TZ=America/New_York`) or the container runs on UTC; the
  image now includes time zone data.
- **Browser alerts**: an optional system notification for the events you
  picked, while the dashboard is in a background tab.
- A dashboard in a background tab only fetches the farm state, every 15
  seconds, and no camera pictures or statistics. It catches up at once when
  you come back to it.

## 0.4.0

Fixes from a third bug check, and service reminders and whole-queue controls.

### Downloads

| System | File | How to run |
|---|---|---|
| Windows 10/11 (64-bit) | `u1farm-0.4.0-windows-x64.zip` | Unzip and double-click `u1farm.exe`. |
| macOS (Apple silicon) | `u1farm-0.4.0-macos-arm64.dmg` | Drag **U1 Farm** to Applications, then open it. |
| macOS, command line | `u1farm-0.4.0-macos-arm64.tar.gz` | Run `xattr -d com.apple.quarantine u1farm` once, then `./u1farm`. |
| Linux (x64) | `u1farm-0.4.0-linux-x64.tar.gz` | `./u1farm --open` |
| Linux (arm64, Raspberry Pi 4/5 64-bit) | `u1farm-0.4.0-linux-arm64.tar.gz` | `./u1farm --host 0.0.0.0 --token <secret>` |
| Docker (amd64 + arm64) | `ghcr.io/kbaker827/u1-print-farm:0.4.0` | See `docker-compose.yml` |
| Python 3.11+ (any OS) | `u1farm-0.4.0-py3-none-any.whl` | `pip install u1farm-0.4.0-py3-none-any.whl` |

Check downloads against `SHA256SUMS.txt`. The data folder is upgraded on
first start. After upgrading from 0.3.0, force-reload the dashboard once
(Ctrl+F5, or Cmd+Shift+R on a Mac).

### Fixed

- **A printer disabled in the middle of a print lost its Pause, Cancel and
  E-stop buttons**: its card only said "Disabled". A disabled printer now
  shows its real state (and its controls) until the print is over, with a
  "disabled" tag.
- **Moving a job down could lower its priority**: with two high-priority
  jobs and a normal one, "move down" on the first made it normal. It now
  stays in its priority group.
- **After an upgrade, browsers could run old cached dashboard scripts**
  against the new page, so new controls were missing. Dashboard files are
  now checked again on every load. *Upgrading from 0.3.0: force-reload the
  dashboard once (Ctrl+F5, or Cmd+Shift+R on a Mac).*
- The queue list was rebuilt every two seconds even when nothing changed,
  which could swallow a click or interrupt dragging a job.
- A print the farm had seen running, whose result was then lost (the
  printer restarted and kept no history), was reported as "the printer did
  not start the job" and counted no printing time. It now says the result
  is unknown and keeps its printing time.
- A saved printer API key could not be removed from the dashboard.

### New

- **Service reminders**: set a number of print hours per printer; its card
  asks for a service when they are reached, and **Done** starts the count
  again. A `maintenance_due` notification can be turned on.
- **Activity log kept across restarts** (the newest 500 entries).
- **Hold all / Release all** and **Clear** for the whole queue.
- A **job started** notification (`dispatched`) can be turned on.

## 0.3.0

Fixes from a second bug check, and four new features.

### Downloads

| System | File | How to run |
|---|---|---|
| Windows 10/11 (64-bit) | `u1farm-0.3.0-windows-x64.zip` | Unzip and double-click `u1farm.exe`. |
| macOS (Apple silicon) | `u1farm-0.3.0-macos-arm64.dmg` | Drag **U1 Farm** to Applications, then open it. |
| macOS, command line | `u1farm-0.3.0-macos-arm64.tar.gz` | Run `xattr -d com.apple.quarantine u1farm` once, then `./u1farm`. |
| Linux (x64) | `u1farm-0.3.0-linux-x64.tar.gz` | `./u1farm --open` |
| Linux (arm64, Raspberry Pi 4/5 64-bit) | `u1farm-0.3.0-linux-arm64.tar.gz` | `./u1farm --host 0.0.0.0 --token <secret>` |
| Docker (amd64 + arm64) | `ghcr.io/kbaker827/u1-print-farm:0.3.0` | See `docker-compose.yml` |
| Python 3.11+ (any OS) | `u1farm-0.3.0-py3-none-any.whl` | `pip install u1farm-0.3.0-py3-none-any.whl` |

Check downloads against `SHA256SUMS.txt`. Upgrading from 0.2.x needs no
steps: the data folder is upgraded on first start.

### Fixed

- **A print that ended while the farm was not watching could be recorded as
  failed**: if the printer was restarted afterwards (switched off overnight,
  for example), its status no longer showed the print, and the job failed
  with "the printer did not start the job" and no filament. The farm now
  reads the printer's own job history and records the real result, end time
  and filament.
- **Deleting a file erased its print history** and took its jobs out of the
  statistics and filament totals. Deleted files now keep their history;
  "Print again" is replaced by "file deleted".
- A job that never started counted the whole time from sending it until the
  farm gave up as printing time, which inflated printing time and
  utilisation (by days, if the farm was off meanwhile).
- The daily statistics could skip or repeat a date around a daylight saving
  change.
- A job could be sent to a group name that no printer can have (for example
  with `!` or `/`); it then waited forever. Such names are now refused.

### New

- **Restart Klipper** on a printer in an error state, for example after an
  emergency stop.
- **Hold** a queued job: it keeps its place but is not sent until released.
  `/api/summary` reports `held`.
- **Export CSV** of the history (`GET /api/history.csv`). Cells that a
  spreadsheet would run as a formula are escaped.
- Printer cards show when the print should finish; the queue shows its total
  printing time (held jobs not counted).

## 0.2.1

### Fixed

- **The dashboard did not load from the Python package or the Docker image
  of 0.2.0**: its JavaScript files were left out of the package. The
  Windows, macOS and Linux apps were not affected. The release now checks
  that every dashboard file is in the package and the image.

### New

- **macOS app**: `u1farm-0.2.1-macos-arm64.dmg` holds **U1 Farm.app**. Drag it
  to Applications and double-click it: the farm runs in the background and
  the dashboard opens in your browser. Opening it again shows the dashboard,
  and **Settings → Quit U1 Farm** stops it. The app is not signed with an
  Apple developer ID: the first time, allow it in System Settings → Privacy &
  Security ("Open Anyway").
- `u1farm --app` runs the same desktop mode on any system: output goes to
  `u1farm.log` in the data folder, and the dashboard can stop the farm.

### Downloads

| System | File | How to run |
|---|---|---|
| Windows 10/11 (64-bit) | `u1farm-0.2.1-windows-x64.zip` | Unzip and double-click `u1farm.exe`. |
| macOS (Apple silicon) | `u1farm-0.2.1-macos-arm64.dmg` | Drag **U1 Farm** to Applications, then open it. |
| macOS, command line | `u1farm-0.2.1-macos-arm64.tar.gz` | Run `xattr -d com.apple.quarantine u1farm` once, then `./u1farm`. |
| Linux (x64) | `u1farm-0.2.1-linux-x64.tar.gz` | `./u1farm --open` |
| Linux (arm64, Raspberry Pi 4/5 64-bit) | `u1farm-0.2.1-linux-arm64.tar.gz` | `./u1farm --host 0.0.0.0 --token <secret>` |
| Docker (amd64 + arm64) | `ghcr.io/kbaker827/u1-print-farm:0.2.1` | See `docker-compose.yml` |
| Python 3.11+ (any OS) | `u1farm-0.2.1-py3-none-any.whl` | `pip install u1farm-0.2.1-py3-none-any.whl` |

Check downloads against `SHA256SUMS.txt`. Upgrading from 0.2.0 needs no
steps; from 0.1.0, see the 0.2.0 notes.

## 0.2.0

Fixes from a full bug check, and eight new features.

### Downloads

| System | File | How to run |
|---|---|---|
| Windows 10/11 (64-bit) | `u1farm-0.2.0-windows-x64.zip` | Unzip and double-click `u1farm.exe`. |
| macOS (Apple silicon) | `u1farm-0.2.0-macos-arm64.tar.gz` | Run `xattr -d com.apple.quarantine u1farm` once, then `./u1farm`. |
| Linux (x64) | `u1farm-0.2.0-linux-x64.tar.gz` | `./u1farm --open` |
| Linux (arm64, Raspberry Pi 4/5 64-bit) | `u1farm-0.2.0-linux-arm64.tar.gz` | `./u1farm --host 0.0.0.0 --token <secret>` |
| Docker (amd64 + arm64) | `ghcr.io/kbaker827/u1-print-farm:0.2.0` | See `docker-compose.yml` |
| Python 3.11+ (any OS) | `u1farm-0.2.0-py3-none-any.whl` | `pip install u1farm-0.2.0-py3-none-any.whl` |

A v0.1.0 data folder is upgraded on first start. Check downloads against
`SHA256SUMS.txt`.

### New

- **Send from the slicer**: U1 Farm answers the OctoPrint upload API. In
  Snapmaker Orca, add a physical printer with host type OctoPrint, the farm's
  address and the access token as API key; "Upload and print" queues the file.
- **Notifications** to ntfy, Discord or any webhook (JSON, so Home Assistant
  webhook triggers work), with a choice of events and a test button.
- **Printer groups** (tags): filter the dashboard by group and send a job to
  "any printer in group X". **Mark beds clear** clears every waiting printer
  at once.
- **Job priority** (high, normal, low) and optional **colour matching**: a job
  only goes to a printer whose loaded colours are close to the sliced ones.
- **Statistics**: jobs, success rate, printing time, utilisation and filament
  per day and per printer, for 7, 30 or 90 days.
- **Spoolman**: pick a spool for each toolhead; finished jobs take their
  filament off those spools.
- **Find printers**: scans the local network (or a network you enter, up to a
  /22) for U1s and adds them in one click.
- **Prometheus metrics** at `/metrics` and a small JSON summary at
  `/api/summary` for Home Assistant REST sensors.

### Fixed

- A job could be printed twice when the start command timed out but the
  printer had started it. Each attempt now has its own file name, and an
  unconfirmed start is settled by watching the printer instead of requeueing.
- A print that ended while the farm could not see the printer (offline or
  the farm stopped) could leave its bed marked clear.
- Two dispatches could claim the same job, and a claim could be left stuck in
  "starting" after a crash.
- Removing a printer left its running job and its pinned queued jobs behind.
- Odd or malformed printer replies (NaN temperatures, wrong types) could stop
  polling of that printer.
- Changing a printer's address kept using the old connection.
- Uploads larger than the limit were read in full before being refused.
- `/metrics` and the OctoPrint API follow the same token and Origin rules as
  `/api`.
- Dashboard: polling loops could double after a token change; a stale reply
  could overwrite a newer one; cards no longer redraw under the pointer while
  you click them; dropping several files queues them together; the token
  dialog checks the token before keeping it and can no longer be dismissed;
  thumbnails are cached and pruned; the page no longer scrolls sideways on
  narrow screens; no web fonts are loaded from outside.
- `docker-compose.yml` no longer ships a default token: set `U1FARM_TOKEN` in
  `.env`.
- IPv6 listen addresses open the right dashboard URL.
- A printer that was disabled, re-enabled or moved to another address must
  have its bed confirmed clear again, since the farm could not see it.

### Upgrading from 0.1.0

Every printer's bed must be marked clear once after the upgrade: the farm
cannot know what was printed while it was on the old version.

### Known limits

- Tested against simulated printers only; not yet on real U1 hardware.
  Watch your first prints.
- No Intel macOS build. On an Intel Mac, use the Python package.

## 0.1.0

First release.

### Downloads

| System | File | How to run |
|---|---|---|
| Windows 10/11 (64-bit) | `u1farm-0.1.0-windows-x64.zip` | Unzip and double-click `u1farm.exe`. |
| macOS (Apple silicon) | `u1farm-0.1.0-macos-arm64.tar.gz` | See "macOS" below. |
| Linux (x64) | `u1farm-0.1.0-linux-x64.tar.gz` | `./u1farm --open` |
| Linux (arm64, Raspberry Pi 4/5 64-bit) | `u1farm-0.1.0-linux-arm64.tar.gz` | `./u1farm --host 0.0.0.0 --token <secret>` |
| Docker (amd64 + arm64) | `ghcr.io/kbaker827/u1-print-farm:0.1.0` | See `docker-compose.yml` |
| Python 3.11+ (any OS, including Intel Macs) | `u1farm-0.1.0-py3-none-any.whl` | `pip install u1farm-0.1.0-py3-none-any.whl` |

Started with no options, the app opens the dashboard at http://127.0.0.1:8420.
Data is kept in `~/.u1farm`.

The apps are not code-signed:
- **Windows**: SmartScreen may warn. Click "More info", then "Run anyway".
- **macOS**: run `xattr -d com.apple.quarantine u1farm` in the unpacked
  folder once, then `./u1farm`.

Check a download against `SHA256SUMS.txt`.

### Features

- Live dashboard for every U1: state, progress, layer, time left, bed and
  nozzle temperatures, filament in all four toolheads, camera.
- Job queue: copies, drag-and-drop order, pin a job to one printer.
- Auto-dispatch to idle printers whose bed is marked clear, only if the
  loaded filament types match the job's toolheads.
- Pause, resume, cancel, emergency stop; history with "print again".
- Files the farm uploads are deleted from the printer when their job ends.
- Localhost-only by default; access token for network use.
- `python -m u1farm.simulator` for trying it without printers.

### Known limits

- Tested against simulated printers only; not yet on real U1 hardware.
  Watch your first prints.
- No Intel macOS build. On an Intel Mac, use the Python package.
