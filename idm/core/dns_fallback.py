"""Automatic DNS-over-HTTPS (DoH) fallback when OS DNS fails or stalls on CDN/video hosts."""

from __future__ import annotations

import ipaddress
import os
import socket
import ssl
import threading
import time
from typing import Any, Callable, TypeVar

import requests

_T = TypeVar("_T")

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
_OS_DNS_TIMEOUT_SEC = 2.5
_CACHE_LOCK = threading.Lock()
_DOH_CACHE: dict[tuple[str, bool], tuple[float, list[str]]] = {}
_RESOLVED_IPS_CACHE: dict[tuple[str, bool], tuple[float, list[str]]] = {}
_SLOW_OS_HOSTS: dict[str, float] = {}

_INSTALL_LOCK = threading.Lock()
_INSTALLED = False
_ORIG_GETADDRINFO: Any = None


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _should_doh_fallback(host_str: Any, flags: int = 0) -> str:
    """Return normalized external hostname if DoH fallback applies, else empty string."""
    if not isinstance(host_str, str):
        return ""
    if flags & (getattr(socket, "AI_NUMERICHOST", 0) | getattr(socket, "AI_PASSIVE", 0)):
        return ""
    clean = host_str.strip().lower().rstrip(".")
    if (
        not clean
        or "." not in clean
        or clean in _BYPASS_HOSTS
        or clean.endswith((".local", ".internal", ".localhost"))
        or _is_ip_literal(clean)
    ):
        return ""
    return clean


def _is_slow_os_host(clean_host: str) -> bool:
    now = time.monotonic()
    with _CACHE_LOCK:
        ts = _SLOW_OS_HOSTS.get(clean_host)
        if ts is None:
            return False
        if (now - ts) < _CACHE_TTL_SEC:
            return True
        _SLOW_OS_HOSTS.pop(clean_host, None)
        return False


def _mark_slow_os_host(clean_host: str) -> None:
    with _CACHE_LOCK:
        _SLOW_OS_HOSTS[clean_host] = time.monotonic()


def _call_with_timeout(fn: Callable[[], _T], timeout: float) -> _T:
    """Execute fn in a daemon thread so a hanging libc getaddrinfo() cannot stall callers."""
    done = threading.Event()
    box: list[Any] = [None, None]

    def _runner() -> None:
        try:
            box[0] = fn()
        except BaseException as exc:
            box[1] = exc
        finally:
            done.set()

    threading.Thread(target=_runner, name="IDMDnsLookup", daemon=True).start()
    if not done.wait(max(0.1, float(timeout))):
        raise TimeoutError("OS DNS lookup timed out")
    if box[1] is not None:
        raise box[1]
    return box[0]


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
    os_timeout = min(_OS_DNS_TIMEOUT_SEC, max(0.5, float(timeout)))

    if not _is_slow_os_host(clean):
        for fam in families:
            try:
                infos = _call_with_timeout(
                    lambda f=fam: resolver(clean, None, f, socket.SOCK_STREAM),
                    timeout=os_timeout,
                )
                for info in infos:
                    sockaddr = info[4]
                    if not sockaddr:
                        continue
                    ip = str(sockaddr[0]).split("%", 1)[0].strip()
                    if ip and _is_ip_literal(ip) and ip not in seen:
                        seen.add(ip)
                        ips.append(ip)
            except TimeoutError:
                _mark_slow_os_host(clean)
                break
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


def ensure_ca_bundle_env() -> None:
    """Ensure SSL_CERT_FILE/REQUESTS_CA_BUNDLE point to certifi when OS CA bundle path is absent."""
    try:
        import certifi

        ca = certifi.where()
    except Exception:
        return
    if not ca or not os.path.isfile(ca):
        return
    cur_ssl = os.environ.get("SSL_CERT_FILE", "").strip()
    if not cur_ssl or not os.path.isfile(cur_ssl):
        default_ca = ssl.get_default_verify_paths().cafile
        if not default_ca or not os.path.isfile(default_ca):
            os.environ["SSL_CERT_FILE"] = ca
    cur_req = os.environ.get("REQUESTS_CA_BUNDLE", "").strip()
    if not cur_req or not os.path.isfile(cur_req):
        os.environ.setdefault("REQUESTS_CA_BUNDLE", ca)


def install_doh_fallback() -> None:
    """Wrap socket.getaddrinfo idempotently to fall back to DoH on OS DNS gaierror or timeout."""
    global _INSTALLED, _ORIG_GETADDRINFO
    ensure_ca_bundle_env()
    with _INSTALL_LOCK:
        if _INSTALLED:
            return
        _ORIG_GETADDRINFO = socket.getaddrinfo
        orig = _ORIG_GETADDRINFO

        def _resolve_doh_for_addrinfo(clean: str, family: int, port: Any, type: int, proto: int, flags: int):
            want_v6 = family == socket.AF_INET6
            ips = resolve_via_doh(clean, ipv6=want_v6)
            if not ips and family == 0:
                ips = resolve_via_doh(clean, ipv6=True)
            if ips:
                return orig(ips[0], port, family, type, proto, flags)
            return None

        def _doh_getaddrinfo(
            host: Any,
            port: Any,
            family: int = 0,
            type: int = 0,
            proto: int = 0,
            flags: int = 0,
        ):
            host_str = host.decode("ascii", "ignore") if isinstance(host, (bytes, bytearray)) else host
            clean = _should_doh_fallback(host_str, flags)
            if not clean:
                return orig(host, port, family, type, proto, flags)

            if _is_slow_os_host(clean):
                doh_res = _resolve_doh_for_addrinfo(clean, family, port, type, proto, flags)
                if doh_res is not None:
                    return doh_res

            try:
                return _call_with_timeout(
                    lambda: orig(host, port, family, type, proto, flags),
                    timeout=_OS_DNS_TIMEOUT_SEC,
                )
            except TimeoutError:
                _mark_slow_os_host(clean)
                doh_res = _resolve_doh_for_addrinfo(clean, family, port, type, proto, flags)
                if doh_res is not None:
                    return doh_res
                raise socket.gaierror(getattr(socket, "EAI_AGAIN", -3), f"DNS lookup timed out for {clean}")
            except socket.gaierror:
                doh_res = _resolve_doh_for_addrinfo(clean, family, port, type, proto, flags)
                if doh_res is not None:
                    return doh_res
                raise

        socket.getaddrinfo = _doh_getaddrinfo  # type: ignore[assignment]
        _INSTALLED = True
