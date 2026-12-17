"""Integration tests for the multi-threaded dynamic-segmentation download engine."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

from idm.core.database import Database
from idm.core.engine import DownloadManager, probe_url
from idm.core.models import DownloadStatus, SiteLogin


def _wait_for_status(
    manager: DownloadManager,
    item_id: str,
    target_statuses: set[DownloadStatus],
    timeout: float = 20.0,
):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = manager.get_snapshot(item_id)
        if snap and snap.status in target_statuses:
            return snap
        time.sleep(0.05)
    return manager.get_snapshot(item_id)


def _file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_multi_segment_download_and_sha256(http_server, temp_env) -> None:
    tmp_path, db, manager = temp_env
    size = 4 * 1024 * 1024  # 4 MB
    url = f"{http_server.base_url}/file/{size}"

    probe = probe_url(url, manager.settings)
    assert probe.error == ""
    assert probe.total_size == size
    assert probe.resume_capable is True

    snap = manager.add_download(
        url,
        filename="payload_4mb.bin",
        save_dir=str(tmp_path / "out"),
        max_connections=8,
        probe=probe,
        start_immediately=True,
    )
    done = _wait_for_status(manager, snap.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
    assert done is not None
    assert done.status == DownloadStatus.COMPLETE, done.error_message
    assert len(done.segments) >= 8
    assert Path(done.save_path).exists()
    assert _file_sha256(done.save_path) == http_server.sha256(size)


def test_dynamic_segmentation_splits_slow_segment(http_server, temp_env) -> None:
    tmp_path, db, manager = temp_env
    size = 2 * 1024 * 1024  # 2 MB; seg 1 throttled at server so fast seg 2 steals work
    url = f"{http_server.base_url}/file/{size}?asymmetric=1"

    snap = manager.add_download(
        url,
        filename="asymmetric.bin",
        save_dir=str(tmp_path / "out"),
        max_connections=2,
        start_immediately=True,
    )
    done = _wait_for_status(manager, snap.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
    assert done is not None
    assert done.status == DownloadStatus.COMPLETE, done.error_message
    assert len(done.segments) > 2  # Fast worker dynamically bisected slow worker 1
    assert _file_sha256(done.save_path) == http_server.sha256(size)


def test_pause_persist_and_resume_across_restart(http_server, temp_env) -> None:
    tmp_path, db, manager = temp_env
    size = 2 * 1024 * 1024
    url = f"{http_server.base_url}/file/{size}?delay_ms=25"

    snap = manager.add_download(
        url,
        filename="resumable.bin",
        save_dir=str(tmp_path / "out"),
        max_connections=4,
        start_immediately=True,
    )

    # Wait until some bytes have been downloaded, then pause
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        cur = manager.get_snapshot(snap.id)
        if cur and cur.downloaded_size > 131072:
            break
        time.sleep(0.05)

    manager.pause_download(snap.id)
    paused = manager.get_snapshot(snap.id)
    assert paused is not None
    assert paused.status == DownloadStatus.PAUSED
    assert 0 < paused.downloaded_size < size
    assert Path(paused.temp_path).exists()

    # Simulate complete app restart with fresh Database + DownloadManager
    manager.shutdown()
    db.close()

    db2 = Database(tmp_path / "idm.db")
    manager2 = DownloadManager(db2)
    try:
        reloaded = manager2.get_snapshot(snap.id)
        assert reloaded is not None
        assert reloaded.status == DownloadStatus.PAUSED
        manager2.start_download(snap.id)
        done = _wait_for_status(manager2, snap.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
        assert done is not None
        assert done.status == DownloadStatus.COMPLETE, done.error_message
        assert _file_sha256(done.save_path) == http_server.sha256(size)
    finally:
        manager2.shutdown()
        db2.close()


def test_no_range_and_unknown_size_fallbacks(http_server, temp_env) -> None:
    tmp_path, db, manager = temp_env
    size = 512 * 1024

    s1 = manager.add_download(
        f"{http_server.base_url}/no-range/{size}",
        filename="no_range.bin",
        save_dir=str(tmp_path / "out"),
        max_connections=8,
        start_immediately=True,
    )
    s2 = manager.add_download(
        f"{http_server.base_url}/unknown-size/{size}",
        filename="unknown.bin",
        save_dir=str(tmp_path / "out"),
        max_connections=8,
        start_immediately=True,
    )

    d1 = _wait_for_status(manager, s1.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
    d2 = _wait_for_status(manager, s2.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
    assert d1 is not None and d1.status == DownloadStatus.COMPLETE, d1.error_message
    assert d2 is not None and d2.status == DownloadStatus.COMPLETE, d2.error_message
    assert _file_sha256(d1.save_path) == http_server.sha256(size)
    assert _file_sha256(d2.save_path) == http_server.sha256(size)


def test_speed_limiter_caps_transfer_rate(http_server, temp_env) -> None:
    tmp_path, db, manager = temp_env
    size = 512 * 1024  # 512 KB
    manager.update_global_speed_limit(True, 256)  # 256 KB/s -> >= ~1.5s elapsed (with burst)

    t0 = time.monotonic()
    snap = manager.add_download(
        f"{http_server.base_url}/file/{size}",
        filename="throttled.bin",
        save_dir=str(tmp_path / "out"),
        max_connections=4,
        start_immediately=True,
    )
    done = _wait_for_status(manager, snap.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
    elapsed = time.monotonic() - t0
    assert done is not None and done.status == DownloadStatus.COMPLETE
    assert elapsed >= 1.0
    assert _file_sha256(done.save_path) == http_server.sha256(size)


def test_redirects_utf8_disposition_auth_retry_and_collision(http_server, temp_env) -> None:
    tmp_path, db, manager = temp_env
    manager.settings.retry_delay = 0.2

    # 1. Redirect 302
    s_redir = manager.add_download(
        f"{http_server.base_url}/redirect",
        filename="redir.bin",
        save_dir=str(tmp_path / "out"),
        start_immediately=True,
    )

    # 2. UTF-8 RFC 5987 Content-Disposition filename
    s_disp = manager.add_download(
        f"{http_server.base_url}/disposition",
        save_dir=str(tmp_path / "out"),
        start_immediately=True,
    )

    # 3. Basic Auth via Sites Logins
    db.save_site_login(SiteLogin(host_pattern="127.0.0.1", username="user", password="secret"))
    s_auth = manager.add_download(
        f"{http_server.base_url}/auth",
        filename="auth.bin",
        save_dir=str(tmp_path / "out"),
        start_immediately=True,
    )

    # 4. Flaky 503 x2 then 200
    s_flaky = manager.add_download(
        f"{http_server.base_url}/flaky",
        filename="flaky.bin",
        save_dir=str(tmp_path / "out"),
        start_immediately=True,
    )

    for sid, expected_sz in (
        (s_redir.id, 131072),
        (s_disp.id, 65536),
        (s_auth.id, 65536),
        (s_flaky.id, 65536),
    ):
        d = _wait_for_status(manager, sid, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
        assert d is not None and d.status == DownloadStatus.COMPLETE, d.error_message
        assert _file_sha256(d.save_path) == http_server.sha256(expected_sz)

    disp_done = manager.get_snapshot(s_disp.id)
    assert disp_done is not None
    assert disp_done.filename == "tải_về.zip"

    # 5. Filename collision auto-numbering
    s_dup = manager.add_download(
        f"{http_server.base_url}/file/65536",
        filename="auth.bin",
        save_dir=str(tmp_path / "out"),
        start_immediately=True,
    )
    d_dup = _wait_for_status(manager, s_dup.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR})
    assert d_dup is not None and d_dup.status == DownloadStatus.COMPLETE
    assert Path(d_dup.save_path).name == "auth (1).bin"
