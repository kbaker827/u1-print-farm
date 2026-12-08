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

Queued jobs are taken by priority (high, normal, low), then queue order.

A job fits a printer when:

- it has no target, targets that printer, or targets a group (tag) the
  printer is in, and
- for every toolhead the job uses, the printer has filament loaded in that
  slot and its material type matches (case-insensitive). If a printer reports
  no filament information at all, the material check is skipped. Material
  matching can be turned off in Settings.

With colour matching on, each loaded colour must also be close to the
sliced colour (RGB distance of 80 or less), so near shades count as the
same.

A job is claimed in the database (status `starting`) before its upload
begins, so it can never be sent to two printers. Uploads run in the
background, so a slow upload does not stop the other printers being polled.

Each attempt at a job uploads a file with its own name,
`u1farm_<job>-<attempt>-<stamp>_<name>.gcode`, so a retry never mistakes
an old attempt's file for its own. The stamp comes from the job's creation
time, so a job id reused after the history is cleared gets a new name too.

When an upload or start fails, the farm works out what happened before
deciding:

- If the printer reports our file printing, the job counts as started.
- If the file was uploaded and the start error is ambiguous (the request was
  sent but no reply came), the job is marked started but unconfirmed. Normal
  tracking then settles it: it finishes if the file runs, or fails if the
  file never shows up. It is never requeued, so it cannot print twice.
- Otherwise the job goes back to the queue with the error, and that printer
  is held back from dispatch for a minute. The bed-clear flag is restored
  only if the printer answered and is idle.

A claim left in `starting` (for example after a crash mid-dispatch) is
released back to the queue.

Whether a printer was printing is stored, so a print that ends while the
printer is unreachable or the farm is stopped still clears the bed-clear
flag. A farm job is only finished on a state that belongs to its own file;
if the file never shows up on the printer within 10 minutes, the job fails.

A print can also end while the farm is not looking, and a printer
restarted afterwards reports nothing about it. So when a farm job's file is
no longer on the printer's status, and the print has ended or the 10
minutes have passed, the farm looks the file up in Moonraker's job history
(`/server/history/list`, the newest 50 entries). A `completed`, `cancelled`
or error entry settles the job, with the printer's end time and, for a job
that did not finish, the share of filament it used. Without an entry the
rules above apply. A job that never started gets no start time, so it adds
no printing time to the statistics.

A job whose own file the farm has seen printing is marked as such, so if
its result is later lost it is reported as unknown, not as never started.

A disabled printer gets no new jobs, but while it still prints (or is in
an error state) the dashboard shows that state and its controls.

A held job stays in the queue but dispatch skips it. Deleting a file only
marks it deleted, so the history and statistics of its jobs remain; it
cannot be printed again until it is uploaded again.

If a printer comes back after being unseen for over a minute, the farm
compares Moonraker's last job start time with when it last saw the printer.
A job that started in the gap clears the bed-clear flag, so a print the
farm never saw still needs a person to clear the bed. If the printer's
history cannot be read, the flag is cleared anyway. The check runs before
the printer's new status is published, so no dispatch can see it ready in
the meantime. Disabling or re-enabling a printer, or changing its address,
also clears the flag, and so does upgrading from 0.1.0 (once).

When a farm job ends (or a start fails after the upload), the farm deletes
its `u1farm_…` file from the printer, so the U1's storage
does not fill up. Files the farm did not upload are never touched.

## Quiet hours

`quiet_start` and `quiet_end` ("HH:MM" on the farm server's clock, which in
Docker is UTC unless `TZ` is set; may run past midnight) stop the poll loop's automatic dispatch. "Dispatch now" ignores
them: a person is there to watch the start. The bed-clear interlock applies
either way.

## Events and integrations

Every farm event (job done, failed or cancelled, dispatch error, printer
error or offline, any print ending) is logged and passed to listeners with
the job, the printer and the filament used per toolhead:

- **Notifier** posts the events the user picked to ntfy, Discord or
  webhooks, in the background.
- **Spoolman** takes the grams used off the spool set for each toolhead.
  Failed and cancelled jobs count the fraction that printed.

The farm also answers the OctoPrint upload API (`/api/version`,
`/api/files/local`) so slicers can send files, and serves `/api/stats`,
`/api/summary` and Prometheus `/metrics`. Discovery probes private IPv4
networks (at most a /22) on ports 80 and 7125 for Moonraker and checks for
the U1's four filament slots.

## Access

With no token, only requests addressed to `127.0.0.1`, `localhost` or `::1`
are served (this blocks DNS rebinding), and API requests from another site's
page (a different `Origin`) are refused.

With a token, the dashboard sends it only in the `Authorization` header.
Slicers may send it as `X-Api-Key`. `/metrics` and the OctoPrint routes
are protected the same way as `/api`.
Images are fetched the same way and shown as blob URLs, so the token never
appears in a URL, browser history or a proxy log. A `?token=` query is not
accepted.

## Camera

`/webcam/snapshot.jpg` is used when the printer has it (Extended Firmware).
On stock firmware the farm sends `camera.start_monitor` over Moonraker's
WebSocket and serves `/server/files/camera/monitor.jpg`.
The camera service rewrites that file in place, so a read can catch half a
frame; a frame without the JPEG end marker is read again, up to three times.

## Not in scope (yet)

- Slicing, or 3MF files (slice first, upload G-code).
- Printer control beyond pause, resume, cancel and emergency stop (no
  jogging or temperature setting).
- User accounts beyond one shared access token.
