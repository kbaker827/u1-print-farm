# Changelog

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
