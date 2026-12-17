"""Authentic IDM 'Download complete' notification dialog."""

from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from idm.core.models import DownloadItem
from idm.core.utils import (
    format_size,
    format_speed,
    open_file_in_os,
    open_folder_select_file,
    open_with_dialog,
)
from .i18n import tr
from .icons import get_icon, icon_for_filename


class DownloadCompleteDialog(QDialog):
    """Popup displayed when a download finishes with Open / Open With / Open Folder actions."""

    def __init__(
        self,
        item: DownloadItem,
        *,
        on_disable_dialog=None,
        icon_style: str = "classic",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.item = item
        self._on_disable_dialog = on_disable_dialog

        self.setWindowTitle(tr("dlg_complete_title"))
        self.setWindowIcon(get_icon("status_complete", icon_style))
        self.setMinimumWidth(480)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        header = QHBoxLayout()
        icon_lbl = QLabel()
        icon_lbl.setPixmap(icon_for_filename(item.filename, icon_style).pixmap(40, 40))
        title_lbl = QLabel(f"<b>{item.filename}</b>")
        title_lbl.setWordWrap(True)
        header.addWidget(icon_lbl)
        header.addWidget(title_lbl, 1)
        root.addLayout(header)

        form = QFormLayout()
        addr_edit = QLineEdit(item.url)
        addr_edit.setReadOnly(True)
        saved_edit = QLineEdit(item.save_path)
        saved_edit.setReadOnly(True)

        size_bytes = item.total_size if item.total_size >= 0 else item.downloaded_size
        size_lbl = QLabel(format_size(size_bytes))

        avg_bps = 0.0
        if item.completed_at and item.last_try_at and item.completed_at > item.last_try_at:
            avg_bps = size_bytes / max(0.1, item.completed_at - item.last_try_at)
        speed_lbl = QLabel(format_speed(avg_bps))

        form.addRow(tr("lbl_address"), addr_edit)
        form.addRow(tr("lbl_saved_as"), saved_edit)
        form.addRow(tr("lbl_file_size"), size_lbl)
        form.addRow(tr("lbl_avg_speed"), speed_lbl)
        if item.description:
            form.addRow(tr("lbl_description"), QLabel(item.description))
        root.addLayout(form)

        self.dont_show_chk = QCheckBox(tr("chk_dont_show_complete"))
        root.addWidget(self.dont_show_chk)

        btn_row = QHBoxLayout()
        self.open_btn = QPushButton(tr("btn_open"))
        self.open_with_btn = QPushButton(tr("btn_open_with"))
        self.open_folder_btn = QPushButton(tr("btn_open_folder"))
        self.close_btn = QPushButton(tr("btn_close"))
        self.close_btn.setDefault(True)

        btn_row.addWidget(self.open_btn)
        btn_row.addWidget(self.open_with_btn)
        btn_row.addWidget(self.open_folder_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.close_btn)
        root.addLayout(btn_row)

        self.open_btn.clicked.connect(self._open_file)
        self.open_with_btn.clicked.connect(self._open_with)
        self.open_folder_btn.clicked.connect(self._open_folder)
        self.close_btn.clicked.connect(self.accept)

    def _persist_dont_show(self) -> None:
        if self.dont_show_chk.isChecked() and self._on_disable_dialog:
            self._on_disable_dialog()

    def _open_file(self) -> None:
        self._persist_dont_show()
        open_file_in_os(self.item.save_path)
        self.accept()

    def _open_with(self) -> None:
        self._persist_dont_show()
        open_with_dialog(self.item.save_path)
        self.accept()

    def _open_folder(self) -> None:
        self._persist_dont_show()
        target = (
            self.item.save_path
            if (self.item.save_path and os.path.exists(self.item.save_path))
            else self.item.save_dir
        )
        open_folder_select_file(target)
        self.accept()

    def accept(self) -> None:
        self._persist_dont_show()
        super().accept()
