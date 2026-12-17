"""Custom IDM widgets: SegmentedProgressBar, SpeedSparkline, and InlineStatusDelegate."""

from __future__ import annotations

from collections import deque

from PySide6.QtCore import QModelIndex, QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from idm.core.models import DownloadStatus, SegmentState


class SegmentedProgressBar(QWidget):
    """Authentic IDM multi-segment download progress bar showing each connection's byte range."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._total_size: int = -1
        self._segments: list[SegmentState] = []
        self._status: DownloadStatus = DownloadStatus.QUEUED
        self._dark_mode: bool = False
        self._pulse_offset: float = 0.0

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(80)
        self._pulse_timer.timeout.connect(self._advance_pulse)

        self.setMinimumHeight(24)
        self.setMaximumHeight(28)

    def hideEvent(self, event) -> None:  # type: ignore[override]
        if self._pulse_timer.isActive():
            self._pulse_timer.stop()
        super().hideEvent(event)

    def set_dark_mode(self, dark: bool) -> None:
        self._dark_mode = bool(dark)
        self.update()

    def set_state(
        self,
        total_size: int,
        segments: list[SegmentState],
        status: DownloadStatus,
    ) -> None:
        self._total_size = int(total_size)
        self._segments = list(segments)
        self._status = status

        should_pulse = (
            self._total_size <= 0
            and status in (DownloadStatus.CONNECTING, DownloadStatus.DOWNLOADING)
        )
        if should_pulse and not self._pulse_timer.isActive():
            self._pulse_timer.start()
        elif not should_pulse and self._pulse_timer.isActive():
            self._pulse_timer.stop()
        self.update()

    def _advance_pulse(self) -> None:
        self._pulse_offset = (self._pulse_offset + 0.03) % 1.0
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(360, 24)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)

        rect = self.rect().adjusted(0, 0, -1, -1)
        bg = QColor("#1b2026" if self._dark_mode else "#ffffff")
        border = QColor("#444c56" if self._dark_mode else "#8a9bb2")

        p.fillRect(rect, bg)
        inner = rect.adjusted(1, 1, 0, 0)
        w = float(inner.width())
        h = float(inner.height())

        if w <= 2 or h <= 2:
            p.setPen(border)
            p.drawRect(rect)
            return

        if self._status == DownloadStatus.COMPLETE:
            grad = QLinearGradient(0, inner.top(), 0, inner.bottom())
            grad.setColorAt(0.0, QColor("#67d6ff"))
            grad.setColorAt(0.45, QColor("#2489e8"))
            grad.setColorAt(1.0, QColor("#1662b5"))
            p.fillRect(inner, grad)
        elif self._total_size <= 0:
            if self._status in (DownloadStatus.CONNECTING, DownloadStatus.DOWNLOADING):
                block_w = max(36.0, w * 0.25)
                x_pos = inner.left() + (w + block_w) * self._pulse_offset - block_w
                seg_r = QRectF(x_pos, inner.top(), block_w, h).intersected(QRectF(inner))
                grad = QLinearGradient(0, inner.top(), 0, inner.bottom())
                grad.setColorAt(0.0, QColor("#74dcff"))
                grad.setColorAt(1.0, QColor("#1f74d1"))
                p.fillRect(seg_r, grad)
        else:
            total = float(self._total_size)
            for seg in self._segments:
                dl_end = max(seg.start, seg.current)
                x1 = inner.left() + (seg.start / total) * w
                x2 = inner.left() + min(1.0, dl_end / total) * w
                seg_w = x2 - x1
                if seg_w > 0.4:
                    seg_rect = QRectF(x1, inner.top(), max(1.0, seg_w), h)
                    grad = QLinearGradient(0, inner.top(), 0, inner.bottom())
                    if seg.error:
                        grad.setColorAt(0.0, QColor("#fca5a5"))
                        grad.setColorAt(1.0, QColor("#dc2626"))
                    elif self._status == DownloadStatus.PAUSED:
                        grad.setColorAt(0.0, QColor("#9ec5f0"))
                        grad.setColorAt(1.0, QColor("#5c8bc4"))
                    elif seg.is_done:
                        grad.setColorAt(0.0, QColor("#67d6ff"))
                        grad.setColorAt(0.5, QColor("#2584e0"))
                        grad.setColorAt(1.0, QColor("#155eb0"))
                    else:
                        grad.setColorAt(0.0, QColor("#8ce2ff"))
                        grad.setColorAt(0.45, QColor("#2b96f3"))
                        grad.setColorAt(1.0, QColor("#1a6bc9"))
                    p.fillRect(seg_rect, grad)

                # Vertical divider marking segment start boundary
                if seg.start > 0:
                    div_x = int(round(inner.left() + (seg.start / total) * w))
                    p.setPen(QPen(QColor("#0f3a6e" if not self._dark_mode else "#0b192c"), 1))
                    p.drawLine(div_x, inner.top(), div_x, inner.bottom())

        # Glossy top highlight strip
        highlight = QColor(255, 255, 255, 45 if not self._dark_mode else 28)
        p.fillRect(QRectF(inner.left(), inner.top(), w, max(2.0, h * 0.25)), highlight)

        p.setPen(border)
        p.drawRect(rect)


class SpeedSparkline(QWidget):
    """Compact status-bar graph visualizing aggregate transfer speed over time."""

    def __init__(self, parent: QWidget | None = None, max_samples: int = 60) -> None:
        super().__init__(parent)
        self._samples: deque[float] = deque([0.0] * max_samples, maxlen=max_samples)
        self._max_samples = max_samples
        self._dark_mode = False
        self.setFixedSize(118, 18)

    def set_dark_mode(self, dark: bool) -> None:
        self._dark_mode = bool(dark)
        self.update()

    def append_speed(self, bps: float) -> None:
        self._samples.append(max(0.0, float(bps)))
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        bg = QColor("#161b22" if self._dark_mode else "#ffffff")
        border = QColor("#3b434d" if self._dark_mode else "#b5c4d8")
        p.setPen(QPen(border, 1.0))
        p.setBrush(bg)
        p.drawRoundedRect(rect, 2.0, 2.0)

        peak = max(self._samples) if self._samples else 0.0
        if peak <= 0:
            return

        w = rect.width() - 2.0
        h = rect.height() - 3.0
        left = rect.left() + 1.0
        bottom = rect.bottom() - 1.0
        count = len(self._samples)
        if count < 2:
            return

        line_path = QPainterPath()
        area_path = QPainterPath()
        step_x = w / (count - 1)
        for idx, val in enumerate(self._samples):
            x = left + idx * step_x
            y = bottom - (val / peak) * h
            pt = QPointF(x, y)
            if idx == 0:
                line_path.moveTo(pt)
                area_path.moveTo(QPointF(x, bottom))
                area_path.lineTo(pt)
            else:
                line_path.lineTo(pt)
                area_path.lineTo(pt)
        area_path.lineTo(QPointF(left + (count - 1) * step_x, bottom))
        area_path.closeSubpath()

        fill_c = QColor("#38bdf8" if self._dark_mode else "#2b8af0")
        fill_c.setAlpha(65)
        p.setPen(Qt.NoPen)
        p.setBrush(fill_c)
        p.drawPath(area_path)

        stroke_c = QColor("#58a6ff" if self._dark_mode else "#1668c7")
        p.setPen(QPen(stroke_c, 1.3))
        p.setBrush(Qt.NoBrush)
        p.drawPath(line_path)


class InlineStatusDelegate(QStyledItemDelegate):
    """Renders an inline subtle progress bar inside the Status column of the download table."""

    PROGRESS_ROLE = Qt.UserRole + 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dark_mode = False

    def set_dark_mode(self, dark: bool) -> None:
        self._dark_mode = bool(dark)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        pct = index.data(self.PROGRESS_ROLE)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)

        if isinstance(pct, (int, float)) and 0.0 < float(pct) < 100.0:
            painter.save()
            style = opt.widget.style() if opt.widget else None
            # Let style draw selection / background first without text
            bg_opt = QStyleOptionViewItem(opt)
            bg_opt.text = ""
            bg_opt.icon = opt.icon.__class__()
            if style:
                style.drawControl(QStyle.CE_ItemViewItem, bg_opt, painter, opt.widget)

            r = opt.rect.adjusted(3, 3, -3, -3)
            fill_w = max(2, int(r.width() * (float(pct) / 100.0)))
            bar_rect = QRectF(r.left(), r.top(), fill_w, r.height())
            bar_color = QColor("#1f578c" if self._dark_mode else "#d2e8ff")
            border_color = QColor("#3a7bbf" if self._dark_mode else "#8bbef5")
            painter.fillRect(bar_rect, bar_color)
            painter.setPen(QPen(border_color, 1))
            painter.drawRect(r)
            painter.restore()

            # Draw foreground icon + text cleanly over the bar without repainting background
            fg_opt = QStyleOptionViewItem(opt)
            fg_opt.backgroundBrush = Qt.NoBrush
            fg_opt.state &= ~QStyle.State_Selected
            if style:
                style.drawControl(QStyle.CE_ItemViewItem, fg_opt, painter, opt.widget)
            return

        super().paint(painter, option, index)
