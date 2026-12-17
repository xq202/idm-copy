"""Shared pytest fixtures: local HTTP test server covering ranges, auth, redirects, flaky responses, and site grabber HTML."""

from __future__ import annotations

import base64
import hashlib
import os
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest


def deterministic_payload(size: int) -> bytes:
    """Generate deterministic non-repeating-block payload of exact byte length."""
    chunks: list[bytes] = []
    remaining = size
    counter = 0
    while remaining > 0:
        block = hashlib.sha256(f"IDM-TEST-{counter}".encode("ascii")).digest()
        take = min(len(block), remaining)
        chunks.append(block[:take])
        remaining -= take
        counter += 1
    return b"".join(chunks)


@dataclass
class TestHttpServer:
    """Wrapper around an ephemeral local ThreadingHTTPServer for deterministic tests."""

    base_url: str
    server: ThreadingHTTPServer
    payloads: dict[int, bytes] = field(default_factory=dict)
    flaky_attempts: dict[str, int] = field(default_factory=dict)
    request_log: list[tuple[str, str, str]] = field(default_factory=list)

    def get_payload(self, size: int) -> bytes:
        if size not in self.payloads:
            self.payloads[size] = deterministic_payload(size)
        return self.payloads[size]

    def sha256(self, size: int) -> str:
        return hashlib.sha256(self.get_payload(size)).hexdigest()


@pytest.fixture()
def http_server():
    holder: dict[str, TestHttpServer] = {}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _srv(self) -> TestHttpServer:
            return holder["srv"]

        def _record(self) -> None:
            rng = self.headers.get("Range", "")
            with lock:
                self._srv().request_log.append((self.command, self.path, rng))

        def do_HEAD(self) -> None:
            self._record()
            parsed = urlsplit(self.path)
            path = parsed.path

            if path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/file/131072")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if path == "/disposition":
                data = self._srv().get_payload(65536)
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header(
                    "Content-Disposition",
                    "attachment; filename*=UTF-8''t%E1%BA%A3i_v%E1%BB%81.zip",
                )
                self.send_header("Content-Type", "application/zip")
                self.end_headers()
                return

            if path == "/auth":
                expected = "Basic " + base64.b64encode(b"user:secret").decode("ascii")
                if self.headers.get("Authorization") != expected:
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="IDMTest"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = self._srv().get_payload(65536)
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                return

            if path.startswith("/file/"):
                size = int(path.split("/")[2])
                self.send_response(200)
                self.send_header("Content-Length", str(size))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", f'"etag-{size}"')
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                return

            if path.startswith("/no-range/"):
                size = int(path.split("/")[2])
                self.send_response(200)
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                return

            if path.startswith("/unknown-size/"):
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                return

            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            self._record()
            parsed = urlsplit(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            srv = self._srv()

            if path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/file/131072")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if path == "/flaky":
                with lock:
                    count = srv.flaky_attempts.get("flaky", 0)
                    srv.flaky_attempts["flaky"] = count + 1
                if count < 2:
                    self.send_response(503)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = srv.get_payload(65536)
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            if path == "/auth":
                expected = "Basic " + base64.b64encode(b"user:secret").decode("ascii")
                if self.headers.get("Authorization") != expected:
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="IDMTest"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = srv.get_payload(65536)
                self._send_ranged(data)
                return

            if path == "/disposition":
                data = srv.get_payload(65536)
                self._send_ranged(
                    data,
                    extra_headers={
                        "Content-Disposition": "attachment; filename*=UTF-8''t%E1%BA%A3i_v%E1%BB%81.zip",
                        "Content-Type": "application/zip",
                    },
                )
                return

            if path.startswith("/file/"):
                size = int(path.split("/")[2])
                delay_ms = float(qs.get("delay_ms", ["0"])[0])
                asymmetric = qs.get("asymmetric", ["0"])[0] == "1"
                data = srv.get_payload(size)
                self._send_ranged(data, delay_ms=delay_ms, asymmetric=asymmetric)
                return

            if path.startswith("/no-range/"):
                size = int(path.split("/")[2])
                data = srv.get_payload(size)
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                self._write_chunked_bytes(data, 0.0)
                return

            if path.startswith("/unknown-size/"):
                size = int(path.split("/")[2])
                data = srv.get_payload(size)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                self._write_chunked_bytes(data, 0.0)
                self.close_connection = True
                return

            if path == "/site/index.html":
                html = (
                    "<html><body>"
                    '<a href="/site/page2.html">Page 2</a>'
                    '<img src="/site/photo.jpg" />'
                    '<a href="/file/1024">data.bin</a>'
                    '<a href="/site/guide.pdf">Guide PDF</a>'
                    "</body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if path == "/site/page2.html":
                html = (
                    "<html><body>"
                    '<a href="/site/archive.zip">Archive</a>'
                    '<video src="/site/clip.mp4"></video>'
                    "</body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if path in ("/site/photo.jpg", "/site/guide.pdf", "/site/archive.zip", "/site/clip.mp4"):
                body = b"TEST-ASSET-" + path.encode("ascii")
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/cookie-protected":
                cookie_hdr = self.headers.get("Cookie", "")
                if "session=abc123" not in cookie_hdr:
                    self.send_response(403)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = srv.get_payload(65536)
                self._send_ranged(data)
                return

            if path == "/hls/master.m3u8":
                body = (
                    "#EXTM3U\n"
                    "#EXT-X-VERSION:3\n"
                    "#EXT-X-STREAM-INF:BANDWIDTH=4500000,RESOLUTION=1920x1080\n"
                    "1080p.m3u8\n"
                    "#EXT-X-STREAM-INF:BANDWIDTH=1800000,RESOLUTION=1280x720\n"
                    "720p.m3u8\n"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path in ("/hls/1080p.m3u8", "/hls/720p.m3u8"):
                delay_q = "?delay_ms=120" if "delay" in parsed.query else ""
                lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:2", "#EXT-X-MEDIA-SEQUENCE:0"]
                for idx in range(6):
                    lines.append("#EXTINF:2.0,")
                    lines.append(f"/hls/seg_{idx}.ts{delay_q}")
                lines.append("#EXT-X-ENDLIST")
                body = ("\n".join(lines) + "\n").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/hls/enc.m3u8":
                lines = [
                    "#EXTM3U",
                    "#EXT-X-VERSION:3",
                    "#EXT-X-TARGETDURATION:2",
                    "#EXT-X-MEDIA-SEQUENCE:10",
                    '#EXT-X-KEY:METHOD=AES-128,URI="/hls/aes.key"',
                ]
                for idx in range(4):
                    lines.append("#EXTINF:2.0,")
                    lines.append(f"/hls/enc_seg_{idx}.ts")
                lines.append("#EXT-X-ENDLIST")
                body = ("\n".join(lines) + "\n").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/hls/aes.key":
                key = b"0123456789ABCDEF"
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(key)))
                self.end_headers()
                self.wfile.write(key)
                return

            if path.startswith("/hls/seg_") and path.endswith(".ts"):
                idx = int(path.removeprefix("/hls/seg_").removesuffix(".ts"))
                seg_data = deterministic_payload(32768 + idx * 1024)
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Content-Length", str(len(seg_data)))
                self.end_headers()
                delay_ms = float(qs.get("delay_ms", ["0"])[0])
                self._write_chunked_bytes(seg_data, delay_ms / 1000.0)
                return

            if path.startswith("/hls/enc_seg_") and path.endswith(".ts"):
                from Crypto.Cipher import AES
                from Crypto.Util.Padding import pad

                idx = int(path.removeprefix("/hls/enc_seg_").removesuffix(".ts"))
                plain = deterministic_payload(24576 + idx * 512)
                key = b"0123456789ABCDEF"
                iv = (10 + idx).to_bytes(16, "big")
                enc = AES.new(key, AES.MODE_CBC, iv=iv).encrypt(pad(plain, 16))
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Content-Length", str(len(enc)))
                self.end_headers()
                self.wfile.write(enc)
                return

            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _send_ranged(
            self,
            data: bytes,
            *,
            delay_ms: float = 0.0,
            asymmetric: bool = False,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            total = len(data)
            rng = self.headers.get("Range", "")
            start = 0
            end = total - 1
            status = 200
            if rng.startswith("bytes="):
                spec = rng[6:].split(",")[0].strip()
                p0, p1 = spec.split("-", 1)
                start = int(p0) if p0 else 0
                end = int(p1) if p1 else (total - 1)
                end = min(end, total - 1)
                status = 206

            slice_data = data[start : end + 1]
            self.send_response(status)
            self.send_header("Content-Length", str(len(slice_data)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", f'"etag-{total}"')
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()

            eff_delay = delay_ms / 1000.0
            if asymmetric and start == 0:
                eff_delay = max(eff_delay, 0.04)
            self._write_chunked_bytes(slice_data, eff_delay)

        def _write_chunked_bytes(self, data: bytes, delay_sec: float) -> None:
            offset = 0
            chunk = 32768
            while offset < len(data):
                part = data[offset : offset + chunk]
                try:
                    self.wfile.write(part)
                    self.wfile.flush()
                except OSError:
                    break
                offset += len(part)
                if delay_sec > 0:
                    time.sleep(delay_sec)

    srv_raw = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv_raw.daemon_threads = True
    port = srv_raw.server_address[1]
    wrapper = TestHttpServer(base_url=f"http://127.0.0.1:{port}", server=srv_raw)
    holder["srv"] = wrapper

    thread = threading.Thread(target=srv_raw.serve_forever, daemon=True)
    thread.start()
    try:
        yield wrapper
    finally:
        srv_raw.shutdown()
        srv_raw.server_close()
        thread.join(timeout=2.0)


@pytest.fixture()
def temp_env(tmp_path):
    """Provide isolated Database and DownloadManager inside tmp_path."""
    from idm.core.database import Database
    from idm.core.engine import DownloadManager

    save_dir = tmp_path / "downloads"
    save_dir.mkdir()
    db = Database(tmp_path / "idm.db", default_save_dir=str(save_dir))
    manager = DownloadManager(db)
    try:
        yield tmp_path, db, manager
    finally:
        manager.shutdown()
        db.close()
