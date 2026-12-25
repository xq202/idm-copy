"""Tests for HLS (.m3u8), AES-128 decryption, yt-dlp, ffmpeg, cookies, media bridge & UI dialog."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import requests
from PySide6.QtWidgets import QApplication

from idm.core.bridge import LocalBridgeServer
from idm.core.database import Database
from idm.core.engine import DownloadManager
from idm.core.media import (
    cookies_header_to_netscape_file,
    detect_media_mode,
    extract_facebook_video_url,
    get_deno_path,
    get_ffmpeg_path,
    parse_hls_playlist,
    resolve_media,
)
from idm.core.models import DownloadStatus
from idm.ui.add_dialog import DownloadFileInfoDialog
from tests.conftest import deterministic_payload


def _wait_status(manager: DownloadManager, item_id: str, targets: set[DownloadStatus], timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = manager.get_snapshot(item_id)
        if snap and snap.status in targets:
            return snap
        time.sleep(0.05)
    return manager.get_snapshot(item_id)


def test_ffmpeg_binary_available_and_classifiers() -> None:
    ffmpeg_exe = get_ffmpeg_path()
    assert ffmpeg_exe != "" and os.path.isfile(ffmpeg_exe)
    assert detect_media_mode("https://cdn.example.com/live/master.m3u8?token=1") == "hls"
    assert detect_media_mode("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "ytdlp"
    assert detect_media_mode("https://www.facebook.com/watch/?v=12345") == "ytdlp"
    assert detect_media_mode("https://example.com/files/setup.exe") == "http"


def test_hls_master_parse_download_pause_resume_and_aes128(http_server, temp_env) -> None:
    tmp_path, db, manager = temp_env

    # 1. Master playlist parsing (1080p + 720p)
    res, segs = parse_hls_playlist(f"{http_server.base_url}/hls/master.m3u8", manager.settings)
    assert res.error == ""
    assert segs == []
    assert len(res.formats) == 2
    assert res.formats[0].height == 1080
    assert res.formats[1].height == 720

    # 2. Download 6-segment HLS stream with pause & resume
    snap = manager.add_download(
        f"{http_server.base_url}/hls/720p.m3u8?delay=1",
        filename="stream_720p.mp4",
        save_dir=str(tmp_path / "hls_out"),
        max_connections=2,
        media_mode="hls",
        start_immediately=True,
    )
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        cur = manager.get_snapshot(snap.id)
        if cur and cur.downloaded_size > 0:
            break
        time.sleep(0.01)
    manager.pause_download(snap.id)
    paused = manager.get_snapshot(snap.id)
    assert paused is not None and paused.status == DownloadStatus.PAUSED
    assert 0 < paused.downloaded_size < sum(32768 + i * 1024 for i in range(6))

    manager.start_download(snap.id)
    done = _wait_status(manager, snap.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
    assert done is not None and done.status == DownloadStatus.COMPLETE, done.error_message

    expected_plain = b"".join(deterministic_payload(32768 + i * 1024) for i in range(6))
    assert hashlib.sha256(Path(done.save_path).read_bytes()).hexdigest() == hashlib.sha256(expected_plain).hexdigest()

    # 3. AES-128 encrypted HLS playlist
    snap_enc = manager.add_download(
        f"{http_server.base_url}/hls/enc.m3u8",
        filename="encrypted_stream.mp4",
        save_dir=str(tmp_path / "hls_out"),
        max_connections=2,
        media_mode="hls",
        start_immediately=True,
    )
    done_enc = _wait_status(manager, snap_enc.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
    assert done_enc is not None and done_enc.status == DownloadStatus.COMPLETE, done_enc.error_message

    expected_enc_plain = b"".join(deterministic_payload(24576 + i * 512) for i in range(4))
    assert hashlib.sha256(Path(done_enc.save_path).read_bytes()).hexdigest() == hashlib.sha256(expected_enc_plain).hexdigest()


def test_cookie_forwarding_and_ytdlp_local_download(http_server, temp_env) -> None:
    tmp_path, db, manager = temp_env

    # Cookie-protected endpoint fails without cookie, succeeds with cookie
    s_no_cookie = manager.add_download(
        f"{http_server.base_url}/cookie-protected",
        filename="blocked.bin",
        save_dir=str(tmp_path / "out"),
        start_immediately=True,
    )
    d_fail = _wait_status(manager, s_no_cookie.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
    assert d_fail is not None and d_fail.status == DownloadStatus.ERROR

    s_cookie = manager.add_download(
        f"{http_server.base_url}/cookie-protected",
        filename="allowed.bin",
        save_dir=str(tmp_path / "out"),
        cookies="session=abc123",
        start_immediately=True,
    )
    d_ok = _wait_status(manager, s_cookie.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
    assert d_ok is not None and d_ok.status == DownloadStatus.COMPLETE, d_ok.error_message
    assert hashlib.sha256(Path(d_ok.save_path).read_bytes()).hexdigest() == http_server.sha256(65536)

    # yt-dlp task against local HTTP binary/media stream
    s_yt = manager.add_download(
        f"{http_server.base_url}/file/131072",
        filename="yt_local.mp4",
        save_dir=str(tmp_path / "out"),
        media_mode="ytdlp",
        media_format="best",
        start_immediately=True,
    )
    d_yt = _wait_status(manager, s_yt.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
    assert d_yt is not None and d_yt.status == DownloadStatus.COMPLETE, d_yt.error_message
    assert hashlib.sha256(Path(d_yt.save_path).read_bytes()).hexdigest() == http_server.sha256(131072)


def test_bridge_resolve_media_and_dialog_quality_selector(http_server, temp_env) -> None:
    tmp_path, db, manager = temp_env
    added_payloads: list[dict] = []

    srv = LocalBridgeServer(
        port=0,
        on_add=added_payloads.append,
        on_resolve_media=lambda p: resolve_media(
            str(p.get("url", "")),
            manager.settings,
            cookies=str(p.get("cookies", "")),
            referer=str(p.get("referer", "")),
            user_agent=str(p.get("user_agent", "")),
        ).to_dict(),
    )
    assert srv.start(0)
    try:
        base = f"http://127.0.0.1:{srv.bound_port}"
        r_health = requests.get(f"{base}/health", timeout=2).json()
        assert "video_panel" in r_health["capabilities"]

        r_res = requests.post(
            f"{base}/resolve-media",
            json={"url": f"{http_server.base_url}/hls/master.m3u8"},
            timeout=5,
        ).json()
        assert r_res["ok"] is True
        assert [f["height"] for f in r_res["formats"]] == [1080, 720]

        r_add = requests.post(
            f"{base}/add",
            json={
                "url": f"{http_server.base_url}/hls/1080p.m3u8",
                "cookies": "sid=xyz",
                "media_mode": "hls",
                "media_format": "hls_1",
                "user_agent": "CustomBrowser/1.0",
            },
            timeout=2,
        )
        assert r_add.status_code == 200
        assert added_payloads[0]["cookies"] == "sid=xyz"
        assert added_payloads[0]["media_mode"] == "hls"
    finally:
        srv.stop()

    # Offscreen UI test for DownloadFileInfoDialog quality dropdown
    app = QApplication.instance() or QApplication(["pytest-media"])
    dlg = DownloadFileInfoDialog(
        db,
        manager.settings,
        f"{http_server.base_url}/hls/master.m3u8",
    )
    dlg.show()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and dlg.quality_combo.count() == 0:
        app.processEvents()
        time.sleep(0.02)
    assert dlg.quality_combo.count() == 2
    assert "1080p" in dlg.quality_combo.itemText(0)
    assert "720p" in dlg.quality_combo.itemText(1)
    dlg.close()

    # Verify DB migration works on a legacy schema missing media_mode/media_format
    legacy_db_path = tmp_path / "legacy.db"
    import sqlite3

    conn = sqlite3.connect(str(legacy_db_path))
    conn.execute("CREATE TABLE downloads (id TEXT PRIMARY KEY, url TEXT NOT NULL)")
    conn.commit()
    conn.close()
    migrated = Database(legacy_db_path)
    cols = {r["name"] for r in migrated._conn.execute("PRAGMA table_info(downloads)").fetchall()}
    assert {"media_mode", "media_format"} <= cols
    migrated.close()


def test_browser_extension_manifest_and_assets_valid() -> None:
    ext_dir = Path(__file__).resolve().parent.parent / "browser_extension"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    for perm in ("cookies", "webRequest", "downloads", "contextMenus", "tabs"):
        assert perm in manifest["permissions"]
    assert (ext_dir / manifest["background"]["service_worker"]).is_file()
    for cs in manifest["content_scripts"]:
        for js_file in cs["js"]:
            p = ext_dir / js_file
            assert p.is_file() and p.stat().st_size > 100
    assert (ext_dir / manifest["action"]["default_popup"]).is_file()
    for icon_path in manifest["icons"].values():
        assert (ext_dir / icon_path).is_file()

    bg_src = (ext_dir / "background.js").read_text(encoding="utf-8")
    assert "chrome.webRequest && chrome.webRequest.onHeadersReceived" in bg_src
    assert "!chrome.cookies || !chrome.cookies.getAll" in bg_src
    assert "REPORT_PAGE_MEDIA" in bg_src
    assert "videoplayback" in bg_src
    assert "extractFacebookVideoUrl" in bg_src


def test_deno_doh_fallback_and_fbcdn_extractor(monkeypatch) -> None:
    import base64
    import socket
    from idm.core import dns_fallback

    deno_exe = get_deno_path()
    assert deno_exe != "" and os.path.isfile(deno_exe)

    efg_json = json.dumps({"video_id": 1821507042410607}).encode("utf-8")
    efg_b64 = base64.urlsafe_b64encode(efg_json).decode("ascii").rstrip("=")
    fbcdn_url = f"https://scontent.fhan18-1.fna.fbcdn.net/v/video.mp4?efg={efg_b64}&bytestart=0&byteend=999"
    assert extract_facebook_video_url(fbcdn_url) == "https://www.facebook.com/watch/?v=1821507042410607"
    assert detect_media_mode(fbcdn_url) == "ytdlp"

    # Mock OS DNS failing for fake domain and falling back to DoH
    class FakeResp:
        status_code = 200

        @staticmethod
        def json():
            return {"Answer": [{"type": 1, "data": "127.0.0.1"}]}

    monkeypatch.setattr(dns_fallback.requests.Session, "get", lambda *a, **kw: FakeResp())
    ips = dns_fallback.resolve_via_doh("mock-blocked-cdn.example.net")
    assert ips == ["127.0.0.1"]

    # Ensure socket.getaddrinfo wrapper handles gaierror -> DoH without failing on localhost
    dns_fallback.install_doh_fallback()
    orig = dns_fallback._ORIG_GETADDRINFO

    def fake_orig(host, port, family=0, type=0, proto=0, flags=0):
        if host == "mock-blocked-cdn.example.net":
            raise socket.gaierror(11001, "getaddrinfo failed")
        return orig(host, port, family, type, proto, flags)

    monkeypatch.setattr(dns_fallback, "_ORIG_GETADDRINFO", fake_orig)
    # Re-install wrapper cleanly around monkeypatched _ORIG_GETADDRINFO
    monkeypatch.setattr(dns_fallback, "_INSTALLED", False)
    monkeypatch.setattr(socket, "getaddrinfo", fake_orig)
    dns_fallback.install_doh_fallback()
    res = socket.getaddrinfo("mock-blocked-cdn.example.net", 443)
    assert res[0][4][0] == "127.0.0.1"


def test_netscape_cookie_jar_conversion() -> None:
    from yt_dlp.cookies import YoutubeDLCookieJar

    for test_url, expected_domain in (
        ("https://www.facebook.com/watch/?v=123", ".facebook.com"),
        ("https://www.youtube.com/watch?v=abc", ".youtube.com"),
        ("http://127.0.0.1:8080/video", "127.0.0.1"),
    ):
        cookie_path = cookies_header_to_netscape_file(
            "datr=tlGgiayHEnJ_Ob35nxDzcP; xs=val\twith_tab; c_user=10001",
            test_url,
        )
        try:
            jar = YoutubeDLCookieJar(cookie_path)
            jar.load()
            loaded = {c.name: c for c in jar}
            assert set(loaded) == {"datr", "xs", "c_user"}
            assert loaded["datr"].domain == expected_domain
            assert loaded["xs"].value == "valwith_tab"
        finally:
            if os.path.exists(cookie_path):
                os.remove(cookie_path)


def test_doh_timeout_fallback_and_ca_bundle_env(monkeypatch, tmp_path) -> None:
    import socket
    import ssl
    from types import SimpleNamespace
    from idm.core import dns_fallback

    class FakeResp:
        status_code = 200

        @staticmethod
        def json():
            return {"Answer": [{"type": 1, "data": "127.0.0.1"}]}

    monkeypatch.setattr(dns_fallback.requests.Session, "get", lambda *a, **kw: FakeResp())
    monkeypatch.setattr(dns_fallback, "_OS_DNS_TIMEOUT_SEC", 0.15)
    with dns_fallback._CACHE_LOCK:
        dns_fallback._DOH_CACHE.clear()
        dns_fallback._RESOLVED_IPS_CACHE.clear()
        dns_fallback._SLOW_OS_HOSTS.clear()

    dns_fallback.install_doh_fallback()
    orig = dns_fallback._ORIG_GETADDRINFO
    release_stall = __import__("threading").Event()

    def stalling_orig(host, port, family=0, type=0, proto=0, flags=0):
        if host == "mock-stalled-cdn.example.net":
            release_stall.wait(2.0)
            raise socket.gaierror(-3, "timed out")
        return orig(host, port, family, type, proto, flags)

    monkeypatch.setattr(dns_fallback, "_ORIG_GETADDRINFO", stalling_orig)
    monkeypatch.setattr(dns_fallback, "_INSTALLED", False)
    monkeypatch.setattr(socket, "getaddrinfo", stalling_orig)
    dns_fallback.install_doh_fallback()
    try:
        ips = dns_fallback.resolve_all_ips("mock-stalled-cdn.example.net", timeout=0.5)
        assert ips == ["127.0.0.1"]
        res = socket.getaddrinfo("mock-stalled-cdn.example.net", 443)
        assert res[0][4][0] == "127.0.0.1"
    finally:
        release_stall.set()

    # ensure_ca_bundle_env sets SSL_CERT_FILE when OS default cafile is missing
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.setattr(
        ssl,
        "get_default_verify_paths",
        lambda: SimpleNamespace(cafile=str(tmp_path / "nonexistent-ca.pem")),
    )
    dns_fallback.ensure_ca_bundle_env()
    assert os.path.isfile(os.environ["SSL_CERT_FILE"])
    assert os.path.isfile(os.environ["REQUESTS_CA_BUNDLE"])


def test_dialog_reports_video_resolve_error_without_html_probe(monkeypatch, temp_env) -> None:
    from idm.core.media import MediaResolveResult
    import idm.ui.add_dialog as add_dialog_mod

    _tmp_path, db, manager = temp_env
    app = QApplication.instance() or QApplication(["pytest-media-err"])

    monkeypatch.setattr(
        add_dialog_mod,
        "resolve_media",
        lambda *a, **kw: MediaResolveResult(
            page_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            error="Simulated resolver failure",
        ),
    )

    def fail_probe(*_a, **_kw):
        raise AssertionError("probe_url should not be called when video site resolve_media fails")

    monkeypatch.setattr(add_dialog_mod, "probe_url", fail_probe)

    dlg = DownloadFileInfoDialog(
        db,
        manager.settings,
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    )
    dlg.show()
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and "Simulated resolver failure" not in dlg.probe_status_lbl.text():
        app.processEvents()
        time.sleep(0.02)
    assert "Simulated resolver failure" in dlg.probe_status_lbl.text()
    assert dlg.quality_combo.count() == 0
    dlg.close()
