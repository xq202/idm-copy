"""Classic IDM 'Enter new address to download' and 'Download File Info' dialogs."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from idm.core.database import Database
from idm.core.engine import ProbeResult, probe_url
from idm.core.media import (
    MediaFormat,
    MediaResolveResult,
    detect_media_mode,
    is_dash_url,
    is_hls_url,
    is_video_site_url,
    resolve_media,
)
from idm.core.models import AppSettings
from idm.core.utils import (
    extract_filename_from_headers_or_url,
    format_size,
    is_valid_http_url,
    sanitize_filename,
    unique_filepath,
)
from .i18n import tr
from .icons import get_icon, icon_for_filename


class EnterNewAddressDialog(QDialog):
    """Classic IDM 'Enter new address to download' prompt with optional auth & advanced headers."""

    def __init__(
        self,
        parent: QWidget | None = None,
        initial_url: str = "",
        icon_style: str = "classic",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("dlg_enter_url_title"))
        self.setWindowIcon(get_icon("add_url", icon_style))
        self.setMinimumWidth(500)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        top_row = QHBoxLayout()
        lbl_addr = QLabel(tr("lbl_address"))
        self.url_edit = QLineEdit(initial_url.strip())
        self.url_edit.setPlaceholderText("https://example.com/file.zip")
        top_row.addWidget(lbl_addr)
        top_row.addWidget(self.url_edit, 1)
        root.addLayout(top_row)

        self.auth_check = QCheckBox(tr("chk_use_auth"))
        root.addWidget(self.auth_check)

        self.auth_box = QGroupBox()
        auth_form = QFormLayout(self.auth_box)
        self.user_edit = QLineEdit()
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.Password)
        auth_form.addRow(tr("lbl_login"), self.user_edit)
        auth_form.addRow(tr("lbl_password"), self.pass_edit)
        self.auth_box.setEnabled(False)
        root.addWidget(self.auth_box)

        self.adv_panel = QWidget()
        adv_form = QFormLayout(self.adv_panel)
        adv_form.setContentsMargins(0, 4, 0, 4)
        self.referer_edit = QLineEdit()
        self.cookies_edit = QLineEdit()
        self.ua_edit = QLineEdit()
        adv_form.addRow(tr("lbl_referer"), self.referer_edit)
        adv_form.addRow(tr("lbl_cookies"), self.cookies_edit)
        adv_form.addRow(tr("lbl_user_agent"), self.ua_edit)
        self.adv_panel.setVisible(False)
        root.addWidget(self.adv_panel)

        btn_row = QHBoxLayout()
        self.adv_btn = QPushButton(tr("btn_advanced"))
        self.ok_btn = QPushButton(tr("btn_ok"))
        self.ok_btn.setDefault(True)
        self.cancel_btn = QPushButton(tr("btn_cancel"))
        btn_row.addWidget(self.adv_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.ok_btn)
        btn_row.addWidget(self.cancel_btn)
        root.addLayout(btn_row)

        self.auth_check.toggled.connect(self.auth_box.setEnabled)
        self.adv_btn.clicked.connect(self._toggle_advanced)
        self.ok_btn.clicked.connect(self._on_accept)
        self.cancel_btn.clicked.connect(self.reject)
        self.url_edit.selectAll()
        self.url_edit.setFocus()

    def _toggle_advanced(self) -> None:
        vis = not self.adv_panel.isVisible()
        self.adv_panel.setVisible(vis)
        self.adv_btn.setText(tr("btn_advanced_hide") if vis else tr("btn_advanced"))
        self.adjustSize()

    def _on_accept(self) -> None:
        url = self.url_edit.text().strip()
        if not is_valid_http_url(url):
            QMessageBox.warning(self, tr("app_title"), "Please enter a valid HTTP or HTTPS URL.")
            self.url_edit.setFocus()
            return
        self.accept()

    def payload(self) -> dict[str, str]:
        return {
            "url": self.url_edit.text().strip(),
            "auth_user": self.user_edit.text().strip() if self.auth_check.isChecked() else "",
            "auth_pass": self.pass_edit.text() if self.auth_check.isChecked() else "",
            "referer": self.referer_edit.text().strip(),
            "cookies": self.cookies_edit.text().strip(),
            "user_agent": self.ua_edit.text().strip(),
        }


class DownloadFileInfoDialog(QDialog):
    """Classic IDM 'Download File Info' dialog with async URL probing & save options."""

    probe_finished = Signal(object)
    media_resolved = Signal(object)

    def __init__(
        self,
        db: Database,
        settings: AppSettings,
        url: str,
        *,
        referer: str = "",
        cookies: str = "",
        user_agent: str = "",
        auth_user: str = "",
        auth_pass: str = "",
        suggested_filename: str = "",
        media_mode: str = "",
        media_format: str = "",
        title_hint: str = "",
        reserved_paths: set[str] | None = None,
        icon_style: str = "classic",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.settings = settings
        self.url = url.strip()
        self._selected_url = self.url
        self.referer = referer
        self.cookies = cookies
        self.user_agent = user_agent
        self.auth_user = auth_user
        self.auth_pass = auth_pass
        self._media_mode = (media_mode or "").strip().lower() or detect_media_mode(self.url)
        self._media_format = media_format.strip()
        self._title_hint = title_hint.strip()
        self._media_title = ""
        self._reserved_paths = reserved_paths or set()
        self._icon_style = icon_style
        self._probe_result: ProbeResult | None = None
        self._user_edited_path = False
        self._user_edited_cat = False
        self.action_choice: str = "cancel"  # "start" | "later" | "cancel"

        self.setWindowTitle(tr("dlg_info_title"))
        self.setWindowIcon(get_icon("app_logo", icon_style))
        self.setMinimumWidth(560)

        self._categories = {c.name: c for c in db.load_categories()}
        self._queues = db.load_queues()

        root = QVBoxLayout(self)
        root.setSpacing(10)

        # Header banner with file icon, probe status & file size
        top_card = QHBoxLayout()
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(48, 48)
        self.icon_label.setAlignment(Qt.AlignCenter)
        top_card.addWidget(self.icon_label)

        info_col = QVBoxLayout()
        self.url_label = QLineEdit(self.url)
        self.url_label.setReadOnly(True)
        init_probe_msg = tr("lbl_probing_media") if self._media_mode in ("hls", "ytdlp") else tr("lbl_probing")
        self.probe_status_lbl = QLabel(init_probe_msg)
        self.probe_status_lbl.setWordWrap(True)
        info_col.addWidget(self.url_label)
        info_col.addWidget(self.probe_status_lbl)
        top_card.addLayout(info_col, 1)

        size_col = QVBoxLayout()
        size_col.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.size_title_lbl = QLabel(tr("lbl_file_size"))
        self.size_val_lbl = QLabel("...")
        font_sz = self.size_val_lbl.font()
        font_sz.setBold(True)
        font_sz.setPointSize(font_sz.pointSize() + 1)
        self.size_val_lbl.setFont(font_sz)
        size_col.addWidget(self.size_title_lbl, 0, Qt.AlignRight)
        size_col.addWidget(self.size_val_lbl, 0, Qt.AlignRight)
        top_card.addLayout(size_col)
        root.addLayout(top_card)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setFrameShadow(QFrame.Sunken)
        root.addWidget(sep)

        form = QFormLayout()
        form.setSpacing(8)

        self.cat_combo = QComboBox()
        for c_name in self._categories:
            self.cat_combo.addItem(c_name)

        save_row = QHBoxLayout()
        self.save_edit = QLineEdit()
        self.browse_btn = QPushButton(tr("btn_browse"))
        save_row.addWidget(self.save_edit, 1)
        save_row.addWidget(self.browse_btn)

        self.desc_edit = QLineEdit()

        opts_row = QHBoxLayout()
        self.conn_combo = QComboBox()
        for n in (1, 2, 4, 8, 16, 32):
            self.conn_combo.addItem(str(n), n)
        idx_conn = self.conn_combo.findData(settings.default_connections)
        if idx_conn >= 0:
            self.conn_combo.setCurrentIndex(idx_conn)

        self.queue_combo = QComboBox()
        for q in self._queues:
            self.queue_combo.addItem(q.name)

        opts_row.addWidget(self.conn_combo)
        opts_row.addSpacing(12)
        opts_row.addWidget(QLabel(tr("lbl_queue")))
        opts_row.addWidget(self.queue_combo, 1)

        self.quality_lbl = QLabel(tr("lbl_quality"))
        self.quality_combo = QComboBox()
        self.quality_lbl.setVisible(False)
        self.quality_combo.setVisible(False)

        form.addRow(tr("lbl_category"), self.cat_combo)
        form.addRow(self.quality_lbl, self.quality_combo)
        form.addRow(tr("lbl_save_as"), save_row)
        form.addRow(tr("lbl_description"), self.desc_edit)
        form.addRow(tr("lbl_connections"), opts_row)
        root.addLayout(form)

        btn_row = QHBoxLayout()
        self.later_btn = QPushButton(tr("btn_download_later"))
        self.start_btn = QPushButton(tr("btn_start_download"))
        self.start_btn.setDefault(True)
        self.cancel_btn = QPushButton(tr("btn_cancel"))
        btn_row.addWidget(self.later_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.start_btn)
        btn_row.addWidget(self.cancel_btn)
        root.addLayout(btn_row)

        # Initial provisional filename before probe returns
        init_name = suggested_filename or extract_filename_from_headers_or_url({}, self.url)
        if not suggested_filename and self._media_mode in ("hls", "ytdlp"):
            stem = os.path.splitext(init_name)[0] or sanitize_filename(self._title_hint or "video")
            if self._media_format == "bestaudio_mp3":
                init_name = f"{stem}.mp3"
            elif self._media_format == "bestaudio_m4a":
                init_name = f"{stem}.m4a"
            elif Path(init_name).suffix.lower() in ("", ".m3u8", ".mpd", ".html", ".htm", ".php"):
                init_name = f"{stem}.mp4"
        self._apply_filename_and_category(init_name)

        self.cat_combo.currentTextChanged.connect(self._on_category_changed)
        self.quality_combo.currentIndexChanged.connect(self._on_quality_changed)
        self.save_edit.textEdited.connect(lambda _: setattr(self, "_user_edited_path", True))
        self.browse_btn.clicked.connect(self._browse_save_path)
        self.later_btn.clicked.connect(self._on_later)
        self.start_btn.clicked.connect(self._on_start)
        self.cancel_btn.clicked.connect(self.reject)

        self.probe_finished.connect(self._on_probe_finished)
        self.media_resolved.connect(self._on_media_resolved)
        self._start_async_probe()

    def _apply_filename_and_category(self, filename: str) -> None:
        self.icon_label.setPixmap(icon_for_filename(filename, self._icon_style).pixmap(44, 44))
        if not self._user_edited_cat:
            cat = self.db.resolve_category_for_filename(filename)
            idx = self.cat_combo.findText(cat.name)
            if idx >= 0:
                self.cat_combo.blockSignals(True)
                self.cat_combo.setCurrentIndex(idx)
                self.cat_combo.blockSignals(False)
            save_dir = cat.save_dir or self.settings.default_save_dir
        else:
            cat_name = self.cat_combo.currentText()
            cat = self._categories.get(cat_name)
            save_dir = cat.save_dir if cat else self.settings.default_save_dir

        if not self._user_edited_path:
            dest = unique_filepath(save_dir, filename, self._reserved_paths)
            self.save_edit.setText(str(dest))

    def _on_category_changed(self, cat_name: str) -> None:
        self._user_edited_cat = True
        cat = self._categories.get(cat_name)
        if not cat:
            return
        cur_name = Path(self.save_edit.text().strip() or "download.bin").name
        dest = unique_filepath(cat.save_dir or self.settings.default_save_dir, cur_name, self._reserved_paths)
        self.save_edit.setText(str(dest))
        self._user_edited_path = False

    def _browse_save_path(self) -> None:
        current = self.save_edit.text().strip() or self.settings.default_save_dir
        chosen, _ = QFileDialog.getSaveFileName(self, tr("lbl_save_as"), current)
        if chosen:
            self.save_edit.setText(os.path.normpath(chosen))
            self._user_edited_path = True

    def _start_async_probe(self) -> None:
        login = self.db.find_login_for_url(self.url)

        def worker() -> None:
            if self._media_mode in ("hls", "ytdlp") and not self._media_format:
                m_res = resolve_media(
                    self.url,
                    self.settings,
                    cookies=self.cookies,
                    referer=self.referer,
                    user_agent=self.user_agent,
                )
                if not m_res.error and m_res.formats:
                    self.media_resolved.emit(m_res)
                    return
                if is_video_site_url(self.url) or is_hls_url(self.url) or is_dash_url(self.url):
                    err_msg = (m_res.error or "No downloadable video qualities found.").strip()
                    if len(err_msg) > 220:
                        err_msg = err_msg[:217] + "..."
                    self.probe_finished.emit(
                        ProbeResult(
                            final_url=m_res.page_url or self.url,
                            filename=Path(self.save_edit.text().strip() or "video.mp4").name,
                            error=err_msg,
                        )
                    )
                    return

            res = probe_url(
                self.url,
                self.settings,
                referer=self.referer,
                user_agent=self.user_agent,
                cookies=self.cookies,
                auth_user=self.auth_user,
                auth_pass=self.auth_pass,
                site_login=login,
            )
            self.probe_finished.emit(res)

        threading.Thread(target=worker, daemon=True).start()

    def _on_media_resolved(self, m_res: MediaResolveResult) -> None:
        self._media_title = m_res.title or self._title_hint or "video"
        self.quality_combo.blockSignals(True)
        self.quality_combo.clear()
        for fmt in m_res.formats:
            sz_txt = f" ({format_size(fmt.filesize)})" if fmt.filesize > 0 else ""
            self.quality_combo.addItem(f"{fmt.label}{sz_txt}", fmt)
        self.quality_combo.blockSignals(False)

        self.quality_lbl.setVisible(True)
        self.quality_combo.setVisible(True)
        self.probe_status_lbl.setText(f"Streaming Media Ready  |  {len(m_res.formats)} format(s)")
        if self.quality_combo.count() > 0:
            self.quality_combo.setCurrentIndex(0)
            self._on_quality_changed(0)

    def _on_quality_changed(self, idx: int) -> None:
        fmt = self.quality_combo.itemData(idx)
        if not isinstance(fmt, MediaFormat):
            return
        self._media_mode = fmt.media_mode
        self._media_format = fmt.format_id if fmt.media_mode == "ytdlp" else ""
        if fmt.target_url:
            self._selected_url = fmt.target_url
        self.size_val_lbl.setText(format_size(fmt.filesize) if fmt.filesize > 0 else "Streaming")
        stem = sanitize_filename(self._media_title or Path(self.save_edit.text().strip() or "video").stem)
        ext = fmt.ext or "mp4"
        self._apply_filename_and_category(f"{stem}.{ext}")

    def _on_probe_finished(self, res: ProbeResult) -> None:
        self._probe_result = res
        if res.error:
            self.probe_status_lbl.setText(f"Note: {res.error}")
            self.size_val_lbl.setText("Unknown")
            return

        res_txt = tr("lbl_yes") if res.resume_capable else tr("lbl_no")
        self.probe_status_lbl.setText(tr("lbl_probe_ok", res_txt))
        self.size_val_lbl.setText(format_size(res.total_size))
        if res.filename and self._media_mode == "http":
            self._apply_filename_and_category(res.filename)

    def _on_later(self) -> None:
        self.action_choice = "later"
        self.accept()

    def _on_start(self) -> None:
        self.action_choice = "start"
        self.accept()

    def result_params(self) -> dict:
        save_path = Path(self.save_edit.text().strip())
        return {
            "url": self._selected_url,
            "filename": save_path.name,
            "save_dir": str(save_path.parent),
            "category": self.cat_combo.currentText(),
            "queue_name": self.queue_combo.currentText(),
            "description": self.desc_edit.text().strip(),
            "referer": self.referer,
            "cookies": self.cookies,
            "user_agent": self.user_agent,
            "auth_user": self.auth_user,
            "auth_pass": self.auth_pass,
            "max_connections": int(self.conn_combo.currentData() or self.settings.default_connections),
            "probe": self._probe_result if self._media_mode == "http" else None,
            "media_mode": self._media_mode,
            "media_format": self._media_format,
            "start_immediately": self.action_choice == "start",
        }
