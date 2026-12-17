"""Native C libcurl + BoringSSL + HTTP/2 transport layer with requests fallback."""

from __future__ import annotations

import ipaddress
import re
import socket
import threading
from typing import Any, Callable
from urllib.parse import quote, urlsplit

import certifi
import requests
from requests.adapters import HTTPAdapter

from .models import AppSettings

_STATUS_LINE_RE = re.compile(r"^HTTP/\S+\s+(\d{3})(?:\s+(.*))?$", re.IGNORECASE)

try:
    from curl_cffi import Curl, CurlECode, CurlError, CurlHttpVersion, CurlInfo, CurlOpt, ffi, lib
    from curl_cffi.curl import CURL_WRITEFUNC_ERROR

    _HAS_CURL_CFFI = True
except Exception:  # pragma: no cover - fallback when curl_cffi absent
    _HAS_CURL_CFFI = False
    CURL_WRITEFUNC_ERROR = 0xFFFFFFFF  # type: ignore[assignment]


def is_native_curl_available() -> bool:
    """Return True when native C libcurl (curl_cffi) is available."""
    return _HAS_CURL_CFFI


class TunedHTTPAdapter(HTTPAdapter):
    """requests HTTPAdapter configured with TCP_NODELAY and a 2 MB socket receive buffer."""

    def __init__(
        self,
        pool_connections: int = 32,
        pool_maxsize: int = 32,
        max_retries: int = 0,
    ) -> None:
        self._socket_options = [
            (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),
            (socket.SOL_SOCKET, socket.SO_RCVBUF, 2 * 1024 * 1024),
        ]
        super().__init__(
            pool_connections=pool_connections,
            pool_maxsize=pool_maxsize,
            max_retries=max_retries,
        )

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        kwargs["socket_options"] = self._socket_options
        super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, proxy: str, **proxy_kwargs: Any) -> Any:
        proxy_kwargs["socket_options"] = self._socket_options
        return super().proxy_manager_for(proxy, **proxy_kwargs)


class NativeTransferAborted(Exception):
    """Raised when a transfer is aborted cleanly by stop_event or worker abort()."""


class NativeHttpError(Exception):
    """Raised for HTTP >= 400 status responses from native libcurl."""

    def __init__(self, status_code: int, reason: str = "") -> None:
        self.status_code = int(status_code)
        self.reason = reason.strip()
        msg = f"HTTP {self.status_code} {self.reason}".strip()
        super().__init__(msg)


class NativeNetworkError(Exception):
    """Raised when native libcurl encounters a transport/socket/TLS error."""

    def __init__(self, message: str, code: int = 0) -> None:
        self.code = int(code)
        super().__init__(message)


class NativeRangeIgnored(Exception):
    """Raised if Range was requested but the server returned 200 without honoring Range."""

    def __init__(self, status_code: int, reason: str, headers: dict[str, str]) -> None:
        self.status_code = status_code
        self.reason = reason
        self.headers = headers
        super().__init__("Server ignored Range request")


def _is_loopback_or_ip(host: str) -> bool:
    clean = host.strip().lower().strip("[]")
    if not clean or clean in ("localhost", "ip6-localhost"):
        return True
    try:
        ipaddress.ip_address(clean)
        return True
    except ValueError:
        return False


def _proxy_url_and_disable(settings: AppSettings) -> tuple[str | None, bool]:
    """Return (proxy_url, disable_proxy) derived from AppSettings."""
    if settings.proxy_mode == "none":
        return "", True
    if settings.proxy_mode == "manual" and settings.proxy_host.strip():
        scheme = "socks5h" if settings.proxy_type == "socks5" else "http"
        creds = ""
        if settings.proxy_user:
            creds = f"{quote(settings.proxy_user, safe='')}:{quote(settings.proxy_pass, safe='')}@"
        return f"{scheme}://{creds}{settings.proxy_host.strip()}:{int(settings.proxy_port)}", False
    return None, False


class NativeCurlWorker:
    """Thread-affine native C libcurl worker using curl_multi for sub-ms abort & HTTP/2 pooling."""

    def __init__(self, settings: AppSettings) -> None:
        if not _HAS_CURL_CFFI:
            raise RuntimeError("curl_cffi is not available")
        self.settings = settings
        self._curl: Curl | None = Curl()
        self._multi = lib.curl_multi_init()
        self._abort_flag = False
        self._closed = False
        self._lock = threading.Lock()
        self._cainfo = certifi.where()

    def abort(self) -> None:
        """Immediately wake curl_multi_poll from any thread to cancel the active transfer."""
        self._abort_flag = True
        with self._lock:
            m = self._multi
            if m and not self._closed:
                try:
                    lib.curl_multi_wakeup(m)
                except Exception:
                    pass

    def close(self) -> None:
        """Release libcurl easy & multi handles."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._abort_flag = True
            if self._multi:
                try:
                    lib.curl_multi_wakeup(self._multi)
                except Exception:
                    pass
            c = self._curl
            m = self._multi
            self._curl = None
            self._multi = None
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
        if m:
            try:
                lib.curl_multi_cleanup(m)
            except Exception:
                pass

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def _build_header_list(
        self,
        *,
        user_agent: str = "",
        referer: str = "",
        cookies: str = "",
        custom_headers: dict[str, str] | None = None,
        extra_headers: dict[str, str] | None = None,
        accept_encoding: str = "identity",
    ) -> list[bytes]:
        hdrs: dict[str, str] = {
            "User-Agent": user_agent.strip() or self.settings.user_agent,
            "Accept": "*/*",
        }
        if accept_encoding:
            hdrs["Accept-Encoding"] = accept_encoding
        if referer.strip():
            hdrs["Referer"] = referer.strip()
        if cookies.strip():
            hdrs["Cookie"] = cookies.strip()
        if custom_headers:
            for k, v in custom_headers.items():
                hdrs[str(k)] = str(v)
        if extra_headers:
            for k, v in extra_headers.items():
                hdrs[str(k)] = str(v)
        return [f"{k}: {v}".encode("latin-1", "replace") for k, v in hdrs.items()]

    def stream_request(
        self,
        url: str,
        *,
        range_start: int | None = None,
        range_end: int | None = None,
        headers: dict[str, str] | None = None,
        custom_headers: dict[str, str] | None = None,
        referer: str = "",
        user_agent: str = "",
        cookies: str = "",
        auth_user: str = "",
        auth_pass: str = "",
        resolved_ip: str = "",
        accept_encoding: str = "identity",
        stop_event: threading.Event | None = None,
        on_headers: Callable[[int, str, dict[str, str]], bool] | None = None,
        on_chunk: Callable[[bytes], bool] | None = None,
        stall_check: Callable[[], bool] | None = None,
    ) -> tuple[int, str, dict[str, str], str]:
        """Execute one HTTP(S) streaming transfer, reusing multi handle connections & TLS cache."""
        if self._closed or self._curl is None or not self._multi:
            raise NativeTransferAborted()
        if stop_event is not None and stop_event.is_set():
            raise NativeTransferAborted()

        self._abort_flag = False
        c = self._curl
        m = self._multi

        c.reset()
        c.setopt(CurlOpt.URL, url)
        if self._cainfo:
            c.setopt(CurlOpt.CAINFO, self._cainfo)

        c.setopt(CurlOpt.BUFFERSIZE, 524288)
        c.setopt(CurlOpt.TCP_NODELAY, 1)
        c.setopt(CurlOpt.TCP_KEEPALIVE, 1)
        c.setopt(CurlOpt.FOLLOWLOCATION, 1)
        c.setopt(CurlOpt.MAXREDIRS, 10)
        c.setopt(CurlOpt.NOSIGNAL, 1)
        c.setopt(CurlOpt.CONNECTTIMEOUT, max(5, int(self.settings.connect_timeout)))
        c.setopt(CurlOpt.LOW_SPEED_LIMIT, 1)
        c.setopt(CurlOpt.LOW_SPEED_TIME, max(10, int(self.settings.read_timeout)))

        scheme = urlsplit(url).scheme.lower()
        if scheme == "https":
            c.setopt(CurlOpt.HTTP_VERSION, CurlHttpVersion.V2TLS)
        else:
            c.setopt(CurlOpt.HTTP_VERSION, CurlHttpVersion.V1_1)

        if range_start is not None:
            if range_end is not None and range_end >= range_start:
                c.setopt(CurlOpt.RANGE, f"{range_start}-{range_end}")
            else:
                c.setopt(CurlOpt.RANGE, f"{range_start}-")

        if accept_encoding == "":
            c.setopt(CurlOpt.ACCEPT_ENCODING, b"")

        header_bytes = self._build_header_list(
            user_agent=user_agent,
            referer=referer,
            cookies=cookies,
            custom_headers=custom_headers,
            extra_headers=headers,
            accept_encoding=accept_encoding,
        )
        c.setopt(CurlOpt.HTTPHEADER, header_bytes)

        if auth_user or auth_pass:
            c.setopt(CurlOpt.HTTPAUTH, 1)  # CURLAUTH_BASIC
            c.setopt(CurlOpt.USERPWD, f"{auth_user}:{auth_pass}")

        proxy_url, disable_proxy = _proxy_url_and_disable(self.settings)
        if disable_proxy:
            c.setopt(CurlOpt.PROXY, "")
        elif proxy_url:
            c.setopt(CurlOpt.PROXY, proxy_url)

        if resolved_ip and self.settings.proxy_mode != "manual" and not disable_proxy_conflict(proxy_url):
            parsed = urlsplit(url)
            host = (parsed.hostname or "").strip().lower()
            if host and not _is_loopback_or_ip(host):
                port = parsed.port or (443 if scheme == "https" else 80)
                c.setopt(CurlOpt.RESOLVE, [f"{host}:{port}:{resolved_ip}"])

        resp_status = 0
        resp_reason = ""
        resp_headers: dict[str, str] = {}
        headers_checked = False
        callback_stop = False
        http_err: NativeHttpError | None = None

        def _header_cb(raw_line: bytes) -> int:
            nonlocal resp_status, resp_reason, resp_headers
            line = raw_line.decode("latin-1", "replace").strip("\r\n")
            if not line:
                return len(raw_line)
            m_st = _STATUS_LINE_RE.match(line)
            if m_st:
                resp_status = int(m_st.group(1))
                resp_reason = (m_st.group(2) or "").strip()
                resp_headers = {}
            elif ":" in line:
                k, v = line.split(":", 1)
                key = k.strip().lower()
                if key in resp_headers and key == "set-cookie":
                    resp_headers[key] = resp_headers[key] + "; " + v.strip()
                else:
                    resp_headers[key] = v.strip()
            return len(raw_line)

        def _write_cb(chunk: bytes) -> int:
            nonlocal headers_checked, callback_stop, http_err
            if self._abort_flag or (stop_event is not None and stop_event.is_set()):
                callback_stop = True
                return CURL_WRITEFUNC_ERROR
            if not headers_checked:
                headers_checked = True
                if resp_status >= 400:
                    http_err = NativeHttpError(resp_status, resp_reason)
                    callback_stop = True
                    return CURL_WRITEFUNC_ERROR
                if on_headers is not None:
                    if not on_headers(resp_status, resp_reason, resp_headers):
                        callback_stop = True
                        return CURL_WRITEFUNC_ERROR
            if on_chunk is not None and chunk:
                if not on_chunk(chunk):
                    callback_stop = True
                    return CURL_WRITEFUNC_ERROR
            return len(chunk)

        c.setopt(CurlOpt.HEADERFUNCTION, _header_cb)
        c.setopt(CurlOpt.WRITEFUNCTION, _write_cb)

        added = False
        running = ffi.new("int *", 0)
        numfds = ffi.new("int *", 0)
        msgs_left = ffi.new("int *", 0)
        curl_ecode = 0

        try:
            add_rc = lib.curl_multi_add_handle(m, c._curl)
            if add_rc != 0:
                raise NativeNetworkError(f"curl_multi_add_handle failed ({add_rc})", add_rc)
            added = True

            while True:
                if self._abort_flag or (stop_event is not None and stop_event.is_set()):
                    raise NativeTransferAborted()
                if stall_check is not None and stall_check():
                    raise NativeNetworkError("Transfer stalled; switching endpoint", 28)

                m_rc = lib.curl_multi_perform(m, running)
                if m_rc != 0:
                    raise NativeNetworkError(f"curl_multi_perform failed ({m_rc})", m_rc)

                if running[0] == 0:
                    break

                poll_rc = lib.curl_multi_poll(m, ffi.NULL, 0, 100, numfds)
                if poll_rc != 0:
                    raise NativeNetworkError(f"curl_multi_poll failed ({poll_rc})", poll_rc)

            while True:
                msg = lib.curl_multi_info_read(m, msgs_left)
                if msg == ffi.NULL:
                    break
                if msg.msg == 1:  # CURLMSG_DONE
                    curl_ecode = int(msg.data.result)

            cb_exc = c._get_callback_exception()
            if cb_exc is not None:
                raise cb_exc

            if self._abort_flag or (stop_event is not None and stop_event.is_set()):
                raise NativeTransferAborted()

            if http_err is not None:
                raise http_err

            if not headers_checked:
                final_code = int(c.getinfo(CurlInfo.RESPONSE_CODE) or resp_status or 0)
                if final_code:
                    resp_status = final_code
                if resp_status >= 400:
                    raise NativeHttpError(resp_status, resp_reason)
                if resp_status > 0 and on_headers is not None and curl_ecode == 0:
                    on_headers(resp_status, resp_reason, resp_headers)

            if curl_ecode != 0 and not callback_stop:
                err_bytes = lib.curl_easy_strerror(curl_ecode)
                err_msg = ffi.string(err_bytes).decode("utf-8", "replace") if err_bytes != ffi.NULL else ""
                raise NativeNetworkError(err_msg or f"libcurl error {curl_ecode}", curl_ecode)

            eff_raw = c.getinfo(CurlInfo.EFFECTIVE_URL)
            if isinstance(eff_raw, bytes):
                eff_url = eff_raw.decode("utf-8", "replace")
            elif isinstance(eff_raw, str):
                eff_url = eff_raw
            else:
                eff_url = url
            return resp_status, resp_reason, resp_headers, eff_url
        finally:
            if added and c._curl is not None:
                try:
                    lib.curl_multi_remove_handle(m, c._curl)
                except Exception:
                    pass
            try:
                c.clean_handles_and_buffers(clear_headers=True, clear_resolve=True)
            except Exception:
                pass

    def fetch_bytes(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        custom_headers: dict[str, str] | None = None,
        referer: str = "",
        user_agent: str = "",
        cookies: str = "",
        resolved_ip: str = "",
        stop_event: threading.Event | None = None,
        on_chunk_limit: Callable[[int], bool] | None = None,
    ) -> bytes:
        """Download a complete small/medium resource (e.g. HLS segment or key) into memory."""
        chunks: list[bytes] = []

        def _on_chunk(chunk: bytes) -> bool:
            if on_chunk_limit is not None and not on_chunk_limit(len(chunk)):
                return False
            chunks.append(chunk)
            return True

        self.stream_request(
            url,
            headers=headers,
            custom_headers=custom_headers,
            referer=referer,
            user_agent=user_agent,
            cookies=cookies,
            resolved_ip=resolved_ip,
            accept_encoding="",
            stop_event=stop_event,
            on_chunk=_on_chunk,
        )
        return b"".join(chunks)


def disable_proxy_conflict(proxy_url: str | None) -> bool:
    return bool(proxy_url)
