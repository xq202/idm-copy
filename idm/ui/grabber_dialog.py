"""IDM Site Grabber dialog for crawling web pages and batch-downloading discovered assets."""

from __future__ import annotations

import json
import threading
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from idm.core.database import Database
from idm.core.grabber import GrabbedFile, SiteGrabber
from idm.core.models import GrabberProject
from idm.core.utils import is_valid_http_url
from .i18n import tr
from .icons import get_icon


class SiteGrabberDialog(QDialog):
    """Crawl a starting URL up to configured depth and select files to download."""

    crawl_progress = Signal(int, int, str)
    crawl_finished = Signal(list)

    def __init__(
        self,
        db: Database,
        *,
        initial_project: GrabberProject | None = None,
        icon_style: str = "classic",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self._cancel_event = threading.Event()
        self._discovered: list[GrabbedFile] = []

        self.setWindowTitle(tr("dlg_grabber_title"))
        self.setWindowIcon(get_icon("grabber", icon_style))
        self.setMinimumSize(720, 520)

        root = QVBoxLayout(self)

        cfg_form = QFormLayout()
        self.name_edit = QLineEdit(initial_project.name if initial_project else "Website Grabber Project")
        url_row = QHBoxLayout()
        self.url_edit = QLineEdit(initial_project.start_url if initial_project else "")
        self.url_edit.setPlaceholderText("https://example.com/")
        self.scan_btn = QPushButton("Explore / Scan")
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(self.scan_btn)

        opts_row = QHBoxLayout()
        self.depth_spin = QSpinBox()
        self.depth_spin.setRange(0, 3)
        self.depth_spin.setValue(1)
        self.same_domain_chk = QCheckBox("Explore within same domain only")
        self.same_domain_chk.setChecked(True)
        opts_row.addWidget(QLabel("Link depth:"))
        opts_row.addWidget(self.depth_spin)
        opts_row.addSpacing(12)
        opts_row.addWidget(self.same_domain_chk)
        opts_row.addStretch(1)

        cfg_form.addRow("Project Name:", self.name_edit)
        cfg_form.addRow("Start Page URL:", url_row)
        cfg_form.addRow("Crawl Options:", opts_row)
        root.addLayout(cfg_form)

        # File filters
        flt_grp = QGroupBox("File Types to Grab")
        flt_lay = QHBoxLayout(flt_grp)
        self.type_checks: dict[str, QCheckBox] = {}
        for g in ("Images", "Videos", "Audio", "Documents", "Archives", "Programs"):
            chk = QCheckBox(g)
            chk.setChecked(g in ("Images", "Videos", "Documents", "Archives"))
            self.type_checks[g] = chk
            flt_lay.addWidget(chk)
        self.custom_ext_edit = QLineEdit()
        self.custom_ext_edit.setPlaceholderText("Extra ext: e.g. iso dmg")
        flt_lay.addWidget(self.custom_ext_edit, 1)
        root.addWidget(flt_grp)

        self.status_lbl = QLabel("Ready to scan.")
        root.addWidget(self.status_lbl)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["File Name", "Type", "Category", "URL"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        root.addWidget(self.table, 1)

        bot = QHBoxLayout()
        sel_all = QPushButton("Check All")
        sel_none = QPushButton("Uncheck All")
        self.download_btn = QPushButton("Save Project && Download Checked")
        self.download_btn.setEnabled(False)
        self.close_btn = QPushButton(tr("btn_close"))
        bot.addWidget(sel_all)
        bot.addWidget(sel_none)
        bot.addStretch(1)
        bot.addWidget(self.download_btn)
        bot.addWidget(self.close_btn)
        root.addLayout(bot)

        self.scan_btn.clicked.connect(self._toggle_scan)
        sel_all.clicked.connect(lambda: self._check_all(True))
        sel_none.clicked.connect(lambda: self._check_all(False))
        self.download_btn.clicked.connect(self._on_download_selected)
        self.close_btn.clicked.connect(self.reject)
        self.crawl_progress.connect(self._on_progress)
        self.crawl_finished.connect(self._on_finished)

        if initial_project and initial_project.files:
            loaded = [
                GrabbedFile(
                    url=f.get("url", ""),
                    filename=f.get("filename", ""),
                    file_type=f.get("file_type", ""),
                    category=f.get("category", "General"),
                    source_page=f.get("source_page", ""),
                )
                for f in initial_project.files
            ]
            self._populate_results(loaded)

    def _toggle_scan(self) -> None:
        if self.scan_btn.text() == "Stop":
            self._cancel_event.set()
            self.scan_btn.setEnabled(False)
            return

        url = self.url_edit.text().strip()
        if not is_valid_http_url(url):
            QMessageBox.warning(self, tr("app_title"), "Please enter a valid HTTP or HTTPS start URL.")
            return

        if self.name_edit.text().strip() == "Website Grabber Project":
            host = urlsplit(url).hostname or "Project"
            self.name_edit.setText(f"Grab - {host}")

        self._cancel_event.clear()
        self.table.setRowCount(0)
        self.download_btn.setEnabled(False)
        self.scan_btn.setText("Stop")
        self.status_lbl.setText("Crawling website...")

        groups = {k for k, chk in self.type_checks.items() if chk.isChecked()}
        custom = {e.strip().lstrip(".") for e in self.custom_ext_edit.text().replace(",", " ").split() if e.strip()}
        depth = self.depth_spin.value()
        same_dom = self.same_domain_chk.isChecked()
        settings = self.db.load_settings()

        def worker() -> None:
            grabber = SiteGrabber(settings)
            results = grabber.crawl(
                url,
                max_depth=depth,
                same_domain_only=same_dom,
                include_groups=groups,
                custom_extensions=custom,
                progress_cb=lambda pages, files, cur: self.crawl_progress.emit(pages, files, cur),
                cancel_event=self._cancel_event,
            )
            self.crawl_finished.emit(results)

        threading.Thread(target=worker, daemon=True).start()

    def _on_progress(self, pages: int, files: int, cur_url: str) -> None:
        self.status_lbl.setText(f"Pages scanned: {pages} | Files found: {files} | {cur_url}")

    def _on_finished(self, results: list) -> None:
        self.scan_btn.setText("Explore / Scan")
        self.scan_btn.setEnabled(True)
        self._populate_results(results)
        self.status_lbl.setText(f"Scan complete: {len(results)} file(s) found.")

    def _populate_results(self, results: list[GrabbedFile]) -> None:
        self._discovered = results
        self.table.setRowCount(len(results))
        for r, gf in enumerate(results):
            c0 = QTableWidgetItem(gf.filename)
            c0.setFlags(c0.flags() | Qt.ItemIsUserCheckable)
            c0.setCheckState(Qt.Checked)
            self.table.setItem(r, 0, c0)
            self.table.setItem(r, 1, QTableWidgetItem(gf.file_type))
            self.table.setItem(r, 2, QTableWidgetItem(gf.category))
            self.table.setItem(r, 3, QTableWidgetItem(gf.url))
        self.download_btn.setEnabled(len(results) > 0)

    def _check_all(self, checked: bool) -> None:
        state = Qt.Checked if checked else Qt.Unchecked
        for r in range(self.table.rowCount()):
            self.table.item(r, 0).setCheckState(state)

    def selected_files(self) -> list[GrabbedFile]:
        chosen: list[GrabbedFile] = []
        for r in range(self.table.rowCount()):
            if self.table.item(r, 0).checkState() == Qt.Checked:
                chosen.append(self._discovered[r])
        return chosen

    def _on_download_selected(self) -> None:
        project = GrabberProject(
            name=self.name_edit.text().strip() or "Grabber Project",
            start_url=self.url_edit.text().strip(),
            files_json=json.dumps([
                {
                    "url": gf.url,
                    "filename": gf.filename,
                    "file_type": gf.file_type,
                    "category": gf.category,
                    "source_page": gf.source_page,
                }
                for gf in self._discovered
            ]),
        )
        self.db.save_grabber_project(project)
        self.accept()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._cancel_event.set()
        super().closeEvent(event)
