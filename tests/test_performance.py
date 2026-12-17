"""Performance and non-blocking stop/UI-refresh tests for IDM."""

from __future__ import annotations

import copy
import hashlib
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from idm.core.bridge import LocalBridgeServer
from idm.core.models import DownloadItem, DownloadStatus
from idm.core.scheduler import SchedulerManager
from idm.ui.main_window import MainWindow
from idm.ui.table_model import DownloadTableModel


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-idm"])
    return app  # type: ignore[return-value]


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_pause_wait_false_returns_immediately(http_server, temp_env) -> None:
    tmp_path, _db, manager = temp_env
    size = 2 * 1024 * 1024
    url = f"{http_server.base_url}/file/{size}?delay_ms=150"

    item = manager.add_download(
        url,
        filename="slow_pause.bin",
        save_dir=str(tmp_path / "dl"),
        max_connections=4,
        start_immediately=True,
    )

    started = _wait_until(
        lambda: (snap := manager.get_snapshot(item.id)) is not None
        and snap.status == DownloadStatus.DOWNLOADING
        and snap.downloaded_size > 0,
        timeout=10.0,
    )
    assert started

    t0 = time.perf_counter()
    manager.pause_download(item.id, DownloadStatus.PAUSED, wait=False)
    elapsed = time.perf_counter() - t0

    assert elapsed < 0.15, f"pause_download(wait=False) blocked for {elapsed:.3f}s"
    snap_after = manager.get_snapshot(item.id)
    assert snap_after is not None
    assert snap_after.status == DownloadStatus.PAUSED

    assert _wait_until(lambda: manager.active_count() == 0, timeout=5.0)


def test_rapid_pause_resume_cycles_produce_exact_sha256(http_server, temp_env) -> None:
    tmp_path, _db, manager = temp_env
    size = 1536 * 1024
    url = f"{http_server.base_url}/file/{size}?delay_ms=50"

    item = manager.add_download(
        url,
        filename="rapid_cycle.bin",
        save_dir=str(tmp_path / "dl"),
        max_connections=4,
        start_immediately=True,
    )

    assert _wait_until(
        lambda: (snap := manager.get_snapshot(item.id)) is not None
        and snap.status == DownloadStatus.DOWNLOADING,
        timeout=10.0,
    )

    # First rapid pause -> immediate resume while background stop wait may still be running
    t0 = time.perf_counter()
    manager.pause_download(item.id, DownloadStatus.PAUSED, wait=False)
    assert time.perf_counter() - t0 < 0.15
    assert manager.start_download(item.id) is True

    time.sleep(0.08)

    # Second rapid pause -> immediate resume
    t1 = time.perf_counter()
    manager.pause_download(item.id, DownloadStatus.PAUSED, wait=False)
    assert time.perf_counter() - t1 < 0.15
    assert manager.start_download(item.id) is True

    finished = _wait_until(
        lambda: (snap := manager.get_snapshot(item.id)) is not None
        and snap.status in {DownloadStatus.COMPLETE, DownloadStatus.ERROR},
        timeout=25.0,
        interval=0.05,
    )
    assert finished
    done = manager.get_snapshot(item.id)
    assert done is not None
    assert done.status == DownloadStatus.COMPLETE, done.error_message
    assert _file_sha256(done.save_path) == http_server.sha256(size)


def test_delete_wait_false_removes_immediately_and_cleans_part_file(http_server, temp_env) -> None:
    tmp_path, _db, manager = temp_env
    size = 2 * 1024 * 1024
    url = f"{http_server.base_url}/file/{size}?delay_ms=150"

    item = manager.add_download(
        url,
        filename="delete_active.bin",
        save_dir=str(tmp_path / "dl"),
        max_connections=4,
        start_immediately=True,
    )

    ready = _wait_until(
        lambda: (snap := manager.get_snapshot(item.id)) is not None
        and snap.status == DownloadStatus.DOWNLOADING
        and snap.downloaded_size > 0
        and Path(snap.temp_path).exists(),
        timeout=10.0,
    )
    assert ready
    snap = manager.get_snapshot(item.id)
    assert snap is not None
    part_path = Path(snap.temp_path)

    t0 = time.perf_counter()
    manager.delete_download(item.id, delete_file=True, wait=False)
    elapsed = time.perf_counter() - t0

    assert elapsed < 0.15, f"delete_download(wait=False) blocked for {elapsed:.3f}s"
    assert manager.get_snapshot(item.id) is None

    cleaned = _wait_until(
        lambda: (not part_path.exists()) and manager.active_count() == 0,
        timeout=5.0,
    )
    assert cleaned


def test_table_model_diff_emits_minimal_data_changed() -> None:
    _get_qapp()
    model = DownloadTableModel()
    items = [
        DownloadItem(
            id=f"item-{i}",
            url=f"https://example.com/file_{i}.bin",
            filename=f"file_{i}.bin",
            save_dir="C:/Downloads",
            total_size=1000,
            downloaded_size=i * 10,
            status=DownloadStatus.PAUSED,
        )
        for i in range(20)
    ]
    model.sync_items(items)

    events: list[tuple[int, int]] = []
    model.dataChanged.connect(lambda tl, br, _roles=None: events.append((tl.row(), br.row())))

    # Unchanged re-sync must emit zero dataChanged signals
    model.sync_items(copy.deepcopy(items))
    assert events == []

    # Mutate only row 5 and re-sync -> only row 5 is emitted
    updated = copy.deepcopy(items)
    updated[5].downloaded_size = 999
    updated[5].speed_bps = 12345.0
    updated[5].status = DownloadStatus.DOWNLOADING
    model.sync_items(updated)

    assert len(events) >= 1
    assert all(top == 5 and bot == 5 for top, bot in events), f"Unexpected diff spans: {events}"


def test_main_window_idle_ui_tick_skips_refresh(http_server, temp_env) -> None:
    app = _get_qapp()
    tmp_path, db, manager = temp_env
    scheduler = SchedulerManager(db, manager)
    bridge = LocalBridgeServer(port=0, active_count_fn=manager.active_count)
    ext_dir = Path(__file__).resolve().parent.parent / "browser_extension"

    manager.add_download(
        f"{http_server.base_url}/file/65536",
        filename="idle_paused.bin",
        save_dir=str(tmp_path / "dl"),
        start_immediately=False,
    )

    win = MainWindow(db, manager, scheduler, bridge, ext_dir)
    try:
        win.show()
        app.processEvents()

        # First tick synchronizes _last_ui_revision with manager.revision
        win._on_ui_tick()
        app.processEvents()

        rev_before = win._last_ui_revision
        assert manager.active_count() == 0
        assert rev_before == manager.revision

        source_model = win.proxy_model.sourceModel()
        events: list[tuple[int, int]] = []
        source_model.dataChanged.connect(lambda tl, br, _roles=None: events.append((tl.row(), br.row())))

        refresh_calls = 0
        orig_refresh_table = win._refresh_table

        def _counting_refresh_table(*args, **kwargs):
            nonlocal refresh_calls
            refresh_calls += 1
            return orig_refresh_table(*args, **kwargs)

        win._refresh_table = _counting_refresh_table  # type: ignore[method-assign]

        for _ in range(5):
            win._on_ui_tick()
            app.processEvents()

        assert events == []
        assert refresh_calls == 0
        assert win._last_ui_revision == rev_before
    finally:
        win.quit_application()
        app.processEvents()
