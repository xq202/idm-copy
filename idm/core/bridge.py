"""Localhost HTTP bridge server for Chrome/Edge/Brave browser extension integration."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from .utils import is_valid_http_url


class LocalBridgeServer:
    """Loopback-only HTTP server allowing browser extensions to send downloads to IDM."""

    def __init__(
        self,
        port: int = 16888,
        on_add: Callable[[dict[str, Any]], None] | None = None,
        on_batch: Callable[[dict[str, Any]], None] | None = None,
        on_resolve_media: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        active_count_fn: Callable[[], int] | None = None,
    ) -> None:
        self.port = int(port)
        self.on_add = on_add
        self.on_batch = on_batch
        self.on_resolve_media = on_resolve_media
        self.active_count_fn = active_count_fn
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.last_error: str = ""

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._server is not None and self._thread is not None and self._thread.is_alive()

    @property
    def bound_port(self) -> int:
        with self._lock:
            if self._server:
                return int(self._server.server_address[1])
            return self.port

    def start(self, port: int | None = None) -> bool:
        with self._lock:
            if port is not None:
                self.port = int(port)
            if self._server is not None:
                return True

            bridge_ref = self

            class BridgeHandler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format: str, *args: Any) -> None:
                    return

                def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                    body = json.dumps(payload).encode("utf-8")
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type")
                    self.end_headers()
                    self.wfile.write(body)

                def do_OPTIONS(self) -> None:
                    self._send_json(204, {})

                def do_GET(self) -> None:
                    if self.path.split("?", 1)[0] == "/health":
                        active = bridge_ref.active_count_fn() if bridge_ref.active_count_fn else 0
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "app": "Internet Download Manager Copy",
                                "version": "1.1.0",
                                "active_downloads": active,
                                "capabilities": ["http", "hls", "ytdlp", "cookies", "video_panel"],
                            },
                        )
                        return
                    self._send_json(404, {"ok": False, "error": "Not found"})

                def do_POST(self) -> None:
                    route = self.path.split("?", 1)[0]
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                    except ValueError:
                        self._send_json(400, {"ok": False, "error": "Invalid Content-Length"})
                        return
                    if length <= 0 or length > 2 * 1024 * 1024:
                        self._send_json(400, {"ok": False, "error": "Invalid request body size"})
                        return

                    raw = self.rfile.read(length)
                    try:
                        data = json.loads(raw.decode("utf-8"))
                    except Exception:
                        self._send_json(400, {"ok": False, "error": "Malformed JSON"})
                        return

                    if not isinstance(data, dict):
                        self._send_json(400, {"ok": False, "error": "JSON object required"})
                        return

                    if route == "/add":
                        url = str(data.get("url", "")).strip()
                        if not is_valid_http_url(url):
                            self._send_json(400, {"ok": False, "error": "Invalid HTTP(S) URL"})
                            return
                        if bridge_ref.on_add:
                            bridge_ref.on_add(data)
                        self._send_json(200, {"ok": True, "queued": True, "url": url})
                        return

                    if route == "/batch":
                        raw_urls = data.get("urls", [])
                        if not isinstance(raw_urls, list):
                            self._send_json(400, {"ok": False, "error": "'urls' must be a list"})
                            return
                        valid = [str(u).strip() for u in raw_urls if is_valid_http_url(str(u).strip())]
                        if not valid:
                            self._send_json(400, {"ok": False, "error": "No valid URLs supplied"})
                            return
                        payload = dict(data)
                        payload["urls"] = valid
                        if bridge_ref.on_batch:
                            bridge_ref.on_batch(payload)
                        self._send_json(200, {"ok": True, "count": len(valid)})
                        return

                    if route == "/resolve-media":
                        url = str(data.get("url", "")).strip()
                        if not is_valid_http_url(url):
                            self._send_json(400, {"ok": False, "error": "Invalid HTTP(S) URL"})
                            return
                        if not bridge_ref.on_resolve_media:
                            self._send_json(503, {"ok": False, "error": "Media resolver unavailable"})
                            return
                        try:
                            res = bridge_ref.on_resolve_media(data)
                            self._send_json(200, res if isinstance(res, dict) else {"ok": False, "error": "Invalid result"})
                        except Exception as exc:
                            self._send_json(500, {"ok": False, "error": str(exc)})
                        return

                    self._send_json(404, {"ok": False, "error": "Unknown endpoint"})

            try:
                server = ThreadingHTTPServer(("127.0.0.1", self.port), BridgeHandler)
                server.daemon_threads = True
                self._server = server
                self.last_error = ""
                self._thread = threading.Thread(
                    target=server.serve_forever,
                    name="IDMBridgeServer",
                    daemon=True,
                )
                self._thread.start()
                return True
            except OSError as exc:
                self.last_error = str(exc)
                self._server = None
                self._thread = None
                return False

    def stop(self) -> None:
        with self._lock:
            server = self._server
            thread = self._thread
            self._server = None
            self._thread = None
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def restart(self, port: int) -> bool:
        self.stop()
        return self.start(port)
