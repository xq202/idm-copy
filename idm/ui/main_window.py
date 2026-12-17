"""Main Internet Download Manager (IDM) window assembling menus, toolbar, tree, table, tray, and dialogs."""

from __future__ import annotations

import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QDragEnterEvent, QDropEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHeaderView,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QSplitter,
    QStatusBar,
    QSystemTrayIcon,
    QTableView,
    QToolBar,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from idm.core.batch import export_ef2, export_txt, import_ef2, import_txt
from idm.core.bridge import LocalBridgeServer
from idm.core.database import Database
from idm.core.engine import DownloadManager
from idm.core.media import resolve_media
from idm.core.models import ACTIVE_STATUSES, DownloadItem, DownloadStatus, QueueConfig
from idm.core.scheduler import SchedulerManager
from idm.core.utils import (
    execute_power_action,
    extract_urls_from_text,
    format_speed,
    is_valid_http_url,
    open_file_in_os,
    open_folder_select_file,
    open_with_dialog,
    play_system_sound,
)
from .add_dialog import DownloadFileInfoDialog, EnterNewAddressDialog
from .batch_dialog import BatchDownloadDialog
from .complete_dialog import DownloadCompleteDialog
from .dialogs_misc import (
    AboutDialog,
    BrowserExtDialog,
    CategoryDialog,
    RefreshAddressDialog,
    ShutdownCountdownDialog,
)
from .drop_target import DropTargetWidget
from .grabber_dialog import SiteGrabberDialog
from .i18n import set_language, tr
from .icons import get_icon
from .options_dialog import OptionsDialog
from .progress_dialog import DownloadProgressDialog
from .properties_dialog import FilePropertiesDialog
from .scheduler_dialog import SchedulerDialog
from .speed_limiter_dialog import SpeedLimiterDialog
from .table_model import (
    COL_CATEGORY,
    COL_DESC,
    COL_ETA,
    COL_FILENAME,
    COL_LAST_TRY,
    COL_QUEUE,
    COL_RATE,
    COL_SAVE_PATH,
    COL_SIZE,
    COL_STATUS,
    COL_URL,
    COLUMN_KEYS,
    DownloadFilterProxyModel,
    DownloadTableModel,
)
from .themes import apply_theme
from .widgets import InlineStatusDelegate, SpeedSparkline

_DEFAULT_HIDDEN_COLS = {COL_URL, COL_CATEGORY, COL_SAVE_PATH}


class _QtEventBridge(QObject):
    """Thread-safe signal bridge translating core callbacks to Qt main-thread signals."""

    download_added = Signal(object)
    download_removed = Signal(str)
    download_status_changed = Signal(object)
    download_completed = Signal(object)
    download_error = Signal(object)
    bridge_add = Signal(dict)
    bridge_batch = Signal(dict)
    queue_state_changed = Signal()
    post_action = Signal(str, str)


class MainWindow(QMainWindow):
    """Full-featured authentic Internet Download Manager main desktop window."""

    def __init__(
        self,
        db: Database,
        manager: DownloadManager,
        scheduler: SchedulerManager,
        bridge: LocalBridgeServer,
        extension_dir: Path,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.manager = manager
        self.scheduler = scheduler
        self.bridge = bridge
        self.extension_dir = extension_dir

        self._force_quit = False
        self._suppress_clipboard = False
        self._last_clipboard_url = ""
        self._progress_dialogs: dict[str, DownloadProgressDialog] = {}
        self._demo_server: ThreadingHTTPServer | None = None
        self._demo_item_id: str = ""
        self._current_tree_filter = "all"
        self._last_ui_revision: int = -1
        self._last_spark_zero: bool = True
        self._sb_cache: dict[str, str] = {}
        self._act_tray_show: QAction | None = None
        self._act_tray_exit: QAction | None = None

        settings = self.manager.settings
        set_language(settings.language)
        self._icon_style = "modern" if settings.toolbar_style.startswith("modern") else "classic"

        self.setWindowTitle(tr("app_title"))
        self.setWindowIcon(get_icon("app_logo", self._icon_style))
        self.setAcceptDrops(True)
        self.resize(1160, 660)

        self._events = _QtEventBridge(self)
        self._bind_core_events()

        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_central()
        self._build_statusbar()
        self._build_tray()

        self.drop_target = DropTargetWidget(icon_style=self._icon_style)
        self.drop_target.urls_dropped.connect(self._handle_dropped_urls)
        self.drop_target.show_main_requested.connect(self.bring_to_front)
        self.drop_target.hide_requested.connect(lambda: self._toggle_drop_target(False))
        if settings.show_drop_target:
            self.drop_target.show()

        self._restore_ui_state()
        self._apply_visual_settings()
        self._refresh_table()
        self._refresh_tree_counts()
        self._update_action_states()

        # Clipboard monitoring
        clip = QApplication.clipboard()
        if clip is not None:
            clip.dataChanged.connect(self._on_clipboard_changed)

        # 250ms UI progress refresh timer & 1s scheduler timer
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(250)
        self._ui_timer.timeout.connect(self._on_ui_tick)
        self._ui_timer.start()

        self._sched_timer = QTimer(self)
        self._sched_timer.setInterval(1000)
        self._sched_timer.timeout.connect(self.scheduler.tick)
        self._sched_timer.start()

    # ── Core Event Wiring ────────────────────────────────────────────────────

    def _bind_core_events(self) -> None:
        self.manager.subscribe("added", self._events.download_added.emit)
        self.manager.subscribe("removed", self._events.download_removed.emit)
        self.manager.subscribe("status_changed", self._events.download_status_changed.emit)
        self.manager.subscribe("completed", self._events.download_completed.emit)
        self.manager.subscribe("error", self._events.download_error.emit)

        self.bridge.on_add = self._events.bridge_add.emit
        self.bridge.on_batch = self._events.bridge_batch.emit
        self.bridge.on_resolve_media = self._resolve_media_for_bridge
        self.scheduler.on_queue_state_changed = self._events.queue_state_changed.emit
        self.scheduler.on_post_action = self._events.post_action.emit

        self._events.download_added.connect(self._on_download_added)
        self._events.download_removed.connect(self._on_download_removed)
        self._events.download_status_changed.connect(self._on_download_status_changed)
        self._events.download_completed.connect(self._on_download_completed)
        self._events.download_error.connect(self._on_download_error)
        self._events.bridge_add.connect(self._on_bridge_add)
        self._events.bridge_batch.connect(self._on_bridge_batch)
        self._events.queue_state_changed.connect(self._on_queue_state_changed)
        self._events.post_action.connect(self._on_post_action)

    # ── Actions, Menus, Toolbar ──────────────────────────────────────────────

    def _build_actions(self) -> None:
        s = self._icon_style
        self.act_add_url = QAction(get_icon("add_url", s), tr("act_add_url"), self)
        self.act_add_url.setShortcut(QKeySequence("Ctrl+N"))
        self.act_add_url.triggered.connect(lambda: self.prompt_add_url())

        self.act_add_batch = QAction(tr("act_add_batch"), self)
        self.act_add_batch.triggered.connect(self.open_batch_dialog)

        self.act_add_batch_clip = QAction(tr("act_add_batch_clip"), self)
        self.act_add_batch_clip.triggered.connect(self.open_batch_from_clipboard)

        self.act_grabber = QAction(get_icon("grabber", s), tr("act_run_grabber"), self)
        self.act_grabber.triggered.connect(lambda: self.open_grabber_dialog())

        self.act_import = QAction(tr("act_import_file"), self)
        self.act_import.triggered.connect(self.import_from_file)

        self.act_export_ef2 = QAction(tr("act_export_ef2"), self)
        self.act_export_ef2.triggered.connect(lambda: self.export_downloads("ef2"))

        self.act_export_txt = QAction(tr("act_export_txt"), self)
        self.act_export_txt.triggered.connect(lambda: self.export_downloads("txt"))

        self.act_exit = QAction(tr("act_exit"), self)
        self.act_exit.setShortcut(QKeySequence("Ctrl+Q"))
        self.act_exit.triggered.connect(self.quit_application)

        self.act_resume = QAction(get_icon("resume", s), tr("act_resume"), self)
        self.act_resume.setShortcut(QKeySequence("Ctrl+R"))
        self.act_resume.triggered.connect(self.resume_selected)

        self.act_stop = QAction(get_icon("stop", s), tr("act_stop"), self)
        self.act_stop.setShortcut(QKeySequence("Ctrl+P"))
        self.act_stop.triggered.connect(self.pause_selected)

        self.act_stop_all = QAction(get_icon("stop_all", s), tr("act_stop_all"), self)
        self.act_stop_all.triggered.connect(lambda: self.manager.stop_all(wait=False))

        self.act_delete = QAction(get_icon("delete", s), tr("act_delete"), self)
        self.act_delete.setShortcut(QKeySequence(Qt.Key_Delete))
        self.act_delete.triggered.connect(self.delete_selected)

        self.act_delete_complete = QAction(get_icon("delete_complete", s), tr("act_delete_complete"), self)
        self.act_delete_complete.triggered.connect(self.delete_completed_items)

        self.act_redownload = QAction(tr("act_redownload"), self)
        self.act_redownload.triggered.connect(self.redownload_selected)

        self.act_refresh_url = QAction(tr("act_refresh_url"), self)
        self.act_refresh_url.triggered.connect(self.refresh_selected_url)

        self.act_open_file = QAction(tr("act_open_file"), self)
        self.act_open_file.triggered.connect(self.open_selected_file)

        self.act_open_with = QAction(tr("act_open_with"), self)
        self.act_open_with.triggered.connect(self.open_selected_with)

        self.act_open_folder = QAction(get_icon("folder", s), tr("act_open_folder"), self)
        self.act_open_folder.triggered.connect(self.open_selected_folder)

        self.act_properties = QAction(tr("act_properties"), self)
        self.act_properties.setShortcut(QKeySequence("Alt+Return"))
        self.act_properties.triggered.connect(self.show_selected_properties)

        self.act_show_progress = QAction(tr("act_show_progress"), self)
        self.act_show_progress.triggered.connect(self.show_selected_progress)

        self.act_copy_url = QAction(tr("act_copy_url"), self)
        self.act_copy_url.setShortcut(QKeySequence("Ctrl+C"))
        self.act_copy_url.triggered.connect(self.copy_selected_urls)

        self.act_select_all = QAction(tr("act_select_all"), self)
        self.act_select_all.setShortcut(QKeySequence("Ctrl+A"))
        self.act_select_all.triggered.connect(lambda: self.table.selectAll())

        self.act_options = QAction(get_icon("options", s), tr("act_options"), self)
        self.act_options.setShortcut(QKeySequence("Ctrl+O"))
        self.act_options.triggered.connect(self.open_options)

        self.act_scheduler = QAction(get_icon("scheduler", s), tr("act_scheduler"), self)
        self.act_scheduler.triggered.connect(lambda: self.open_scheduler())

        self.act_start_queue = QAction(get_icon("start_queue", s), tr("act_start_queue"), self)
        self.act_start_queue.triggered.connect(lambda: self.scheduler.start_queue("Main Download Queue"))

        self.act_stop_queue = QAction(get_icon("stop_queue", s), tr("act_stop_queue"), self)
        self.act_stop_queue.triggered.connect(lambda: self.scheduler.stop_queue("Main Download Queue"))

        self.act_speed_limiter = QAction(get_icon("speed_limiter", s), tr("act_speed_limiter"), self)
        self.act_speed_limiter.triggered.connect(self.open_speed_limiter)

        self.act_clip_monitor = QAction(tr("act_clipboard_monitor"), self, checkable=True)
        self.act_clip_monitor.setChecked(self.manager.settings.monitor_clipboard)
        self.act_clip_monitor.toggled.connect(self._toggle_clipboard_monitor)

        self.act_drop_target = QAction(tr("act_drop_target"), self, checkable=True)
        self.act_drop_target.setChecked(self.manager.settings.show_drop_target)
        self.act_drop_target.toggled.connect(self._toggle_drop_target)

        self.act_show_cats = QAction(tr("act_show_categories"), self, checkable=True)
        self.act_show_cats.setChecked(True)
        self.act_show_cats.toggled.connect(lambda vis: self.tree.setVisible(vis))

        self.act_tb_labels = QAction(tr("act_show_labels"), self, checkable=True)
        self.act_tb_labels.setChecked(self.manager.settings.toolbar_show_labels)
        self.act_tb_labels.toggled.connect(self._set_toolbar_labels)

        self.act_demo = QAction(tr("act_demo_download"), self)
        self.act_demo.triggered.connect(self.run_local_demo_download)

        self.act_browser_ext = QAction(tr("act_browser_ext"), self)
        self.act_browser_ext.triggered.connect(self.show_browser_ext_guide)

        self.act_about = QAction(tr("act_about"), self)
        self.act_about.triggered.connect(lambda: AboutDialog(self._icon_style, self).exec())

    def _build_menus(self) -> None:
        mb = self.menuBar()
        mb.clear()

        # Tasks
        m_tasks = mb.addMenu(tr("menu_tasks"))
        m_tasks.addAction(self.act_add_url)
        m_tasks.addAction(self.act_add_batch)
        m_tasks.addAction(self.act_add_batch_clip)
        m_tasks.addAction(self.act_grabber)
        m_tasks.addSeparator()
        m_tasks.addAction(self.act_import)
        m_tasks.addAction(self.act_export_ef2)
        m_tasks.addAction(self.act_export_txt)
        m_tasks.addSeparator()
        m_tasks.addAction(self.act_exit)

        # File
        m_file = mb.addMenu(tr("menu_file"))
        m_file.addAction(self.act_open_file)
        m_file.addAction(self.act_open_with)
        m_file.addAction(self.act_open_folder)
        m_file.addSeparator()
        m_file.addAction(self.act_redownload)
        m_file.addAction(self.act_refresh_url)
        m_file.addAction(self.act_delete)
        m_file.addSeparator()
        m_file.addAction(self.act_select_all)
        m_file.addAction(self.act_properties)

        # Downloads
        m_dl = mb.addMenu(tr("menu_downloads"))
        m_dl.addAction(self.act_resume)
        m_dl.addAction(self.act_stop)
        m_dl.addAction(self.act_stop_all)
        m_dl.addAction(self.act_delete_complete)
        m_dl.addSeparator()
        m_dl.addAction(self.act_scheduler)
        self.m_start_q = m_dl.addMenu(tr("act_start_queue"))
        self.m_stop_q = m_dl.addMenu(tr("act_stop_queue"))
        m_dl.addSeparator()
        m_dl.addAction(self.act_speed_limiter)
        m_dl.addAction(self.act_options)

        # View
        m_view = mb.addMenu(tr("menu_view"))
        m_tb = m_view.addMenu(tr("menu_toolbar"))
        tb_grp = QActionGroup(self)
        for key, code in (
            ("act_tb_classic_large", "classic_large"),
            ("act_tb_classic_small", "classic_small"),
            ("act_tb_modern_large", "modern_large"),
            ("act_tb_modern_small", "modern_small"),
        ):
            a = QAction(tr(key), self, checkable=True)
            a.setChecked(self.manager.settings.toolbar_style == code)
            a.triggered.connect(lambda _=False, c=code: self._set_toolbar_style(c))
            tb_grp.addAction(a)
            m_tb.addAction(a)
        m_tb.addSeparator()
        m_tb.addAction(self.act_tb_labels)

        m_view.addAction(self.act_show_cats)
        m_view.addAction(self.act_drop_target)
        m_view.addAction(self.act_clip_monitor)

        self.m_columns = m_view.addMenu(tr("menu_columns"))
        m_sort = m_view.addMenu(tr("menu_sort_by"))
        for col_idx, key in enumerate(COLUMN_KEYS[:8]):
            a = QAction(tr(key), self)
            a.triggered.connect(lambda _=False, c=col_idx: self.table.sortByColumn(c, Qt.AscendingOrder))
            m_sort.addAction(a)

        m_view.addSeparator()
        m_theme = m_view.addMenu(tr("menu_theme"))
        theme_grp = QActionGroup(self)
        for key, code in (("act_theme_classic", "classic"), ("act_theme_light", "light"), ("act_theme_dark", "dark")):
            a = QAction(tr(key), self, checkable=True)
            a.setChecked(self.manager.settings.theme == code)
            a.triggered.connect(lambda _=False, c=code: self._set_theme(c))
            theme_grp.addAction(a)
            m_theme.addAction(a)

        m_lang = m_view.addMenu(tr("menu_language"))
        lang_grp = QActionGroup(self)
        for key, code in (("act_lang_en", "en"), ("act_lang_vi", "vi")):
            a = QAction(tr(key), self, checkable=True)
            a.setChecked(self.manager.settings.language == code)
            a.triggered.connect(lambda _=False, c=code: self._set_language(c))
            lang_grp.addAction(a)
            m_lang.addAction(a)

        # Help
        m_help = mb.addMenu(tr("menu_help"))
        m_help.addAction(self.act_demo)
        m_help.addAction(self.act_browser_ext)
        m_help.addSeparator()
        m_help.addAction(self.act_about)

        self._rebuild_queue_menus()

    def _rebuild_queue_menus(self) -> None:
        self.m_start_q.clear()
        self.m_stop_q.clear()
        for q in self.db.load_queues():
            a_start = QAction(q.name, self)
            a_start.triggered.connect(lambda _=False, n=q.name: self.scheduler.start_queue(n))
            self.m_start_q.addAction(a_start)

            a_stop = QAction(q.name, self)
            a_stop.triggered.connect(lambda _=False, n=q.name: self.scheduler.stop_queue(n))
            self.m_stop_q.addAction(a_stop)

    def _build_toolbar(self) -> None:
        self.toolbar = QToolBar("IDM Main Toolbar", self)
        self.toolbar.setObjectName("IDMToolbar")
        self.toolbar.setMovable(False)
        self.addToolBar(Qt.TopToolBarArea, self.toolbar)

        for act in (
            self.act_add_url,
            self.act_resume,
            self.act_stop,
            self.act_stop_all,
            self.act_delete,
            self.act_delete_complete,
        ):
            self.toolbar.addAction(act)

        self.toolbar.addSeparator()
        for act in (
            self.act_options,
            self.act_scheduler,
            self.act_start_queue,
            self.act_stop_queue,
        ):
            self.toolbar.addAction(act)

        self.toolbar.addSeparator()
        self.toolbar.addAction(self.act_grabber)

        spacer = QWidget()
        spacer.setMinimumWidth(8)
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.toolbar.addWidget(spacer)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(tr("search_placeholder"))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(140)
        self.search_edit.setMaximumWidth(200)
        self.search_edit.textChanged.connect(self._on_search_changed)
        self.toolbar.addWidget(self.search_edit)

    def _build_central(self) -> None:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(0, 0, 0, 0)

        self.splitter = QSplitter(Qt.Horizontal)
        lay.addWidget(self.splitter)

        # Left Category / Queue tree
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumWidth(185)
        self.tree.setMaximumWidth(340)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        self.tree.currentItemChanged.connect(self._on_tree_selection_changed)
        self.tree.itemDoubleClicked.connect(self._on_tree_double_clicked)
        self.splitter.addWidget(self.tree)

        # Right Download table
        self.table_model = DownloadTableModel(self)
        self.proxy_model = DownloadFilterProxyModel(self)
        self.proxy_model.setSourceModel(self.table_model)

        self.table = QTableView()
        self.table.setModel(self.proxy_model)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.setShowGrid(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        self.table.doubleClicked.connect(self._on_table_double_clicked)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._update_action_states())

        self.status_delegate = InlineStatusDelegate(self.table)
        self.table.setItemDelegateForColumn(COL_STATUS, self.status_delegate)

        hdr = self.table.horizontalHeader()
        hdr.setStretchLastSection(True)
        hdr.setSectionsMovable(True)
        hdr.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        # Default IDM column widths & hidden optional columns
        default_widths = {
            COL_FILENAME: 220,
            COL_QUEUE: 32,
            COL_SIZE: 82,
            COL_STATUS: 132,
            COL_ETA: 86,
            COL_RATE: 96,
            COL_LAST_TRY: 138,
            COL_DESC: 120,
            COL_URL: 220,
            COL_CATEGORY: 95,
            COL_SAVE_PATH: 220,
        }
        for col, w in default_widths.items():
            self.table.setColumnWidth(col, w)
        for col in _DEFAULT_HIDDEN_COLS:
            self.table.setColumnHidden(col, True)

        self._populate_columns_menu()
        self.splitter.addWidget(self.table)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([235, 925])

        self.setCentralWidget(container)
        self._rebuild_tree()

    def _populate_columns_menu(self) -> None:
        self.m_columns.clear()
        for idx, key in enumerate(COLUMN_KEYS):
            a = QAction(tr(key), self, checkable=True)
            a.setChecked(not self.table.isColumnHidden(idx))
            a.toggled.connect(lambda vis, c=idx: self.table.setColumnHidden(c, not vis))
            self.m_columns.addAction(a)

    def _build_statusbar(self) -> None:
        sb = QStatusBar(self)
        self.setStatusBar(sb)

        self.sb_summary_lbl = QToolButton()
        self.sb_summary_lbl.setAutoRaise(True)
        self.sb_summary_lbl.setEnabled(False)
        sb.addWidget(self.sb_summary_lbl, 1)

        self.sparkline = SpeedSparkline(self)
        sb.addPermanentWidget(self.sparkline)

        self.sb_limiter_btn = QToolButton()
        self.sb_limiter_btn.setAutoRaise(True)
        self.sb_limiter_btn.clicked.connect(self.open_speed_limiter)
        sb.addPermanentWidget(self.sb_limiter_btn)

        self.sb_clip_btn = QToolButton()
        self.sb_clip_btn.setAutoRaise(True)
        self.sb_clip_btn.clicked.connect(lambda: self.act_clip_monitor.toggle())
        sb.addPermanentWidget(self.sb_clip_btn)

        self.sb_bridge_btn = QToolButton()
        self.sb_bridge_btn.setAutoRaise(True)
        self.sb_bridge_btn.clicked.connect(self.show_browser_ext_guide)
        sb.addPermanentWidget(self.sb_bridge_btn)

    def _build_tray(self) -> None:
        self.tray_icon: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(get_icon("app_logo", self._icon_style), self)
        tray.setToolTip(tr("app_title"))
        menu = QMenu(self)
        self._act_tray_show = menu.addAction(tr("tray_show"), self.bring_to_front)
        menu.addAction(self.act_add_url)
        menu.addAction(self.act_drop_target)
        menu.addAction(self.act_clip_monitor)
        menu.addSeparator()
        menu.addAction(self.act_stop_all)
        menu.addSeparator()
        self._act_tray_exit = menu.addAction(tr("tray_exit"), self.quit_application)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self.tray_icon = tray

    # ── Tree Population ──────────────────────────────────────────────────────

    def _cat_icon_name(self, name: str) -> str:
        low = name.lower()
        if low in ("compressed", "documents", "music", "programs", "video"):
            return low
        return "folder"

    def _rebuild_tree(self) -> None:
        selected_key = self._current_tree_filter
        self.tree.blockSignals(True)
        self.tree.clear()

        s = self._icon_style
        cats = self.db.load_categories()

        root_all = QTreeWidgetItem([tr("tree_all")])
        root_all.setIcon(0, get_icon("all_downloads", s))
        root_all.setData(0, Qt.UserRole, "all")
        self.tree.addTopLevelItem(root_all)
        for cat in cats:
            child = QTreeWidgetItem([cat.name])
            child.setIcon(0, get_icon(self._cat_icon_name(cat.name), s))
            child.setData(0, Qt.UserRole, f"category:{cat.name}")
            root_all.addChild(child)
        root_all.setExpanded(True)

        root_unfin = QTreeWidgetItem([tr("tree_unfinished")])
        root_unfin.setIcon(0, get_icon("unfinished", s))
        root_unfin.setData(0, Qt.UserRole, "unfinished")
        self.tree.addTopLevelItem(root_unfin)
        for cat in cats:
            child = QTreeWidgetItem([cat.name])
            child.setIcon(0, get_icon(self._cat_icon_name(cat.name), s))
            child.setData(0, Qt.UserRole, f"unfinished_category:{cat.name}")
            root_unfin.addChild(child)

        root_fin = QTreeWidgetItem([tr("tree_finished")])
        root_fin.setIcon(0, get_icon("finished", s))
        root_fin.setData(0, Qt.UserRole, "finished")
        self.tree.addTopLevelItem(root_fin)
        for cat in cats:
            child = QTreeWidgetItem([cat.name])
            child.setIcon(0, get_icon(self._cat_icon_name(cat.name), s))
            child.setData(0, Qt.UserRole, f"finished_category:{cat.name}")
            root_fin.addChild(child)

        root_grab = QTreeWidgetItem([tr("tree_grabber")])
        root_grab.setIcon(0, get_icon("grabber_proj", s))
        root_grab.setData(0, Qt.UserRole, "grabber")
        self.tree.addTopLevelItem(root_grab)
        for proj in self.db.load_grabber_projects():
            child = QTreeWidgetItem([proj.name])
            child.setIcon(0, get_icon("grabber_proj", s))
            child.setData(0, Qt.UserRole, f"grabber_project:{proj.id}")
            root_grab.addChild(child)

        root_queues = QTreeWidgetItem([tr("tree_queues")])
        root_queues.setIcon(0, get_icon("queues", s))
        root_queues.setData(0, Qt.UserRole, "queues")
        self.tree.addTopLevelItem(root_queues)
        for q in self.db.load_queues():
            child = QTreeWidgetItem([q.name])
            child.setIcon(0, get_icon("queue_item", s))
            child.setData(0, Qt.UserRole, f"queue:{q.name}")
            root_queues.addChild(child)
        root_queues.setExpanded(True)

        # Restore selection
        target = self._find_tree_item_by_key(selected_key) or root_all
        self.tree.setCurrentItem(target)
        self.tree.blockSignals(False)

    def _find_tree_item_by_key(self, key: str) -> QTreeWidgetItem | None:
        def walk(parent: QTreeWidgetItem) -> QTreeWidgetItem | None:
            if parent.data(0, Qt.UserRole) == key:
                return parent
            for idx in range(parent.childCount()):
                hit = walk(parent.child(idx))
                if hit:
                    return hit
            return None

        for i in range(self.tree.topLevelItemCount()):
            found = walk(self.tree.topLevelItem(i))
            if found:
                return found
        return None

    def _refresh_tree_counts(self, items: list[DownloadItem] | None = None) -> None:
        if items is None:
            items = self.manager.get_all_snapshots()
        counts: dict[str, int] = {
            "all": len(items),
            "unfinished": sum(1 for it in items if it.status != DownloadStatus.COMPLETE),
            "finished": sum(1 for it in items if it.status == DownloadStatus.COMPLETE),
        }
        for it in items:
            c_key = f"category:{it.category}"
            counts[c_key] = counts.get(c_key, 0) + 1
            if it.status != DownloadStatus.COMPLETE:
                uc = f"unfinished_category:{it.category}"
                counts[uc] = counts.get(uc, 0) + 1
            else:
                fc = f"finished_category:{it.category}"
                counts[fc] = counts.get(fc, 0) + 1
            qk = f"queue:{it.queue_name}"
            counts[qk] = counts.get(qk, 0) + 1

        base_labels = {
            "all": tr("tree_all"),
            "unfinished": tr("tree_unfinished"),
            "finished": tr("tree_finished"),
        }

        def update_node(node: QTreeWidgetItem) -> None:
            key = str(node.data(0, Qt.UserRole) or "")
            new_text: str | None = None
            if key in base_labels:
                new_text = f"{base_labels[key]} ({counts.get(key, 0)})"
            elif key.startswith(("category:", "unfinished_category:", "finished_category:")):
                name = key.split(":", 1)[1]
                n = counts.get(key, 0)
                new_text = f"{name} ({n})" if n else name
            elif key.startswith("queue:"):
                name = key.split(":", 1)[1]
                n = counts.get(key, 0)
                running = " [Running]" if self.scheduler.is_queue_running(name) else ""
                new_text = f"{name} ({n}){running}" if n or running else name
            if new_text is not None and node.text(0) != new_text:
                node.setText(0, new_text)
            for i in range(node.childCount()):
                update_node(node.child(i))

        for i in range(self.tree.topLevelItemCount()):
            update_node(self.tree.topLevelItem(i))

    # ── Selection & Filtering ────────────────────────────────────────────────

    def _selected_items(self) -> list[DownloadItem]:
        sel = self.table.selectionModel()
        if not sel:
            return []
        rows = {self.proxy_model.mapToSource(idx).row() for idx in sel.selectedRows()}
        out: list[DownloadItem] = []
        for r in sorted(rows):
            it = self.table_model.item_at_row(r)
            if it:
                out.append(it)
        return out

    def _update_action_states(self) -> None:
        sel = self._selected_items()
        has_sel = len(sel) > 0
        any_active = any(it.status in ACTIVE_STATUSES for it in sel)
        any_resumable = any(it.status not in ACTIVE_STATUSES and it.status != DownloadStatus.COMPLETE for it in sel)
        any_complete = any(it.status == DownloadStatus.COMPLETE for it in sel)

        self.act_resume.setEnabled(any_resumable)
        self.act_stop.setEnabled(any_active)
        self.act_delete.setEnabled(has_sel)
        self.act_redownload.setEnabled(has_sel)
        self.act_refresh_url.setEnabled(len(sel) == 1 and sel[0].status != DownloadStatus.COMPLETE)
        self.act_open_file.setEnabled(len(sel) == 1 and any_complete)
        self.act_open_with.setEnabled(len(sel) == 1 and any_complete)
        self.act_open_folder.setEnabled(len(sel) == 1)
        self.act_properties.setEnabled(len(sel) == 1)
        self.act_copy_url.setEnabled(has_sel)
        self.act_show_progress.setEnabled(len(sel) == 1)

    def _on_tree_selection_changed(self, current: QTreeWidgetItem | None, _prev=None) -> None:
        if not current:
            return
        key = str(current.data(0, Qt.UserRole) or "all")
        self._current_tree_filter = key
        if key.startswith(("grabber_project:", "grabber", "queues")):
            self.proxy_model.set_filter_mode("all")
        else:
            self.proxy_model.set_filter_mode(key)

    def _on_tree_double_clicked(self, item: QTreeWidgetItem) -> None:
        key = str(item.data(0, Qt.UserRole) or "")
        if key.startswith("grabber_project:"):
            proj_id = key.split(":", 1)[1]
            for p in self.db.load_grabber_projects():
                if p.id == proj_id:
                    self.open_grabber_dialog(initial_project=p)
                    return

    def _on_search_changed(self, text: str) -> None:
        self.proxy_model.set_search_text(text)

    # ── Context Menus ────────────────────────────────────────────────────────

    def _on_tree_context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if not item:
            return
        key = str(item.data(0, Qt.UserRole) or "")
        menu = QMenu(self)
        if key.startswith("queue:"):
            q_name = key.split(":", 1)[1]
            if self.scheduler.is_queue_running(q_name):
                menu.addAction(tr("act_stop_queue"), lambda: self.scheduler.stop_queue(q_name))
            else:
                menu.addAction(tr("act_start_queue"), lambda: self.scheduler.start_queue(q_name))
            menu.addAction(tr("act_scheduler"), lambda: self.open_scheduler(initial_queue=q_name))
        elif key in ("queues",):
            menu.addAction(tr("act_add_queue"), lambda: self.open_scheduler())
        elif key in ("all", "unfinished", "finished") or key.startswith(("category:", "unfinished_category:", "finished_category:")):
            menu.addAction(tr("act_add_category"), self._add_custom_category)
            if ":" in key:
                cat_name = key.split(":", 1)[1]
                cats = {c.name: c for c in self.db.load_categories()}
                cat = cats.get(cat_name)
                if cat and cat.save_dir:
                    menu.addAction(tr("act_open_folder"), lambda d=cat.save_dir: open_folder_select_file(d))
                if cat and not cat.is_builtin:
                    menu.addAction(tr("act_delete_category"), lambda n=cat_name: self._delete_custom_category(n))
        elif key.startswith("grabber_project:"):
            proj_id = key.split(":", 1)[1]
            menu.addAction("Open Project...", lambda: self._on_tree_double_clicked(item))
            menu.addAction("Delete Project", lambda: (self.db.delete_grabber_project(proj_id), self._rebuild_tree()))

        if not menu.isEmpty():
            menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _on_table_context_menu(self, pos) -> None:
        sel = self._selected_items()
        menu = QMenu(self)
        if not sel:
            menu.addAction(self.act_add_url)
            menu.addAction(self.act_add_batch)
            menu.addAction(self.act_select_all)
            menu.exec(self.table.viewport().mapToGlobal(pos))
            return

        if len(sel) == 1 and sel[0].status == DownloadStatus.COMPLETE:
            menu.addAction(self.act_open_file)
            menu.addAction(self.act_open_with)
            menu.addAction(self.act_open_folder)
            menu.addSeparator()
        elif len(sel) == 1:
            menu.addAction(self.act_show_progress)
            menu.addAction(self.act_open_folder)
            menu.addSeparator()

        menu.addAction(self.act_resume)
        menu.addAction(self.act_stop)
        menu.addAction(self.act_redownload)
        if len(sel) == 1 and sel[0].status != DownloadStatus.COMPLETE:
            menu.addAction(self.act_refresh_url)
        menu.addSeparator()
        menu.addAction(self.act_copy_url)

        q_menu = menu.addMenu(tr("act_move_to_queue"))
        for q in self.db.load_queues():
            q_menu.addAction(q.name, lambda qn=q.name: self._move_selected_to_queue(qn))

        menu.addSeparator()
        menu.addAction("Remove from list", lambda: self.delete_selected(delete_files=False))
        menu.addAction("Delete with file from disk...", lambda: self.delete_selected(delete_files=True))
        if len(sel) == 1:
            menu.addSeparator()
            menu.addAction(self.act_properties)

        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _on_table_double_clicked(self, proxy_index) -> None:
        src_idx = self.proxy_model.mapToSource(proxy_index)
        item = self.table_model.item_at_row(src_idx.row())
        if not item:
            return
        if item.status == DownloadStatus.COMPLETE:
            self.open_selected_file()
        else:
            self.open_progress_dialog(item.id)

    # ── Core Download Actions ────────────────────────────────────────────────

    def prompt_add_url(
        self,
        initial_url: str = "",
        *,
        referer: str = "",
        cookies: str = "",
        user_agent: str = "",
        suggested_filename: str = "",
        media_mode: str = "",
        media_format: str = "",
        title_hint: str = "",
    ) -> None:
        url_candidate = initial_url.strip()
        if not url_candidate:
            clip_txt = QApplication.clipboard().text().strip() if QApplication.clipboard() else ""
            if is_valid_http_url(clip_txt):
                url_candidate = clip_txt

        if not initial_url:
            enter_dlg = EnterNewAddressDialog(self, initial_url=url_candidate, icon_style=self._icon_style)
            if enter_dlg.exec() != EnterNewAddressDialog.Accepted:
                return
            payload = enter_dlg.payload()
        else:
            payload = {
                "url": url_candidate,
                "auth_user": "",
                "auth_pass": "",
                "referer": referer,
                "cookies": cookies,
                "user_agent": user_agent,
            }

        self._handle_new_url_flow(
            payload["url"],
            referer=payload.get("referer", ""),
            cookies=payload.get("cookies", ""),
            user_agent=payload.get("user_agent", ""),
            auth_user=payload.get("auth_user", ""),
            auth_pass=payload.get("auth_pass", ""),
            suggested_filename=suggested_filename,
            media_mode=media_mode,
            media_format=media_format,
            title_hint=title_hint,
        )

    def _handle_new_url_flow(
        self,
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
    ) -> None:
        if not is_valid_http_url(url):
            return

        if self.manager.settings.show_info_dialog:
            info_dlg = DownloadFileInfoDialog(
                self.db,
                self.manager.settings,
                url,
                referer=referer,
                cookies=cookies,
                user_agent=user_agent,
                auth_user=auth_user,
                auth_pass=auth_pass,
                suggested_filename=suggested_filename,
                media_mode=media_mode,
                media_format=media_format,
                title_hint=title_hint,
                reserved_paths=self.manager.reserved_save_paths(),
                icon_style=self._icon_style,
                parent=self,
            )
            if info_dlg.exec() != DownloadFileInfoDialog.Accepted or info_dlg.action_choice == "cancel":
                return
            params = info_dlg.result_params()
            snap = self.manager.add_download(**params)
            if params["start_immediately"] and self.manager.settings.show_progress_dialog:
                self.open_progress_dialog(snap.id)
        else:
            snap = self.manager.add_download(
                url,
                filename=suggested_filename,
                referer=referer,
                cookies=cookies,
                user_agent=user_agent,
                auth_user=auth_user,
                auth_pass=auth_pass,
                media_mode=media_mode,
                media_format=media_format,
                start_immediately=True,
            )
            if self.manager.settings.show_progress_dialog:
                self.open_progress_dialog(snap.id)

    def open_progress_dialog(self, item_id: str) -> None:
        dlg = self._progress_dialogs.get(item_id)
        if dlg is not None:
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
            return
        dark = self.manager.settings.theme == "dark"
        dlg = DownloadProgressDialog(
            self.manager,
            item_id,
            dark_mode=dark,
            icon_style=self._icon_style,
            parent=None,
        )
        dlg.finished.connect(lambda _=0, iid=item_id: self._progress_dialogs.pop(iid, None))
        self._progress_dialogs[item_id] = dlg
        dlg.show()

    def resume_selected(self) -> None:
        for it in self._selected_items():
            if it.status != DownloadStatus.COMPLETE:
                self.manager.start_download(it.id)
                if self.manager.settings.show_progress_dialog and len(self._selected_items()) == 1:
                    self.open_progress_dialog(it.id)

    def pause_selected(self) -> None:
        for it in self._selected_items():
            if it.status in ACTIVE_STATUSES or it.status == DownloadStatus.QUEUED:
                self.manager.pause_download(it.id, wait=False)

    def redownload_selected(self) -> None:
        for it in self._selected_items():
            self.manager.redownload(it.id, wait=False)

    def refresh_selected_url(self) -> None:
        sel = self._selected_items()
        if len(sel) != 1:
            return
        it = sel[0]
        dlg = RefreshAddressDialog(it.filename, it.url, self._icon_style, self)
        if dlg.exec() == RefreshAddressDialog.Accepted:
            self.manager.refresh_address(it.id, dlg.new_url_edit.text().strip(), resume=True, wait=False)

    def delete_selected(self, delete_files: bool = False) -> None:
        sel = self._selected_items()
        if not sel:
            return
        if delete_files:
            msg = f"Delete {len(sel)} download(s) AND remove downloaded files from disk?"
            if QMessageBox.question(self, tr("app_title"), msg) != QMessageBox.Yes:
                return
        for it in sel:
            dlg = self._progress_dialogs.pop(it.id, None)
            if dlg:
                dlg.close()
            self.manager.delete_download(it.id, delete_file=delete_files, wait=False)

    def delete_completed_items(self) -> None:
        self.manager.delete_completed()

    def open_selected_file(self) -> None:
        sel = self._selected_items()
        if len(sel) == 1 and sel[0].status == DownloadStatus.COMPLETE:
            if not open_file_in_os(sel[0].save_path):
                QMessageBox.warning(self, tr("app_title"), f"File not found:\n{sel[0].save_path}")

    def open_selected_with(self) -> None:
        sel = self._selected_items()
        if len(sel) == 1 and sel[0].status == DownloadStatus.COMPLETE:
            open_with_dialog(sel[0].save_path)

    def open_selected_folder(self) -> None:
        sel = self._selected_items()
        if len(sel) == 1:
            live = self.manager.get_snapshot(sel[0].id) or sel[0]
            target = (
                live.save_path
                if (live.save_path and os.path.exists(live.save_path))
                else (live.save_dir or self.manager.settings.default_save_dir)
            )
            open_folder_select_file(target)

    def show_selected_properties(self) -> None:
        sel = self._selected_items()
        if len(sel) == 1:
            live = self.manager.get_snapshot(sel[0].id) or sel[0]
            FilePropertiesDialog(self.manager, live, self._icon_style, self).exec()

    def show_selected_progress(self) -> None:
        sel = self._selected_items()
        if len(sel) == 1:
            self.open_progress_dialog(sel[0].id)

    def copy_selected_urls(self) -> None:
        sel = self._selected_items()
        if not sel:
            return
        text = "\n".join(it.url for it in sel)
        self._suppress_clipboard = True
        if len(sel) == 1:
            self._last_clipboard_url = sel[0].url
        clip = QApplication.clipboard()
        if clip:
            clip.setText(text)
        QTimer.singleShot(250, lambda: setattr(self, "_suppress_clipboard", False))

    def _move_selected_to_queue(self, queue_name: str) -> None:
        for it in self._selected_items():
            self.manager.update_item_metadata(it.id, queue_name=queue_name)
        self._refresh_tree_counts()

    # ── Batch, Grabber, Import/Export, Options, Scheduler, Limiter ───────────

    def open_batch_dialog(self) -> None:
        dlg = BatchDownloadDialog(self.db, icon_style=self._icon_style, parent=self)
        if dlg.exec() == BatchDownloadDialog.Accepted:
            q_name = dlg.queue_combo.currentText()
            save_dir = dlg.save_dir_edit.text().strip()
            for url in dlg.selected_urls():
                self.manager.add_download(
                    url,
                    save_dir=save_dir,
                    queue_name=q_name,
                    start_immediately=dlg.start_immediately,
                )

    def open_batch_from_clipboard(self) -> None:
        txt = QApplication.clipboard().text() if QApplication.clipboard() else ""
        urls = extract_urls_from_text(txt)
        if not urls:
            QMessageBox.information(self, tr("app_title"), "No HTTP/HTTPS URLs found in clipboard.")
            return
        dlg = BatchDownloadDialog(self.db, preloaded_urls=urls, icon_style=self._icon_style, parent=self)
        if dlg.exec() == BatchDownloadDialog.Accepted:
            q_name = dlg.queue_combo.currentText()
            save_dir = dlg.save_dir_edit.text().strip()
            for url in dlg.selected_urls():
                self.manager.add_download(
                    url,
                    save_dir=save_dir,
                    queue_name=q_name,
                    start_immediately=dlg.start_immediately,
                )

    def open_grabber_dialog(self, initial_project=None) -> None:
        dlg = SiteGrabberDialog(
            self.db,
            initial_project=initial_project,
            icon_style=self._icon_style,
            parent=self,
        )
        if dlg.exec() == SiteGrabberDialog.Accepted:
            self._rebuild_tree()
            for gf in dlg.selected_files():
                self.manager.add_download(
                    gf.url,
                    filename=gf.filename,
                    referer=gf.source_page,
                    start_immediately=True,
                )

    def import_from_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Downloads",
            "",
            "IDM Export / Text (*.ef2 *.txt);;All Files (*.*)",
        )
        if not path:
            return
        if path.lower().endswith(".ef2"):
            entries = import_ef2(path)
            for ent in entries:
                self.manager.add_download(
                    ent["url"],
                    referer=ent.get("referer", ""),
                    cookies=ent.get("cookies", ""),
                    user_agent=ent.get("user_agent", ""),
                    description=ent.get("description", ""),
                    start_immediately=False,
                )
        else:
            for url in import_txt(path):
                self.manager.add_download(url, start_immediately=False)

    def export_downloads(self, fmt: str) -> None:
        items = self._selected_items() or self.manager.get_all_snapshots()
        if not items:
            QMessageBox.information(self, tr("app_title"), "There are no downloads to export.")
            return
        ext = "ef2" if fmt == "ef2" else "txt"
        path, _ = QFileDialog.getSaveFileName(
            self,
            f"Export .{ext.upper()}",
            f"downloads.{ext}",
            f"*.{ext}",
        )
        if not path:
            return
        if fmt == "ef2":
            export_ef2(items, path)
        else:
            export_txt(items, path)

    def open_options(self) -> None:
        dlg = OptionsDialog(
            self.db,
            bridge_running=self.bridge.is_running,
            extension_dir=self.extension_dir,
            icon_style=self._icon_style,
            parent=self,
        )
        if dlg.exec() == OptionsDialog.Accepted:
            old_port = self.manager.settings.bridge_port
            old_enabled = self.manager.settings.bridge_enabled
            old_lang = self.manager.settings.language
            old_drop = self.manager.settings.show_drop_target
            s = self.manager.reload_settings()
            if s.bridge_enabled and (not self.bridge.is_running or s.bridge_port != old_port):
                self.bridge.restart(s.bridge_port)
            elif not s.bridge_enabled and old_enabled:
                self.bridge.stop()
            set_language(s.language)
            self._apply_visual_settings()
            if s.show_drop_target != old_drop:
                if s.show_drop_target:
                    self.drop_target.show()
                else:
                    self.drop_target.hide()
            if s.language != old_lang:
                self._retranslate_ui()
                self.statusBar().showMessage(tr("msg_lang_applied"), 3500)
            else:
                self._rebuild_tree()
                self._refresh_tree_counts()

    def open_scheduler(self, initial_queue: str = "Main Download Queue") -> None:
        dlg = SchedulerDialog(
            self.db,
            self.manager,
            self.scheduler,
            initial_queue=initial_queue,
            icon_style=self._icon_style,
            parent=self,
        )
        dlg.exec()
        self._rebuild_tree()
        self._rebuild_queue_menus()
        self._refresh_tree_counts()

    def open_speed_limiter(self) -> None:
        s = self.manager.settings
        dlg = SpeedLimiterDialog(
            s.global_speed_limit_enabled,
            s.global_speed_limit_kbps,
            icon_style=self._icon_style,
            parent=self,
        )
        if dlg.exec() == SpeedLimiterDialog.Accepted:
            enabled, kbps = dlg.result_values()
            self.manager.update_global_speed_limit(enabled, kbps)
            self._update_status_bar()

    def show_browser_ext_guide(self) -> None:
        BrowserExtDialog(
            self.extension_dir,
            self.bridge.bound_port,
            self.bridge.is_running,
            icon_style=self._icon_style,
            parent=self,
        ).exec()

    def _add_custom_category(self) -> None:
        dlg = CategoryDialog(self.manager.settings.default_save_dir, self._icon_style, self)
        if dlg.exec() == CategoryDialog.Accepted:
            self.db.save_category(dlg.build_category())
            self._rebuild_tree()
            self._refresh_tree_counts()

    def _delete_custom_category(self, name: str) -> None:
        if self.db.delete_category(name):
            self._current_tree_filter = "all"
            self.proxy_model.set_filter_mode("all")
            self._rebuild_tree()
            self._refresh_tree_counts()

    # ── Built-in Offline 8-Segment Demo Download ─────────────────────────────

    def run_local_demo_download(self) -> None:
        """Start a temporary local range-capable HTTP server and download 10 MB across 8 segments."""
        if self._demo_server is not None:
            return
        total_bytes = 10 * 1024 * 1024
        block = (b"IDM-COPY-8-SEGMENT-DEMO-PAYLOAD-" * 2048)[:65536]

        class DemoHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_HEAD(self) -> None:
                self.send_response(200)
                self.send_header("Content-Length", str(total_bytes))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="idm_8segment_demo.zip"')
                self.end_headers()

            def do_GET(self) -> None:
                rng = self.headers.get("Range", "")
                start = 0
                end = total_bytes - 1
                status = 200
                if rng.startswith("bytes="):
                    spec = rng[6:].split(",")[0].strip()
                    p0, p1 = spec.split("-", 1)
                    start = int(p0) if p0 else 0
                    end = int(p1) if p1 else (total_bytes - 1)
                    end = min(end, total_bytes - 1)
                    status = 206
                length = max(0, end - start + 1)
                self.send_response(status)
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="idm_8segment_demo.zip"')
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total_bytes}")
                self.end_headers()
                sent = 0
                while sent < length:
                    chunk = min(65536, length - sent)
                    try:
                        self.wfile.write(block[:chunk])
                        self.wfile.flush()
                    except OSError:
                        break
                    sent += chunk
                    time.sleep(0.014)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), DemoHandler)
        srv.daemon_threads = True
        self._demo_server = srv
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        url = f"http://127.0.0.1:{port}/idm_8segment_demo.zip"
        snap = self.manager.add_download(
            url,
            filename="idm_8segment_demo.zip",
            max_connections=8,
            description="Local 8-segment demonstration download",
            start_immediately=True,
        )
        self._demo_item_id = snap.id
        self.open_progress_dialog(snap.id)

    # ── Appearance & Language ────────────────────────────────────────────────

    def _set_theme(self, theme_name: str) -> None:
        s = self.manager.settings
        s.theme = theme_name
        self.db.save_settings(s)
        self._apply_visual_settings()

    def _set_language(self, lang: str) -> None:
        s = self.manager.settings
        s.language = lang
        self.db.save_settings(s)
        set_language(lang)
        self._retranslate_ui()
        self.statusBar().showMessage(tr("msg_lang_applied"), 3500)

    def _set_toolbar_style(self, style_code: str) -> None:
        s = self.manager.settings
        s.toolbar_style = style_code
        self.db.save_settings(s)
        self._apply_visual_settings()

    def _set_toolbar_labels(self, show: bool) -> None:
        s = self.manager.settings
        s.toolbar_show_labels = bool(show)
        self.db.save_settings(s)
        self._apply_visual_settings()

    def _toggle_clipboard_monitor(self, enabled: bool) -> None:
        s = self.manager.settings
        s.monitor_clipboard = bool(enabled)
        self.db.save_settings(s)
        self._update_status_bar()

    def _toggle_drop_target(self, visible: bool) -> None:
        s = self.manager.settings
        s.show_drop_target = bool(visible)
        self.db.save_settings(s)
        self.act_drop_target.blockSignals(True)
        self.act_drop_target.setChecked(visible)
        self.act_drop_target.blockSignals(False)
        if visible:
            self.drop_target.show()
        else:
            self.drop_target.hide()

    def _apply_visual_settings(self) -> None:
        s = self.manager.settings
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, s.theme)

        dark = s.theme == "dark"
        self._icon_style = "modern" if s.toolbar_style.startswith("modern") else "classic"
        icon_sz = 20 if s.toolbar_style.endswith("small") else 32
        from PySide6.QtCore import QSize

        self.toolbar.setIconSize(QSize(icon_sz, icon_sz))
        self.toolbar.setToolButtonStyle(
            Qt.ToolButtonTextUnderIcon if s.toolbar_show_labels else Qt.ToolButtonIconOnly
        )

        # Refresh action & widget icons
        icon_map = {
            self.act_add_url: "add_url",
            self.act_resume: "resume",
            self.act_stop: "stop",
            self.act_stop_all: "stop_all",
            self.act_delete: "delete",
            self.act_delete_complete: "delete_complete",
            self.act_options: "options",
            self.act_scheduler: "scheduler",
            self.act_start_queue: "start_queue",
            self.act_stop_queue: "stop_queue",
            self.act_grabber: "grabber",
            self.act_speed_limiter: "speed_limiter",
            self.act_open_folder: "folder",
        }
        for act, ic_name in icon_map.items():
            act.setIcon(get_icon(ic_name, self._icon_style))

        self.setWindowIcon(get_icon("app_logo", self._icon_style))
        if self.tray_icon:
            self.tray_icon.setIcon(get_icon("app_logo", self._icon_style))

        self.table_model.set_icon_style(self._icon_style)
        self.status_delegate.set_dark_mode(dark)
        self.sparkline.set_dark_mode(dark)
        self.drop_target.set_icon_style(self._icon_style)
        for dlg in self._progress_dialogs.values():
            dlg.seg_bar.set_dark_mode(dark)

        self.act_clip_monitor.blockSignals(True)
        self.act_clip_monitor.setChecked(s.monitor_clipboard)
        self.act_clip_monitor.blockSignals(False)
        self.act_drop_target.blockSignals(True)
        self.act_drop_target.setChecked(s.show_drop_target)
        self.act_drop_target.blockSignals(False)
        self.act_tb_labels.blockSignals(True)
        self.act_tb_labels.setChecked(s.toolbar_show_labels)
        self.act_tb_labels.blockSignals(False)
        self._update_status_bar()

    def _retranslate_ui(self) -> None:
        self.setWindowTitle(tr("app_title"))
        self.act_add_url.setText(tr("act_add_url"))
        self.act_add_batch.setText(tr("act_add_batch"))
        self.act_add_batch_clip.setText(tr("act_add_batch_clip"))
        self.act_grabber.setText(tr("act_run_grabber"))
        self.act_import.setText(tr("act_import_file"))
        self.act_export_ef2.setText(tr("act_export_ef2"))
        self.act_export_txt.setText(tr("act_export_txt"))
        self.act_exit.setText(tr("act_exit"))
        self.act_resume.setText(tr("act_resume"))
        self.act_stop.setText(tr("act_stop"))
        self.act_stop_all.setText(tr("act_stop_all"))
        self.act_delete.setText(tr("act_delete"))
        self.act_delete_complete.setText(tr("act_delete_complete"))
        self.act_redownload.setText(tr("act_redownload"))
        self.act_refresh_url.setText(tr("act_refresh_url"))
        self.act_open_file.setText(tr("act_open_file"))
        self.act_open_with.setText(tr("act_open_with"))
        self.act_open_folder.setText(tr("act_open_folder"))
        self.act_properties.setText(tr("act_properties"))
        self.act_show_progress.setText(tr("act_show_progress"))
        self.act_copy_url.setText(tr("act_copy_url"))
        self.act_select_all.setText(tr("act_select_all"))
        self.act_options.setText(tr("act_options"))
        self.act_scheduler.setText(tr("act_scheduler"))
        self.act_start_queue.setText(tr("act_start_queue"))
        self.act_stop_queue.setText(tr("act_stop_queue"))
        self.act_speed_limiter.setText(tr("act_speed_limiter"))
        self.act_clip_monitor.setText(tr("act_clipboard_monitor"))
        self.act_drop_target.setText(tr("act_drop_target"))
        self.act_show_cats.setText(tr("act_show_categories"))
        self.act_tb_labels.setText(tr("act_show_labels"))
        self.act_demo.setText(tr("act_demo_download"))
        self.act_browser_ext.setText(tr("act_browser_ext"))
        self.act_about.setText(tr("act_about"))
        self.search_edit.setPlaceholderText(tr("search_placeholder"))

        self._build_menus()
        self._populate_columns_menu()
        self._rebuild_tree()
        self._refresh_tree_counts()
        self.table_model.refresh_translations()
        if self.tray_icon:
            self.tray_icon.setToolTip(tr("app_title"))
        if self._act_tray_show is not None:
            self._act_tray_show.setText(tr("tray_show"))
        if self._act_tray_exit is not None:
            self._act_tray_exit.setText(tr("tray_exit"))
        self.drop_target.retranslate_ui()
        for dlg in self._progress_dialogs.values():
            dlg.retranslate_ui()
        self._update_status_bar()

    # ── Event Handlers & Periodic Refresh ────────────────────────────────────

    def _on_ui_tick(self) -> None:
        rev = self.manager.revision
        active = self.manager.active_count()
        if rev == self._last_ui_revision and active == 0:
            if not self._last_spark_zero:
                self.sparkline.append_speed(0.0)
                self._last_spark_zero = True
            return

        self._last_ui_revision = rev
        items = self.manager.get_all_snapshots()
        self._refresh_table(items)
        self._update_status_bar(items)
        total_spd = sum(it.speed_bps for it in items if it.status in ACTIVE_STATUSES)
        self.sparkline.append_speed(total_spd)
        self._last_spark_zero = total_spd <= 0.0

    def _refresh_table(self, items: list[DownloadItem] | None = None) -> None:
        if items is None:
            items = self.manager.get_all_snapshots()
        else:
            items = list(items)
        items.sort(key=lambda it: it.created_at, reverse=True)
        self.table_model.sync_items(items)

    def _set_sb_text(self, key: str, widget: QToolButton, text: str) -> None:
        if self._sb_cache.get(key) != text:
            self._sb_cache[key] = text
            widget.setText(text)

    def _update_status_bar(self, items: list[DownloadItem] | None = None) -> None:
        if items is None:
            items = self.manager.get_all_snapshots()
        total = len(items)
        active = sum(1 for it in items if it.status in ACTIVE_STATUSES)
        comp = sum(1 for it in items if it.status == DownloadStatus.COMPLETE)
        total_spd = sum(it.speed_bps for it in items if it.status in ACTIVE_STATUSES)
        spd = format_speed(total_spd)
        self._set_sb_text("sum", self.sb_summary_lbl, f"{tr('sb_total', total, active, comp)}  |  {tr('sb_speed', spd)}")

        s = self.manager.settings
        lim_txt = tr("sb_limiter_on", s.global_speed_limit_kbps) if s.global_speed_limit_enabled else tr("sb_limiter_off")
        self._set_sb_text("lim", self.sb_limiter_btn, lim_txt)
        self._set_sb_text("clip", self.sb_clip_btn, tr("sb_clip_on") if s.monitor_clipboard else tr("sb_clip_off"))
        bridge_txt = tr("sb_bridge_on", self.bridge.bound_port) if self.bridge.is_running else tr("sb_bridge_off")
        self._set_sb_text("bridge", self.sb_bridge_btn, bridge_txt)

    def _on_download_added(self, _item: DownloadItem) -> None:
        self._last_ui_revision = self.manager.revision
        items = self.manager.get_all_snapshots()
        self._refresh_table(items)
        self._refresh_tree_counts(items)
        self._update_status_bar(items)
        self._update_action_states()

    def _on_download_removed(self, _item_id: str) -> None:
        self._last_ui_revision = self.manager.revision
        items = self.manager.get_all_snapshots()
        self._refresh_table(items)
        self._refresh_tree_counts(items)
        self._update_status_bar(items)
        self._update_action_states()

    def _on_download_status_changed(self, item: DownloadItem) -> None:
        self._last_ui_revision = self.manager.revision
        items = self.manager.get_all_snapshots()
        self._refresh_table(items)
        self._refresh_tree_counts(items)
        self._update_status_bar(items)
        self._update_action_states()
        dlg = self._progress_dialogs.get(item.id)
        if dlg is not None:
            dlg.update_from_item(item)

    def _on_download_completed(self, item: DownloadItem) -> None:
        if item.id == self._demo_item_id and self._demo_server is not None:
            srv = self._demo_server
            self._demo_server = None
            self._demo_item_id = ""
            threading.Thread(target=lambda: (srv.shutdown(), srv.server_close()), daemon=True).start()

        if self.manager.settings.play_sounds:
            play_system_sound("complete")

        dlg = self._progress_dialogs.pop(item.id, None)
        if dlg is not None:
            dlg.close()

        if self.tray_icon and not self.isVisible():
            self.tray_icon.showMessage(
                tr("dlg_complete_title"),
                f"{item.filename}\n{item.save_path}",
                QSystemTrayIcon.Information,
                4000,
            )

        opts = item.on_complete_options
        show_dlg = opts.get("show_complete_dialog", self.manager.settings.show_complete_dialog)
        if show_dlg:
            comp_dlg = DownloadCompleteDialog(
                item,
                on_disable_dialog=self._disable_complete_dialog,
                icon_style=self._icon_style,
                parent=self if self.isVisible() else None,
            )
            comp_dlg.open()

        if opts.get("open_file"):
            open_file_in_os(item.save_path)
        if opts.get("open_folder"):
            open_folder_select_file(item.save_path)
        if opts.get("power_action"):
            self._trigger_power_action(str(opts["power_action"]))
        elif opts.get("exit_idm"):
            self.quit_application()

    def _disable_complete_dialog(self) -> None:
        s = self.manager.settings
        s.show_complete_dialog = False
        self.db.save_settings(s)

    def _on_download_error(self, item: DownloadItem) -> None:
        if self.manager.settings.play_sounds:
            play_system_sound("error")
        if self.tray_icon and not self.isVisible():
            self.tray_icon.showMessage(
                "Download Error",
                f"{item.filename}: {item.error_message}",
                QSystemTrayIcon.Warning,
                4000,
            )

    def _resolve_media_for_bridge(self, payload: dict[str, Any]) -> dict[str, Any]:
        res = resolve_media(
            str(payload.get("url", "")),
            self.manager.settings,
            cookies=str(payload.get("cookies", "")),
            referer=str(payload.get("referer", "")),
            user_agent=str(payload.get("user_agent", "")),
        )
        return res.to_dict()

    def _on_bridge_add(self, payload: dict[str, Any]) -> None:
        self.bring_to_front()
        self.prompt_add_url(
            str(payload.get("url", "")),
            referer=str(payload.get("referer", "")),
            cookies=str(payload.get("cookies", "")),
            user_agent=str(payload.get("user_agent", "")),
            suggested_filename=str(payload.get("filename", "")),
            media_mode=str(payload.get("media_mode", "")),
            media_format=str(payload.get("media_format", "")),
            title_hint=str(payload.get("title", "")),
        )

    def _on_bridge_batch(self, payload: dict[str, Any]) -> None:
        urls = [str(u) for u in payload.get("urls", []) if is_valid_http_url(str(u))]
        if not urls:
            return
        self.bring_to_front()
        dlg = BatchDownloadDialog(self.db, preloaded_urls=urls, icon_style=self._icon_style, parent=self)
        if dlg.exec() == BatchDownloadDialog.Accepted:
            q_name = dlg.queue_combo.currentText()
            save_dir = dlg.save_dir_edit.text().strip()
            for u in dlg.selected_urls():
                self.manager.add_download(u, save_dir=save_dir, queue_name=q_name, start_immediately=dlg.start_immediately)

    def _on_queue_state_changed(self) -> None:
        self._refresh_tree_counts()

    def _on_post_action(self, queue_name: str, action: str) -> None:
        if action == "exit_idm":
            self.quit_application()
        elif action in ("shutdown", "sleep", "hibernate"):
            self._trigger_power_action(action)

    def _trigger_power_action(self, action: str) -> None:
        dlg = ShutdownCountdownDialog(action, self)
        if dlg.exec() == ShutdownCountdownDialog.Accepted:
            execute_power_action(action)

    def _on_clipboard_changed(self) -> None:
        if self._suppress_clipboard or not self.manager.settings.monitor_clipboard:
            return
        clip = QApplication.clipboard()
        if not clip:
            return
        text = clip.text().strip()
        if not is_valid_http_url(text) or text == self._last_clipboard_url:
            return
        self._last_clipboard_url = text
        self.bring_to_front()
        self._handle_new_url_flow(text)

    # ── Drag & Drop on Main Window ───────────────────────────────────────────

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        md = event.mimeData()
        if md.hasUrls() or md.hasText():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        md = event.mimeData()
        urls: list[str] = []
        if md.hasUrls():
            for u in md.urls():
                s = u.toString()
                if is_valid_http_url(s) and s not in urls:
                    urls.append(s)
        if md.hasText():
            for s in extract_urls_from_text(md.text()):
                if s not in urls:
                    urls.append(s)
        if urls:
            self._handle_dropped_urls(urls)
            event.acceptProposedAction()

    def _handle_dropped_urls(self, urls: list[str]) -> None:
        self.bring_to_front()
        if len(urls) == 1:
            self._handle_new_url_flow(urls[0])
        else:
            dlg = BatchDownloadDialog(self.db, preloaded_urls=urls, icon_style=self._icon_style, parent=self)
            if dlg.exec() == BatchDownloadDialog.Accepted:
                q_name = dlg.queue_combo.currentText()
                save_dir = dlg.save_dir_edit.text().strip()
                for u in dlg.selected_urls():
                    self.manager.add_download(u, save_dir=save_dir, queue_name=q_name, start_immediately=dlg.start_immediately)

    # ── Window Lifecycle, State Persistence, Tray ────────────────────────────

    def _save_ui_state(self) -> None:
        self.db.set_ui_pref("geometry", bytes(self.saveGeometry().toHex()).decode("ascii"))
        self.db.set_ui_pref("splitter", bytes(self.splitter.saveState().toHex()).decode("ascii"))
        self.db.set_ui_pref("header", bytes(self.table.horizontalHeader().saveState().toHex()).decode("ascii"))

    def _restore_ui_state(self) -> None:
        geom = self.db.get_ui_pref("geometry")
        if geom:
            self.restoreGeometry(QByteArray.fromHex(geom.encode("ascii")))
        spl = self.db.get_ui_pref("splitter")
        if spl:
            self.splitter.restoreState(QByteArray.fromHex(spl.encode("ascii")))
        hdr = self.db.get_ui_pref("header")
        if hdr:
            self.table.horizontalHeader().restoreState(QByteArray.fromHex(hdr.encode("ascii")))
            self._populate_columns_menu()

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            self.bring_to_front()

    def bring_to_front(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_application(self) -> None:
        self._force_quit = True
        self.close()
        app = QApplication.instance()
        if app:
            app.quit()

    def closeEvent(self, event: QCloseEvent) -> None:
        if (
            not self._force_quit
            and self.manager.settings.minimize_to_tray
            and self.tray_icon is not None
            and self.tray_icon.isVisible()
        ):
            self._save_ui_state()
            self.hide()
            event.ignore()
            return

        self._ui_timer.stop()
        self._sched_timer.stop()
        self._save_ui_state()
        for dlg in list(self._progress_dialogs.values()):
            dlg.close()
        self.drop_target.close()
        if self._demo_server is not None:
            try:
                self._demo_server.shutdown()
                self._demo_server.server_close()
            except Exception:
                pass
            self._demo_server = None
        self.bridge.stop()
        self.manager.shutdown()
        self.db.close()
        if self.tray_icon:
            self.tray_icon.hide()
        super().closeEvent(event)
