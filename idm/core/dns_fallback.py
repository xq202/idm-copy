"""Automatic DNS-over-HTTPS (DoH) fallback when Windows OS DNS fails to resolve CDN/video hosts."""

from __future__ import annotations

import ipaddress
import socket
import threading
import time
from typing import Any

import requests

_DOH_ENDPOINTS = (
    "https://cloudflare-dns.com/dns-query",
    "https://mozilla.cloudflare-dns.com/dns-query",
)
_BYPASS_HOSTS = frozenset({
    "localhost",
    "cloudflare-dns.com",
    "mozilla.cloudflare-dns.com",
})
_CACHE_TTL_SEC = 300.0
_CACHE_LOCK = threading.Lock()
_DOH_CACHE: dict[tuple[str, bool], tuple[float, list[str]]] = {}
_RESOLVED_IPS_CACHE: dict[tuple[str, bool], tuple[float, list[str]]] = {}

_INSTALL_LOCK = threading.Lock()
_INSTALLED = False
_ORIG_GETADDRINFO: Any = None


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def resolve_via_doh(host: str, *, ipv6: bool = False, timeout: float = 4.0) -> list[str]:
    """Resolve hostname via DNS-over-HTTPS (Cloudflare / Mozilla) with 5-minute TTL cache."""
    clean = host.strip().lower().rstrip(".")
    if not clean or clean in _BYPASS_HOSTS or _is_ip_literal(clean):
        return []

    key = (clean, bool(ipv6))
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _DOH_CACHE.get(key)
        if cached and (now - cached[0]) < _CACHE_TTL_SEC:
            return list(cached[1])

    rr_type = "AAAA" if ipv6 else "A"
    expected_num_type = 28 if ipv6 else 1
    ips: list[str] = []

    session = requests.Session()
    try:
        for endpoint in _DOH_ENDPOINTS:
            try:
                resp = session.get(
                    endpoint,
                    params={"name": clean, "type": rr_type},
                    headers={"Accept": "application/dns-json"},
                    timeout=timeout,
                )
                if resp.status_code != 200:
                    continue
                data = resp.json()
                for ans in data.get("Answer") or []:
                    if ans.get("type") != expected_num_type:
                        continue
                    raw_ip = str(ans.get("data", "")).strip()
                    if _is_ip_literal(raw_ip):
                        ips.append(raw_ip)
                if ips:
                    break
            except Exception:
                continue
    finally:
        session.close()

    if ips:
        with _CACHE_LOCK:
            _DOH_CACHE[key] = (time.monotonic(), list(ips))
    return ips


def resolve_all_ips(
    host: str,
    *,
    include_ipv6: bool = False,
    timeout: float = 4.0,
) -> list[str]:
    """Resolve all deduplicated OS/DoH IPs for a host (5-minute TTL) for CDN round-robin."""
    clean = host.strip().lower().rstrip(".")
    if not clean or clean in _BYPASS_HOSTS or _is_ip_literal(clean):
        return []

    key = (clean, bool(include_ipv6))
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _RESOLVED_IPS_CACHE.get(key)
        if cached and (now - cached[0]) < _CACHE_TTL_SEC:
            return list(cached[1])

    ips: list[str] = []
    seen: set[str] = set()
    families = (socket.AF_INET, socket.AF_INET6) if include_ipv6 else (socket.AF_INET,)
    resolver = _ORIG_GETADDRINFO or socket.getaddrinfo

    for fam in families:
        try:
            infos = resolver(clean, None, fam, socket.SOCK_STREAM)
            for info in infos:
                sockaddr = info[4]
                if not sockaddr:
                    continue
                ip = str(sockaddr[0]).split("%", 1)[0].strip()
                if ip and _is_ip_literal(ip) and ip not in seen:
                    seen.add(ip)
                    ips.append(ip)
        except OSError:
            continue

    if not ips:
        for ip in resolve_via_doh(clean, ipv6=False, timeout=timeout):
            if ip not in seen:
                seen.add(ip)
                ips.append(ip)
    if not ips and include_ipv6:
        for ip in resolve_via_doh(clean, ipv6=True, timeout=timeout):
            if ip not in seen:
                seen.add(ip)
                ips.append(ip)

    if ips:
        with _CACHE_LOCK:
            _RESOLVED_IPS_CACHE[key] = (time.monotonic(), list(ips))
    return ips


def install_doh_fallback() -> None:
    """Wrap socket.getaddrinfo idempotently to fall back to DoH on OS DNS gaierror."""
    global _INSTALLED, _ORIG_GETADDRINFO
    with _INSTALL_LOCK:
        if _INSTALLED:
            return
        _ORIG_GETADDRINFO = socket.getaddrinfo
        orig = _ORIG_GETADDRINFO

        def _doh_getaddrinfo(
            host: Any,
            port: Any,
            family: int = 0,
            type: int = 0,
            proto: int = 0,
            flags: int = 0,
        ):
            try:
                return orig(host, port, family, type, proto, flags)
            except socket.gaierror:
                host_str = host.decode("ascii", "ignore") if isinstance(host, (bytes, bytearray)) else host
                if (
                    isinstance(host_str, str)
                    and host_str.strip()
                    and host_str.strip().lower() not in _BYPASS_HOSTS
                    and not _is_ip_literal(host_str)
                ):
                    want_v6 = family == socket.AF_INET6
                    ips = resolve_via_doh(host_str, ipv6=want_v6)
                    if ips:
                        return orig(ips[0], port, family, type, proto, flags)
                raise

        socket.getaddrinfo = _doh_getaddrinfo  # type: ignore[assignment]
        _INSTALLED = True
