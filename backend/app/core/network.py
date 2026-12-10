"""Trusted reverse-proxy boundary and client IP resolution."""

import ipaddress
from collections.abc import Sequence

from starlette.requests import Request

from app.core.config import settings

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


def parse_trusted_networks(entries: Sequence[str]) -> tuple[IPNetwork, ...]:
    """Parse IP addresses and CIDR ranges into validated ip_network objects."""
    networks: list[IPNetwork] = []
    for entry in entries:
        stripped = entry.strip()
        if not stripped:
            continue
        networks.append(ipaddress.ip_network(stripped, strict=False))
    return tuple(networks)


def _parse_ip(value: str | None) -> IPAddress | None:
    if not value:
        return None
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def is_trusted_proxy(ip_str: str | None, networks: Sequence[IPNetwork]) -> bool:
    """Return True only when ip_str is a valid IP inside one of the trusted proxy networks."""
    if not networks:
        return False
    addr = _parse_ip(ip_str)
    if addr is None:
        return False
    return any(addr.version == net.version and addr in net for net in networks)


def resolve_client_ip_from_values(
    peer_ip: str | None,
    x_forwarded_for: str | None,
    trusted_proxies: Sequence[str] | None = None,
) -> str | None:
    """Resolve client IP safely from peer address and optional X-Forwarded-For chain.

    - Never trusts X-Forwarded-For unless peer_ip is inside trusted_proxies.
    - Walks X-Forwarded-For from right to left, skipping trusted proxy hops, and returns
      the first untrusted valid IP address.
    - Fails closed to peer_ip on malformed IP entries.
    """
    if not peer_ip:
        return None

    proxy_entries = settings.TRUSTED_PROXIES if trusted_proxies is None else trusted_proxies
    networks = parse_trusted_networks(proxy_entries)
    if not networks or not is_trusted_proxy(peer_ip, networks):
        return peer_ip

    if not x_forwarded_for or not x_forwarded_for.strip():
        return peer_ip

    raw_hops = [hop.strip() for hop in x_forwarded_for.split(",") if hop.strip()]
    if not raw_hops:
        return peer_ip

    last_valid_trusted: str | None = None
    for hop in reversed(raw_hops):
        addr = _parse_ip(hop)
        if addr is None:
            # Malformed hop in chain — do not trust anything further left
            return last_valid_trusted or peer_ip
        canonical = str(addr)
        if any(addr.version == net.version and addr in net for net in networks):
            last_valid_trusted = canonical
            continue
        return canonical

    return last_valid_trusted or peer_ip


def resolve_client_ip(
    request: Request,
    *,
    trusted_proxies: Sequence[str] | None = None,
) -> str | None:
    """Resolve the client IP for an incoming Starlette/FastAPI request."""
    peer_ip = request.client.host if request.client is not None else None
    return resolve_client_ip_from_values(
        peer_ip=peer_ip,
        x_forwarded_for=request.headers.get("x-forwarded-for"),
        trusted_proxies=trusted_proxies,
    )
