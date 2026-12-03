"""Running U1 Farm as a double-clicked desktop app (the macOS .app).

There is no terminal: output goes to a log file in the data folder, a second
launch opens the dashboard of the farm that is already running, and problems
are shown in a dialog.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FILE = "u1farm.log"
LOG_BYTES = 1_000_000
LOG_BACKUPS = 2
PROBE_TIMEOUT = 2.0

_LOGGER = logging.getLogger(__name__)


def log_to_file(data_dir: Path) -> Path:
    """Send all logging to a rotating file in the data folder."""
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / LOG_FILE
    handler = RotatingFileHandler(path, maxBytes=LOG_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    return path


def running_farm(url: str) -> str | None:
    """The version of the U1 Farm already answering at url, or None."""
    try:
        with urllib.request.urlopen(f"{url}api/info", timeout=PROBE_TIMEOUT) as resp:  # noqa: S310 - local http URL we built
            info = json.load(resp)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    version = info.get("version") if isinstance(info, dict) else None
    return version if isinstance(version, str) else None


def alert(message: str) -> None:
    """Show a message in a dialog (macOS), or log it where no dialog is possible."""
    _LOGGER.error("%s", message)
    osascript = shutil.which("osascript")
    if sys.platform != "darwin" or not osascript:
        return
    script = f"display alert \"U1 Farm\" message {json.dumps(message, ensure_ascii=False)} as critical"
    try:
        subprocess.run([osascript, "-e", script], check=False, timeout=600)  # noqa: S603 - fixed program, quoted text
    except (OSError, subprocess.SubprocessError):
        _LOGGER.exception("could not show the alert")
