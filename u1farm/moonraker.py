"""A small Moonraker client for one Snapmaker U1."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import httpx

from .status import QUERY_OBJECTS, PrinterStatus, parse_status

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = 8.0
UPLOAD_TIMEOUT = 600.0
# Starting a print can make Klipper busy for a while before it answers
START_TIMEOUT = 60.0
SNAPSHOT_PATH = "/webcam/snapshot.jpg"
MONITOR_PATH = "/server/files/camera/monitor.jpg"
MONITOR_WAIT_SECONDS = 6.0
MONITOR_FRESH_SECONDS = 10.0
# The camera service rewrites monitor.jpg in place, so a read can catch half a frame
FRAME_ATTEMPTS = 3
FRAME_RETRY_DELAY = 0.2
JPEG_START = bytes((0xFF, 0xD8))
JPEG_END = bytes((0xFF, 0xD9))
# How many of the printer's newest history entries are searched for a farm job
HISTORY_LOOKUP = 50


class PrinterError(Exception):
    """The printer refused a request or could not be reached.

    ``status_code`` is the HTTP status when the printer answered with an error.
    ``ambiguous`` is True when the request was sent but no answer came back
    (a timeout or a dropped connection): it may or may not have taken effect.
    """

    def __init__(
        self, message: str, status_code: int | None = None, ambiguous: bool = False
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.ambiguous = ambiguous


def is_whole_jpeg(data: bytes) -> bool:
    """True when the bytes hold a JPEG with both its start and end markers.

    The end marker may be followed by padding or an older frame's tail, so it
    is looked for anywhere after the start.
    """
    return data.startswith(JPEG_START) and data.rfind(JPEG_END) >= len(JPEG_START)


class MoonrakerClient:
    def __init__(
        self,
        host: str,
        port: int = 80,
        api_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = REQUEST_TIMEOUT,
    ) -> None:
        self.host = host
        self.port = port
        headers = {"X-Api-Key": api_key} if api_key else {}
        self._http = httpx.AsyncClient(
            base_url=self.base_url, headers=headers, timeout=timeout, transport=transport
        )
        self._api_key = api_key

    @property
    def base_url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host and not self.host.startswith("[") else self.host
        return f"http://{host}" if self.port == 80 else f"http://{host}:{self.port}"

    async def close(self) -> None:
        await self._http.aclose()

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            resp = await self._http.request(method, path, **kwargs)
        except httpx.HTTPError as err:
            never_sent = isinstance(err, (httpx.ConnectError, httpx.ConnectTimeout))
            raise PrinterError(
                f"{self.host}: {err.__class__.__name__}: {err}", ambiguous=not never_sent
            ) from err
        if resp.status_code >= 400:
            detail = resp.text[:200]
            try:
                detail = resp.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                pass
            raise PrinterError(f"{self.host}: HTTP {resp.status_code}: {detail}", resp.status_code)
        return resp

    async def query_status(self) -> PrinterStatus:
        params = "&".join(QUERY_OBJECTS)
        resp = await self._request("GET", f"/printer/objects/query?{params}")
        try:
            status = resp.json()["result"]["status"]
        except (ValueError, KeyError, TypeError) as err:
            raise PrinterError(f"{self.host}: unexpected status reply", resp.status_code) from err
        return parse_status(status)

    async def server_info(self) -> dict:
        """Moonraker's /server/info result (used to recognise a printer)."""
        resp = await self._request("GET", "/server/info")
        try:
            result = resp.json()["result"]
        except (ValueError, KeyError, TypeError) as err:
            raise PrinterError(f"{self.host}: not a Moonraker reply", resp.status_code) from err
        if not isinstance(result, dict):
            raise PrinterError(f"{self.host}: not a Moonraker reply", resp.status_code)
        return result

    async def last_job_start(self) -> float | None:
        """When the newest print in the printer's history began (None if it has none)."""
        resp = await self._request("GET", "/server/history/list", params={"limit": 1, "order": "desc"})
        try:
            jobs = resp.json()["result"]["jobs"]
        except (ValueError, KeyError, TypeError) as err:
            raise PrinterError(f"{self.host}: unexpected history reply", resp.status_code) from err
        if not jobs or not isinstance(jobs[0], dict):
            return None
        start = jobs[0].get("start_time")
        return float(start) if isinstance(start, (int, float)) else None

    async def history_entry(self, filename: str) -> dict | None:
        """The newest entry in the printer's job history for a file, or None."""
        resp = await self._request(
            "GET", "/server/history/list", params={"limit": HISTORY_LOOKUP, "order": "desc"}
        )
        try:
            jobs = resp.json()["result"]["jobs"]
        except (ValueError, KeyError, TypeError) as err:
            raise PrinterError(f"{self.host}: unexpected history reply", resp.status_code) from err
        if not isinstance(jobs, list):
            raise PrinterError(f"{self.host}: unexpected history reply", resp.status_code)
        return next(
            (j for j in jobs if isinstance(j, dict) and j.get("filename") == filename), None
        )

    async def upload(self, path: Path, remote_name: str) -> None:
        with path.open("rb") as fh:
            await self._request(
                "POST",
                "/server/files/upload",
                files={"file": (remote_name, fh, "application/octet-stream")},
                data={"root": "gcodes"},
                timeout=UPLOAD_TIMEOUT,
            )

    async def delete_file(self, remote_name: str) -> None:
        """Delete a file from the printer's gcodes folder; a missing file is fine."""
        try:
            await self._request("DELETE", f"/server/files/gcodes/{quote(remote_name)}")
        except PrinterError as err:
            if "HTTP 404" not in str(err):
                raise

    async def start_print(self, remote_name: str) -> None:
        await self._request(
            "POST", "/printer/print/start", params={"filename": remote_name}, timeout=START_TIMEOUT
        )

    async def pause(self) -> None:
        await self._request("POST", "/printer/print/pause")

    async def resume(self) -> None:
        await self._request("POST", "/printer/print/resume")

    async def cancel(self) -> None:
        await self._request("POST", "/printer/print/cancel")

    async def emergency_stop(self) -> None:
        await self._request("POST", "/printer/emergency_stop")

    async def firmware_restart(self) -> None:
        """Restart Klipper, e.g. after an emergency stop or an error shutdown."""
        await self._request("POST", "/printer/firmware_restart", timeout=START_TIMEOUT)

    # Camera -------------------------------------------------------------

    async def snapshot(self) -> bytes:
        """One JPEG frame from the printer's camera."""
        try:
            resp = await self._request("GET", SNAPSHOT_PATH)
            if resp.headers.get("content-type", "").startswith("image/"):
                return resp.content
        except PrinterError:
            pass
        return await self._monitor_frame()

    async def _monitor_age(self) -> float | None:
        try:
            resp = await self._request("HEAD", MONITOR_PATH)
        except PrinterError:
            return None
        modified = resp.headers.get("last-modified")
        if not modified:
            return None
        try:
            # Compare with the printer's own clock when it sends one, so a
            # printer whose clock is off still counts its frames as fresh
            served = resp.headers.get("date")
            now = parsedate_to_datetime(served).timestamp() if served else time.time()
            return now - parsedate_to_datetime(modified).timestamp()
        except (TypeError, ValueError):
            return None

    async def _monitor_frame(self) -> bytes:
        """Stock firmware: ask for frames over the WebSocket, then read monitor.jpg."""
        age = await self._monitor_age()
        if age is None or age > MONITOR_FRESH_SECONDS:
            await self._start_camera_monitor()
            deadline = time.monotonic() + MONITOR_WAIT_SECONDS
            while time.monotonic() < deadline:
                await asyncio.sleep(0.5)
                age = await self._monitor_age()
                if age is not None and age <= MONITOR_FRESH_SECONDS:
                    break
            else:
                raise PrinterError(f"{self.host}: the camera sent no new frame")
        return await self._read_monitor()

    async def _read_monitor(self) -> bytes:
        """Read monitor.jpg, again when the read caught a frame being written."""
        problem = "no reply"
        for attempt in range(FRAME_ATTEMPTS):
            if attempt:
                await asyncio.sleep(FRAME_RETRY_DELAY)
            try:
                data = (await self._request("GET", MONITOR_PATH)).content
            except PrinterError as err:
                if not err.ambiguous:  # refused or unreachable: retrying will not help
                    raise
                problem = str(err)
                continue
            if is_whole_jpeg(data):
                return data
            problem = f"{len(data)} bytes without a JPEG end"
        raise PrinterError(f"{self.host}: camera frame incomplete after "
                           f"{FRAME_ATTEMPTS} tries ({problem})")

    async def _start_camera_monitor(self) -> None:
        import websockets  # imported here so tests without a printer never need it

        url = self.base_url.replace("http://", "ws://") + "/websocket"
        headers = {"X-Api-Key": self._api_key} if self._api_key else None
        message = {
            "jsonrpc": "2.0",
            "method": "camera.start_monitor",
            "params": {"domain": "lan", "interval": 0, "req_id": 1},
            "id": 1,
        }
        try:
            async with websockets.connect(
                url, additional_headers=headers, open_timeout=REQUEST_TIMEOUT
            ) as ws:
                await ws.send(json.dumps(message))
        except (TimeoutError, OSError, websockets.WebSocketException) as err:
            raise PrinterError(f"{self.host}: camera WebSocket failed: {err}") from err
