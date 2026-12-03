"""Find Snapmaker U1 printers on the local network.

Scans the computer's own /24 networks (or one network the user names) for
Moonraker, then checks for the U1's filament configuration.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from .moonraker import MoonrakerClient, PrinterError

PROBE_TIMEOUT = 1.5
CONCURRENCY = 64
MAX_HOSTS = 1024
MAX_TARGETS = MAX_HOSTS * 2  # every host on each port
MIN_PREFIX = 22
# Home and office LANs (RFC 1918); not loopback, link-local or "this network"
LAN_NETWORKS = tuple(
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
# The U1 serves Moonraker on port 80; 7125 is the Moonraker default elsewhere
DEFAULT_PORTS = (80, 7125)

Prober = Callable[[str, int], Awaitable[dict[str, Any] | None]]


def _usable(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.version == 4 and ip.is_private and not ip.is_loopback and not ip.is_link_local


def local_addresses() -> list[str]:
    """This computer's private IPv4 addresses. Nothing is sent on the network."""
    found: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(str(info[4][0]))
    except OSError:
        pass
    # Connecting a UDP socket only picks the outgoing interface; no packet is sent
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("10.254.254.254", 9))
            found.add(sock.getsockname()[0])
        except OSError:
            pass
    return sorted(a for a in found if _usable(a))


def local_networks() -> list[ipaddress.IPv4Network]:
    networks = {ipaddress.ip_network(f"{a}/24", strict=False) for a in local_addresses()}
    return sorted(networks)  # type: ignore[arg-type]


def parse_network(text: str) -> ipaddress.IPv4Network:
    """A private IPv4 network of at most 1024 addresses, e.g. 192.168.1.0/24."""
    network = ipaddress.ip_network(text.strip(), strict=False)
    if network.version != 4 or not any(network.subnet_of(lan) for lan in LAN_NETWORKS):
        raise ValueError("enter a private IPv4 network such as 192.168.1.0/24")
    if network.prefixlen < MIN_PREFIX:
        raise ValueError(f"scan at most a /{MIN_PREFIX} (1024 addresses)")
    return network  # type: ignore[return-value]


async def probe(host: str, port: int) -> dict[str, Any] | None:
    """Is a Moonraker printer at host:port, and is it a U1?"""
    client = MoonrakerClient(host, port, timeout=PROBE_TIMEOUT)
    try:
        info = await client.server_info()
        try:
            status = await client.query_status()
            is_u1 = bool(status.slots)
        except PrinterError:
            is_u1 = False
        return {"host": host, "port": port, "klippy_state": info.get("klippy_state"),
                "is_u1": is_u1}
    except PrinterError:
        return None
    finally:
        await client.close()


async def scan(
    networks: Iterable[ipaddress.IPv4Network],
    ports: Iterable[int] = DEFAULT_PORTS,
    prober: Prober = probe,
    skip: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Probe every host on each port, skipping hosts already in the farm.

    A U1 answers on more than one port, so each host is listed once, on the
    first port (in the order given) that answered.
    """
    targets = [
        (str(host), port)
        for network in networks for host in network.hosts() if str(host) not in skip
        for port in ports
    ][:MAX_TARGETS]
    limit = asyncio.Semaphore(CONCURRENCY)

    async def one(host: str, port: int) -> dict[str, Any] | None:
        async with limit:
            try:
                return await prober(host, port)
            except Exception:  # an odd device must not end the scan
                return None

    results = await asyncio.gather(*(one(h, p) for h, p in targets))
    by_host: dict[str, dict[str, Any]] = {}
    for result in results:  # in target order, so the first port wins
        if result and result["host"] not in by_host:
            by_host[result["host"]] = result
    return sorted(by_host.values(), key=lambda r: (not r["is_u1"], ipaddress.ip_address(r["host"])))
