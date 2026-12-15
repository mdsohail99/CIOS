"""Security helpers for secondary email sync (Section 5.1).

Pure validation logic with no DB or network side effects beyond explicit DNS
resolution in :func:`validate_imap_endpoint` before opening any socket.
"""
from __future__ import annotations

import ipaddress
import re
import socket

_HOSTNAME_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


class ImapSecurityError(ValueError):
    """Raised when an IMAP endpoint violates TLS, hostname, or SSRF policy."""


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        candidates.append(ip.ipv4_mapped)
    for candidate in candidates:
        if (
            candidate.is_loopback
            or candidate.is_private
            or candidate.is_link_local
            or candidate.is_reserved
            or candidate.is_multicast
            or candidate.is_unspecified
            or not candidate.is_global
        ):
            return True
    return False


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _validate_hostname_syntax(host: str) -> str:
    if not isinstance(host, str) or not host or not host.strip():
        raise ImapSecurityError("IMAP host must not be empty")
    if any(ch.isspace() for ch in host) or "\x00" in host:
        raise ImapSecurityError("IMAP host must not contain whitespace or control characters")
    if "://" in host:
        raise ImapSecurityError("IMAP host must be a hostname or IP address, not a URL")
    if any(ch in host for ch in ("/", "\\", "@", "?", "#")):
        raise ImapSecurityError("IMAP host contains disallowed URL characters")

    clean = host
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1]
        if _parse_ip_literal(clean) is None:
            raise ImapSecurityError("Invalid bracketed IPv6 IMAP host")
        return clean

    if ":" in clean:
        if _parse_ip_literal(clean) is not None:
            return clean
        raise ImapSecurityError("IMAP host must not include a port")

    clean = clean.rstrip(".")
    if not clean or len(clean) > 253:
        raise ImapSecurityError("IMAP host length is invalid")

    if _parse_ip_literal(clean) is not None:
        return clean

    labels = clean.split(".")
    if any(not _HOSTNAME_LABEL_RE.fullmatch(label) for label in labels):
        raise ImapSecurityError("IMAP host is not a valid hostname")
    return clean.lower()


def validate_imap_endpoint(
    host: str,
    port: int = 993,
    *,
    use_ssl: bool = True,
    allow_private_for_tests: bool = False,
) -> tuple[str, int]:
    """Validate an IMAP server endpoint for TLS and SSRF safety BEFORE dialing.

    Enforces ``use_ssl=True`` (no plaintext or ``port=143``), strict hostname/IP
    syntax, and blocks loopback, private, link-local, reserved, multicast, and
    unspecified IP addresses (both raw literals and DNS ``getaddrinfo`` results).
    """
    if not use_ssl:
        raise ImapSecurityError("Plaintext IMAP is forbidden; TLS (use_ssl=True) is required")
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ImapSecurityError("IMAP port must be an integer between 1 and 65535")
    if port == 143:
        raise ImapSecurityError("Plaintext IMAP port 143 is forbidden; use IMAPS (e.g. 993)")

    normalized = _validate_hostname_syntax(host)
    ip_literal = _parse_ip_literal(normalized)

    if allow_private_for_tests:
        return normalized, port

    if ip_literal is not None:
        if _is_forbidden_ip(ip_literal):
            raise ImapSecurityError(f"IMAP host {normalized!r} resolves to a disallowed IP range")
        return normalized, port

    if normalized == "localhost" or normalized.endswith((".localhost", ".local", ".internal")):
        raise ImapSecurityError(f"IMAP host {normalized!r} is a disallowed local/internal hostname")

    try:
        infos = socket.getaddrinfo(normalized, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ImapSecurityError(f"Failed to resolve IMAP host {normalized!r}") from exc

    if not infos:
        raise ImapSecurityError(f"IMAP host {normalized!r} resolved to no addresses")

    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        resolved_ip = _parse_ip_literal(raw_ip)
        if resolved_ip is None or _is_forbidden_ip(resolved_ip):
            raise ImapSecurityError(
                f"IMAP host {normalized!r} resolved to a disallowed IP range"
            )

    return normalized, port
