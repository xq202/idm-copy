"""File Properties dialog with editable metadata and async MD5/SHA-1/SHA-256 checksum verifier."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from idm.core.engine import DownloadManager
from idm.core.models import DownloadItem, DownloadStatus
from idm.core.utils import compute_file_hash, format_size, format_timestamp
from .i18n import tr
from .icons import get_icon, icon_for_filename


class FilePropertiesDialog(QDialog):
    """Shows full download properties, allows metadata edits, and verifies file checksums."""

    hash_progress = Signal(int, int)
    hash_done = Signal(str)

    def __init__(
        self,
        manager: DownloadManager,
        item: DownloadItem,
        icon_style: str = "classic",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self.item = item
        self._cancel_hash = threading.Event()

        self.setWindowTitle(f"{tr('dlg_props_title')} - {item.filename}")
        self.setWindowIcon(get_icon("app_logo", icon_style))
        self.setMinimumWidth(560)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        top = QHBoxLayout()
        icon_lbl = QLabel()
        icon_lbl.setPixmap(icon_for_filename(item.filename, icon_style).pixmap(40, 40))
        top.addWidget(icon_lbl)
        name_lbl = QLabel(f"<b>{item.filename}</b>")
        name_lbl.setWordWrap(True)
        top.addWidget(name_lbl, 1)
        root.addLayout(top)

        form = QFormLayout()
        self.url_edit = QLineEdit(item.url)
        self.url_edit.setReadOnly(True)
        self.save_edit = QLineEdit(item.save_path)
        self.save_edit.setReadOnly(True)

        self.cat_combo = QComboBox()
        for cat in manager.db.load_categories():
            self.cat_combo.addItem(cat.name)
        idx_c = self.cat_combo.findText(item.category)
        if idx_c >= 0:
            self.cat_combo.setCurrentIndex(idx_c)

        self.queue_combo = QComboBox()
        for q in manager.db.load_queues():
            self.queue_combo.addItem(q.name)
        idx_q = self.queue_combo.findText(item.queue_name)
        if idx_q >= 0:
            self.queue_combo.setCurrentIndex(idx_q)

        self.desc_edit = QLineEdit(item.description)
        self.ref_edit = QLineEdit(item.referer)
        self.user_edit = QLineEdit(item.auth_user)
        self.pass_edit = QLineEdit(item.auth_pass)
        self.pass_edit.setEchoMode(QLineEdit.Password)

        size_str = format_size(item.total_size)
        if item.downloaded_size > 0 and item.status != DownloadStatus.COMPLETE:
            size_str += f" ({format_size(item.downloaded_size)} downloaded)"
        resume_str = tr("lbl_yes") if item.resume_capable else tr("lbl_no")

        form.addRow(tr("lbl_url"), self.url_edit)
        form.addRow(tr("lbl_save_as"), self.save_edit)
        form.addRow(tr("lbl_file_size"), QLabel(size_str))
        form.addRow(tr("lbl_resume_cap"), QLabel(f"{resume_str}  |  {item.content_type or 'N/A'}"))
        form.addRow("Last Try:", QLabel(format_timestamp(item.last_try_at or item.created_at)))
        form.addRow(tr("lbl_category"), self.cat_combo)
        form.addRow(tr("lbl_queue"), self.queue_combo)
        form.addRow(tr("lbl_description"), self.desc_edit)
        form.addRow(tr("lbl_referer"), self.ref_edit)
        form.addRow(tr("lbl_login"), self.user_edit)
        form.addRow(tr("lbl_password"), self.pass_edit)
        root.addLayout(form)

        # Checksum group box
        chk_grp = QGroupBox(tr("grp_checksum"))
        chk_form = QFormLayout(chk_grp)
        algo_row = QHBoxLayout()
        self.algo_combo = QComboBox()
        self.algo_combo.addItems(["SHA256", "SHA1", "MD5"])
        self.calc_btn = QPushButton(tr("btn_compute_hash"))
        self.calc_btn.setEnabled(
            item.status == DownloadStatus.COMPLETE and os.path.isfile(item.save_path)
        )
        algo_row.addWidget(self.algo_combo)
        algo_row.addWidget(self.calc_btn)
        algo_row.addStretch(1)

        self.expected_edit = QLineEdit()
        self.expected_edit.setPlaceholderText("Paste expected hex digest to verify...")
        self.computed_edit = QLineEdit()
        self.computed_edit.setReadOnly(True)
        self.hash_bar = QProgressBar()
        self.hash_bar.setRange(0, 100)
        self.hash_bar.setVisible(False)
        self.match_lbl = QLabel("")

        chk_form.addRow(tr("lbl_algorithm"), algo_row)
        chk_form.addRow(tr("lbl_expected_hash"), self.expected_edit)
        chk_form.addRow(tr("lbl_computed_hash"), self.computed_edit)
        chk_form.addRow(self.hash_bar)
        chk_form.addRow(self.match_lbl)
        root.addWidget(chk_grp)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.ok_btn = QPushButton(tr("btn_ok"))
        self.ok_btn.setDefault(True)
        self.cancel_btn = QPushButton(tr("btn_cancel"))
        btns.addWidget(self.ok_btn)
        btns.addWidget(self.cancel_btn)
        root.addLayout(btns)

        self.calc_btn.clicked.connect(self.start_hash_calculation)
        self.expected_edit.textChanged.connect(self._update_match_label)
        self.hash_progress.connect(self._on_hash_progress)
        self.hash_done.connect(self._on_hash_done)
        self.ok_btn.clicked.connect(self._on_save)
        self.cancel_btn.clicked.connect(self.reject)

    def start_hash_calculation(self) -> None:
        if not os.path.isfile(self.item.save_path):
            return
        self._cancel_hash.clear()
        self.calc_btn.setEnabled(False)
        self.hash_bar.setVisible(True)
        self.hash_bar.setValue(0)
        algo = self.algo_combo.currentText().lower()
        target = Path(self.item.save_path)

        def worker() -> None:
            digest = compute_file_hash(
                target,
                algorithm=algo,
                progress_cb=lambda done, total: self.hash_progress.emit(done, total),
                cancel_event=self._cancel_hash,
            )
            self.hash_done.emit(digest)

        threading.Thread(target=worker, daemon=True).start()

    def _on_hash_progress(self, done: int, total: int) -> None:
        pct = int((done / total) * 100) if total > 0 else 100
        self.hash_bar.setValue(pct)

    def _on_hash_done(self, digest: str) -> None:
        self.calc_btn.setEnabled(True)
        self.hash_bar.setValue(100)
        self.computed_edit.setText(digest)
        self._update_match_label()

    def _update_match_label(self) -> None:
        computed = self.computed_edit.text().strip().lower()
        expected = self.expected_edit.text().strip().lower()
        if not computed or not expected:
            self.match_lbl.setText("")
            return
        if computed == expected:
            self.match_lbl.setText(f"<b style='color:#16a34a'>{tr('hash_match')}</b>")
        else:
            self.match_lbl.setText(f"<b style='color:#dc2626'>{tr('hash_mismatch')}</b>")

    def _on_save(self) -> None:
        self.manager.update_item_metadata(
            self.item.id,
            description=self.desc_edit.text().strip(),
            category=self.cat_combo.currentText(),
            queue_name=self.queue_combo.currentText(),
            referer=self.ref_edit.text().strip(),
            auth_user=self.user_edit.text().strip(),
            auth_pass=self.pass_edit.text(),
        )
        self.accept()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._cancel_hash.set()
        super().closeEvent(event)
