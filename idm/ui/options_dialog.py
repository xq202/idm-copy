"""Multi-tab IDM Configuration (Options) dialog."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from idm.core.database import Database
from idm.core.models import AppSettings, CategoryConfig, SiteLogin
from idm.core.utils import open_folder_select_file, set_system_autostart
from .i18n import tr
from .icons import get_icon


class _LoginEditDialog(QDialog):
    """Small modal to add or edit a Sites Logins entry."""

    def __init__(self, login: SiteLogin | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Site Login")
        self.setMinimumWidth(360)
        form = QFormLayout(self)
        self.host_edit = QLineEdit(login.host_pattern if login else "")
        self.host_edit.setPlaceholderText("example.com or *.example.com")
        self.user_edit = QLineEdit(login.username if login else "")
        self.pass_edit = QLineEdit(login.password if login else "")
        self.pass_edit.setEchoMode(QLineEdit.Password)

        form.addRow("Site / Host pattern:", self.host_edit)
        form.addRow(tr("lbl_login"), self.user_edit)
        form.addRow(tr("lbl_password"), self.pass_edit)

        row = QHBoxLayout()
        row.addStretch(1)
        ok_btn = QPushButton(tr("btn_ok"))
        ok_btn.setDefault(True)
        cancel_btn = QPushButton(tr("btn_cancel"))
        row.addWidget(ok_btn)
        row.addWidget(cancel_btn)
        form.addRow(row)

        ok_btn.clicked.connect(self.accept)
        cancel_btn.clicked.connect(self.reject)


class OptionsDialog(QDialog):
    """Full 8-tab IDM Configuration dialog."""

    def __init__(
        self,
        db: Database,
        *,
        bridge_running: bool = False,
        extension_dir: str | Path = "",
        icon_style: str = "classic",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.settings: AppSettings = db.load_settings()
        self._categories: list[CategoryConfig] = db.load_categories()
        self._logins: list[SiteLogin] = db.load_site_logins()
        self._extension_dir = str(extension_dir)
        self._bridge_running = bridge_running

        self.setWindowTitle(tr("dlg_options_title"))
        self.setWindowIcon(get_icon("options", icon_style))
        self.setMinimumSize(640, 480)

        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self._build_general_tab()
        self._build_file_types_tab()
        self._build_save_to_tab()
        self._build_connection_tab()
        self._build_proxy_tab()
        self._build_logins_tab()
        self._build_sounds_tab()
        self._build_browser_tab()

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.ok_btn = QPushButton(tr("btn_ok"))
        self.ok_btn.setDefault(True)
        self.cancel_btn = QPushButton(tr("btn_cancel"))
        btn_row.addWidget(self.ok_btn)
        btn_row.addWidget(self.cancel_btn)
        root.addLayout(btn_row)

        self.ok_btn.clicked.connect(self._save_and_accept)
        self.cancel_btn.clicked.connect(self.reject)

    # ── Tab 1: General ───────────────────────────────────────────────────────

    def _build_general_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)

        self.chk_clip = QCheckBox(tr("opt_chk_clip"))
        self.chk_clip.setChecked(self.settings.monitor_clipboard)
        self.chk_autostart = QCheckBox(tr("opt_chk_autostart"))
        self.chk_autostart.setChecked(self.settings.start_with_windows)
        self.chk_info_dlg = QCheckBox(tr("opt_chk_info_dlg"))
        self.chk_info_dlg.setChecked(self.settings.show_info_dialog)
        self.chk_prog_dlg = QCheckBox(tr("opt_chk_prog_dlg"))
        self.chk_prog_dlg.setChecked(self.settings.show_progress_dialog)
        self.chk_drop_target = QCheckBox(tr("opt_chk_drop_target"))
        self.chk_drop_target.setChecked(self.settings.show_drop_target)

        lay.addWidget(self.chk_clip)
        lay.addWidget(self.chk_autostart)
        lay.addWidget(self.chk_info_dlg)
        lay.addWidget(self.chk_prog_dlg)
        lay.addWidget(self.chk_drop_target)

        app_grp = QGroupBox(tr("opt_grp_appearance"))
        app_form = QFormLayout(app_grp)
        self.theme_combo = QComboBox()
        self.theme_combo.addItem(tr("act_theme_classic"), "classic")
        self.theme_combo.addItem(tr("act_theme_light"), "light")
        self.theme_combo.addItem(tr("act_theme_dark"), "dark")
        self._select_combo_data(self.theme_combo, self.settings.theme)

        self.lang_combo = QComboBox()
        self.lang_combo.addItem("English", "en")
        self.lang_combo.addItem("Tiếng Việt", "vi")
        self._select_combo_data(self.lang_combo, self.settings.language)

        self.tb_style_combo = QComboBox()
        self.tb_style_combo.addItem(tr("act_tb_classic_large"), "classic_large")
        self.tb_style_combo.addItem(tr("act_tb_classic_small"), "classic_small")
        self.tb_style_combo.addItem(tr("act_tb_modern_large"), "modern_large")
        self.tb_style_combo.addItem(tr("act_tb_modern_small"), "modern_small")
        self._select_combo_data(self.tb_style_combo, self.settings.toolbar_style)

        self.chk_tb_labels = QCheckBox(tr("opt_chk_tb_labels"))
        self.chk_tb_labels.setChecked(self.settings.toolbar_show_labels)

        app_form.addRow(tr("opt_lbl_theme"), self.theme_combo)
        app_form.addRow(tr("opt_lbl_language"), self.lang_combo)
        app_form.addRow(tr("opt_lbl_tb_style"), self.tb_style_combo)
        app_form.addRow("", self.chk_tb_labels)
        lay.addWidget(app_grp)
        lay.addStretch(1)
        self.tabs.addTab(tab, tr("tab_opt_general"))

    # ── Tab 2: File Types ────────────────────────────────────────────────────

    def _build_file_types_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.addWidget(QLabel("Automatically classify downloads by file extension (space or comma separated):"))
        self.ext_edits: dict[str, QLineEdit] = {}
        form = QFormLayout()
        for cat in self._categories:
            if cat.name == "General":
                continue
            edit = QLineEdit(" ".join(cat.extensions))
            self.ext_edits[cat.name] = edit
            form.addRow(f"{cat.name}:", edit)
        lay.addLayout(form)
        lay.addStretch(1)
        self.tabs.addTab(tab, tr("tab_opt_file_types"))

    # ── Tab 3: Save To ───────────────────────────────────────────────────────

    def _build_save_to_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        form = QFormLayout()

        self.default_save_edit = QLineEdit(self.settings.default_save_dir)
        form.addRow("Default download directory:", self._dir_row(self.default_save_edit))

        self.temp_dir_edit = QLineEdit(self.settings.temp_dir)
        form.addRow("Temporary folder (.idm.part):", self._dir_row(self.temp_dir_edit))

        self.cat_dir_edits: dict[str, QLineEdit] = {}
        for cat in self._categories:
            edit = QLineEdit(cat.save_dir)
            self.cat_dir_edits[cat.name] = edit
            form.addRow(f"{cat.name} folder:", self._dir_row(edit))

        lay.addLayout(form)
        lay.addStretch(1)
        self.tabs.addTab(tab, tr("tab_opt_save_to"))

    def _dir_row(self, line_edit: QLineEdit) -> QWidget:
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 0, 0, 0)
        btn = QPushButton(tr("btn_browse"))
        btn.clicked.connect(lambda: self._pick_dir(line_edit))
        row.addWidget(line_edit, 1)
        row.addWidget(btn)
        return w

    def _pick_dir(self, edit: QLineEdit) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Directory", edit.text().strip())
        if chosen:
            edit.setText(chosen)

    # ── Tab 4: Connection ────────────────────────────────────────────────────

    def _build_connection_tab(self) -> None:
        tab = QWidget()
        form = QFormLayout(tab)

        self.conns_combo = QComboBox()
        for n in (1, 2, 4, 8, 16, 32):
            self.conns_combo.addItem(str(n), n)
        self._select_combo_data(self.conns_combo, self.settings.default_connections)

        self.chk_dyn_seg = QCheckBox("Enable dynamic segmentation (split remaining work dynamically)")
        self.chk_dyn_seg.setChecked(self.settings.dynamic_segmentation)

        self.conn_timeout_spin = QSpinBox()
        self.conn_timeout_spin.setRange(3, 120)
        self.conn_timeout_spin.setSuffix(" sec")
        self.conn_timeout_spin.setValue(self.settings.connect_timeout)

        self.read_timeout_spin = QSpinBox()
        self.read_timeout_spin.setRange(5, 300)
        self.read_timeout_spin.setSuffix(" sec")
        self.read_timeout_spin.setValue(self.settings.read_timeout)

        self.retries_spin = QSpinBox()
        self.retries_spin.setRange(0, 50)
        self.retries_spin.setValue(self.settings.max_retries)

        self.ua_edit = QLineEdit(self.settings.user_agent)

        form.addRow("Default max. connection number:", self.conns_combo)
        form.addRow("", self.chk_dyn_seg)
        form.addRow("Connect timeout:", self.conn_timeout_spin)
        form.addRow("Read timeout:", self.read_timeout_spin)
        form.addRow("Max retries on error:", self.retries_spin)
        form.addRow("Default User-Agent:", self.ua_edit)
        self.tabs.addTab(tab, tr("tab_opt_connection"))

    # ── Tab 5: Proxy / Socks ─────────────────────────────────────────────────

    def _build_proxy_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)

        self.proxy_grp = QButtonGroup(self)
        self.rb_proxy_none = QRadioButton("No proxy (direct connection)")
        self.rb_proxy_sys = QRadioButton("Use system proxy settings")
        self.rb_proxy_manual = QRadioButton("Use manual proxy:")
        for rb in (self.rb_proxy_none, self.rb_proxy_sys, self.rb_proxy_manual):
            self.proxy_grp.addButton(rb)
            lay.addWidget(rb)

        manual_box = QGroupBox("Manual Proxy Configuration")
        m_form = QFormLayout(manual_box)
        self.proxy_type_combo = QComboBox()
        self.proxy_type_combo.addItem("HTTP / HTTPS", "http")
        self.proxy_type_combo.addItem("SOCKS5", "socks5")
        self._select_combo_data(self.proxy_type_combo, self.settings.proxy_type)

        self.proxy_host_edit = QLineEdit(self.settings.proxy_host)
        self.proxy_port_spin = QSpinBox()
        self.proxy_port_spin.setRange(1, 65535)
        self.proxy_port_spin.setValue(self.settings.proxy_port)
        self.proxy_user_edit = QLineEdit(self.settings.proxy_user)
        self.proxy_pass_edit = QLineEdit(self.settings.proxy_pass)
        self.proxy_pass_edit.setEchoMode(QLineEdit.Password)

        m_form.addRow("Protocol:", self.proxy_type_combo)
        m_form.addRow("Proxy address:", self.proxy_host_edit)
        m_form.addRow("Port:", self.proxy_port_spin)
        m_form.addRow(tr("lbl_login"), self.proxy_user_edit)
        m_form.addRow(tr("lbl_password"), self.proxy_pass_edit)
        lay.addWidget(manual_box)
        lay.addStretch(1)

        if self.settings.proxy_mode == "system":
            self.rb_proxy_sys.setChecked(True)
        elif self.settings.proxy_mode == "manual":
            self.rb_proxy_manual.setChecked(True)
        else:
            self.rb_proxy_none.setChecked(True)

        manual_box.setEnabled(self.rb_proxy_manual.isChecked())
        self.rb_proxy_manual.toggled.connect(manual_box.setEnabled)
        self.tabs.addTab(tab, tr("tab_opt_proxy"))

    # ── Tab 6: Sites Logins ──────────────────────────────────────────────────

    def _build_logins_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        self.login_table = QTableWidget(0, 2)
        self.login_table.setHorizontalHeaderLabels(["Host / Pattern", "Username"])
        self.login_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.login_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.login_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.login_table.setEditTriggers(QTableWidget.NoEditTriggers)
        lay.addWidget(self.login_table, 1)

        btn_row = QHBoxLayout()
        add_btn = QPushButton("New...")
        edit_btn = QPushButton("Edit...")
        del_btn = QPushButton("Delete")
        btn_row.addWidget(add_btn)
        btn_row.addWidget(edit_btn)
        btn_row.addWidget(del_btn)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        add_btn.clicked.connect(self._add_login)
        edit_btn.clicked.connect(self._edit_login)
        del_btn.clicked.connect(self._delete_login)
        self._reload_login_table()
        self.tabs.addTab(tab, tr("tab_opt_logins"))

    def _reload_login_table(self) -> None:
        self.login_table.setRowCount(len(self._logins))
        for r, login in enumerate(self._logins):
            item_host = QTableWidgetItem(login.host_pattern)
            item_host.setData(Qt.UserRole, login.id)
            self.login_table.setItem(r, 0, item_host)
            self.login_table.setItem(r, 1, QTableWidgetItem(login.username))

    def _add_login(self) -> None:
        dlg = _LoginEditDialog(parent=self)
        if dlg.exec() == QDialog.Accepted and dlg.host_edit.text().strip():
            entry = SiteLogin(
                host_pattern=dlg.host_edit.text().strip(),
                username=dlg.user_edit.text().strip(),
                password=dlg.pass_edit.text(),
            )
            self.db.save_site_login(entry)
            self._logins = self.db.load_site_logins()
            self._reload_login_table()

    def _edit_login(self) -> None:
        row = self.login_table.currentRow()
        if row < 0 or row >= len(self._logins):
            return
        cur = self._logins[row]
        dlg = _LoginEditDialog(cur, parent=self)
        if dlg.exec() == QDialog.Accepted and dlg.host_edit.text().strip():
            cur.host_pattern = dlg.host_edit.text().strip()
            cur.username = dlg.user_edit.text().strip()
            cur.password = dlg.pass_edit.text()
            self.db.save_site_login(cur)
            self._logins = self.db.load_site_logins()
            self._reload_login_table()

    def _delete_login(self) -> None:
        row = self.login_table.currentRow()
        if row < 0 or row >= len(self._logins):
            return
        cur = self._logins[row]
        self.db.delete_site_login(cur.id)
        self._logins = self.db.load_site_logins()
        self._reload_login_table()

    # ── Tab 7: Sounds & Dialogs ──────────────────────────────────────────────

    def _build_sounds_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        self.chk_complete_dlg = QCheckBox("Show 'Download complete' dialog when finished")
        self.chk_complete_dlg.setChecked(self.settings.show_complete_dialog)
        self.chk_min_tray = QCheckBox("Minimize to system tray when closing main window")
        self.chk_min_tray.setChecked(self.settings.minimize_to_tray)
        self.chk_sounds = QCheckBox("Play sound notifications on download completion or error")
        self.chk_sounds.setChecked(self.settings.play_sounds)

        lay.addWidget(self.chk_complete_dlg)
        lay.addWidget(self.chk_min_tray)
        lay.addWidget(self.chk_sounds)
        lay.addStretch(1)
        self.tabs.addTab(tab, tr("tab_opt_sounds"))

    # ── Tab 8: Browser Integration ───────────────────────────────────────────

    def _build_browser_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)

        self.chk_bridge = QCheckBox("Enable local browser integration HTTP bridge (127.0.0.1)")
        self.chk_bridge.setChecked(self.settings.bridge_enabled)
        lay.addWidget(self.chk_bridge)

        form = QFormLayout()
        self.bridge_port_spin = QSpinBox()
        self.bridge_port_spin.setRange(1024, 65535)
        self.bridge_port_spin.setValue(self.settings.bridge_port)
        status_txt = "Running" if self._bridge_running else "Stopped"
        form.addRow("Bridge Port:", self.bridge_port_spin)
        form.addRow("Status:", QLabel(f"<b>{status_txt}</b>"))
        lay.addLayout(form)

        guide = QLabel(
            "<b>How to install Chrome / Edge / Brave extension:</b><br>"
            "1. Open <code>chrome://extensions</code> (or <code>edge://extensions</code>).<br>"
            "2. Enable <b>Developer mode</b>.<br>"
            "3. Click <b>Load unpacked</b> and select the <code>browser_extension</code> folder."
        )
        guide.setWordWrap(True)
        lay.addWidget(guide)

        if self._extension_dir:
            ext_btn = QPushButton("Open Extension Folder")
            ext_btn.clicked.connect(lambda: open_folder_select_file(Path(self._extension_dir) / "manifest.json"))
            lay.addWidget(ext_btn, 0, Qt.AlignLeft)

        lay.addStretch(1)
        self.tabs.addTab(tab, tr("tab_opt_browser"))

    @staticmethod
    def _select_combo_data(combo: QComboBox, value: object) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _save_and_accept(self) -> None:
        s = self.settings
        s.monitor_clipboard = self.chk_clip.isChecked()
        s.start_with_windows = self.chk_autostart.isChecked()
        s.show_info_dialog = self.chk_info_dlg.isChecked()
        s.show_progress_dialog = self.chk_prog_dlg.isChecked()
        s.show_drop_target = self.chk_drop_target.isChecked()
        s.theme = str(self.theme_combo.currentData())
        s.language = str(self.lang_combo.currentData())
        s.toolbar_style = str(self.tb_style_combo.currentData())
        s.toolbar_show_labels = self.chk_tb_labels.isChecked()

        s.default_save_dir = self.default_save_edit.text().strip() or s.default_save_dir
        s.temp_dir = self.temp_dir_edit.text().strip() or s.temp_dir
        s.default_connections = int(self.conns_combo.currentData() or 8)
        s.dynamic_segmentation = self.chk_dyn_seg.isChecked()
        s.connect_timeout = self.conn_timeout_spin.value()
        s.read_timeout = self.read_timeout_spin.value()
        s.max_retries = self.retries_spin.value()
        s.user_agent = self.ua_edit.text().strip() or s.user_agent

        if self.rb_proxy_sys.isChecked():
            s.proxy_mode = "system"
        elif self.rb_proxy_manual.isChecked():
            s.proxy_mode = "manual"
        else:
            s.proxy_mode = "none"
        s.proxy_type = str(self.proxy_type_combo.currentData())
        s.proxy_host = self.proxy_host_edit.text().strip()
        s.proxy_port = self.proxy_port_spin.value()
        s.proxy_user = self.proxy_user_edit.text().strip()
        s.proxy_pass = self.proxy_pass_edit.text()

        s.show_complete_dialog = self.chk_complete_dlg.isChecked()
        s.minimize_to_tray = self.chk_min_tray.isChecked()
        s.play_sounds = self.chk_sounds.isChecked()
        s.bridge_enabled = self.chk_bridge.isChecked()
        s.bridge_port = self.bridge_port_spin.value()

        self.db.save_settings(s)

        for cat in self._categories:
            if cat.name in self.ext_edits:
                raw_exts = self.ext_edits[cat.name].text().replace(",", " ").split()
                cat.extensions = [e.lower().lstrip(".") for e in raw_exts if e.strip()]
            if cat.name in self.cat_dir_edits:
                cat.save_dir = self.cat_dir_edits[cat.name].text().strip() or cat.save_dir
            self.db.save_category(cat)

        if sys.platform == "win32" or sys.platform.startswith("linux"):
            launcher = os.environ.get("IDM_LAUNCHER_BIN", "").strip()
            if launcher and os.path.isfile(launcher) and os.access(launcher, os.X_OK):
                cmd = f'"{launcher}"'
            else:
                cmd = f'"{sys.executable}" -m idm'
            icon_p = str(Path(__file__).resolve().parent.parent.parent / "assets" / "idm.png")
            set_system_autostart(
                s.start_with_windows,
                cmd,
                icon_path=icon_p if os.path.isfile(icon_p) else "",
            )

        self.accept()
