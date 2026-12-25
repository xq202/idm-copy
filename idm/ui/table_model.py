"""Qt item model and filter/sort proxy for the main IDM downloads list."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt

from idm.core.models import ACTIVE_STATUSES, DownloadItem, DownloadStatus
from idm.core.utils import format_eta, format_size, format_speed, format_timestamp
from .i18n import tr
from .icons import get_icon, icon_for_filename
from .widgets import InlineStatusDelegate

COL_FILENAME = 0
COL_QUEUE = 1
COL_SIZE = 2
COL_STATUS = 3
COL_ETA = 4
COL_RATE = 5
COL_LAST_TRY = 6
COL_DESC = 7
COL_URL = 8
COL_CATEGORY = 9
COL_SAVE_PATH = 10

COLUMN_KEYS = [
    "col_filename",
    "col_q",
    "col_size",
    "col_status",
    "col_eta",
    "col_rate",
    "col_last_try",
    "col_desc",
    "col_url",
    "col_category",
    "col_save_path",
]


def _status_icon_name(status: DownloadStatus) -> str:
    if status == DownloadStatus.COMPLETE:
        return "status_complete"
    if status in ACTIVE_STATUSES:
        return "status_downloading"
    if status in (DownloadStatus.PAUSED, DownloadStatus.STOPPED):
        return "status_paused"
    if status == DownloadStatus.ERROR:
        return "status_error"
    return "status_queued"


def _status_display_text(item: DownloadItem) -> str:
    if item.status == DownloadStatus.COMPLETE:
        return tr("status_complete")
    if item.status == DownloadStatus.CONNECTING:
        return tr("status_connecting")
    if item.status == DownloadStatus.DOWNLOADING:
        if item.total_size > 0:
            return f"{item.progress_percent:.2f}%"
        return f"{tr('status_downloading')} ({format_size(item.downloaded_size)})"
    if item.status == DownloadStatus.PAUSED:
        if item.total_size > 0 and item.downloaded_size > 0:
            return f"{tr('status_paused')} ({item.progress_percent:.1f}%)"
        return tr("status_paused")
    if item.status == DownloadStatus.STOPPED:
        if item.total_size > 0 and item.downloaded_size > 0:
            return f"{tr('status_stopped')} ({item.progress_percent:.1f}%)"
        return tr("status_stopped")
    if item.status == DownloadStatus.ERROR:
        return f"{tr('status_error')}: {item.error_message}" if item.error_message else tr("status_error")
    return tr("status_queued")


class DownloadTableModel(QAbstractTableModel):
    """Table model storing DownloadItem snapshots with numeric sort keys and icons."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: list[DownloadItem] = []
        self._row_sigs: list[tuple] = []
        self._icon_style: str = "classic"

    @staticmethod
    def _row_signature(item: DownloadItem) -> tuple:
        return (
            item.status,
            item.downloaded_size,
            item.total_size,
            int(item.speed_bps),
            int(item.eta_seconds) if item.eta_seconds is not None else -1,
            item.filename,
            item.category,
            item.queue_name,
            item.description,
            item.error_message,
            item.last_try_at,
        )

    def set_icon_style(self, style: str) -> None:
        self._icon_style = style
        if self._items:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._items) - 1, len(COLUMN_KEYS) - 1),
            )

    def refresh_translations(self) -> None:
        """Re-emit header and visible row translations immediately on language change."""
        self.headerDataChanged.emit(Qt.Horizontal, 0, len(COLUMN_KEYS) - 1)
        if self._items:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._items) - 1, len(COLUMN_KEYS) - 1),
            )

    def sync_items(self, items: list[DownloadItem]) -> None:
        """Update table in-place emitting dataChanged ONLY for rows whose display state changed."""
        new_ids = [it.id for it in items]
        old_ids = [it.id for it in self._items]
        new_sigs = [self._row_signature(it) for it in items]
        if new_ids == old_ids:
            old_sigs = self._row_sigs
            self._items = items
            self._row_sigs = new_sigs
            if not items:
                return
            last_col = len(COLUMN_KEYS) - 1
            span_start: int | None = None
            for idx, (s_new, s_old) in enumerate(zip(new_sigs, old_sigs)):
                if s_new != s_old:
                    if span_start is None:
                        span_start = idx
                elif span_start is not None:
                    self.dataChanged.emit(
                        self.index(span_start, 0),
                        self.index(idx - 1, last_col),
                    )
                    span_start = None
            if span_start is not None:
                self.dataChanged.emit(
                    self.index(span_start, 0),
                    self.index(len(items) - 1, last_col),
                )
        else:
            self.beginResetModel()
            self._items = items
            self._row_sigs = new_sigs
            self.endResetModel()

    def item_at_row(self, row: int) -> DownloadItem | None:
        if 0 <= row < len(self._items):
            return self._items[row]
        return None

    def row_for_id(self, item_id: str) -> int:
        for idx, it in enumerate(self._items):
            if it.id == item_id:
                return idx
        return -1

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._items)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(COLUMN_KEYS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole) -> Any:
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            if 0 <= section < len(COLUMN_KEYS):
                return tr(COLUMN_KEYS[section])
        return None

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:
        if not index.isValid():
            return None
        item = self._items[index.row()]
        col = index.column()

        if role == Qt.DisplayRole:
            if col == COL_FILENAME:
                return item.filename
            if col == COL_QUEUE:
                return "M" if item.queue_name == "Main Download Queue" else item.queue_name[:2].upper()
            if col == COL_SIZE:
                return format_size(item.total_size if item.total_size >= 0 else item.downloaded_size if item.status == DownloadStatus.COMPLETE else -1)
            if col == COL_STATUS:
                return _status_display_text(item)
            if col == COL_ETA:
                return format_eta(item.eta_seconds) if item.status in ACTIVE_STATUSES else ""
            if col == COL_RATE:
                return format_speed(item.speed_bps, zero_empty=True) if item.status in ACTIVE_STATUSES else ""
            if col == COL_LAST_TRY:
                return format_timestamp(item.last_try_at or item.created_at)
            if col == COL_DESC:
                return item.description
            if col == COL_URL:
                return item.url
            if col == COL_CATEGORY:
                return item.category
            if col == COL_SAVE_PATH:
                return item.save_path

        elif role == Qt.DecorationRole:
            if col == COL_FILENAME:
                return icon_for_filename(item.filename, self._icon_style)
            if col == COL_STATUS:
                return get_icon(_status_icon_name(item.status), self._icon_style)

        elif role == Qt.ToolTipRole:
            if col == COL_STATUS and item.error_message:
                return item.error_message
            if col == COL_FILENAME:
                return f"{item.filename}\n{item.url}\n{item.save_path}"

        elif role == Qt.TextAlignmentRole:
            if col in (COL_SIZE, COL_RATE, COL_ETA):
                return int(Qt.AlignRight | Qt.AlignVCenter)
            if col == COL_QUEUE:
                return int(Qt.AlignCenter)

        elif role == Qt.UserRole:
            # Numeric/typed sort keys
            if col == COL_FILENAME:
                return item.filename.lower()
            if col == COL_QUEUE:
                return (item.queue_name.lower(), item.queue_order)
            if col == COL_SIZE:
                return item.total_size
            if col == COL_STATUS:
                return (0 if item.status == DownloadStatus.COMPLETE else 1, item.progress_percent)
            if col == COL_ETA:
                return item.eta_seconds if item.eta_seconds is not None else float("inf")
            if col == COL_RATE:
                return item.speed_bps
            if col == COL_LAST_TRY:
                return item.last_try_at or item.created_at
            if col == COL_DESC:
                return item.description.lower()
            if col == COL_URL:
                return item.url.lower()
            if col == COL_CATEGORY:
                return item.category.lower()
            if col == COL_SAVE_PATH:
                return item.save_path.lower()

        elif role == InlineStatusDelegate.PROGRESS_ROLE and col == COL_STATUS:
            if item.status != DownloadStatus.COMPLETE and item.total_size > 0 and item.downloaded_size > 0:
                return item.progress_percent

        return None


class DownloadFilterProxyModel(QSortFilterProxyModel):
    """Filters downloads by left-pane tree category/queue/status and live search query."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._filter_mode: str = "all"
        self._search_text: str = ""
        self.setSortRole(Qt.UserRole)

    def _apply_filter_change(self, assign_fn) -> None:
        if hasattr(self, "endFilterChange"):
            self.beginFilterChange()
            assign_fn()
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            assign_fn()
            self.invalidateFilter()

    def set_filter_mode(self, mode: str) -> None:
        if self._filter_mode != mode:
            self._apply_filter_change(lambda: setattr(self, "_filter_mode", mode))

    def set_search_text(self, text: str) -> None:
        cleaned = text.strip().lower()
        if self._search_text != cleaned:
            self._apply_filter_change(lambda: setattr(self, "_search_text", cleaned))

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        src = self.sourceModel()
        if not isinstance(src, DownloadTableModel):
            return True
        item = src.item_at_row(source_row)
        if not item:
            return False

        mode = self._filter_mode
        if mode == "unfinished":
            if item.status == DownloadStatus.COMPLETE:
                return False
        elif mode == "finished":
            if item.status != DownloadStatus.COMPLETE:
                return False
        elif mode.startswith("category:"):
            cat = mode.split(":", 1)[1]
            if item.category != cat:
                return False
        elif mode.startswith("unfinished_category:"):
            cat = mode.split(":", 1)[1]
            if item.status == DownloadStatus.COMPLETE or item.category != cat:
                return False
        elif mode.startswith("finished_category:"):
            cat = mode.split(":", 1)[1]
            if item.status != DownloadStatus.COMPLETE or item.category != cat:
                return False
        elif mode.startswith("queue:"):
            q_name = mode.split(":", 1)[1]
            if item.queue_name != q_name:
                return False

        if self._search_text:
            hay = " ".join(
                (item.filename, item.url, item.description, item.category, item.queue_name)
            ).lower()
            if self._search_text not in hay:
                return False

        return True

    def lessThan(self, source_left: QModelIndex, source_right: QModelIndex) -> bool:
        left_val = source_left.data(Qt.UserRole)
        right_val = source_right.data(Qt.UserRole)
        if left_val is None or right_val is None:
            return super().lessThan(source_left, source_right)
        try:
            return bool(left_val < right_val)
        except TypeError:
            return str(left_val) < str(right_val)
