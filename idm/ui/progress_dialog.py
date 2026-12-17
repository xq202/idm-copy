"""Authentic 3-tab IDM Download Progress dialog with live SegmentedProgressBar."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from idm.core.engine import DownloadManager
from idm.core.models import ACTIVE_STATUSES, DownloadItem, DownloadStatus
from idm.core.utils import format_eta, format_size, format_speed
from .i18n import tr
from .icons import get_icon
from .widgets import SegmentedProgressBar


class DownloadProgressDialog(QDialog):
    """Iconic 3-tab IDM progress dialog with per-connection details and live speed limiter."""

    def __init__(
        self,
        manager: DownloadManager,
        item_id: str,
        *,
        dark_mode: bool = False,
        icon_style: str = "classic",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self.item_id = item_id
        self._dark_mode = dark_mode
        self._icon_style = icon_style
        self._details_visible = True
        self._cache: dict[str, object] = {}
        self._seg_cache: list[tuple] = []

        self.setWindowIcon(get_icon("app_logo", icon_style))
        self.setMinimumWidth(620)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs)

        # ── Tab 1: Download status ──────────────────────────────────────────
        tab_status = QWidget()
        s_lay = QVBoxLayout(tab_status)
        s_lay.setSpacing(8)

        self.url_lbl = QLabel()
        self.url_lbl.setWordWrap(True)
        self.url_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        s_lay.addWidget(self.url_lbl)

        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(4)

        self.val_status = QLabel()
        self.val_status.setWordWrap(True)
        self.val_size = QLabel()
        self.val_downloaded = QLabel()
        self.val_rate = QLabel()
        self.val_eta = QLabel()
        self.val_resume = QLabel()

        bold_font = self.val_status.font()
        bold_font.setBold(True)
        self.val_status.setFont(bold_font)

        rows = [
            ("lbl_status", self.val_status),
            ("lbl_file_size", self.val_size),
            ("lbl_downloaded", self.val_downloaded),
            ("lbl_transfer_rate", self.val_rate),
            ("lbl_time_left", self.val_eta),
            ("lbl_resume_cap", self.val_resume),
        ]
        self._row_labels: list[tuple[str, QLabel]] = []
        for idx, (label_key, val_lbl) in enumerate(rows):
            lbl = QLabel(tr(label_key))
            self._row_labels.append((label_key, lbl))
            grid.addWidget(lbl, idx, 0, Qt.AlignLeft)
            grid.addWidget(val_lbl, idx, 1, Qt.AlignLeft)
        grid.setColumnStretch(1, 1)
        s_lay.addLayout(grid)

        self.overall_bar = QProgressBar()
        self.overall_bar.setRange(0, 100)
        self.overall_bar.setFixedHeight(20)
        s_lay.addWidget(self.overall_bar)

        self.seg_bar = SegmentedProgressBar()
        self.seg_bar.set_dark_mode(dark_mode)
        s_lay.addWidget(self.seg_bar)

        btn_row = QHBoxLayout()
        self.details_btn = QPushButton(tr("btn_hide_details"))
        self.pause_btn = QPushButton(tr("btn_pause"))
        self.hide_btn = QPushButton(tr("btn_hide"))
        self.cancel_btn = QPushButton(tr("btn_cancel"))
        btn_row.addWidget(self.details_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.pause_btn)
        btn_row.addWidget(self.hide_btn)
        btn_row.addWidget(self.cancel_btn)
        s_lay.addLayout(btn_row)

        self.conn_table = QTableWidget(0, 3)
        self.conn_table.setHorizontalHeaderLabels([
            tr("col_conn_n"),
            tr("col_conn_dl"),
            tr("col_conn_info"),
        ])
        self.conn_table.verticalHeader().setVisible(False)
        self.conn_table.verticalHeader().setDefaultSectionSize(22)
        self.conn_table.setWordWrap(False)
        self.conn_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.conn_table.setSelectionMode(QTableWidget.NoSelection)
        self.conn_table.setAlternatingRowColors(True)
        self.conn_table.setFixedHeight(205)
        hdr = self.conn_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.Stretch)
        s_lay.addWidget(self.conn_table)

        self.tabs.addTab(tab_status, tr("tab_dl_status"))

        # ── Tab 2: Speed Limiter ────────────────────────────────────────────
        tab_limit = QWidget()
        l_lay = QFormLayout(tab_limit)
        l_lay.setSpacing(10)
        self.limit_chk = QCheckBox(tr("chk_use_limiter"))
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(8, 1_000_000)
        self.limit_spin.setSuffix(" KB/sec")
        self.limit_spin.setValue(512)
        l_lay.addRow(self.limit_chk)
        self._lbl_max_speed = QLabel(tr("lbl_max_speed_kb"))
        l_lay.addRow(self._lbl_max_speed, self.limit_spin)
        self.tabs.addTab(tab_limit, tr("tab_speed_limiter"))

        # ── Tab 3: Options on completion ────────────────────────────────────
        tab_comp = QWidget()
        c_lay = QVBoxLayout(tab_comp)
        c_lay.setSpacing(8)
        self.comp_show_dlg = QCheckBox(tr("chk_comp_show_dlg"))
        self.comp_show_dlg.setChecked(manager.settings.show_complete_dialog)
        self.comp_open_file = QCheckBox(tr("chk_comp_open_file"))
        self.comp_open_folder = QCheckBox(tr("chk_comp_open_folder"))
        self.comp_exit = QCheckBox(tr("chk_comp_exit"))

        power_row = QHBoxLayout()
        self.comp_power_chk = QCheckBox(tr("chk_comp_power"))
        self.comp_power_combo = QComboBox()
        self.comp_power_combo.addItem("Shutdown", "shutdown")
        self.comp_power_combo.addItem("Sleep", "sleep")
        self.comp_power_combo.addItem("Hibernate", "hibernate")
        self.comp_power_combo.setEnabled(False)
        power_row.addWidget(self.comp_power_chk)
        power_row.addWidget(self.comp_power_combo)
        power_row.addStretch(1)

        c_lay.addWidget(self.comp_show_dlg)
        c_lay.addWidget(self.comp_open_file)
        c_lay.addWidget(self.comp_open_folder)
        c_lay.addWidget(self.comp_exit)
        c_lay.addLayout(power_row)
        c_lay.addStretch(1)
        self.tabs.addTab(tab_comp, tr("tab_on_complete"))

        # Connect signals
        self.details_btn.clicked.connect(self._toggle_details)
        self.pause_btn.clicked.connect(self._toggle_pause_resume)
        self.hide_btn.clicked.connect(self.hide)
        self.cancel_btn.clicked.connect(self._on_cancel)

        self.limit_chk.toggled.connect(self._apply_speed_limit)
        self.limit_spin.valueChanged.connect(lambda _: self._apply_speed_limit())

        self.comp_power_chk.toggled.connect(self.comp_power_combo.setEnabled)
        for chk in (
            self.comp_show_dlg,
            self.comp_open_file,
            self.comp_open_folder,
            self.comp_exit,
            self.comp_power_chk,
        ):
            chk.toggled.connect(self._save_completion_opts)
        self.comp_power_combo.currentIndexChanged.connect(lambda _: self._save_completion_opts())

        self._sync_initial_controls()

        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    def _sync_initial_controls(self) -> None:
        item = self.manager.get_snapshot(self.item_id)
        if not item:
            return
        self.limit_chk.blockSignals(True)
        self.limit_spin.blockSignals(True)
        self.limit_chk.setChecked(item.speed_limit_enabled)
        if item.speed_limit_kbps > 0:
            self.limit_spin.setValue(item.speed_limit_kbps)
        self.limit_chk.blockSignals(False)
        self.limit_spin.blockSignals(False)
        self.limit_spin.setEnabled(item.speed_limit_enabled)

        opts = item.on_complete_options
        if opts:
            for widget, key in (
                (self.comp_show_dlg, "show_complete_dialog"),
                (self.comp_open_file, "open_file"),
                (self.comp_open_folder, "open_folder"),
                (self.comp_exit, "exit_idm"),
            ):
                if key in opts:
                    widget.blockSignals(True)
                    widget.setChecked(bool(opts[key]))
                    widget.blockSignals(False)
            if "power_action" in opts and opts["power_action"]:
                self.comp_power_chk.blockSignals(True)
                self.comp_power_chk.setChecked(True)
                self.comp_power_combo.setEnabled(True)
                idx = self.comp_power_combo.findData(opts["power_action"])
                if idx >= 0:
                    self.comp_power_combo.setCurrentIndex(idx)
                self.comp_power_chk.blockSignals(False)

    def retranslate_ui(self) -> None:
        """Apply active UI language immediately across all tabs and controls."""
        self.tabs.setTabText(0, tr("tab_dl_status"))
        self.tabs.setTabText(1, tr("tab_speed_limiter"))
        self.tabs.setTabText(2, tr("tab_on_complete"))
        for label_key, lbl in self._row_labels:
            lbl.setText(tr(label_key))
        self.details_btn.setText(
            tr("btn_hide_details") if self._details_visible else tr("btn_show_details")
        )
        self.hide_btn.setText(tr("btn_hide"))
        self.cancel_btn.setText(tr("btn_cancel"))
        self.conn_table.setHorizontalHeaderLabels([
            tr("col_conn_n"),
            tr("col_conn_dl"),
            tr("col_conn_info"),
        ])
        self.limit_chk.setText(tr("chk_use_limiter"))
        self._lbl_max_speed.setText(tr("lbl_max_speed_kb"))
        self.comp_show_dlg.setText(tr("chk_comp_show_dlg"))
        self.comp_open_file.setText(tr("chk_comp_open_file"))
        self.comp_open_folder.setText(tr("chk_comp_open_folder"))
        self.comp_exit.setText(tr("chk_comp_exit"))
        self.comp_power_chk.setText(tr("chk_comp_power"))
        self._cache.clear()
        self.refresh()

    def _toggle_details(self) -> None:
        self._details_visible = not self._details_visible
        self.conn_table.setVisible(self._details_visible)
        self.details_btn.setText(
            tr("btn_hide_details") if self._details_visible else tr("btn_show_details")
        )
        self.adjustSize()

    def _toggle_pause_resume(self) -> None:
        item = self.manager.get_snapshot(self.item_id)
        if not item:
            return
        if item.status in ACTIVE_STATUSES:
            self.manager.pause_download(self.item_id, wait=False)
        elif item.status != DownloadStatus.COMPLETE:
            self.manager.start_download(self.item_id)
            if not self._timer.isActive():
                self._timer.start()
        self.refresh()

    def _on_cancel(self) -> None:
        item = self.manager.get_snapshot(self.item_id)
        if item and item.status in ACTIVE_STATUSES:
            self.manager.pause_download(self.item_id, DownloadStatus.STOPPED, wait=False)
        self.close()

    def _apply_speed_limit(self) -> None:
        enabled = self.limit_chk.isChecked()
        self.limit_spin.setEnabled(enabled)
        self.manager.update_item_speed_limit(self.item_id, enabled, self.limit_spin.value())

    def _save_completion_opts(self) -> None:
        opts = {
            "show_complete_dialog": self.comp_show_dlg.isChecked(),
            "open_file": self.comp_open_file.isChecked(),
            "open_folder": self.comp_open_folder.isChecked(),
            "exit_idm": self.comp_exit.isChecked(),
            "power_action": self.comp_power_combo.currentData() if self.comp_power_chk.isChecked() else "",
        }
        self.manager.update_item_metadata(self.item_id, on_complete_options=opts)

    def refresh(self) -> None:
        item = self.manager.get_snapshot(self.item_id)
        if not item:
            self.close()
            return
        self.update_from_item(item)

    def _set_cached(self, key: str, value: object, apply_fn) -> None:
        if self._cache.get(key) != value:
            self._cache[key] = value
            apply_fn(value)

    def update_from_item(self, item: DownloadItem) -> None:
        if item.status in ACTIVE_STATUSES and not self._timer.isActive():
            self._timer.start()

        pct = item.progress_percent
        title = f"{pct:.1f}% - {item.filename}" if item.total_size > 0 else (item.filename or tr("app_title"))
        self._set_cached("title", title, self.setWindowTitle)
        self._set_cached("url", item.url, self.url_lbl.setText)

        status_str = item.status.value
        if item.error_message and item.status == DownloadStatus.ERROR:
            status_str = f"{status_str}: {item.error_message}"
        self._set_cached("status", status_str, self.val_status.setText)
        self._set_cached("size", format_size(item.total_size), self.val_size.setText)

        if item.total_size > 0:
            dl_txt = f"{format_size(item.downloaded_size)} ({pct:.2f}%)"
            bar_max, bar_val = 100, int(round(pct))
        else:
            dl_txt = format_size(item.downloaded_size)
            if item.status in ACTIVE_STATUSES:
                bar_max, bar_val = 0, 0
            else:
                bar_max, bar_val = 100, (100 if item.status == DownloadStatus.COMPLETE else 0)
        self._set_cached("dl", dl_txt, self.val_downloaded.setText)
        if self._cache.get("bar_max") != bar_max:
            self._cache["bar_max"] = bar_max
            self.overall_bar.setRange(0, bar_max)
        if bar_max > 0:
            self._set_cached("bar_val", bar_val, self.overall_bar.setValue)

        rate_txt = format_speed(item.speed_bps) if item.status in ACTIVE_STATUSES else "0 Bytes/sec"
        eta_txt = format_eta(item.eta_seconds) if item.status in ACTIVE_STATUSES else ""
        res_txt = tr("lbl_yes") if item.resume_capable else tr("lbl_no")
        self._set_cached("rate", rate_txt, self.val_rate.setText)
        self._set_cached("eta", eta_txt, self.val_eta.setText)
        self._set_cached("resume", res_txt, self.val_resume.setText)

        if item.status in ACTIVE_STATUSES:
            pause_txt, pause_en = tr("btn_pause"), True
        elif item.status == DownloadStatus.COMPLETE:
            pause_txt, pause_en = tr("btn_pause"), False
        else:
            pause_txt, pause_en = tr("btn_resume"), True
        self._set_cached("pause_txt", pause_txt, self.pause_btn.setText)
        self._set_cached("pause_en", pause_en, self.pause_btn.setEnabled)

        seg_sig = (
            item.total_size,
            item.status,
            tuple((s.seg_id, s.start, s.current, s.end, s.error) for s in item.segments),
        )
        if self._cache.get("seg_bar") != seg_sig:
            self._cache["seg_bar"] = seg_sig
            self.seg_bar.set_state(item.total_size, item.segments, item.status)

        segs = item.segments
        if self.conn_table.rowCount() != len(segs):
            self.conn_table.setRowCount(len(segs))
            self._seg_cache = []
        while len(self._seg_cache) < len(segs):
            self._seg_cache.append(())

        for r, seg in enumerate(segs):
            if seg.total > 0:
                dl_cell = f"{format_size(seg.downloaded)} / {format_size(seg.total)}"
            else:
                dl_cell = format_size(seg.downloaded)
            info_cell = seg.status
            if seg.speed_bps > 0 and not seg.is_done:
                info_cell = f"{seg.status} ({format_speed(seg.speed_bps)})"
            elif seg.error:
                info_cell = f"Error: {seg.error}"
            row_sig = (str(seg.seg_id), dl_cell, info_cell)
            if self._seg_cache[r] != row_sig:
                self._seg_cache[r] = row_sig
                if not self.conn_table.item(r, 0):
                    self.conn_table.setItem(r, 0, QTableWidgetItem())
                    self.conn_table.setItem(r, 1, QTableWidgetItem())
                    self.conn_table.setItem(r, 2, QTableWidgetItem())
                self.conn_table.item(r, 0).setText(row_sig[0])
                self.conn_table.item(r, 1).setText(row_sig[1])
                self.conn_table.item(r, 2).setText(row_sig[2])

        if item.status not in ACTIVE_STATUSES:
            self._timer.stop()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._timer.stop()
        super().closeEvent(event)
