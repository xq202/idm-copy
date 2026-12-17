"""Multi-threaded dynamic-segmentation HTTP/HTTPS download engine."""

from __future__ import annotations

import _socket
import os
import re
import shutil
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlsplit

import requests
from requests.auth import HTTPBasicAuth

from .database import Database
from .dns_fallback import install_doh_fallback, resolve_all_ips
from .fast_http import (
    NativeCurlWorker,
    NativeHttpError,
    NativeNetworkError,
    NativeTransferAborted,
    TunedHTTPAdapter,
    is_native_curl_available,
)
from .models import (
    ACTIVE_STATUSES,
    AppSettings,
    DownloadItem,
    DownloadStatus,
    SegmentState,
    SiteLogin,
)
from .speed_limiter import TokenBucketLimiter
from .utils import (
    choose_same_drive_temp_path,
    clear_sparse_attribute,
    extract_filename_from_headers_or_url,
    move_file_low_io,
    open_sparse_random_file,
    unique_filepath,
    write_all_at,
)

_CONTENT_RANGE_RE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.IGNORECASE)
install_doh_fallback()
_CHUNK_SIZE = 262144
_WRITE_BUFFER_MIN = 65536
_WRITE_BUFFER_MAX = 4 * 1024 * 1024
_FLUSH_INTERVAL_SEC = 1.5
_MIN_INITIAL_SEG_BYTES = 65536
_MIN_DYNAMIC_SPLIT_BYTES = 262144


def force_close_response(resp: requests.Response) -> None:
    """Abort the underlying TCP/TLS socket of a streaming Response without blocking on BufferedReader."""
    raw = getattr(resp, "raw", None)
    sock = None
    try:
        if raw is not None:
            fp = getattr(raw, "_fp", None)
            if fp is not None:
                buf = getattr(fp, "fp", None)
                fp_raw = getattr(buf, "raw", None) if buf is not None else getattr(fp, "raw", None)
                sock = getattr(fp_raw, "_sock", None) if fp_raw is not None else getattr(fp, "_sock", None)
            if sock is None:
                conn = getattr(raw, "_connection", None)
                sock = getattr(conn, "sock", None) if conn is not None else None
    except Exception:
        sock = None
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            if isinstance(sock, _socket.socket):
                _socket.socket.close(sock)
            else:
                sock.close()
        except Exception:
            pass


@dataclass
class ProbeResult:
    """Metadata gathered from probing a remote URL before downloading."""

    final_url: str
    filename: str
    total_size: int = -1
    resume_capable: bool = False
    content_type: str = ""
    etag: str = ""
    last_modified: str = ""
    status_code: int = 0
    error: str = ""


def build_requests_session(
    settings: AppSettings,
    *,
    referer: str = "",
    user_agent: str = "",
    cookies: str = "",
    custom_headers: dict[str, str] | None = None,
    auth_user: str = "",
    auth_pass: str = "",
    site_login: SiteLogin | None = None,
) -> requests.Session:
    """Create a configured requests.Session with TCP tuning, proxy, headers, and Basic Auth."""
    session = requests.Session()
    adapter = TunedHTTPAdapter(pool_connections=32, pool_maxsize=32)
    session.mount("http://", adapter)
    session.mount("https://", adapter)

    if settings.proxy_mode == "none":
        session.trust_env = False
    elif settings.proxy_mode == "system":
        session.trust_env = True
    elif settings.proxy_mode == "manual" and settings.proxy_host.strip():
        session.trust_env = False
        scheme = "socks5h" if settings.proxy_type == "socks5" else "http"
        creds = ""
        if settings.proxy_user:
            creds = f"{quote(settings.proxy_user, safe='')}:{quote(settings.proxy_pass, safe='')}@"
        proxy_url = f"{scheme}://{creds}{settings.proxy_host.strip()}:{int(settings.proxy_port)}"
        session.proxies = {"http": proxy_url, "https": proxy_url}

    headers: dict[str, str] = {
        "User-Agent": user_agent.strip() or settings.user_agent,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }
    if referer.strip():
        headers["Referer"] = referer.strip()
    if cookies.strip():
        headers["Cookie"] = cookies.strip()
    if custom_headers:
        for k, v in custom_headers.items():
            headers[str(k)] = str(v)
    session.headers.update(headers)

    eff_user = auth_user or (site_login.username if site_login else "")
    eff_pass = auth_pass if auth_user else (site_login.password if site_login else "")
    if eff_user:
        session.auth = HTTPBasicAuth(eff_user, eff_pass)

    return session


def _parse_int_header(headers: Any, key: str, default: int = -1) -> int:
    val = headers.get(key)
    if val is None:
        return default
    try:
        parsed = int(str(val).strip())
        return parsed if parsed >= 0 else default
    except ValueError:
        return default


def probe_url(
    url: str,
    settings: AppSettings,
    *,
    referer: str = "",
    user_agent: str = "",
    cookies: str = "",
    custom_headers: dict[str, str] | None = None,
    auth_user: str = "",
    auth_pass: str = "",
    site_login: SiteLogin | None = None,
) -> ProbeResult:
    """Probe URL using HEAD and/or 1-byte Range GET to detect size, filename, and resume support."""
    session = build_requests_session(
        settings,
        referer=referer,
        user_agent=user_agent,
        cookies=cookies,
        custom_headers=custom_headers,
        auth_user=auth_user,
        auth_pass=auth_pass,
        site_login=site_login,
    )
    timeout = (settings.connect_timeout, settings.read_timeout)
    final_url = url
    total_size = -1
    resume_capable = False
    content_type = ""
    etag = ""
    last_modified = ""
    status_code = 0
    best_headers: dict[str, str] = {}

    try:
        try:
            head_resp = session.head(url, allow_redirects=True, timeout=timeout)
            status_code = head_resp.status_code
            final_url = head_resp.url or url
            if 200 <= status_code < 400:
                best_headers = dict(head_resp.headers)
                content_type = head_resp.headers.get("Content-Type", "")
                etag = head_resp.headers.get("ETag", "")
                last_modified = head_resp.headers.get("Last-Modified", "")
                total_size = _parse_int_header(head_resp.headers, "Content-Length", -1)
                accept_ranges = head_resp.headers.get("Accept-Ranges", "").lower()
                resume_capable = "bytes" in accept_ranges and total_size > 0
            head_resp.close()
        except requests.RequestException:
            status_code = 0

        # Fallback or confirm with Range: bytes=0-0 if HEAD was rejected or lacked size/range clarity
        if status_code == 0 or status_code >= 400 or total_size < 0 or not resume_capable:
            resp = session.get(
                url,
                headers={"Range": "bytes=0-0"},
                allow_redirects=True,
                stream=True,
                timeout=timeout,
            )
            try:
                status_code = resp.status_code
                final_url = resp.url or final_url
                if status_code >= 400:
                    return ProbeResult(
                        final_url=final_url,
                        filename=extract_filename_from_headers_or_url(resp.headers, final_url),
                        status_code=status_code,
                        error=f"HTTP {status_code} {resp.reason or ''}".strip(),
                    )
                best_headers = dict(resp.headers)
                content_type = resp.headers.get("Content-Type", content_type)
                etag = resp.headers.get("ETag", etag)
                last_modified = resp.headers.get("Last-Modified", last_modified)

                if status_code == 206:
                    resume_capable = True
                    cr = resp.headers.get("Content-Range", "")
                    match = _CONTENT_RANGE_RE.search(cr)
                    if match and match.group(3) != "*":
                        total_size = int(match.group(3))
                    elif total_size < 0:
                        total_size = _parse_int_header(resp.headers, "Content-Length", -1)
                else:
                    # Server responded 200 to Range: bytes=0-0 -> does not support range requests
                    resume_capable = False
                    cl = _parse_int_header(resp.headers, "Content-Length", -1)
                    if cl >= 0:
                        total_size = cl
            finally:
                resp.close()

        filename = extract_filename_from_headers_or_url(best_headers, final_url, content_type)
        return ProbeResult(
            final_url=final_url,
            filename=filename,
            total_size=total_size,
            resume_capable=resume_capable,
            content_type=content_type,
            etag=etag,
            last_modified=last_modified,
            status_code=status_code,
            error="",
        )
    except requests.RequestException as exc:
        return ProbeResult(
            final_url=final_url,
            filename=extract_filename_from_headers_or_url({}, final_url),
            status_code=status_code,
            error=str(exc),
        )
    finally:
        session.close()


class _SpeedTracker:
    """Sliding window byte counter for smooth EMA speed estimation."""

    def __init__(self, window_sec: float = 1.5) -> None:
        self._window = window_sec
        self._lock = threading.Lock()
        self._samples: deque[tuple[float, int]] = deque()
        self._ema_bps: float = 0.0

    def record(self, num_bytes: int) -> None:
        now = time.monotonic()
        with self._lock:
            self._samples.append((now, num_bytes))
            self._prune(now)

    def _prune(self, now: float) -> None:
        cutoff = now - self._window
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    def speed_bps(self) -> float:
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            if not self._samples:
                self._ema_bps *= 0.5
                return 0.0 if self._ema_bps < 1.0 else self._ema_bps
            total_bytes = sum(b for _, b in self._samples)
            span = max(0.25, now - self._samples[0][0])
            instant = total_bytes / span
            if self._ema_bps <= 0:
                self._ema_bps = instant
            else:
                self._ema_bps = 0.55 * instant + 0.45 * self._ema_bps
            return self._ema_bps


class DownloadTask:
    """Coordinates multi-segment downloading, dynamic bisection, pause/resume, and completion."""

    def __init__(
        self,
        item: DownloadItem,
        manager: DownloadManager,
        global_limiter: TokenBucketLimiter,
        site_login: SiteLogin | None = None,
        prev_task: Any = None,
    ) -> None:
        self.item = item
        self.manager = manager
        self.global_limiter = global_limiter
        self.site_login = site_login
        self._prev_task = prev_task
        self.item_limiter = TokenBucketLimiter(item.speed_limit_kbps, item.speed_limit_enabled)

        self._stop_event = threading.Event()
        self._pause_requested = False
        self._desired_stop_status = DownloadStatus.PAUSED
        self._seg_lock = threading.RLock()
        self._file_lock = threading.Lock()
        self._resp_lock = threading.Lock()
        self._active_responses: set[requests.Response] = set()
        self._active_curl_workers: set[NativeCurlWorker] = set()
        self._resolved_ips: list[str] = []
        self._file_handle: Any = None
        self._next_seg_id = 1
        self._fallback_single = False
        self._fallback_claimed = False
        self._total_tracker = _SpeedTracker()
        self._seg_trackers: dict[int, _SpeedTracker] = {}
        self._worker_errors: list[str] = []
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._pause_requested = False
        self._thread = threading.Thread(
            target=self._run,
            name=f"IDMTask-{self.item.id}",
            daemon=True,
        )
        self._thread.start()

    def pause(self, status: DownloadStatus = DownloadStatus.PAUSED) -> None:
        self._pause_requested = True
        self._desired_stop_status = status
        self._stop_event.set()
        self._abort_active_responses()

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout=timeout)

    def update_speed_limit(self, enabled: bool, kbps: int) -> None:
        self.item.speed_limit_enabled = bool(enabled)
        self.item.speed_limit_kbps = int(kbps)
        self.item_limiter.set_limit(kbps, enabled)

    def _abort_active_responses(self) -> None:
        with self._resp_lock:
            responses = list(self._active_responses)
            curl_workers = list(self._active_curl_workers)
        for cw in curl_workers:
            try:
                cw.abort()
            except Exception:
                pass
        for resp in responses:
            force_close_response(resp)

    def _register_response(self, resp: requests.Response) -> None:
        with self._resp_lock:
            self._active_responses.add(resp)

    def _unregister_response(self, resp: requests.Response) -> None:
        with self._resp_lock:
            self._active_responses.discard(resp)
        try:
            resp.close()
        except Exception:
            pass

    def _make_session(self) -> requests.Session:
        return build_requests_session(
            self.manager.settings,
            referer=self.item.referer,
            user_agent=self.item.user_agent,
            cookies=self.item.cookies,
            custom_headers=self.item.custom_headers,
            auth_user=self.item.auth_user,
            auth_pass=self.item.auth_pass,
            site_login=self.site_login,
        )

    def _prepare_item_and_segments(self) -> bool:
        """Probe URL if needed and initialize/validate segment map and temp file."""
        settings = self.manager.settings
        needs_probe = (not self.item.final_url) or (
            self.item.total_size < 0 and not self.item.segments
        )
        if needs_probe:
            max_retries = max(0, int(settings.max_retries))
            retry_delay = max(0.2, float(settings.retry_delay))
            probe: ProbeResult | None = None
            for attempt in range(max_retries + 1):
                probe = probe_url(
                    self.item.url,
                    settings,
                    referer=self.item.referer,
                    user_agent=self.item.user_agent,
                    cookies=self.item.cookies,
                    custom_headers=self.item.custom_headers,
                    auth_user=self.item.auth_user,
                    auth_pass=self.item.auth_pass,
                    site_login=self.site_login,
                )
                if self._stop_event.is_set():
                    return False
                if not probe.error:
                    break
                is_transient = probe.status_code in (0, 429, 500, 502, 503, 504)
                if not is_transient or attempt >= max_retries:
                    self.item.error_message = probe.error
                    return False
                backoff = min(15.0, retry_delay * (2 ** min(attempt, 3)))
                if self._stop_event.wait(backoff):
                    return False
            assert probe is not None
            self.item.final_url = probe.final_url or self.item.url
            self.item.total_size = probe.total_size
            self.item.resume_capable = probe.resume_capable
            self.item.content_type = probe.content_type
            self.item.etag = probe.etag
            self.item.last_modified = probe.last_modified
            if (not self.item.filename or self.item.id in self.manager._auto_named_ids) and probe.filename:
                self.manager._auto_named_ids.discard(self.item.id)
                self.item.filename = probe.filename
                cat = self.manager.db.resolve_category_for_filename(self.item.filename)
                if self.item.id in self.manager._auto_dir_ids:
                    self.manager._auto_dir_ids.discard(self.item.id)
                    self.item.category = cat.name
                    self.item.save_dir = cat.save_dir
                dest = unique_filepath(
                    self.item.save_dir or settings.default_save_dir,
                    self.item.filename,
                    self.manager.reserved_save_paths(exclude_id=self.item.id),
                )
                self.item.save_path = str(dest)
                self.item.filename = dest.name

        if not self.item.final_url:
            self.item.final_url = self.item.url

        target_host = urlsplit(self.item.final_url).hostname or ""
        self._resolved_ips = resolve_all_ips(target_host) if (settings.proxy_mode != "manual" and target_host) else []

        if not self.item.save_dir:
            self.item.save_dir = settings.default_save_dir
        if not self.item.save_path:
            dest = unique_filepath(
                self.item.save_dir,
                self.item.filename or "download.bin",
                self.manager.reserved_save_paths(exclude_id=self.item.id),
            )
            self.item.filename = dest.name
            self.item.save_path = str(dest)

        temp_dir = Path(settings.temp_dir)
        temp_dir.mkdir(parents=True, exist_ok=True)
        existing_temp = Path(self.item.temp_path) if self.item.temp_path else None
        if not self.item.temp_path or (existing_temp is not None and not existing_temp.exists() and not self.item.segments):
            self.item.temp_path = str(
                choose_same_drive_temp_path(
                    self.item.id,
                    temp_dir,
                    self.item.save_dir or settings.default_save_dir,
                )
            )

        temp_file = Path(self.item.temp_path)
        can_resume_existing = (
            self.item.resume_capable
            and bool(self.item.segments)
            and temp_file.exists()
            and self.item.total_size > 0
        )

        if can_resume_existing:
            self._file_handle = open_sparse_random_file(temp_file, "r+b")
            for seg in self.item.segments:
                if not seg.is_done:
                    seg.status = "Queued..."
                    seg.error = ""
                else:
                    seg.status = "Complete"
            self._next_seg_id = max((s.seg_id for s in self.item.segments), default=0) + 1
        else:
            self._file_handle = open_sparse_random_file(temp_file, "w+b")
            self.item.downloaded_size = 0
            if self.item.total_size == 0:
                self.item.segments = [SegmentState(seg_id=1, start=0, current=0, end=-1, status="Complete")]
                self._next_seg_id = 2
                return True

            if self.item.resume_capable and self.item.total_size > 0:
                max_conns = max(1, min(32, int(self.item.max_connections)))
                n_segs = max(1, min(max_conns, self.item.total_size // _MIN_INITIAL_SEG_BYTES))
                part = self.item.total_size // n_segs
                segs: list[SegmentState] = []
                offset = 0
                for idx in range(1, n_segs + 1):
                    end = (self.item.total_size - 1) if idx == n_segs else (offset + part - 1)
                    segs.append(
                        SegmentState(
                            seg_id=idx,
                            start=offset,
                            current=offset,
                            end=end,
                            status="Connecting...",
                        )
                    )
                    offset = end + 1
                self.item.segments = segs
                self._next_seg_id = n_segs + 1
            else:
                end = self.item.total_size - 1 if self.item.total_size > 0 else -1
                self.item.segments = [
                    SegmentState(seg_id=1, start=0, current=0, end=end, status="Connecting...")
                ]
                self._next_seg_id = 2

        for seg in self.item.segments:
            self._seg_trackers[seg.seg_id] = _SpeedTracker()
        return True

    def _recompute_progress_locked(self) -> None:
        total_dl = sum(s.downloaded for s in self.item.segments)
        self.item.downloaded_size = total_dl
        speed = self._total_tracker.speed_bps()
        self.item.speed_bps = speed
        if self.item.total_size > 0 and speed > 0:
            remaining = max(0, self.item.total_size - total_dl)
            self.item.eta_seconds = remaining / speed
        else:
            self.item.eta_seconds = None
        for seg in self.item.segments:
            tracker = self._seg_trackers.get(seg.seg_id)
            if tracker and not seg.is_done and seg.status == "Receiving data...":
                seg.speed_bps = tracker.speed_bps()
            else:
                seg.speed_bps = 0.0

    def _try_steal_segment(self) -> SegmentState | None:
        """Bisect the slowest/largest active segment using ETA-aware dynamic segmentation."""
        if (
            not self.manager.settings.dynamic_segmentation
            or not self.item.resume_capable
            or self.item.total_size <= 0
            or self._fallback_single
            or self._stop_event.is_set()
        ):
            return None

        with self._seg_lock:
            best_donor: SegmentState | None = None
            best_rem = 0
            best_eta = -1.0
            best_donor_speed = 0.0
            active_speeds: list[float] = []

            for candidate in self.item.segments:
                if candidate.end < 0 or candidate.is_done:
                    continue
                if candidate.status not in ("Receiving data...", "Connecting...", "Queued..."):
                    continue
                tracker = self._seg_trackers.get(candidate.seg_id)
                c_speed = tracker.speed_bps() if tracker else 0.0
                if c_speed > 0:
                    active_speeds.append(c_speed)
                rem = candidate.end - candidate.current + 1
                if rem < _MIN_DYNAMIC_SPLIT_BYTES:
                    continue
                est_eta = rem / max(c_speed, 16384.0)
                if (est_eta, rem) > (best_eta, best_rem):
                    best_eta = est_eta
                    best_rem = rem
                    best_donor = candidate
                    best_donor_speed = c_speed

            if best_donor is None:
                return None

            avg_speed = (sum(active_speeds) / len(active_speeds)) if active_speeds else 0.0
            if best_donor_speed > 0 and avg_speed > best_donor_speed * 2.0 and best_rem >= 512 * 1024:
                donor_keep = max(128 * 1024, int(best_rem * 0.35))
                mid = best_donor.current + donor_keep - 1
            else:
                mid = best_donor.current + (best_rem // 2) - 1
            if mid < best_donor.current or mid + 1 > best_donor.end:
                return None

            new_seg = SegmentState(
                seg_id=self._next_seg_id,
                start=mid + 1,
                current=mid + 1,
                end=best_donor.end,
                status="Connecting...",
            )
            self._next_seg_id += 1
            best_donor.end = mid
            self.item.segments.append(new_seg)
            self._seg_trackers[new_seg.seg_id] = _SpeedTracker()
            return new_seg

    def _buffer_flush_limit(self) -> int:
        if self.global_limiter.enabled or self.item.speed_limit_enabled:
            return _WRITE_BUFFER_MIN
        spd = self.item.speed_bps
        if spd >= 32 * 1024 * 1024:
            return _WRITE_BUFFER_MAX
        if spd >= 8 * 1024 * 1024:
            return 2 * 1024 * 1024
        if spd >= 2 * 1024 * 1024:
            return 1024 * 1024
        return 512 * 1024

    def _write_buffer(self, seg: SegmentState, buf: bytearray) -> tuple[int, bool]:
        """Flush buffered chunk bytes under _seg_lock and perform disk I/O under _file_lock."""
        if not buf:
            with self._seg_lock:
                return 0, seg.is_done
        with self._seg_lock:
            if self._file_handle is None:
                buf.clear()
                return 0, False
            if seg.end >= 0:
                room = max(0, seg.end - seg.current + 1)
                if room <= 0:
                    seg.status = "Complete"
                    buf.clear()
                    return 0, True
                payload = bytes(memoryview(buf)[:room])
            else:
                payload = bytes(buf)

            write_offset = seg.current
            seg.current += len(payload)
            seg.status = "Complete" if seg.is_done else "Receiving data..."
            self._recompute_progress_locked()
            finished = seg.is_done
            buf.clear()

        with self._file_lock:
            if self._file_handle is not None:
                write_all_at(self._file_handle, write_offset, payload)
        return len(payload), finished

    def _append_chunk_buffered(
        self,
        seg: SegmentState,
        chunk: bytes,
        buf: bytearray,
        last_flush_ref: list[float],
    ) -> tuple[bool, bool]:
        """Record speed, buffer chunk, and flush adaptively. Returns (should_continue, seg_finished)."""
        n = len(chunk)
        self._total_tracker.record(n)
        tracker = self._seg_trackers.get(seg.seg_id)
        if tracker:
            tracker.record(n)
        buf.extend(chunk)
        now = time.monotonic()
        initial_kick = seg.downloaded == 0 and len(buf) >= _WRITE_BUFFER_MIN
        near_end = seg.end >= 0 and (seg.current + len(buf)) > seg.end
        if initial_kick or near_end or len(buf) >= self._buffer_flush_limit() or (now - last_flush_ref[0]) >= _FLUSH_INTERVAL_SEC:
            _, finished = self._write_buffer(seg, buf)
            last_flush_ref[0] = now
            if finished or (self._fallback_single and seg.seg_id != 1):
                return False, finished
        return True, False

    def _write_chunk(self, seg: SegmentState, data: bytes) -> tuple[int, bool]:
        """Write an unbuffered chunk safely under locks (helper for single-chunk callers)."""
        self._total_tracker.record(len(data))
        tracker = self._seg_trackers.get(seg.seg_id)
        if tracker:
            tracker.record(len(data))
        return self._write_buffer(seg, bytearray(data))

    def _claim_single_stream_fallback(self, content_length: int) -> SegmentState | None:
        with self._seg_lock:
            if self._fallback_claimed:
                return None
            self._fallback_claimed = True
            self._fallback_single = True
            if content_length >= 0:
                self.item.total_size = content_length
            self.item.resume_capable = False
            single = SegmentState(
                seg_id=1,
                start=0,
                current=0,
                end=self.item.total_size - 1 if self.item.total_size > 0 else -1,
                status="Receiving data...",
            )
            self.item.segments = [single]
            self._seg_trackers = {1: _SpeedTracker()}
            with self._file_lock:
                if self._file_handle:
                    self._file_handle.seek(0)
                    self._file_handle.truncate(0)
            return single

    def _consume_limiters(self, num_bytes: int) -> bool:
        if not self.global_limiter.consume(num_bytes, self._stop_event):
            return False
        if self.item.speed_limit_enabled:
            if not self.item_limiter.consume(num_bytes, self._stop_event):
                return False
        return True

    def _stream_response_to_segment(self, resp: requests.Response, seg: SegmentState) -> None:
        with self._seg_lock:
            seg.status = "Receiving data..."
        buf = bytearray()
        last_flush = [time.monotonic()]
        try:
            for chunk in resp.iter_content(chunk_size=_CHUNK_SIZE):
                if self._stop_event.is_set():
                    return
                if not chunk:
                    continue
                if not self._consume_limiters(len(chunk)):
                    return
                cont, _ = self._append_chunk_buffered(seg, chunk, buf, last_flush)
                if not cont:
                    return
        finally:
            if buf:
                self._write_buffer(seg, buf)

    def _download_segment(self, initial_seg: SegmentState, worker_idx: int = 0) -> None:
        if is_native_curl_available():
            self._download_segment_curl(initial_seg, worker_idx)
        else:
            self._download_segment_requests(initial_seg)

    def _download_segment_curl(self, initial_seg: SegmentState, worker_idx: int = 0) -> None:
        worker = NativeCurlWorker(self.manager.settings)
        with self._resp_lock:
            self._active_curl_workers.add(worker)

        seg: SegmentState | None = initial_seg
        max_retries = max(0, int(self.manager.settings.max_retries))
        retry_delay = max(0.2, float(self.manager.settings.retry_delay))
        eff_user = self.item.auth_user or (self.site_login.username if self.site_login else "")
        eff_pass = self.item.auth_pass if self.item.auth_user else (self.site_login.password if self.site_login else "")

        try:
            while seg is not None and not self._stop_event.is_set():
                if self._fallback_single and seg.seg_id != 1:
                    return
                if seg.is_done:
                    seg = self._try_steal_segment()
                    continue

                attempt = 0
                while not self._stop_event.is_set():
                    if self._fallback_single and seg.seg_id != 1:
                        return

                    with self._seg_lock:
                        start_pos = seg.current
                        end_pos = seg.end
                        use_range = self.item.resume_capable and end_pos >= start_pos
                        seg.status = "Connecting..."
                        seg.error = ""

                    range_start: int | None = None
                    range_end: int | None = None
                    if use_range:
                        range_start, range_end = start_pos, end_pos
                    elif start_pos > 0 and end_pos < 0:
                        range_start, range_end = start_pos, None

                    resolved_ip = ""
                    if self._resolved_ips:
                        resolved_ip = self._resolved_ips[(worker_idx + attempt) % len(self._resolved_ips)]

                    buf = bytearray()
                    last_flush = [time.monotonic()]
                    lost_fallback = False
                    seg_started_ts = time.monotonic()
                    low_speed_since = 0.0

                    def _on_headers(status_code: int, _reason: str, headers: dict[str, str]) -> bool:
                        nonlocal seg, lost_fallback
                        if use_range and status_code == 200:
                            cl = _parse_int_header(headers, "content-length", -1)
                            single = self._claim_single_stream_fallback(cl)
                            if single is None:
                                lost_fallback = True
                                return False
                            seg = single
                        else:
                            with self._seg_lock:
                                assert seg is not None
                                seg.status = "Receiving data..."
                        return True

                    def _on_chunk(chunk: bytes) -> bool:
                        assert seg is not None
                        if self._stop_event.is_set():
                            return False
                        if not self._consume_limiters(len(chunk)):
                            return False
                        cont, _ = self._append_chunk_buffered(seg, chunk, buf, last_flush)
                        return cont

                    def _stall_check() -> bool:
                        nonlocal low_speed_since
                        if not use_range or attempt >= max_retries or len(self._resolved_ips) <= 1:
                            return False
                        assert seg is not None
                        rem = seg.end - seg.current + 1 if seg.end >= 0 else 0
                        if rem <= 512 * 1024:
                            return False
                        now = time.monotonic()
                        if (now - seg_started_ts) < 2.0:
                            return False
                        tracker = self._seg_trackers.get(seg.seg_id)
                        seg_spd = tracker.speed_bps() if tracker else 0.0
                        if self.item.speed_bps > 262144.0 and seg_spd < 16384.0:
                            if low_speed_since == 0.0:
                                low_speed_since = now
                            elif (now - low_speed_since) >= 5.0:
                                return True
                        else:
                            low_speed_since = 0.0
                        return False

                    try:
                        target_url = self.item.final_url or self.item.url
                        worker.stream_request(
                            target_url,
                            range_start=range_start,
                            range_end=range_end,
                            referer=self.item.referer,
                            user_agent=self.item.user_agent,
                            cookies=self.item.cookies,
                            custom_headers=self.item.custom_headers,
                            auth_user=eff_user,
                            auth_pass=eff_pass,
                            resolved_ip=resolved_ip,
                            accept_encoding="identity",
                            stop_event=self._stop_event,
                            on_headers=_on_headers,
                            on_chunk=_on_chunk,
                            stall_check=_stall_check,
                        )
                        if buf:
                            self._write_buffer(seg, buf)

                        if self._stop_event.is_set() or lost_fallback:
                            return
                        if self._fallback_single and seg.seg_id != 1:
                            return

                        with self._seg_lock:
                            if seg.end < 0:
                                seg.status = "Complete"
                                if self.item.total_size < 0:
                                    self.item.total_size = seg.current
                                self._recompute_progress_locked()
                                return
                            if seg.is_done:
                                seg.status = "Complete"
                                break

                        raise NativeNetworkError("Stream ended before segment end", 18)

                    except NativeTransferAborted:
                        if buf:
                            self._write_buffer(seg, buf)
                        return
                    except NativeHttpError as exc:
                        if buf:
                            self._write_buffer(seg, buf)
                        if self._stop_event.is_set():
                            return
                        if exc.status_code in (429, 500, 502, 503, 504):
                            attempt += 1
                            if attempt > max_retries:
                                msg = str(exc)
                                with self._seg_lock:
                                    seg.status = "Error"
                                    seg.error = msg
                                self._worker_errors.append(msg)
                                return
                            with self._seg_lock:
                                seg.status = f"Retrying ({attempt}/{max_retries})..."
                                seg.error = str(exc)
                            backoff = min(15.0, retry_delay * (2 ** min(attempt - 1, 3)))
                            if self._stop_event.wait(backoff):
                                return
                            continue
                        msg = str(exc)
                        with self._seg_lock:
                            seg.status = "Error"
                            seg.error = msg
                        self._worker_errors.append(msg)
                        return
                    except NativeNetworkError as exc:
                        if buf:
                            self._write_buffer(seg, buf)
                        if self._stop_event.is_set():
                            return
                        attempt += 1
                        if attempt > max_retries:
                            msg = str(exc)
                            with self._seg_lock:
                                seg.status = "Error"
                                seg.error = msg
                            self._worker_errors.append(msg)
                            return
                        with self._seg_lock:
                            seg.status = f"Retrying ({attempt}/{max_retries})..."
                            seg.error = str(exc)
                        backoff = min(15.0, retry_delay * (2 ** min(attempt - 1, 3)))
                        if self._stop_event.wait(backoff):
                            return
                    finally:
                        if buf:
                            self._write_buffer(seg, buf)

                seg = self._try_steal_segment()
        finally:
            with self._resp_lock:
                self._active_curl_workers.discard(worker)
            worker.close()

    def _download_segment_requests(self, initial_seg: SegmentState) -> None:
        session = self._make_session()
        seg: SegmentState | None = initial_seg
        max_retries = max(0, int(self.manager.settings.max_retries))
        retry_delay = max(0.2, float(self.manager.settings.retry_delay))
        timeout = (self.manager.settings.connect_timeout, self.manager.settings.read_timeout)

        try:
            while seg is not None and not self._stop_event.is_set():
                if self._fallback_single and seg.seg_id != 1:
                    return
                if seg.is_done:
                    seg = self._try_steal_segment()
                    continue

                attempt = 0
                while not self._stop_event.is_set():
                    if self._fallback_single and seg.seg_id != 1:
                        return

                    req_headers: dict[str, str] = {}
                    with self._seg_lock:
                        start_pos = seg.current
                        end_pos = seg.end
                        use_range = self.item.resume_capable and end_pos >= start_pos
                        if use_range:
                            req_headers["Range"] = f"bytes={start_pos}-{end_pos}"
                        elif start_pos > 0 and end_pos < 0:
                            req_headers["Range"] = f"bytes={start_pos}-"
                        seg.status = "Connecting..."
                        seg.error = ""

                    resp: requests.Response | None = None
                    try:
                        target_url = self.item.final_url or self.item.url
                        resp = session.get(
                            target_url,
                            headers=req_headers,
                            stream=True,
                            allow_redirects=True,
                            timeout=timeout,
                        )
                        self._register_response(resp)

                        if resp.status_code in (429, 500, 502, 503, 504):
                            raise requests.HTTPError(
                                f"HTTP {resp.status_code}", response=resp
                            )
                        if resp.status_code >= 400:
                            msg = f"HTTP {resp.status_code} {resp.reason or ''}".strip()
                            with self._seg_lock:
                                seg.status = "Error"
                                seg.error = msg
                            self._worker_errors.append(msg)
                            return

                        if use_range and resp.status_code == 200:
                            # Server ignored Range header; switch cleanly to single-stream download
                            claimed_fallback = False
                            with self._seg_lock:
                                if not self._fallback_claimed:
                                    self._fallback_claimed = True
                                    self._fallback_single = True
                                    claimed_fallback = True
                                    cl = _parse_int_header(resp.headers, "Content-Length", -1)
                                    if cl >= 0:
                                        self.item.total_size = cl
                                    self.item.resume_capable = False
                                    single = SegmentState(
                                        seg_id=1,
                                        start=0,
                                        current=0,
                                        end=self.item.total_size - 1 if self.item.total_size > 0 else -1,
                                        status="Receiving data...",
                                    )
                                    self.item.segments = [single]
                                    self._seg_trackers = {1: _SpeedTracker()}
                                    with self._file_lock:
                                        if self._file_handle:
                                            self._file_handle.seek(0)
                                            self._file_handle.truncate(0)
                                    seg = single
                            if not claimed_fallback:
                                return

                        self._stream_response_to_segment(resp, seg)
                        if self._stop_event.is_set():
                            return
                        if self._fallback_single and seg.seg_id != 1:
                            return

                        with self._seg_lock:
                            if seg.end < 0:
                                seg.status = "Complete"
                                if self.item.total_size < 0:
                                    self.item.total_size = seg.current
                                self._recompute_progress_locked()
                                return
                            if seg.is_done:
                                seg.status = "Complete"
                                break

                        # Stream ended prematurely before reaching seg.end
                        raise requests.ConnectionError("Stream ended before segment end")

                    except requests.RequestException as exc:
                        if self._stop_event.is_set():
                            return
                        attempt += 1
                        if attempt > max_retries:
                            msg = str(exc)
                            with self._seg_lock:
                                seg.status = "Error"
                                seg.error = msg
                            self._worker_errors.append(msg)
                            return
                        with self._seg_lock:
                            seg.status = f"Retrying ({attempt}/{max_retries})..."
                            seg.error = str(exc)
                        backoff = min(15.0, retry_delay * (2 ** min(attempt - 1, 3)))
                        if self._stop_event.wait(backoff):
                            return
                    finally:
                        if resp is not None:
                            self._unregister_response(resp)

                seg = self._try_steal_segment()
        finally:
            session.close()

    def _finalize_file(self) -> None:
        with self._file_lock:
            if self._file_handle is not None:
                all_done = bool(self.item.segments) and all(s.is_done for s in self.item.segments)
                wrote_all = self.item.total_size <= 0 or (
                    sum(s.downloaded for s in self.item.segments) >= self.item.total_size
                )
                if all_done and wrote_all:
                    clear_sparse_attribute(self._file_handle)
                self._file_handle.flush()
                self._file_handle.close()
                self._file_handle = None

        temp_path = Path(self.item.temp_path)
        dest_dir = Path(self.item.save_dir or self.manager.settings.default_save_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        desired_dest = Path(self.item.save_path) if self.item.save_path else dest_dir / (self.item.filename or "download.bin")
        if desired_dest.exists():
            desired_dest = unique_filepath(
                desired_dest.parent,
                desired_dest.name,
                self.manager.reserved_save_paths(exclude_id=self.item.id),
            )
            self.item.save_path = str(desired_dest)
            self.item.save_dir = str(desired_dest.parent)
            self.item.filename = desired_dest.name

        if self.item.total_size >= 0 and temp_path.exists():
            actual = temp_path.stat().st_size
            if actual > self.item.total_size:
                with temp_path.open("r+b") as fh:
                    fh.truncate(self.item.total_size)

        move_file_low_io(temp_path, desired_dest, stop_event=self._stop_event)

    def _close_file_handle(self) -> None:
        with self._file_lock:
            if self._file_handle is not None:
                try:
                    self._file_handle.flush()
                    self._file_handle.close()
                except OSError:
                    pass
                self._file_handle = None

    def _run(self) -> None:
        if self._prev_task is not None:
            self._prev_task.wait(timeout=5.0)
            self._prev_task = None
            if self._stop_event.is_set() or not self.manager.is_current_task(self.item.id, self):
                return

        self.item.last_try_at = time.time()
        self.item.error_message = ""
        self.item.status = DownloadStatus.CONNECTING
        self.manager._notify_status(self.item, task=self)

        if not self._prepare_item_and_segments():
            self._close_file_handle()
            if self._pause_requested:
                self.item.status = self._desired_stop_status
            else:
                self.item.status = DownloadStatus.ERROR
                if not self.item.error_message:
                    self.item.error_message = "Failed to initialize download."
            self.item.speed_bps = 0.0
            self.item.eta_seconds = None
            self.manager._on_task_finished(self.item, task=self)
            return

        if self.item.total_size == 0:
            try:
                self._finalize_file()
                self.item.status = DownloadStatus.COMPLETE
                self.item.completed_at = time.time()
                self.item.speed_bps = 0.0
                self.item.eta_seconds = 0.0
            except InterruptedError:
                self.item.status = self._desired_stop_status
                self.item.speed_bps = 0.0
                self.item.eta_seconds = None
            except OSError as exc:
                self.item.status = DownloadStatus.ERROR
                self.item.error_message = str(exc)
            self.manager._on_task_finished(self.item, task=self)
            return

        self.item.status = DownloadStatus.DOWNLOADING
        self.manager._notify_status(self.item, task=self)

        initial_segs = [s for s in self.item.segments if not s.is_done]
        worker_threads: list[threading.Thread] = []
        for worker_idx, seg in enumerate(initial_segs):
            t = threading.Thread(
                target=self._download_segment,
                args=(seg, worker_idx),
                name=f"IDMSeg-{self.item.id}-{seg.seg_id}",
                daemon=True,
            )
            worker_threads.append(t)
            t.start()

        last_persist = time.monotonic()
        last_ui_ping = time.monotonic()
        while any(t.is_alive() for t in worker_threads):
            if self._stop_event.wait(0.1):
                break
            now = time.monotonic()
            with self._seg_lock:
                self._recompute_progress_locked()
            if now - last_ui_ping >= 0.2:
                self.manager._notify_updated(self.item, task=self)
                last_ui_ping = now
            if now - last_persist >= 5.0:
                self.manager.persist_item(self.item)
                last_persist = now

        for t in worker_threads:
            t.join()

        with self._seg_lock:
            self._recompute_progress_locked()

        if self._pause_requested or self._stop_event.is_set():
            self._close_file_handle()
            with self._seg_lock:
                for seg in self.item.segments:
                    if not seg.is_done:
                        seg.status = "Paused"
                    seg.speed_bps = 0.0
            self.item.status = self._desired_stop_status
            self.item.speed_bps = 0.0
            self.item.eta_seconds = None
            self.manager._on_task_finished(self.item, task=self)
            return

        all_done = bool(self.item.segments) and all(s.is_done for s in self.item.segments)
        size_ok = self.item.total_size < 0 or self.item.downloaded_size == self.item.total_size
        if all_done and size_ok and not self._worker_errors:
            try:
                self._finalize_file()
                self.item.status = DownloadStatus.COMPLETE
                self.item.completed_at = time.time()
                self.item.speed_bps = 0.0
                self.item.eta_seconds = 0.0
                self.item.error_message = ""
            except InterruptedError:
                self.item.status = self._desired_stop_status
                self.item.speed_bps = 0.0
                self.item.eta_seconds = None
            except OSError as exc:
                self.item.status = DownloadStatus.ERROR
                self.item.error_message = str(exc)
        else:
            self._close_file_handle()
            self.item.status = DownloadStatus.ERROR
            self.item.speed_bps = 0.0
            self.item.eta_seconds = None
            self.item.error_message = self._worker_errors[0] if self._worker_errors else "Download incomplete"

        self.manager._on_task_finished(self.item, task=self)


class DownloadManager:
    """Central manager owning DownloadItems, active DownloadTasks, and persistence."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._lock = threading.RLock()
        self.settings: AppSettings = db.load_settings()
        self.global_limiter = TokenBucketLimiter(
            self.settings.global_speed_limit_kbps,
            self.settings.global_speed_limit_enabled,
        )
        self._items: dict[str, DownloadItem] = {}
        self._tasks: dict[str, Any] = {}
        self._stopping_tasks: dict[str, Any] = {}
        self._revision: int = 0
        self._auto_named_ids: set[str] = set()
        self._auto_dir_ids: set[str] = set()
        self._listeners: dict[str, list[Callable[[Any], None]]] = {
            "added": [],
            "updated": [],
            "removed": [],
            "status_changed": [],
            "completed": [],
            "error": [],
        }

        for loaded in db.load_downloads():
            if loaded.status in ACTIVE_STATUSES:
                loaded.status = DownloadStatus.PAUSED
                loaded.speed_bps = 0.0
                loaded.eta_seconds = None
                for seg in loaded.segments:
                    if not seg.is_done:
                        seg.status = "Paused"
                    seg.speed_bps = 0.0
                db.save_download(loaded)
            self._items[loaded.id] = loaded

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def _bump_revision_locked(self) -> None:
        self._revision += 1

    def is_current_task(self, item_id: str, task: Any) -> bool:
        with self._lock:
            return self._tasks.get(item_id) is task

    def subscribe(self, event: str, callback: Callable[[Any], None]) -> None:
        with self._lock:
            if event in self._listeners:
                self._listeners[event].append(callback)

    def _emit(self, event: str, payload: Any) -> None:
        with self._lock:
            cbs = list(self._listeners.get(event, ()))
        for cb in cbs:
            try:
                cb(payload)
            except Exception:
                pass

    def reload_settings(self) -> AppSettings:
        self.settings = self.db.load_settings()
        self.global_limiter.set_limit(
            self.settings.global_speed_limit_kbps,
            self.settings.global_speed_limit_enabled,
        )
        return self.settings

    def update_global_speed_limit(self, enabled: bool, kbps: int) -> None:
        self.settings.global_speed_limit_enabled = bool(enabled)
        self.settings.global_speed_limit_kbps = int(kbps)
        self.global_limiter.set_limit(kbps, enabled)
        self.db.save_settings(self.settings)

    def update_item_speed_limit(self, item_id: str, enabled: bool, kbps: int) -> None:
        with self._lock:
            item = self._items.get(item_id)
            if not item:
                return
            item.speed_limit_enabled = bool(enabled)
            item.speed_limit_kbps = int(kbps)
            task = self._tasks.get(item_id)
            if task:
                task.update_speed_limit(enabled, kbps)
            self.db.save_download(item)

    def reserved_save_paths(self, exclude_id: str = "") -> set[str]:
        with self._lock:
            return {
                item.save_path
                for item in self._items.values()
                if item.id != exclude_id and item.save_path
            }

    def get_snapshot(self, item_id: str) -> DownloadItem | None:
        with self._lock:
            item = self._items.get(item_id)
            if not item:
                return None
            task = self._tasks.get(item_id)
            if task:
                with task._seg_lock:
                    return item.snapshot()
            return item.snapshot()

    def get_all_snapshots(self) -> list[DownloadItem]:
        with self._lock:
            result: list[DownloadItem] = []
            for item_id, item in self._items.items():
                task = self._tasks.get(item_id)
                if task:
                    with task._seg_lock:
                        result.append(item.snapshot())
                else:
                    result.append(item.snapshot())
            return result

    def total_speed_bps(self) -> float:
        with self._lock:
            return sum(
                item.speed_bps
                for item in self._items.values()
                if item.status in ACTIVE_STATUSES
            )

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for item in self._items.values() if item.status in ACTIVE_STATUSES)

    def add_download(
        self,
        url: str,
        *,
        filename: str = "",
        save_dir: str = "",
        category: str = "",
        queue_name: str = "Main Download Queue",
        description: str = "",
        referer: str = "",
        user_agent: str = "",
        cookies: str = "",
        headers: dict[str, str] | None = None,
        auth_user: str = "",
        auth_pass: str = "",
        max_connections: int | None = None,
        probe: ProbeResult | None = None,
        media_mode: str = "",
        media_format: str = "",
        start_immediately: bool = True,
    ) -> DownloadItem:
        """Create and persist a DownloadItem and optionally start downloading immediately."""
        from .media import detect_media_mode

        settings = self.settings
        eff_mode = (media_mode or "").strip().lower() or detect_media_mode(
            url, probe.content_type if probe else ""
        )
        eff_filename = filename or (probe.filename if probe else "")
        if not eff_filename:
            eff_filename = extract_filename_from_headers_or_url({}, url)
            if eff_mode in ("hls", "ytdlp"):
                stem = os.path.splitext(eff_filename)[0] or "video"
                if media_format == "bestaudio_mp3":
                    eff_filename = f"{stem}.mp3"
                elif media_format == "bestaudio_m4a":
                    eff_filename = f"{stem}.m4a"
                elif Path(eff_filename).suffix.lower() in ("", ".m3u8", ".mpd", ".html", ".htm", ".php"):
                    eff_filename = f"{stem}.mp4"

        resolved_cat = self.db.resolve_category_for_filename(eff_filename)
        eff_category = category or resolved_cat.name
        eff_save_dir = save_dir or resolved_cat.save_dir or settings.default_save_dir
        dest_path = unique_filepath(
            eff_save_dir,
            eff_filename,
            self.reserved_save_paths(),
        )

        item = DownloadItem(
            url=url.strip(),
            final_url=(probe.final_url if probe and probe.final_url else url.strip()),
            filename=dest_path.name,
            save_dir=str(dest_path.parent),
            save_path=str(dest_path),
            category=eff_category,
            queue_name=queue_name or "Main Download Queue",
            queue_order=self.db.next_queue_order(queue_name or "Main Download Queue"),
            status=DownloadStatus.QUEUED,
            total_size=probe.total_size if probe else -1,
            resume_capable=probe.resume_capable if probe else (eff_mode in ("hls", "ytdlp")),
            etag=probe.etag if probe else "",
            last_modified=probe.last_modified if probe else "",
            content_type=probe.content_type if probe else "",
            description=description,
            referer=referer,
            user_agent=user_agent,
            cookies=cookies,
            headers_json="{}" if not headers else __import__("json").dumps(headers),
            auth_user=auth_user,
            auth_pass=auth_pass,
            max_connections=max_connections or settings.default_connections,
            media_mode=eff_mode,
            media_format=media_format.strip(),
        )
        item.temp_path = str(choose_same_drive_temp_path(item.id, settings.temp_dir, dest_path.parent))

        with self._lock:
            self._items[item.id] = item
            if not filename and probe is None and eff_mode == "http":
                self._auto_named_ids.add(item.id)
            if not save_dir and not category and eff_mode == "http":
                self._auto_dir_ids.add(item.id)
            self._bump_revision_locked()
            self.db.save_download(item)

        snap = item.snapshot()
        self._emit("added", snap)
        if start_immediately:
            self.start_download(item.id)
        return snap

    def start_download(self, item_id: str) -> bool:
        from .media import HlsDownloadTask, YtDlpDownloadTask

        with self._lock:
            item = self._items.get(item_id)
            if not item or item.status == DownloadStatus.COMPLETE:
                return False
            existing_task = self._tasks.get(item_id)
            if existing_task and existing_task._thread and existing_task._thread.is_alive():
                return True
            prev_task = self._stopping_tasks.pop(item_id, None)
            login = self.db.find_login_for_url(item.final_url or item.url)
            if item.media_mode == "hls":
                task: Any = HlsDownloadTask(
                    item, self, self.global_limiter, site_login=login, prev_task=prev_task
                )
            elif item.media_mode == "ytdlp":
                task = YtDlpDownloadTask(
                    item, self, self.global_limiter, site_login=login, prev_task=prev_task
                )
            else:
                task = DownloadTask(
                    item, self, self.global_limiter, site_login=login, prev_task=prev_task
                )
            self._tasks[item_id] = task
            self._bump_revision_locked()
            task.start()
            return True

    def pause_download(
        self,
        item_id: str,
        status: DownloadStatus = DownloadStatus.PAUSED,
        *,
        wait: bool = True,
    ) -> None:
        task: Any = None
        snap: DownloadItem | None = None
        with self._lock:
            item = self._items.get(item_id)
            if not item:
                return
            task = self._tasks.pop(item_id, None)
            if task is not None:
                task._pause_requested = True
                task._desired_stop_status = status
                task._stop_event.set()
                self._stopping_tasks[item_id] = task
                with task._seg_lock:
                    for seg in item.segments:
                        if not seg.is_done:
                            seg.status = "Paused"
                        seg.speed_bps = 0.0
                    item.status = status
                    item.speed_bps = 0.0
                    item.eta_seconds = None
                    snap = item.snapshot()
                self._bump_revision_locked()
            elif item.status in (DownloadStatus.QUEUED, DownloadStatus.CONNECTING, DownloadStatus.DOWNLOADING):
                item.status = status
                item.speed_bps = 0.0
                item.eta_seconds = None
                self._bump_revision_locked()
                snap = item.snapshot()
            else:
                return

        if task is not None:
            task.pause(status)

        if snap is not None:
            self._emit("status_changed", snap)

        if wait:
            if task is not None:
                task.wait(timeout=5.0)
                with self._lock:
                    if self._stopping_tasks.get(item_id) is task:
                        self._stopping_tasks.pop(item_id, None)
            if snap is not None and not self.db.is_closed:
                with self._lock:
                    live = self._items.get(item_id)
                    if live is not None and item_id not in self._tasks:
                        snap = live.snapshot()
                self.db.save_download(snap)
        else:
            def _bg_finalize() -> None:
                if task is not None:
                    task.wait(timeout=5.0)
                    with self._lock:
                        if self._stopping_tasks.get(item_id) is task:
                            self._stopping_tasks.pop(item_id, None)
                if not self.db.is_closed:
                    with self._lock:
                        live = self._items.get(item_id)
                        if live is None:
                            return
                        if item_id in self._tasks:
                            return
                        final_snap = live.snapshot()
                    self.db.save_download(final_snap)

            threading.Thread(target=_bg_finalize, daemon=True).start()

    def stop_all(self, *, wait: bool = True) -> None:
        with self._lock:
            active_ids = [
                item_id
                for item_id, item in self._items.items()
                if item.status in ACTIVE_STATUSES
            ]
        for item_id in active_ids:
            self.pause_download(item_id, DownloadStatus.PAUSED, wait=False)
        if wait:
            with self._lock:
                stopping = [self._stopping_tasks.get(iid) for iid in active_ids]
            for task in stopping:
                if task is not None:
                    task.wait(timeout=5.0)
            with self._lock:
                for iid in active_ids:
                    self._stopping_tasks.pop(iid, None)
                    live = self._items.get(iid)
                    if live and not self.db.is_closed:
                        self.db.save_download(live.snapshot())

    def resume_all(self) -> None:
        with self._lock:
            ids = [
                item_id
                for item_id, item in self._items.items()
                if item.status in (DownloadStatus.PAUSED, DownloadStatus.STOPPED, DownloadStatus.ERROR, DownloadStatus.QUEUED)
            ]
        for item_id in ids:
            self.start_download(item_id)

    def _cleanup_temp_artifacts(self, item: DownloadItem) -> None:
        if item.temp_path and os.path.exists(item.temp_path):
            try:
                os.remove(item.temp_path)
            except OSError:
                pass
        for suffix in ("_hls", "_ytdlp"):
            sub = Path(self.settings.temp_dir) / f"{item.id}{suffix}"
            if sub.exists():
                shutil.rmtree(sub, ignore_errors=True)

    def redownload(self, item_id: str, *, wait: bool = True) -> bool:
        self.pause_download(item_id, DownloadStatus.STOPPED, wait=wait)
        with self._lock:
            item = self._items.get(item_id)
            if not item:
                return False
            prev_task = self._stopping_tasks.pop(item_id, None) if not wait else None
            item.segments = []
            item.downloaded_size = 0
            item.speed_bps = 0.0
            item.eta_seconds = None
            item.error_message = ""
            item.completed_at = 0.0
            item.status = DownloadStatus.QUEUED
            self._bump_revision_locked()
            snap = item.snapshot()

        if wait:
            self._cleanup_temp_artifacts(snap)
            self.db.save_download(snap)
            return self.start_download(item_id)

        self._emit("status_changed", snap)

        def _bg_restart() -> None:
            if prev_task is not None:
                prev_task.wait(timeout=5.0)
            self._cleanup_temp_artifacts(snap)
            if not self.db.is_closed:
                self.db.save_download(snap)
            self.start_download(item_id)

        threading.Thread(target=_bg_restart, daemon=True).start()
        return True

    def refresh_address(self, item_id: str, new_url: str, resume: bool = True, *, wait: bool = True) -> bool:
        self.pause_download(item_id, DownloadStatus.PAUSED, wait=wait)
        with self._lock:
            item = self._items.get(item_id)
            if not item:
                return False
            item.url = new_url.strip()
            item.final_url = new_url.strip()
            item.error_message = ""
            self._bump_revision_locked()
            snap = item.snapshot()
        if not self.db.is_closed:
            self.db.save_download(snap)
        self._emit("updated", snap)
        if resume:
            return self.start_download(item_id)
        return True

    def update_item_metadata(
        self,
        item_id: str,
        *,
        description: str | None = None,
        category: str | None = None,
        queue_name: str | None = None,
        save_path: str | None = None,
        referer: str | None = None,
        auth_user: str | None = None,
        auth_pass: str | None = None,
        on_complete_options: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            item = self._items.get(item_id)
            if not item:
                return
            if description is not None:
                item.description = description
            if category is not None:
                item.category = category
            if queue_name is not None:
                item.queue_name = queue_name
            if save_path is not None:
                item.save_path = save_path
                item.save_dir = str(Path(save_path).parent)
                item.filename = Path(save_path).name
            if referer is not None:
                item.referer = referer
            if auth_user is not None:
                item.auth_user = auth_user
            if auth_pass is not None:
                item.auth_pass = auth_pass
            if on_complete_options is not None:
                item.on_complete_options = on_complete_options
            self._bump_revision_locked()
            self.db.save_download(item)
            snap = item.snapshot()
        self._emit("updated", snap)

    def delete_download(self, item_id: str, delete_file: bool = False, *, wait: bool = True) -> None:
        with self._lock:
            item = self._items.pop(item_id, None)
            task = self._tasks.pop(item_id, None)
            stopping = self._stopping_tasks.pop(item_id, None)
            self._bump_revision_locked()
        if not item:
            return
        if task is not None:
            task.pause(DownloadStatus.STOPPED)

        if not self.db.is_closed:
            self.db.delete_download(item_id)
        self._emit("removed", item_id)

        def _cleanup() -> None:
            for t in (task, stopping):
                if t is not None:
                    t.wait(timeout=5.0)
            self._cleanup_temp_artifacts(item)
            if delete_file and item.save_path and os.path.exists(item.save_path):
                try:
                    os.remove(item.save_path)
                except OSError:
                    pass

        if wait:
            _cleanup()
        else:
            threading.Thread(target=_cleanup, daemon=True).start()

    def delete_completed(self) -> int:
        with self._lock:
            completed_ids = [
                item_id
                for item_id, item in self._items.items()
                if item.status == DownloadStatus.COMPLETE
            ]
        for item_id in completed_ids:
            self.delete_download(item_id, delete_file=False, wait=False)
        return len(completed_ids)

    def persist_item(self, item: DownloadItem) -> None:
        if self.db.is_closed:
            return
        with self._lock:
            task = self._tasks.get(item.id)
            if task:
                with task._seg_lock:
                    snap = item.snapshot()
            else:
                snap = item.snapshot()
        self.db.save_download(snap)

    def _notify_updated(self, item: DownloadItem, *, task: Any = None) -> None:
        with self._lock:
            if task is not None and self._tasks.get(item.id) is not task:
                return
            self._bump_revision_locked()
        snap = self.get_snapshot(item.id)
        if snap:
            self._emit("updated", snap)

    def _notify_status(self, item: DownloadItem, *, task: Any = None) -> None:
        with self._lock:
            if task is not None and self._tasks.get(item.id) is not task:
                return
            self._bump_revision_locked()
        snap = self.get_snapshot(item.id)
        if snap:
            if not self.db.is_closed:
                self.db.save_download(snap)
            self._emit("status_changed", snap)

    def _on_task_finished(self, item: DownloadItem, *, task: Any = None) -> None:
        with self._lock:
            if task is not None and self._tasks.get(item.id) is not task:
                return
            self._tasks.pop(item.id, None)
            self._bump_revision_locked()
            snap = item.snapshot()
        if not self.db.is_closed:
            self.db.save_download(snap)
        self._emit("status_changed", snap)
        if snap.status == DownloadStatus.COMPLETE:
            self._emit("completed", snap)
        elif snap.status == DownloadStatus.ERROR:
            self._emit("error", snap)

    def shutdown(self) -> None:
        self.stop_all()
        with self._lock:
            remaining = list(self._stopping_tasks.values())
            self._stopping_tasks.clear()
        for task in remaining:
            if task is not None:
                task.wait(timeout=5.0)
        if self.db.is_closed:
            return
        with self._lock:
            for item in self._items.values():
                self.db.save_download(item)
