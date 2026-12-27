"""Derive the client address of an HTTP or WebSocket connection.

``X-Forwarded-For`` is only believed when the direct TCP peer is a trusted
proxy. The header is then walked from right to left, skipping trusted hops,
and the first untrusted entry is the client. Entries to the left of that one
were supplied by the client and are never used.

Trusted hops are private, loopback, link-local, unique-local and CGNAT
addresses, plus the operator's ``BIFROST_TRUSTED_PROXY_CIDRS``.
"""

import logging
import time
from collections.abc import Iterable, Sequence
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address, ip_network

from starlette.requests import HTTPConnection

from src.config import get_settings

logger = logging.getLogger(__name__)

UNTRUSTED_FORWARDER_WARNING_INTERVAL_SECONDS = 3600

IPAddress = IPv4Address | IPv6Address
IPNetwork = IPv4Network | IPv6Network

INTERNAL_NETWORKS: tuple[IPNetwork, ...] = tuple(
    ip_network(cidr)
    for cidr in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "100.64.0.0/10",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)


def _parse_address(value: str) -> IPAddress | None:
    """Parse an address that may carry a port or IPv6 brackets."""
    value = value.strip()
    if value.startswith("["):
        host, bracket, _ = value[1:].partition("]")
        value = host if bracket else ""
    elif value.count(":") == 1:
        value = value.partition(":")[0]
    try:
        address = ip_address(value)
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _is_trusted(address: IPAddress, extra: Sequence[IPNetwork]) -> bool:
    return any(address in network for network in (*INTERNAL_NETWORKS, *extra))


def _resolve(
    peer: str,
    forwarded_for: Iterable[str],
    extra_trusted: Sequence[IPNetwork],
) -> tuple[str, bool]:
    """Return the client address and whether an untrusted hop forwarded one.

    The flag is set when the chosen client is itself an untrusted address that
    passed along further ``X-Forwarded-For`` entries, which is what a public
    proxy missing from ``BIFROST_TRUSTED_PROXY_CIDRS`` looks like.
    """
    entries = [entry for line in forwarded_for for entry in line.split(",")]
    peer_address = _parse_address(peer)
    if peer_address is None or not _is_trusted(peer_address, extra_trusted):
        return peer, any(entry.strip() for entry in entries)

    client = peer
    for index in range(len(entries) - 1, -1, -1):
        address = _parse_address(entries[index])
        if address is None:
            return client, False
        client = str(address)
        if not _is_trusted(address, extra_trusted):
            return client, index > 0
    return client, False


def resolve_client_address(
    peer: str,
    forwarded_for: Iterable[str],
    extra_trusted: Sequence[IPNetwork] = (),
) -> str:
    """Return the client address for a connection.

    ``peer`` is the direct TCP peer and ``forwarded_for`` holds every
    ``X-Forwarded-For`` header line in the order received.
    """
    return _resolve(peer, forwarded_for, extra_trusted)[0]


class _UntrustedForwarderWarning:
    """Log, at most hourly, that a public address forwarded client addresses."""

    def __init__(self) -> None:
        self.last_logged: float | None = None

    def log(self, address: str) -> None:
        now = time.monotonic()
        if (
            self.last_logged is not None
            and now - self.last_logged < UNTRUSTED_FORWARDER_WARNING_INTERVAL_SECONDS
        ):
            return
        self.last_logged = now
        logger.warning(
            "Public address %s forwarded client addresses that Bifrost ignored. If it "
            "is a proxy you operate, such as Cloudflare in front of a public IP, add "
            "its ranges to BIFROST_TRUSTED_PROXY_CIDRS so each user keeps their own "
            "address and rate limit. See docs/runbooks/trusted-proxies.md.",
            address,
        )


untrusted_forwarder_warning = _UntrustedForwarderWarning()


def client_address(connection: HTTPConnection) -> str | None:
    """Client address of a Request or WebSocket; None when it has no peer."""
    if connection.client is None:
        return None
    address, untrusted_forwarder = _resolve(
        connection.client.host,
        connection.headers.getlist("x-forwarded-for"),
        get_settings().trusted_proxy_cidrs,
    )
    if untrusted_forwarder:
        untrusted_forwarder_warning.log(address)
    return address
