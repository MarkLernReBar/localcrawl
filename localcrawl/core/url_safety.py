"""SSRF URL safety guard for all outbound LocalCrawl requests.

Blocks non-HTTP(S) schemes, loopback addresses, RFC1918 private networks,
link-local and cloud metadata addresses, CGNAT ranges, internal DNS suffixes,
and obfuscated IPv4/IPv6 literals before any socket is opened.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Sequence
from ipaddress import IPv4Address, IPv4Network, IPv6Address
from typing import Any
from urllib.parse import urlparse

ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})

BLOCKED_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.goog",
        "metadata.google.internal",
        "instance-data",
        "instance-data.ec2.internal",
    }
)

BLOCKED_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".internal",
    ".local",
    ".localdomain",
    ".home.arpa",
)

_THIS_NETWORK = IPv4Network("0.0.0.0/8")
_CGNAT_NETWORK = IPv4Network("100.64.0.0/10")


class SSRFBlockedError(ValueError):
    """Raised when a target URL violates the SSRF safety policy."""

    def __init__(self, url: str, reason: str) -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"Blocked URL ({reason}): {url}")


def _parse_int_part(part: str) -> int | None:
    """Parse a single decimal, octal, or hexadecimal IPv4 component."""
    if not part:
        return None
    lower = part.lower()
    try:
        if lower.startswith("0x"):
            if len(lower) == 2:
                return None
            return int(lower, 16)
        if lower.startswith("0") and len(lower) > 1:
            # BSD inet_aton treats leading-zero segments as octal
            if all(ch in "01234567" for ch in lower):
                return int(lower, 8)
            return None
        if all(ch.isdigit() for ch in lower):
            return int(lower, 10)
    except ValueError:
        return None
    return None


def _parse_legacy_ipv4(host: str) -> IPv4Address | None:
    """Parse obfuscated IPv4 literals (integer, hex, octal, or shortened forms)."""
    parts = host.split(".")
    if not 1 <= len(parts) <= 4:
        return None

    nums: list[int] = []
    for part in parts:
        val = _parse_int_part(part)
        if val is None or val < 0:
            return None
        nums.append(val)

    if len(nums) == 1:
        val = nums[0]
        if val > 0xFFFFFFFF:
            return None
        return IPv4Address(val)
    if len(nums) == 2:
        a, b = nums
        if a > 0xFF or b > 0xFFFFFF:
            return None
        return IPv4Address((a << 24) | b)
    if len(nums) == 3:
        a, b, c = nums
        if a > 0xFF or b > 0xFF or c > 0xFFFF:
            return None
        return IPv4Address((a << 24) | (b << 16) | c)

    a, b, c, d = nums
    if any(n > 0xFF for n in (a, b, c, d)):
        return None
    return IPv4Address((a << 24) | (b << 16) | (c << 8) | d)


def _parse_ip_literal(host: str) -> IPv4Address | IPv6Address | None:
    """Parse standard IPv4/IPv6 literals or obfuscated IPv4 forms."""
    candidate = host.split("%", 1)[0]
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return _parse_legacy_ipv4(candidate)


def _classify_blocked_ip(ip: IPv4Address | IPv6Address) -> str | None:
    """Return a human-readable block reason if the IP is non-public, else None."""
    if isinstance(ip, IPv6Address):
        if ip.ipv4_mapped is not None:
            mapped_reason = _classify_blocked_ip(ip.ipv4_mapped)
            if mapped_reason is not None:
                return f"IPv4-mapped {mapped_reason}"
        if ip.sixtofour is not None:
            stf_reason = _classify_blocked_ip(ip.sixtofour)
            if stf_reason is not None:
                return f"6to4 {stf_reason}"
        if ip.teredo is not None:
            for embedded in ip.teredo:
                teredo_reason = _classify_blocked_ip(embedded)
                if teredo_reason is not None:
                    return f"Teredo {teredo_reason}"

    if ip.is_loopback:
        return "loopback IP address"
    if ip.is_link_local:
        return "link-local or cloud metadata IP address"
    if ip.is_unspecified:
        return "unspecified IP address"
    if isinstance(ip, IPv4Address) and ip in _THIS_NETWORK:
        return "local-network address (0.0.0.0/8)"
    if isinstance(ip, IPv4Address) and ip in _CGNAT_NETWORK:
        return "shared CGNAT or internal metadata address (100.64.0.0/10)"
    if ip.is_private:
        return "private network IP address"
    if ip.is_multicast:
        return "multicast IP address"
    if ip.is_reserved:
        return "reserved IP address"
    return None


def validate_url(
    url: str,
    *,
    resolve_dns: bool = False,
    fail_on_dns_error: bool = False,
) -> str:
    """Validate that a target URL is safe to fetch.

    Args:
        url: Target URL string.
        resolve_dns: When True, resolve hostnames and verify every returned IP.
        fail_on_dns_error: When True with resolve_dns, block unresolvable hosts.

    Returns:
        The original URL string if allowed.

    Raises:
        SSRFBlockedError: If the scheme, hostname, literal IP, or resolved IP is blocked.
    """
    if not isinstance(url, str) or not url.strip():
        raise SSRFBlockedError(str(url), "empty URL")

    if any(ord(ch) <= 0x1F or ord(ch) == 0x7F for ch in url):
        raise SSRFBlockedError(url, "control character in URL")

    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise SSRFBlockedError(url, f"disallowed scheme '{scheme or 'missing'}'")

    hostname = parsed.hostname
    if not hostname:
        raise SSRFBlockedError(url, "missing hostname")

    host = hostname.strip().lower().rstrip(".")
    if not host:
        raise SSRFBlockedError(url, "empty hostname")

    try:
        host_ascii = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise SSRFBlockedError(url, "invalid IDNA hostname") from exc

    if host_ascii in BLOCKED_HOSTNAMES:
        raise SSRFBlockedError(url, f"blocked hostname '{host_ascii}'")

    for suffix in BLOCKED_SUFFIXES:
        if host_ascii.endswith(suffix):
            raise SSRFBlockedError(url, f"blocked internal domain suffix '{suffix}'")

    literal_ip = _parse_ip_literal(host_ascii)
    if literal_ip is not None:
        reason = _classify_blocked_ip(literal_ip)
        if reason is not None:
            raise SSRFBlockedError(url, reason)
        return url

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host_ascii, None, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            if fail_on_dns_error:
                raise SSRFBlockedError(url, "DNS resolution failed") from exc
            return url

        for info in infos:
            addr = info[4][0]
            if not isinstance(addr, str):
                continue
            resolved_ip = _parse_ip_literal(addr)
            if resolved_ip is not None:
                reason = _classify_blocked_ip(resolved_ip)
                if reason is not None:
                    raise SSRFBlockedError(
                        url, f"DNS resolved to {reason} ({resolved_ip})"
                    )

    return url


def is_safe_url(url: str, *, resolve_dns: bool = False) -> bool:
    """Return True if validate_url accepts the URL, else False."""
    try:
        validate_url(url, resolve_dns=resolve_dns)
        return True
    except SSRFBlockedError:
        return False


def validate_urls(
    urls: Sequence[str],
    *,
    resolve_dns: bool = False,
) -> list[str]:
    """Validate every URL in a sequence, raising on the first violation."""
    return [validate_url(u, resolve_dns=resolve_dns) for u in urls]


async def ssrf_httpx_request_hook(request: Any) -> None:
    """httpx async request hook that enforces validate_url on every hop."""
    validate_url(str(request.url))
