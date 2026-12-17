"""IDM Scheduler & Queue Management dialog."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from idm.core.database import Database
from idm.core.engine import DownloadManager
from idm.core.models import QueueConfig
from idm.core.scheduler import SchedulerManager
from idm.core.utils import format_size
from .i18n import tr
from .icons import get_icon

_DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


class SchedulerDialog(QDialog):
    """Authentic IDM Scheduler dialog for configuring queues, schedules, and queue file ordering."""

    def __init__(
        self,
        db: Database,
        manager: DownloadManager,
        scheduler: SchedulerManager,
        *,
        initial_queue: str = "Main Download Queue",
        icon_style: str = "classic",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.manager = manager
        self.scheduler = scheduler
        self._current_queue: QueueConfig | None = None

        self.setWindowTitle(tr("dlg_sched_title"))
        self.setWindowIcon(get_icon("scheduler", icon_style))
        self.setMinimumSize(700, 480)

        root = QVBoxLayout(self)
        body = QHBoxLayout()
        root.addLayout(body, 1)

        # Left pane: Queues list
        left = QVBoxLayout()
        left.addWidget(QLabel("<b>Queues:</b>"))
        self.queue_list = QListWidget()
        self.queue_list.setMaximumWidth(210)
        left.addWidget(self.queue_list, 1)

        q_btns = QHBoxLayout()
        self.new_q_btn = QPushButton("New queue")
        self.del_q_btn = QPushButton("Delete")
        q_btns.addWidget(self.new_q_btn)
        q_btns.addWidget(self.del_q_btn)
        left.addLayout(q_btns)
        body.addLayout(left)

        # Right pane: 2 tabs
        self.tabs = QTabWidget()
        body.addWidget(self.tabs, 1)

        self._build_schedule_tab()
        self._build_files_tab()

        # Bottom action buttons
        bottom = QHBoxLayout()
        self.start_now_btn = QPushButton(tr("act_start_queue"))
        self.stop_now_btn = QPushButton(tr("act_stop_queue"))
        self.apply_btn = QPushButton(tr("btn_apply"))
        self.close_btn = QPushButton(tr("btn_close"))
        self.close_btn.setDefault(True)
        bottom.addWidget(self.start_now_btn)
        bottom.addWidget(self.stop_now_btn)
        bottom.addStretch(1)
        bottom.addWidget(self.apply_btn)
        bottom.addWidget(self.close_btn)
        root.addLayout(bottom)

        self.queue_list.currentItemChanged.connect(self._on_queue_selected)
        self.new_q_btn.clicked.connect(self._on_new_queue)
        self.del_q_btn.clicked.connect(self._on_delete_queue)
        self.start_now_btn.clicked.connect(self._on_start_now)
        self.stop_now_btn.clicked.connect(self._on_stop_now)
        self.apply_btn.clicked.connect(self._save_current_queue)
        self.close_btn.clicked.connect(self._on_close)

        self._reload_queues(select_name=initial_queue)

    def _build_schedule_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)

        self.chk_start_launch = QCheckBox("Start download queue on IDM startup")
        self.chk_sched_enable = QCheckBox("Start queue at scheduled time:")
        lay.addWidget(self.chk_start_launch)
        lay.addWidget(self.chk_sched_enable)

        sched_grp = QGroupBox("Schedule Timing")
        s_lay = QVBoxLayout(sched_grp)

        time_row = QHBoxLayout()
        self.start_time_edit = QTimeEdit()
        self.start_time_edit.setDisplayFormat("HH:mm")
        self.rb_once = QRadioButton("Once")
        self.rb_daily = QRadioButton("Daily")
        self.rb_weekly = QRadioButton("Selected days:")
        self._mode_grp = QButtonGroup(self)
        for rb in (self.rb_once, self.rb_daily, self.rb_weekly):
            self._mode_grp.addButton(rb)
        time_row.addWidget(QLabel("Start at:"))
        time_row.addWidget(self.start_time_edit)
        time_row.addWidget(self.rb_once)
        time_row.addWidget(self.rb_daily)
        time_row.addWidget(self.rb_weekly)
        time_row.addStretch(1)
        s_lay.addLayout(time_row)

        days_row = QHBoxLayout()
        self.day_checks: list[QCheckBox] = []
        for idx, d_name in enumerate(_DAY_NAMES):
            chk = QCheckBox(d_name)
            self.day_checks.append(chk)
            days_row.addWidget(chk)
        days_row.addStretch(1)
        s_lay.addLayout(days_row)

        stop_row = QHBoxLayout()
        self.chk_stop_enable = QCheckBox("Stop downloading at:")
        self.stop_time_edit = QTimeEdit()
        self.stop_time_edit.setDisplayFormat("HH:mm")
        stop_row.addWidget(self.chk_stop_enable)
        stop_row.addWidget(self.stop_time_edit)
        stop_row.addStretch(1)
        s_lay.addLayout(stop_row)

        lay.addWidget(sched_grp)

        other_form = QFormLayout()
        self.retries_spin = QSpinBox()
        self.retries_spin.setRange(0, 50)
        self.post_combo = QComboBox()
        self.post_combo.addItem("Do nothing", "none")
        self.post_combo.addItem("Exit IDM", "exit_idm")
        self.post_combo.addItem("Shut down computer", "shutdown")
        self.post_combo.addItem("Put computer to Sleep", "sleep")
        self.post_combo.addItem("Hibernate computer", "hibernate")
        other_form.addRow("Retry each file on error:", self.retries_spin)
        other_form.addRow("When queue completes:", self.post_combo)
        lay.addLayout(other_form)
        lay.addStretch(1)

        self.rb_weekly.toggled.connect(
            lambda checked: [c.setEnabled(checked) for c in self.day_checks]
        )
        self.tabs.addTab(tab, tr("tab_sched_settings"))

    def _build_files_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)

        top = QHBoxLayout()
        top.addWidget(QLabel("Download simultaneously:"))
        self.max_conc_spin = QSpinBox()
        self.max_conc_spin.setRange(1, 16)
        top.addWidget(self.max_conc_spin)
        top.addWidget(QLabel("file(s)"))
        top.addStretch(1)
        lay.addLayout(top)

        self.files_table = QTableWidget(0, 3)
        self.files_table.setHorizontalHeaderLabels([tr("col_filename"), tr("col_size"), tr("col_status")])
        self.files_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.files_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.files_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.files_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.files_table.setEditTriggers(QTableWidget.NoEditTriggers)
        lay.addWidget(self.files_table, 1)

        f_btns = QHBoxLayout()
        self.move_up_btn = QPushButton("Move Up")
        self.move_dn_btn = QPushButton("Move Down")
        self.remove_btn = QPushButton("Remove from Queue")
        f_btns.addWidget(self.move_up_btn)
        f_btns.addWidget(self.move_dn_btn)
        f_btns.addWidget(self.remove_btn)
        f_btns.addStretch(1)
        lay.addLayout(f_btns)

        self.move_up_btn.clicked.connect(lambda: self._move_item(-1))
        self.move_dn_btn.clicked.connect(lambda: self._move_item(1))
        self.remove_btn.clicked.connect(self._remove_from_queue)
        self.tabs.addTab(tab, tr("tab_sched_files"))

    def _reload_queues(self, select_name: str = "") -> None:
        self.queue_list.clear()
        queues = self.db.load_queues()
        target_row = 0
        for idx, q in enumerate(queues):
            item = QListWidgetItem(q.name)
            item.setData(Qt.UserRole, q.name)
            self.queue_list.addItem(item)
            if q.name == select_name:
                target_row = idx
        if queues:
            self.queue_list.setCurrentRow(target_row)

    def _on_queue_selected(self, current: QListWidgetItem | None, _prev=None) -> None:
        if self._current_queue is not None:
            self._save_current_queue()
        if not current:
            return
        q_name = str(current.data(Qt.UserRole))
        q = self.db.get_queue(q_name)
        if not q:
            return
        self._current_queue = q
        self.del_q_btn.setEnabled(not q.is_builtin)

        self.chk_start_launch.setChecked(q.start_on_launch)
        self.chk_sched_enable.setChecked(q.schedule_enabled)
        self.start_time_edit.setTime(QTime.fromString(q.start_time, "HH:mm"))
        self.chk_stop_enable.setChecked(q.stop_time_enabled)
        self.stop_time_edit.setTime(QTime.fromString(q.stop_time, "HH:mm"))

        if q.schedule_mode == "once":
            self.rb_once.setChecked(True)
        elif q.schedule_mode == "weekly":
            self.rb_weekly.setChecked(True)
        else:
            self.rb_daily.setChecked(True)

        for idx, chk in enumerate(self.day_checks):
            chk.setChecked(bool(q.days_mask & (1 << idx)))
            chk.setEnabled(self.rb_weekly.isChecked())

        self.retries_spin.setValue(q.retries)
        self.max_conc_spin.setValue(q.max_concurrent)
        idx_p = self.post_combo.findData(q.post_action)
        if idx_p >= 0:
            self.post_combo.setCurrentIndex(idx_p)

        self._refresh_queue_files()
        self._refresh_running_buttons()

    def _refresh_running_buttons(self) -> None:
        if not self._current_queue:
            return
        running = self.scheduler.is_queue_running(self._current_queue.name)
        self.start_now_btn.setEnabled(not running)
        self.stop_now_btn.setEnabled(running)

    def _refresh_queue_files(self) -> None:
        if not self._current_queue:
            return
        items = [
            it
            for it in self.manager.get_all_snapshots()
            if it.queue_name == self._current_queue.name
        ]
        items.sort(key=lambda it: (it.queue_order, it.created_at))
        self.files_table.setRowCount(len(items))
        for r, it in enumerate(items):
            cell0 = QTableWidgetItem(it.filename)
            cell0.setData(Qt.UserRole, it.id)
            self.files_table.setItem(r, 0, cell0)
            self.files_table.setItem(r, 1, QTableWidgetItem(format_size(it.total_size)))
            self.files_table.setItem(r, 2, QTableWidgetItem(it.status.value))

    def _save_current_queue(self) -> None:
        q = self._current_queue
        if not q:
            return
        q.start_on_launch = self.chk_start_launch.isChecked()
        q.schedule_enabled = self.chk_sched_enable.isChecked()
        q.start_time = self.start_time_edit.time().toString("HH:mm")
        q.stop_time_enabled = self.chk_stop_enable.isChecked()
        q.stop_time = self.stop_time_edit.time().toString("HH:mm")
        if self.rb_once.isChecked():
            q.schedule_mode = "once"
        elif self.rb_weekly.isChecked():
            q.schedule_mode = "weekly"
        else:
            q.schedule_mode = "daily"
        mask = 0
        for idx, chk in enumerate(self.day_checks):
            if chk.isChecked():
                mask |= 1 << idx
        q.days_mask = mask
        q.retries = self.retries_spin.value()
        q.max_concurrent = self.max_conc_spin.value()
        q.post_action = str(self.post_combo.currentData())
        self.db.save_queue(q)

    def _on_new_queue(self) -> None:
        name, ok = QInputDialog.getText(self, "New Queue", "Enter new queue name:")
        if ok and name.strip():
            clean = name.strip()
            if self.db.get_queue(clean):
                QMessageBox.information(self, tr("app_title"), "Queue already exists.")
                return
            self.db.save_queue(QueueConfig(name=clean, is_builtin=False))
            self._reload_queues(select_name=clean)

    def _on_delete_queue(self) -> None:
        q = self._current_queue
        if not q or q.is_builtin:
            return
        self.scheduler.stop_queue(q.name)
        self.db.delete_queue(q.name)
        self._current_queue = None
        self._reload_queues(select_name="Main Download Queue")

    def _move_item(self, delta: int) -> None:
        row = self.files_table.currentRow()
        if row < 0:
            return
        new_row = row + delta
        if new_row < 0 or new_row >= self.files_table.rowCount():
            return
        id_a = str(self.files_table.item(row, 0).data(Qt.UserRole))
        id_b = str(self.files_table.item(new_row, 0).data(Qt.UserRole))
        with self.manager._lock:
            a = self.manager._items.get(id_a)
            b = self.manager._items.get(id_b)
            if a and b:
                a.queue_order, b.queue_order = b.queue_order, a.queue_order
                if a.queue_order == b.queue_order:
                    a.queue_order += delta
                self.db.save_download(a)
                self.db.save_download(b)
        self._refresh_queue_files()
        self.files_table.selectRow(new_row)

    def _remove_from_queue(self) -> None:
        row = self.files_table.currentRow()
        if row < 0 or not self._current_queue:
            return
        item_id = str(self.files_table.item(row, 0).data(Qt.UserRole))
        if self._current_queue.name != "Main Download Queue":
            self.manager.update_item_metadata(item_id, queue_name="Main Download Queue")
        self._refresh_queue_files()

    def _on_start_now(self) -> None:
        self._save_current_queue()
        if self._current_queue:
            self.scheduler.start_queue(self._current_queue.name)
            self._refresh_queue_files()
            self._refresh_running_buttons()

    def _on_stop_now(self) -> None:
        if self._current_queue:
            self.scheduler.stop_queue(self._current_queue.name)
            self._refresh_queue_files()
            self._refresh_running_buttons()

    def _on_close(self) -> None:
        self._save_current_queue()
        self.accept()
