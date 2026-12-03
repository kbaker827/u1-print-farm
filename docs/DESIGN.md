# U1 Farm design

## Goal

Run several Snapmaker U1 printers as one farm from one screen: see every
printer at a glance, keep a queue of print jobs, and send the next job to the
next free printer that has the right filament loaded.

## Shape

One Python process (FastAPI + uvicorn) does three things:

1. **Polls each printer** over its Moonraker HTTP API every few seconds
   (`/printer/objects/query`). Polling keeps the code small and is fine for
   farms of a few dozen printers.
2. **Dispatches jobs**: when a printer is idle and an operator has marked its
   bed clear, the first queued job that fits is uploaded
   (`/server/files/upload`) and started (`/printer/print/start`).
3. **Serves the web dashboard** (plain HTML, CSS and JavaScript, no build
   step) and a JSON API.

It runs the same on Windows, macOS and Linux (`pip install` and `u1farm`),
or headless in Docker. By default it listens on `127.0.0.1` only. To open it
to the LAN, set an access token.

Data lives in one SQLite file plus a folder of uploaded G-code, in a data
folder you choose (`--data-dir`, default `~/.u1farm`).

## Printer state, as the farm sees it

| Farm state   | Meaning                                                      |
|--------------|--------------------------------------------------------------|
| `offline`    | The printer did not answer.                                  |
| `printing`   | A print is running (from the farm or started elsewhere).     |
| `paused`     | A print is paused.                                           |
| `needs_clear`| A print finished, failed or was cancelled; the bed is not confirmed clear. |
| `ready`      | Idle and the bed is confirmed clear: it can take a job.      |
| `error`      | Klipper is in shutdown or error.                             |

The bed-clear flag is the safety interlock: the farm never starts a print on
a printer whose bed has not been confirmed clear by a person since its last
print. Any print that ends clears the flag, even one started outside the
farm.

## Jobs

Uploading a `.gcode` file reads the slicer metadata (estimated time,
filament type, colour and use per toolhead, and the embedded thumbnail).
Adding it to the queue with N copies creates N queue entries.

A job fits a printer when:

- it has no target printer, or targets that printer, and
- for every toolhead the job uses, the printer has filament loaded in that
  slot and its material type matches (case-insensitive). If a printer reports
  no filament information at all, the material check is skipped. Material
  matching can be turned off in Settings.

Colour is shown but not enforced.

A job is claimed in the database (status `starting`) before its upload
begins, so it can never be sent to two printers. Uploads run in the
background, so a slow upload does not stop the other printers being polled.

If an upload or start fails, the job goes back to the queue with the error
and that printer is held back from dispatch for a minute. If the start
command fails but the printer did start the file (for example, the reply
timed out), the job counts as started.

Whether a printer was printing is stored, so a print that ends while the
printer is unreachable or the farm is stopped still clears the bed-clear
flag. A farm job is only finished on a state that belongs to its own file;
if the file never shows up on the printer within 10 minutes, the job fails.

When a farm job ends (or a start fails after the upload), the farm deletes
its `u1farm_<job>_<name>.gcode` file from the printer, so the U1's storage
does not fill up. Files the farm did not upload are never touched.

## Access

With no token, only requests addressed to `127.0.0.1`, `localhost` or `::1`
are served (this blocks DNS rebinding), and API requests from another site's
page (a different `Origin`) are refused.

With a token, the dashboard sends it only in the `Authorization` header.
Images are fetched the same way and shown as blob URLs, so the token never
appears in a URL, browser history or a proxy log. A `?token=` query is not
accepted.

## Camera

`/webcam/snapshot.jpg` is used when the printer has it (Extended Firmware).
On stock firmware the farm sends `camera.start_monitor` over Moonraker's
WebSocket and serves `/server/files/camera/monitor.jpg`.

## Not in scope (yet)

- Slicing, or 3MF files (slice first, upload G-code).
- Spoolman integration.
- User accounts beyond one shared access token.
