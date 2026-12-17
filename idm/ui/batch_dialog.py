"""Batch Download dialog supporting wildcard patterns and clipboard URL lists."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from idm.core.batch import expand_batch_pattern
from idm.core.database import Database
from idm.core.utils import is_valid_http_url
from .i18n import tr
from .icons import get_icon


class BatchDownloadDialog(QDialog):
    """Expand wildcard URL patterns (`*`, `[01-20]`, `[a-z]`) or bulk URLs into downloads."""

    def __init__(
        self,
        db: Database,
        *,
        initial_pattern: str = "",
        preloaded_urls: list[str] | None = None,
        icon_style: str = "classic",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.start_immediately = False

        self.setWindowTitle(tr("dlg_batch_title"))
        self.setWindowIcon(get_icon("add_url", icon_style))
        self.setMinimumSize(620, 500)

        root = QVBoxLayout(self)

        # Pattern / Wildcard input
        form = QFormLayout()
        self.addr_edit = QLineEdit(initial_pattern or "https://example.com/images/img_*.jpg")
        form.addRow("Address (use * or [01-20] / [a-z]):", self.addr_edit)

        mode_row = QHBoxLayout()
        self.rb_nums = QRadioButton("Numbers")
        self.rb_letters = QRadioButton("Letters")
        self.rb_nums.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.rb_nums)
        grp.addButton(self.rb_letters)

        self.from_edit = QLineEdit("1")
        self.from_edit.setMaximumWidth(60)
        self.to_edit = QLineEdit("10")
        self.to_edit.setMaximumWidth(60)
        self.size_spin = QSpinBox()
        self.size_spin.setRange(1, 8)
        self.size_spin.setValue(2)
        self.step_spin = QSpinBox()
        self.step_spin.setRange(1, 100)
        self.step_spin.setValue(1)

        mode_row.addWidget(self.rb_nums)
        mode_row.addWidget(self.rb_letters)
        mode_row.addSpacing(10)
        mode_row.addWidget(QLabel("From:"))
        mode_row.addWidget(self.from_edit)
        mode_row.addWidget(QLabel("To:"))
        mode_row.addWidget(self.to_edit)
        mode_row.addWidget(QLabel("Wildcard size:"))
        mode_row.addWidget(self.size_spin)
        mode_row.addWidget(QLabel("Step:"))
        mode_row.addWidget(self.step_spin)
        mode_row.addStretch(1)
        form.addRow("Replace * with:", mode_row)

        opts_row = QHBoxLayout()
        self.queue_combo = QComboBox()
        for q in db.load_queues():
            self.queue_combo.addItem(q.name)
        self.save_dir_edit = QLineEdit(db.load_settings().default_save_dir)
        opts_row.addWidget(QLabel(tr("lbl_queue")))
        opts_row.addWidget(self.queue_combo)
        opts_row.addSpacing(10)
        opts_row.addWidget(QLabel("Save folder:"))
        opts_row.addWidget(self.save_dir_edit, 1)
        form.addRow("Target:", opts_row)
        root.addLayout(form)

        # Preview box
        prev_grp = QGroupBox("Preview Generated URLs")
        p_lay = QVBoxLayout(prev_grp)
        self.preview_list = QListWidget()
        p_lay.addWidget(self.preview_list, 1)
        sel_row = QHBoxLayout()
        self.count_lbl = QLabel("0 URLs")
        btn_all = QPushButton("Check All")
        btn_none = QPushButton("Uncheck All")
        sel_row.addWidget(self.count_lbl)
        sel_row.addStretch(1)
        sel_row.addWidget(btn_all)
        sel_row.addWidget(btn_none)
        p_lay.addLayout(sel_row)
        root.addWidget(prev_grp, 1)

        btn_row = QHBoxLayout()
        self.add_later_btn = QPushButton("Add to Queue")
        self.start_btn = QPushButton("Start All Now")
        self.start_btn.setDefault(True)
        self.cancel_btn = QPushButton(tr("btn_cancel"))
        btn_row.addWidget(self.add_later_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.start_btn)
        btn_row.addWidget(self.cancel_btn)
        root.addLayout(btn_row)

        btn_all.clicked.connect(lambda: self._check_all(True))
        btn_none.clicked.connect(lambda: self._check_all(False))
        self.add_later_btn.clicked.connect(self._on_add_later)
        self.start_btn.clicked.connect(self._on_start_all)
        self.cancel_btn.clicked.connect(self.reject)

        if preloaded_urls:
            self.addr_edit.setText("")
            self._populate_urls(preloaded_urls)
        else:
            self._update_preview()

        for sig in (
            self.addr_edit.textChanged,
            self.from_edit.textChanged,
            self.to_edit.textChanged,
        ):
            sig.connect(lambda _: self._update_preview())
        self.rb_nums.toggled.connect(lambda _: self._update_preview())
        self.size_spin.valueChanged.connect(lambda _: self._update_preview())
        self.step_spin.valueChanged.connect(lambda _: self._update_preview())

    def _update_preview(self) -> None:
        pat = self.addr_edit.text().strip()
        if not pat:
            return
        urls = expand_batch_pattern(
            pat,
            wildcard_type="letters" if self.rb_letters.isChecked() else "numbers",
            start=self.from_edit.text().strip() or "1",
            end=self.to_edit.text().strip() or "10",
            step=self.step_spin.value(),
            wildcard_size=self.size_spin.value(),
        )
        self._populate_urls([u for u in urls if is_valid_http_url(u)])

    def _populate_urls(self, urls: list[str]) -> None:
        self.preview_list.clear()
        for url in urls[:1000]:
            it = QListWidgetItem(url)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            self.preview_list.addItem(it)
        suffix = " (showing first 1000)" if len(urls) > 1000 else ""
        self.count_lbl.setText(f"{len(urls)} URL(s){suffix}")

    def _check_all(self, checked: bool) -> None:
        state = Qt.Checked if checked else Qt.Unchecked
        for i in range(self.preview_list.count()):
            self.preview_list.item(i).setCheckState(state)

    def selected_urls(self) -> list[str]:
        out: list[str] = []
        for i in range(self.preview_list.count()):
            it = self.preview_list.item(i)
            if it.checkState() == Qt.Checked:
                out.append(it.text())
        return out

    def _on_add_later(self) -> None:
        self.start_immediately = False
        self.accept()

    def _on_start_all(self) -> None:
        self.start_immediately = True
        self.accept()
