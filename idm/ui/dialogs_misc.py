"""Supporting IDM dialogs: Category, Refresh URL, Shutdown Countdown, Browser Extension, and About."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from idm.core.models import CategoryConfig
from idm.core.utils import is_valid_http_url, open_folder_select_file
from .i18n import tr
from .icons import get_icon


class CategoryDialog(QDialog):
    """Create a new custom download category with extension matching and save folder."""

    def __init__(
        self,
        default_save_dir: str,
        icon_style: str = "classic",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add Download Category")
        self.setWindowIcon(get_icon("folder", icon_style))
        self.setMinimumWidth(440)

        form = QFormLayout(self)
        self.name_edit = QLineEdit()
        self.ext_edit = QLineEdit()
        self.ext_edit.setPlaceholderText("e.g. dmg iso img")

        dir_row = QHBoxLayout()
        self.dir_edit = QLineEdit(default_save_dir)
        browse_btn = QPushButton(tr("btn_browse"))
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(browse_btn)

        form.addRow("Category Name:", self.name_edit)
        form.addRow("File Extensions:", self.ext_edit)
        form.addRow("Save Directory:", dir_row)

        btns = QHBoxLayout()
        btns.addStretch(1)
        ok_btn = QPushButton(tr("btn_ok"))
        ok_btn.setDefault(True)
        cancel_btn = QPushButton(tr("btn_cancel"))
        btns.addWidget(ok_btn)
        btns.addWidget(cancel_btn)
        form.addRow(btns)

        browse_btn.clicked.connect(self._browse)
        ok_btn.clicked.connect(self._accept)
        cancel_btn.clicked.connect(self.reject)

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Folder", self.dir_edit.text().strip())
        if chosen:
            self.dir_edit.setText(chosen)

    def _accept(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, tr("app_title"), "Please enter a category name.")
            return
        self.accept()

    def build_category(self) -> CategoryConfig:
        exts = [
            e.lower().lstrip(".").strip()
            for e in self.ext_edit.text().replace(",", " ").split()
            if e.strip()
        ]
        return CategoryConfig(
            name=self.name_edit.text().strip(),
            extensions=exts,
            save_dir=self.dir_edit.text().strip(),
            is_builtin=False,
        )


class RefreshAddressDialog(QDialog):
    """Prompt for a fresh URL when an expired download link needs to resume."""

    def __init__(
        self,
        filename: str,
        old_url: str,
        icon_style: str = "classic",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("act_refresh_url").rstrip("."))
        self.setWindowIcon(get_icon("add_url", icon_style))
        self.setMinimumWidth(500)

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"Enter a fresh download URL for <b>{filename}</b> to resume partial data:"))
        old_edit = QLineEdit(old_url)
        old_edit.setReadOnly(True)
        lay.addWidget(QLabel("Previous URL:"))
        lay.addWidget(old_edit)
        lay.addWidget(QLabel("New URL:"))
        self.new_url_edit = QLineEdit()
        self.new_url_edit.setPlaceholderText("https://...")
        lay.addWidget(self.new_url_edit)

        btns = QHBoxLayout()
        btns.addStretch(1)
        ok_btn = QPushButton(tr("btn_ok"))
        ok_btn.setDefault(True)
        cancel_btn = QPushButton(tr("btn_cancel"))
        btns.addWidget(ok_btn)
        btns.addWidget(cancel_btn)
        lay.addLayout(btns)

        ok_btn.clicked.connect(self._on_ok)
        cancel_btn.clicked.connect(self.reject)

    def _on_ok(self) -> None:
        if not is_valid_http_url(self.new_url_edit.text().strip()):
            QMessageBox.warning(self, tr("app_title"), "Please enter a valid HTTP or HTTPS URL.")
            return
        self.accept()


class ShutdownCountdownDialog(QDialog):
    """Safe 30-second cancelable countdown before performing system power action."""

    def __init__(self, action_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._remaining = 30
        self._action_name = action_name
        self.setWindowTitle("IDM Power Action")
        self.setMinimumWidth(380)

        lay = QVBoxLayout(self)
        self.msg_lbl = QLabel()
        self.msg_lbl.setWordWrap(True)
        lay.addWidget(self.msg_lbl)

        btns = QHBoxLayout()
        btns.addStretch(1)
        now_btn = QPushButton(f"{action_name.title()} Now")
        cancel_btn = QPushButton(tr("btn_cancel"))
        cancel_btn.setDefault(True)
        btns.addWidget(now_btn)
        btns.addWidget(cancel_btn)
        lay.addLayout(btns)

        now_btn.clicked.connect(self.accept)
        cancel_btn.clicked.connect(self.reject)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._update_text()

    def _update_text(self) -> None:
        self.msg_lbl.setText(
            f"All queued downloads are complete.\n"
            f"Computer will <b>{self._action_name}</b> in <b>{self._remaining}</b> second(s)."
        )

    def _tick(self) -> None:
        self._remaining -= 1
        if self._remaining <= 0:
            self._timer.stop()
            self.accept()
        else:
            self._update_text()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._timer.stop()
        super().closeEvent(event)


class BrowserExtDialog(QDialog):
    """Guide dialog for installing the Chrome/Edge/Brave Manifest V3 extension."""

    def __init__(
        self,
        extension_dir: str | Path,
        port: int,
        running: bool,
        icon_style: str = "classic",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Browser Integration Guide")
        self.setWindowIcon(get_icon("app_logo", icon_style))
        self.setMinimumWidth(520)

        lay = QVBoxLayout(self)
        status_str = f"Running on <code>http://127.0.0.1:{port}</code>" if running else "Stopped"
        text = QLabel(
            f"<h3>IDM Browser Extension (Chrome / Edge / Brave)</h3>"
            f"<p><b>Local Bridge Status:</b> {status_str}</p>"
            "<ol>"
            "<li>Open <code>chrome://extensions</code> or <code>edge://extensions</code> in your browser.</li>"
            "<li>Enable <b>Developer mode</b> in the top-right corner.</li>"
            "<li>Click <b>Load unpacked</b> and choose:<br>"
            f"<code>{Path(extension_dir)}</code></li>"
            "<li>If updating from an older version, click the <b>Reload</b> icon on the extension card.</li>"
            "<li>Visit any video site (YouTube, Facebook, TikTok, etc.) to see the floating "
            "<b>Download this video</b> bar, or click the extension icon to view captured streams. "
            "Hold <b>Alt</b> while clicking any link to let the browser handle the download.</li>"
            "</ol>"
        )
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(text)

        btns = QHBoxLayout()
        open_btn = QPushButton("Open Extension Folder")
        open_btn.clicked.connect(lambda: open_folder_select_file(Path(extension_dir) / "manifest.json"))
        close_btn = QPushButton(tr("btn_close"))
        close_btn.setDefault(True)
        close_btn.clicked.connect(self.accept)
        btns.addWidget(open_btn)
        btns.addStretch(1)
        btns.addWidget(close_btn)
        lay.addLayout(btns)


class AboutDialog(QDialog):
    """About IDM Copy dialog."""

    def __init__(self, icon_style: str = "classic", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("act_about").rstrip("."))
        self.setWindowIcon(get_icon("app_logo", icon_style))
        self.setMinimumWidth(440)

        lay = QVBoxLayout(self)
        header = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(get_icon("app_logo", icon_style).pixmap(64, 64))
        header.addWidget(logo)
        title = QLabel(
            "<h2>Internet Download Manager Copy</h2>"
            "<p>Version 1.0.0 — Python &amp; PySide6 Desktop Edition</p>"
        )
        header.addWidget(title, 1)
        lay.addLayout(header)

        desc = QLabel(
            "Features multi-threaded dynamic file segmentation (up to 32 connections), "
            "pause/resume persistence, scheduler queues, speed limiter, batch wildcards, "
            "site grabber, clipboard monitoring, SHA-256/MD5 verification, and browser extension integration."
        )
        desc.setWordWrap(True)
        lay.addWidget(desc)

        btns = QHBoxLayout()
        btns.addStretch(1)
        ok_btn = QPushButton(tr("btn_ok"))
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self.accept)
        btns.addWidget(ok_btn)
        lay.addLayout(btns)
