"""Command line: ``u1farm`` or ``python -m u1farm``."""

from __future__ import annotations

import argparse
import logging
import os
import threading
import webbrowser
from pathlib import Path

import uvicorn

from . import __version__
from .api import create_app

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="u1farm", description="Snapmaker U1 print farm")
    parser.add_argument("--host", default=os.environ.get("U1FARM_HOST", "127.0.0.1"),
                        help="address to listen on (default 127.0.0.1; 0.0.0.0 for the LAN)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("U1FARM_PORT", "8420")))
    parser.add_argument("--data-dir", type=Path,
                        default=Path(os.environ.get("U1FARM_DATA", Path.home() / ".u1farm")),
                        help="where the database and uploaded files are kept")
    parser.add_argument("--token", default=os.environ.get("U1FARM_TOKEN"),
                        help="access token; required when listening beyond this computer")
    parser.add_argument("--open", action="store_true", help="open the dashboard in a browser")
    parser.add_argument("--version", action="version", version=__version__)
    return parser.parse_args(argv)


def dashboard_url(host: str, port: int) -> str:
    """The address to open in a browser for a listen address."""
    if host in ("0.0.0.0", "::", ""):  # noqa: S104 - a comparison, not a bind
        host = "127.0.0.1"
    if ":" in host:
        host = f"[{host.strip('[]')}]"
    return f"http://{host}:{port}/"


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.host not in LOCAL_HOSTS and not args.token:
        raise SystemExit(
            "Listening on the network needs an access token: add --token <secret> "
            "or set U1FARM_TOKEN."
        )
    app = create_app(args.data_dir.expanduser(), token=args.token)
    url = dashboard_url(args.host, args.port)
    if args.open:
        threading.Timer(1.5, webbrowser.open, (url,)).start()
    logging.getLogger(__name__).info("U1 Farm %s on %s (data in %s)", __version__, url, args.data_dir)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
