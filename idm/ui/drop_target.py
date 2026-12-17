"""Always-on-top floating Drag & Drop target basket matching IDM's classic drop target."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QMenu, QWidget

from idm.core.utils import extract_urls_from_text
from .i18n import tr
from .icons import get_icon


class DropTargetWidget(QWidget):
    """Draggable floating circular basket accepting URL drag-and-drop."""

    urls_dropped = Signal(list)
    show_main_requested = Signal()
    hide_requested = Signal()

    def __init__(self, icon_style: str = "classic", parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint,
        )
        self._icon_style = icon_style
        self._drag_offset: QPoint | None = None
        self._hover_drag = False
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAcceptDrops(True)
        self.setFixedSize(68, 68)
        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        self.setToolTip(tr("drop_target_tooltip"))

    def set_icon_style(self, style: str) -> None:
        self._icon_style = style
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = self.rect().adjusted(4, 4, -4, -4)
        bg = QColor("#1d4ed8" if self._hover_drag else "#2563eb")
        bg.setAlpha(225)
        p.setPen(QPen(QColor("#ffffff"), 2.0))
        p.setBrush(bg)
        p.drawEllipse(r)

        pm = get_icon("drop_target", self._icon_style).pixmap(44, 44)
        p.drawPixmap((self.width() - pm.width()) // 2, (self.height() - pm.height()) // 2, pm)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        md = event.mimeData()
        if md.hasUrls() or md.hasText():
            self._hover_drag = True
            self.update()
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # type: ignore[override]
        self._hover_drag = False
        self.update()

    def dropEvent(self, event: QDropEvent) -> None:
        self._hover_drag = False
        self.update()
        md = event.mimeData()
        urls: list[str] = []
        if md.hasUrls():
            for u in md.urls():
                s = u.toString()
                if s.lower().startswith(("http://", "https://")) and s not in urls:
                    urls.append(s)
        if md.hasText():
            for u in extract_urls_from_text(md.text()):
                if u not in urls:
                    urls.append(u)
        if urls:
            self.urls_dropped.emit(urls)
            event.acceptProposedAction()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
        elif event.button() == Qt.RightButton:
            menu = QMenu(self)
            menu.addAction(tr("drop_target_show_main"), self.show_main_requested.emit)
            menu.addAction(tr("drop_target_hide"), self.hide_requested.emit)
            menu.exec(event.globalPosition().toPoint())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self.show_main_requested.emit()
