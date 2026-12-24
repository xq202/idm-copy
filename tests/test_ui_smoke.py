"""Offscreen Qt UI smoke tests covering MainWindow, all dialogs, themes, languages, and widgets."""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from idm.core.bridge import LocalBridgeServer
from idm.core.models import DownloadStatus, SegmentState
from idm.core.scheduler import SchedulerManager
from idm.ui.add_dialog import DownloadFileInfoDialog, EnterNewAddressDialog
from idm.ui.batch_dialog import BatchDownloadDialog
from idm.ui.complete_dialog import DownloadCompleteDialog
from idm.ui.dialogs_misc import AboutDialog, BrowserExtDialog, CategoryDialog, RefreshAddressDialog
from idm.ui.drop_target import DropTargetWidget
from idm.ui.grabber_dialog import SiteGrabberDialog
from idm.ui.main_window import MainWindow
from idm.ui.options_dialog import OptionsDialog
from idm.ui.progress_dialog import DownloadProgressDialog
from idm.ui.properties_dialog import FilePropertiesDialog
from idm.ui.scheduler_dialog import SchedulerDialog
from idm.ui.speed_limiter_dialog import SpeedLimiterDialog
from idm.ui.widgets import SegmentedProgressBar


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-idm"])
    return app  # type: ignore[return-value]


def test_options_autostart_reports_failure_and_persists_success(temp_env, monkeypatch) -> None:
    from idm.ui import options_dialog

    _get_qapp()
    _, db, _ = temp_env
    attempts = []
    warnings = []

    def configure(enabled):
        attempts.append(enabled)
        return (False, "access denied") if len(attempts) == 1 else (True, "")

    monkeypatch.setattr(options_dialog, "configure_idm_autostart", configure)
    monkeypatch.setattr(options_dialog.QMessageBox, "warning", lambda *args: warnings.append(args[-1]))

    dialog = OptionsDialog(db)
    assert not dialog.chk_autostart.isChecked()
    dialog.chk_autostart.setChecked(True)
    dialog._save_and_accept()
    assert dialog.result() != OptionsDialog.Accepted
    assert not db.load_settings().start_with_windows
    assert warnings and "access denied" in warnings[0]

    dialog._save_and_accept()
    assert dialog.result() == OptionsDialog.Accepted
    assert db.load_settings().start_with_windows

    reopened = OptionsDialog(db)
    assert reopened.chk_autostart.isChecked()
    reopened.chk_autostart.setChecked(False)
    reopened._save_and_accept()
    assert reopened.result() == OptionsDialog.Accepted
    assert not db.load_settings().start_with_windows
    assert attempts == [True, True, False]


def test_main_window_themes_languages_filtering_and_dialogs(http_server, temp_env) -> None:
    app = _get_qapp()
    tmp_path, db, manager = temp_env
    scheduler = SchedulerManager(db, manager)
    bridge = LocalBridgeServer(port=0, active_count_fn=manager.active_count)

    # Create a completed download and a paused download for table & properties tests
    done_item = manager.add_download(
        f"{http_server.base_url}/file/65536",
        filename="sample_archive.zip",
        save_dir=str(tmp_path / "dl"),
        description="Sample zip",
        start_immediately=True,
    )
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        snap = manager.get_snapshot(done_item.id)
        if snap and snap.status == DownloadStatus.COMPLETE:
            done_item = snap
            break
        time.sleep(0.05)
    assert done_item.status == DownloadStatus.COMPLETE

    paused_item = manager.add_download(
        f"{http_server.base_url}/file/262144",
        filename="video_clip.mp4",
        save_dir=str(tmp_path / "dl"),
        description="Sample mp4",
        start_immediately=False,
    )

    ext_dir = Path(__file__).resolve().parent.parent / "browser_extension"
    win = MainWindow(db, manager, scheduler, bridge, ext_dir)
    win.show()
    app.processEvents()

    assert win.proxy_model.rowCount() == 2

    # Filtering by tree category & search text
    win.proxy_model.set_filter_mode("finished")
    assert win.proxy_model.rowCount() == 1
    win.proxy_model.set_filter_mode("unfinished")
    assert win.proxy_model.rowCount() == 1
    win.proxy_model.set_filter_mode("all")
    win.search_edit.setText("video_clip")
    assert win.proxy_model.rowCount() == 1
    win.search_edit.setText("")
    assert win.proxy_model.rowCount() == 2

    # Numeric sorting check
    win.table.sortByColumn(2, Qt.AscendingOrder)
    app.processEvents()

    # Switch themes & languages
    for theme in ("light", "dark", "classic"):
        win._set_theme(theme)
        app.processEvents()
    for lang in ("vi", "en"):
        win._set_language(lang)
        app.processEvents()

    # SegmentedProgressBar widget paint & state
    seg_bar = SegmentedProgressBar()
    seg_bar.resize(400, 26)
    seg_bar.set_state(
        1000,
        [
            SegmentState(seg_id=1, start=0, current=400, end=499),
            SegmentState(seg_id=2, start=500, current=750, end=999),
        ],
        DownloadStatus.DOWNLOADING,
    )
    seg_bar.repaint()

    # Exercise all dialogs cleanly
    d_enter = EnterNewAddressDialog(win, initial_url="https://example.com/a.zip")
    assert d_enter.payload()["url"] == "https://example.com/a.zip"
    d_enter.close()

    d_info = DownloadFileInfoDialog(db, manager.settings, f"{http_server.base_url}/file/65536", parent=win)
    d_info.show()
    app.processEvents()
    d_info.close()

    d_prog = DownloadProgressDialog(manager, paused_item.id, parent=win)
    d_prog.show()
    d_prog._toggle_details()
    d_prog._toggle_details()
    d_prog.tabs.setCurrentIndex(1)
    d_prog.tabs.setCurrentIndex(2)
    app.processEvents()
    d_prog.close()

    d_comp = DownloadCompleteDialog(done_item, parent=win)
    d_comp.show()
    app.processEvents()
    d_comp.close()

    d_props = FilePropertiesDialog(manager, done_item, parent=win)
    d_props.show()
    d_props.expected_edit.setText(hashlib.sha256(Path(done_item.save_path).read_bytes()).hexdigest())
    d_props.start_hash_calculation()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not d_props.computed_edit.text():
        app.processEvents()
        time.sleep(0.02)
    assert "MATCH" in d_props.match_lbl.text()
    d_props.close()

    d_opts = OptionsDialog(db, bridge_running=False, extension_dir=ext_dir, parent=win)
    for i in range(d_opts.tabs.count()):
        d_opts.tabs.setCurrentIndex(i)
        app.processEvents()
    d_opts.close()

    d_sched = SchedulerDialog(db, manager, scheduler, parent=win)
    d_sched.show()
    app.processEvents()
    d_sched.close()

    d_batch = BatchDownloadDialog(db, initial_pattern="https://example.com/[01-03].zip", parent=win)
    assert len(d_batch.selected_urls()) == 3
    d_batch.close()

    d_grab = SiteGrabberDialog(db, parent=win)
    d_grab.show()
    app.processEvents()
    d_grab.close()

    d_lim = SpeedLimiterDialog(True, 512, parent=win)
    assert d_lim.result_values() == (True, 512)
    d_lim.close()

    drop = DropTargetWidget()
    drop.show()
    drop.repaint()
    drop.close()

    for misc in (
        CategoryDialog(str(tmp_path), parent=win),
        RefreshAddressDialog("a.zip", "https://example.com/old", parent=win),
        BrowserExtDialog(ext_dir, 16888, True, parent=win),
        AboutDialog(parent=win),
    ):
        misc.show()
        app.processEvents()
        misc.close()

    win.quit_application()
    app.processEvents()


def test_language_switch_from_options_applies_immediately(http_server, temp_env, monkeypatch) -> None:
    from idm.ui.i18n import tr
    from idm.ui.table_model import COL_STATUS

    app = _get_qapp()
    tmp_path, db, manager = temp_env
    scheduler = SchedulerManager(db, manager)
    bridge = LocalBridgeServer(port=0, active_count_fn=manager.active_count)

    done_item = manager.add_download(
        f"{http_server.base_url}/file/32768",
        filename="lang_done.bin",
        save_dir=str(tmp_path / "dl_lang"),
        start_immediately=True,
    )
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        snap = manager.get_snapshot(done_item.id)
        if snap and snap.status == DownloadStatus.COMPLETE:
            done_item = snap
            break
        time.sleep(0.05)
    assert done_item.status == DownloadStatus.COMPLETE

    paused_item = manager.add_download(
        f"{http_server.base_url}/file/65536",
        filename="lang_paused.bin",
        save_dir=str(tmp_path / "dl_lang"),
        start_immediately=False,
    )

    ext_dir = Path(__file__).resolve().parent.parent / "browser_extension"
    win = MainWindow(db, manager, scheduler, bridge, ext_dir)
    win.show()
    win.open_progress_dialog(paused_item.id)
    prog_dlg = win._progress_dialogs[paused_item.id]
    app.processEvents()

    assert win.act_add_url.text() == "Add URL"
    assert win.table_model.headerData(0, Qt.Horizontal) == "File Name"
    row_done = win.table_model.row_for_id(done_item.id)
    assert row_done >= 0
    assert win.table_model.data(win.table_model.index(row_done, COL_STATUS)) == "Complete"
    assert prog_dlg.tabs.tabText(0) == "Download status"

    # Simulate switching language to Vietnamese inside OptionsDialog -> OK
    def fake_options_exec(dlg_self):
        idx = dlg_self.lang_combo.findData("vi")
        assert idx >= 0
        dlg_self.lang_combo.setCurrentIndex(idx)
        dlg_self._save_and_accept()
        return OptionsDialog.Accepted

    monkeypatch.setattr(OptionsDialog, "exec", fake_options_exec)
    win.open_options()
    app.processEvents()

    assert win.act_add_url.text() == "Thêm URL"
    assert win.table_model.headerData(0, Qt.Horizontal) == "Tên tệp"
    row_done = win.table_model.row_for_id(done_item.id)
    assert win.table_model.data(win.table_model.index(row_done, COL_STATUS)) == "Hoàn thành"
    assert prog_dlg.tabs.tabText(0) == "Trạng thái tải"
    assert win.drop_target.toolTip() == tr("drop_target_tooltip", lang="vi")
    assert win.statusBar().currentMessage() == tr("msg_lang_applied", lang="vi")

    # Switch back cleanly to English
    win._set_language("en")
    app.processEvents()
    assert win.act_add_url.text() == "Add URL"
    assert win.table_model.headerData(0, Qt.Horizontal) == "File Name"
    assert win.statusBar().currentMessage() == tr("msg_lang_applied", lang="en")

    win.quit_application()
    app.processEvents()
