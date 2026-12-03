"""Command line: ``u1farm`` or ``python -m u1farm``."""

from __future__ import annotations

import argparse
import logging
import os
import socket
import threading
import webbrowser
from pathlib import Path
from typing import NoReturn

import uvicorn

from . import __version__, desktop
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
    parser.add_argument("--app", action="store_true",
                        help="run as a desktop app: log to a file, open the dashboard, "
                             "allow quitting from the dashboard")
    parser.add_argument("--version", action="version", version=__version__)
    return parser.parse_args(argv)


def dashboard_url(host: str, port: int) -> str:
    """The address to open in a browser for a listen address."""
    if host in ("0.0.0.0", "::", ""):  # noqa: S104 - a comparison, not a bind
        host = "127.0.0.1"
    if ":" in host:
        host = f"[{host.strip('[]')}]"
    return f"http://{host}:{port}/"


def port_free(host: str, port: int) -> bool:
    """Can this process listen on host:port?"""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        if os.name != "nt":  # on Windows this option would allow sharing a busy port
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host.strip("[]"), port))
        except OSError:
            return False
    return True


def fail(args: argparse.Namespace, message: str) -> NoReturn:
    """Stop with a message: a dialog for the desktop app, the terminal otherwise."""
    if args.app:
        desktop.alert(message)
    raise SystemExit(message)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    data_dir = args.data_dir.expanduser()
    if args.app:
        desktop.log_to_file(data_dir)
    else:
        logging.basicConfig(level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.host not in LOCAL_HOSTS and not args.token:
        fail(args, "Listening on the network needs an access token: add --token <secret> "
                   "or set U1FARM_TOKEN.")
    url = dashboard_url(args.host, args.port)
    if args.app and not port_free(args.host, args.port):
        # Opened again while running: show the farm that is already there
        version = desktop.running_farm(url)
        if version:
            logging.getLogger(__name__).info("U1 Farm %s is already running: opening %s", version, url)
            webbrowser.open(url)
            return
        fail(args, f"Port {args.port} is in use by another program, so U1 Farm cannot start.")

    server: uvicorn.Server | None = None

    def quit_farm() -> None:
        if server is not None:
            server.should_exit = True

    try:
        app = create_app(data_dir, token=args.token, on_quit=quit_farm if args.app else None)
    except Exception as err:  # the data folder cannot be used, for example
        logging.getLogger(__name__).exception("U1 Farm could not start")
        fail(args, f"U1 Farm could not start: {err}")
    browser = threading.Timer(1.5, webbrowser.open, (url,))
    if args.open or args.app:
        browser.start()
    logging.getLogger(__name__).info("U1 Farm %s on %s (data in %s)", __version__, url, data_dir)
    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, log_level="warning",
                                           log_config=None if args.app else uvicorn.config.LOGGING_CONFIG))
    try:
        server.run()
    except SystemExit:  # uvicorn exits this way when it cannot listen
        if server.started:
            raise
    if not server.started:  # it could not listen, e.g. another program took the port meanwhile
        browser.cancel()
        fail(args, f"U1 Farm could not listen on {args.host}:{args.port}. Is it in use?")


if __name__ == "__main__":
    main()
