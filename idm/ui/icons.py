"""Procedural high-DPI icon renderer for Classic IDM 3D and Modern Flat styles."""

from __future__ import annotations

import struct
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)

_SIZES = (16, 20, 24, 32, 48)


def _grad(p1: QPointF, p2: QPointF, c1: str, c2: str) -> QLinearGradient:
    g = QLinearGradient(p1, p2)
    g.setColorAt(0.0, QColor(c1))
    g.setColorAt(1.0, QColor(c2))
    return g


def _draw_arrow_down(p: QPainter, rect: QRectF, c_top: str, c_bot: str, border: str) -> None:
    cx = rect.center().x()
    w = rect.width()
    h = rect.height()
    top = rect.top()
    left = rect.left()
    path = QPainterPath()
    path.moveTo(cx - w * 0.18, top + h * 0.08)
    path.lineTo(cx + w * 0.18, top + h * 0.08)
    path.lineTo(cx + w * 0.18, top + h * 0.52)
    path.lineTo(left + w * 0.85, top + h * 0.52)
    path.lineTo(cx, top + h * 0.92)
    path.lineTo(left + w * 0.15, top + h * 0.52)
    path.lineTo(cx - w * 0.18, top + h * 0.52)
    path.closeSubpath()
    p.setPen(QPen(QColor(border), max(1.0, w * 0.05), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(_grad(rect.topLeft(), rect.bottomLeft(), c_top, c_bot))
    p.drawPath(path)


def _draw_globe(p: QPainter, r: QRectF, modern: bool) -> None:
    if modern:
        p.setPen(QPen(QColor("#1d4ed8"), max(1.2, r.width() * 0.05)))
        p.setBrush(QColor("#3b82f6"))
    else:
        rg = QRadialGradient(r.center() - QPointF(r.width() * 0.2, r.height() * 0.2), r.width() * 0.7)
        rg.setColorAt(0.0, QColor("#93d5ff"))
        rg.setColorAt(0.55, QColor("#2575d8"))
        rg.setColorAt(1.0, QColor("#0d3c85"))
        p.setPen(QPen(QColor("#0a2f66"), max(1.0, r.width() * 0.045)))
        p.setBrush(rg)
    p.drawEllipse(r)

    p.setPen(QPen(QColor(255, 255, 255, 130), max(0.8, r.width() * 0.035)))
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QRectF(r.left() + r.width() * 0.24, r.top(), r.width() * 0.52, r.height()))
    p.drawLine(QPointF(r.left() + r.width() * 0.06, r.center().y()), QPointF(r.right() - r.width() * 0.06, r.center().y()))
    p.drawLine(QPointF(r.left() + r.width() * 0.16, r.top() + r.height() * 0.28), QPointF(r.right() - r.width() * 0.16, r.top() + r.height() * 0.28))
    p.drawLine(QPointF(r.left() + r.width() * 0.16, r.bottom() - r.height() * 0.28), QPointF(r.right() - r.width() * 0.16, r.bottom() - r.height() * 0.28))


def _paint_icon(name: str, size: int, style: str = "classic") -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)

    s = float(size)
    m = max(1.2, s * 0.08)
    full = QRectF(m, m, s - 2 * m, s - 2 * m)
    modern = style == "modern"
    sw = max(1.0, s * 0.055)

    if name == "app_logo":
        _draw_globe(p, QRectF(m, m, s * 0.72, s * 0.72), modern)
        # Signature green download arrow + red chevron accent
        arrow_rect = QRectF(s * 0.34, s * 0.28, s * 0.60, s * 0.66)
        _draw_arrow_down(p, arrow_rect, "#8cf058", "#1f9c28", "#125c16")
        # Red speed chevrons top-right
        p.setPen(QPen(QColor("#e11d48"), max(1.4, s * 0.075), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for offset in (0.0, s * 0.12):
            p.drawPolyline([
                QPointF(s * 0.64 + offset, s * 0.12),
                QPointF(s * 0.74 + offset, s * 0.22),
                QPointF(s * 0.64 + offset, s * 0.32),
            ])

    elif name == "add_url":
        _draw_globe(p, QRectF(m, m, s * 0.72, s * 0.72), modern)
        badge = QRectF(s * 0.44, s * 0.44, s * 0.48, s * 0.48)
        p.setPen(QPen(QColor("#14532d"), max(1.0, s * 0.045)))
        p.setBrush(_grad(badge.topLeft(), badge.bottomLeft(), "#86efac", "#16a34a"))
        p.drawEllipse(badge)
        p.setPen(QPen(QColor("#ffffff"), max(1.6, s * 0.09), Qt.SolidLine, Qt.RoundCap))
        bc = badge.center()
        arm = badge.width() * 0.26
        p.drawLine(QPointF(bc.x() - arm, bc.y()), QPointF(bc.x() + arm, bc.y()))
        p.drawLine(QPointF(bc.x(), bc.y() - arm), QPointF(bc.x(), bc.y() + arm))

    elif name in ("resume", "status_complete"):
        if name == "resume":
            c_top, c_bot, border = "#95f562", "#179628", "#0e5e18"
            poly = [
                QPointF(s * 0.24, s * 0.16),
                QPointF(s * 0.84, s * 0.50),
                QPointF(s * 0.24, s * 0.84),
            ]
            path = QPainterPath()
            path.moveTo(poly[0])
            path.lineTo(poly[1])
            path.lineTo(poly[2])
            path.closeSubpath()
            p.setPen(QPen(QColor(border), sw, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(_grad(full.topLeft(), full.bottomLeft(), c_top, c_bot))
            p.drawPath(path)
        else:
            p.setPen(QPen(QColor("#15803d"), sw))
            p.setBrush(_grad(full.topLeft(), full.bottomLeft(), "#86efac", "#22c55e"))
            p.drawEllipse(full)
            p.setPen(QPen(QColor("#ffffff"), max(1.6, s * 0.11), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolyline([
                QPointF(s * 0.28, s * 0.52),
                QPointF(s * 0.44, s * 0.68),
                QPointF(s * 0.74, s * 0.34),
            ])

    elif name == "stop":
        w_bar = s * 0.24
        h_bar = s * 0.68
        y_top = s * 0.16
        p.setPen(QPen(QColor("#9a3412"), sw))
        p.setBrush(_grad(full.topLeft(), full.bottomLeft(), "#fdba74", "#ea580c"))
        p.drawRoundedRect(QRectF(s * 0.20, y_top, w_bar, h_bar), 2.0, 2.0)
        p.drawRoundedRect(QRectF(s * 0.56, y_top, w_bar, h_bar), 2.0, 2.0)

    elif name == "stop_all":
        p.setPen(QPen(QColor("#7f1d1d"), sw))
        p.setBrush(_grad(full.topLeft(), full.bottomLeft(), "#fca5a5", "#dc2626"))
        p.drawEllipse(full)
        sq = QRectF(s * 0.33, s * 0.33, s * 0.34, s * 0.34)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(sq, 2.0, 2.0)

    elif name in ("delete", "status_error"):
        p.setPen(QPen(QColor("#ffffff" if name == "delete" else "#991b1b"), max(1.8, s * 0.13), Qt.SolidLine, Qt.RoundCap))
        if name == "status_error":
            p.setPen(QPen(QColor("#991b1b"), sw))
            p.setBrush(_grad(full.topLeft(), full.bottomLeft(), "#fca5a5", "#ef4444"))
            p.drawEllipse(full)
            p.setPen(QPen(QColor("#ffffff"), max(1.5, s * 0.11), Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(s * 0.33, s * 0.33), QPointF(s * 0.67, s * 0.67))
            p.drawLine(QPointF(s * 0.67, s * 0.33), QPointF(s * 0.33, s * 0.67))
        else:
            p.setPen(QPen(QColor("#991b1b"), max(2.2, s * 0.19), Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(s * 0.22, s * 0.22), QPointF(s * 0.78, s * 0.78))
            p.drawLine(QPointF(s * 0.78, s * 0.22), QPointF(s * 0.22, s * 0.78))
            p.setPen(QPen(QColor("#ef4444"), max(1.5, s * 0.12), Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(s * 0.22, s * 0.22), QPointF(s * 0.78, s * 0.78))
            p.drawLine(QPointF(s * 0.78, s * 0.22), QPointF(s * 0.22, s * 0.78))

    elif name == "delete_complete":
        doc = QRectF(s * 0.14, s * 0.10, s * 0.56, s * 0.74)
        p.setPen(QPen(QColor("#475569"), sw))
        p.setBrush(_grad(doc.topLeft(), doc.bottomLeft(), "#ffffff", "#dbeafe"))
        p.drawRoundedRect(doc, 2.0, 2.0)
        p.setPen(QPen(QColor("#16a34a"), max(1.3, s * 0.08), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline([QPointF(s * 0.24, s * 0.44), QPointF(s * 0.36, s * 0.58), QPointF(s * 0.56, s * 0.32)])
        p.setPen(QPen(QColor("#dc2626"), max(1.8, s * 0.12), Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(s * 0.54, s * 0.54), QPointF(s * 0.86, s * 0.86))
        p.drawLine(QPointF(s * 0.86, s * 0.54), QPointF(s * 0.54, s * 0.86))

    elif name == "options":
        # Classic metallic blue gear
        center = full.center()
        outer = full.width() * 0.46
        inner = full.width() * 0.33
        teeth = 8
        path = QPainterPath()
        import math

        for i in range(teeth * 2):
            ang = i * math.pi / teeth
            r = outer if i % 2 == 0 else inner
            pt = QPointF(center.x() + r * math.cos(ang), center.y() + r * math.sin(ang))
            if i == 0:
                path.moveTo(pt)
            else:
                path.lineTo(pt)
        path.closeSubpath()
        p.setPen(QPen(QColor("#334155"), sw))
        p.setBrush(_grad(full.topLeft(), full.bottomRight(), "#cbd5e1", "#475569"))
        p.drawPath(path)
        hole = full.width() * 0.16
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(center, hole, hole)

    elif name == "scheduler":
        p.setPen(QPen(QColor("#1e3a8a"), sw))
        p.setBrush(_grad(full.topLeft(), full.bottomLeft(), "#ffffff", "#dbeafe"))
        p.drawEllipse(full)
        c = full.center()
        p.setPen(QPen(QColor("#1e293b"), max(1.4, s * 0.08), Qt.SolidLine, Qt.RoundCap))
        p.drawLine(c, QPointF(c.x(), c.y() - full.height() * 0.28))
        p.drawLine(c, QPointF(c.x() + full.width() * 0.24, c.y() + full.height() * 0.10))

    elif name in ("start_queue", "stop_queue"):
        doc = QRectF(s * 0.10, s * 0.12, s * 0.66, s * 0.72)
        p.setPen(QPen(QColor("#475569"), sw))
        p.setBrush(_grad(doc.topLeft(), doc.bottomLeft(), "#ffffff", "#e2e8f0"))
        p.drawRoundedRect(doc, 2.0, 2.0)
        p.setPen(QPen(QColor("#3b82f6"), max(1.1, s * 0.07), Qt.SolidLine, Qt.RoundCap))
        for y in (0.30, 0.48, 0.66):
            p.drawLine(QPointF(s * 0.20, s * y), QPointF(s * 0.62, s * y))
        badge = QRectF(s * 0.46, s * 0.46, s * 0.46, s * 0.46)
        if name == "start_queue":
            p.setPen(QPen(QColor("#14532d"), max(1.0, s * 0.045)))
            p.setBrush(QColor("#22c55e"))
            p.drawEllipse(badge)
            tri = QPainterPath()
            tri.moveTo(badge.left() + badge.width() * 0.36, badge.top() + badge.height() * 0.25)
            tri.lineTo(badge.left() + badge.width() * 0.76, badge.center().y())
            tri.lineTo(badge.left() + badge.width() * 0.36, badge.bottom() - badge.height() * 0.25)
            tri.closeSubpath()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#ffffff"))
            p.drawPath(tri)
        else:
            p.setPen(QPen(QColor("#7f1d1d"), max(1.0, s * 0.045)))
            p.setBrush(QColor("#ef4444"))
            p.drawEllipse(badge)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#ffffff"))
            p.drawRect(QRectF(badge.left() + badge.width() * 0.30, badge.top() + badge.height() * 0.30, badge.width() * 0.40, badge.height() * 0.40))

    elif name in ("grabber", "grabber_proj"):
        _draw_globe(p, QRectF(m, m, s * 0.78, s * 0.78), modern)
        _draw_arrow_down(p, QRectF(s * 0.40, s * 0.38, s * 0.52, s * 0.54), "#fde047", "#d97706", "#78350f")

    elif name == "speed_limiter":
        p.setPen(QPen(QColor("#1e293b"), sw))
        p.setBrush(_grad(full.topLeft(), full.bottomLeft(), "#f8fafc", "#cbd5e1"))
        p.drawEllipse(full)
        p.setPen(QPen(QColor("#ef4444"), max(1.4, s * 0.08), Qt.SolidLine, Qt.RoundCap))
        p.drawLine(full.center(), QPointF(full.center().x() + full.width() * 0.26, full.center().y() - full.height() * 0.20))

    elif name == "drop_target":
        p.setPen(QPen(QColor("#1e40af"), sw))
        p.setBrush(_grad(full.topLeft(), full.bottomLeft(), "#60a5fa", "#1d4ed8"))
        p.drawEllipse(full)
        _draw_arrow_down(p, QRectF(s * 0.22, s * 0.20, s * 0.56, s * 0.62), "#bbf7d0", "#22c55e", "#14532d")

    elif name in ("all_downloads", "folder", "queues", "queue_item"):
        # Classic yellow-gold folder / queue node
        tab = QRectF(s * 0.10, s * 0.18, s * 0.36, s * 0.16)
        body = QRectF(s * 0.10, s * 0.28, s * 0.80, s * 0.56)
        c1, c2, brd = ("#bae6fd", "#38bdf8", "#0369a1") if name in ("queues", "queue_item") else ("#fef08a", "#eab308", "#a16207")
        p.setPen(QPen(QColor(brd), sw))
        p.setBrush(QColor(c1))
        p.drawRoundedRect(tab, 2.0, 2.0)
        p.setBrush(_grad(body.topLeft(), body.bottomLeft(), c1, c2))
        p.drawRoundedRect(body, 2.5, 2.5)
        if name == "all_downloads":
            _draw_arrow_down(p, QRectF(s * 0.42, s * 0.36, s * 0.44, s * 0.46), "#86efac", "#16a34a", "#14532d")

    elif name in ("compressed", "file_zip"):
        box = QRectF(s * 0.16, s * 0.14, s * 0.68, s * 0.72)
        p.setPen(QPen(QColor("#92400e"), sw))
        p.setBrush(_grad(box.topLeft(), box.bottomLeft(), "#fde68a", "#d97706"))
        p.drawRoundedRect(box, 2.0, 2.0)
        p.setPen(QPen(QColor("#78350f"), max(1.0, s * 0.06)))
        p.drawLine(QPointF(s * 0.50, s * 0.16), QPointF(s * 0.50, s * 0.84))

    elif name in ("documents", "file_doc"):
        doc = QRectF(s * 0.18, s * 0.10, s * 0.64, s * 0.80)
        p.setPen(QPen(QColor("#1d4ed8"), sw))
        p.setBrush(_grad(doc.topLeft(), doc.bottomLeft(), "#ffffff", "#dbeafe"))
        p.drawRoundedRect(doc, 2.0, 2.0)
        p.setPen(QPen(QColor("#2563eb"), max(1.0, s * 0.07), Qt.SolidLine, Qt.RoundCap))
        for y in (0.34, 0.52, 0.70):
            p.drawLine(QPointF(s * 0.30, s * y), QPointF(s * 0.70, s * y))

    elif name in ("music", "file_music"):
        p.setPen(QPen(QColor("#7e22ce"), max(1.5, s * 0.09), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QPointF(s * 0.40, s * 0.68), QPointF(s * 0.40, s * 0.22))
        p.drawLine(QPointF(s * 0.40, s * 0.22), QPointF(s * 0.74, s * 0.16))
        p.drawLine(QPointF(s * 0.74, s * 0.16), QPointF(s * 0.74, s * 0.60))
        p.setBrush(QColor("#a855f7"))
        p.drawEllipse(QRectF(s * 0.20, s * 0.58, s * 0.24, s * 0.22))
        p.drawEllipse(QRectF(s * 0.54, s * 0.50, s * 0.24, s * 0.22))

    elif name in ("programs", "file_exe"):
        win = QRectF(s * 0.14, s * 0.16, s * 0.72, s * 0.68)
        p.setPen(QPen(QColor("#1e40af"), sw))
        p.setBrush(_grad(win.topLeft(), win.bottomLeft(), "#ffffff", "#e2e8f0"))
        p.drawRoundedRect(win, 2.0, 2.0)
        p.setBrush(QColor("#2563eb"))
        p.drawRect(QRectF(s * 0.14, s * 0.16, s * 0.72, s * 0.18))

    elif name in ("video", "file_video"):
        film = QRectF(s * 0.14, s * 0.18, s * 0.72, s * 0.64)
        p.setPen(QPen(QColor("#334155"), sw))
        p.setBrush(_grad(film.topLeft(), film.bottomLeft(), "#475569", "#1e293b"))
        p.drawRoundedRect(film, 2.0, 2.0)
        tri = QPainterPath()
        tri.moveTo(s * 0.40, s * 0.34)
        tri.lineTo(s * 0.68, s * 0.50)
        tri.lineTo(s * 0.40, s * 0.66)
        tri.closeSubpath()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#38bdf8"))
        p.drawPath(tri)

    elif name == "unfinished":
        p.setPen(QPen(QColor("#0284c7"), sw))
        p.setBrush(_grad(full.topLeft(), full.bottomLeft(), "#e0f2fe", "#7dd3fc"))
        p.drawEllipse(full)
        _draw_arrow_down(p, QRectF(s * 0.24, s * 0.20, s * 0.52, s * 0.60), "#38bdf8", "#0284c7", "#075985")

    elif name == "finished":
        p.setPen(QPen(QColor("#15803d"), sw))
        p.setBrush(_grad(full.topLeft(), full.bottomLeft(), "#dcfce7", "#4ade80"))
        p.drawEllipse(full)
        p.setPen(QPen(QColor("#14532d"), max(1.6, s * 0.11), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline([QPointF(s * 0.28, s * 0.52), QPointF(s * 0.44, s * 0.68), QPointF(s * 0.74, s * 0.34)])

    elif name == "status_downloading":
        p.setPen(QPen(QColor("#0369a1"), sw))
        p.setBrush(_grad(full.topLeft(), full.bottomLeft(), "#bae6fd", "#0284c7"))
        p.drawEllipse(full)
        _draw_arrow_down(p, QRectF(s * 0.26, s * 0.22, s * 0.48, s * 0.56), "#ffffff", "#e0f2fe", "#075985")

    elif name in ("status_paused", "status_stopped"):
        p.setPen(QPen(QColor("#b45309"), sw))
        p.setBrush(_grad(full.topLeft(), full.bottomLeft(), "#fef3c7", "#f59e0b"))
        p.drawEllipse(full)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ffffff"))
        p.drawRect(QRectF(s * 0.34, s * 0.30, s * 0.12, s * 0.40))
        p.drawRect(QRectF(s * 0.54, s * 0.30, s * 0.12, s * 0.40))

    elif name == "status_queued":
        p.setPen(QPen(QColor("#475569"), sw))
        p.setBrush(_grad(full.topLeft(), full.bottomLeft(), "#f1f5f9", "#cbd5e1"))
        p.drawEllipse(full)
        c = full.center()
        p.setPen(QPen(QColor("#334155"), max(1.2, s * 0.08), Qt.SolidLine, Qt.RoundCap))
        p.drawLine(c, QPointF(c.x(), c.y() - full.height() * 0.26))
        p.drawLine(c, QPointF(c.x() + full.width() * 0.22, c.y()))

    else:  # file_generic / fallback
        doc = QRectF(s * 0.20, s * 0.10, s * 0.60, s * 0.80)
        p.setPen(QPen(QColor("#64748b"), sw))
        p.setBrush(_grad(doc.topLeft(), doc.bottomLeft(), "#ffffff", "#e2e8f0"))
        p.drawRoundedRect(doc, 2.0, 2.0)

    p.end()
    return pm


@lru_cache(maxsize=256)
def get_icon(name: str, style: str = "classic") -> QIcon:
    """Return a cached multi-resolution QIcon for the requested icon name."""
    icon = QIcon()
    for sz in _SIZES:
        icon.addPixmap(_paint_icon(name, sz, style))
    return icon


def icon_for_filename(filename: str, style: str = "classic") -> QIcon:
    """Return matching file-type icon based on file extension."""
    ext = Path(filename).suffix.lower().lstrip(".")
    if ext in {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso", "cab"}:
        return get_icon("file_zip", style)
    if ext in {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "csv", "epub"}:
        return get_icon("file_doc", style)
    if ext in {"mp3", "wav", "flac", "aac", "ogg", "m4a", "wma", "opus"}:
        return get_icon("file_music", style)
    if ext in {"exe", "msi", "dmg", "deb", "rpm", "apk", "bat", "jar"}:
        return get_icon("file_exe", style)
    if ext in {"mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v", "ts"}:
        return get_icon("file_video", style)
    return get_icon("file_generic", style)


def _pixmap_to_png_bytes(pm: QPixmap) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    pm.save(buf, "PNG")
    return bytes(buf.data())


def _write_ico_from_pixmaps(pixmaps: list[QPixmap], dest: Path) -> None:
    """Pack PNG-encoded multi-size frames into a standard Windows .ico file."""
    entries: list[tuple[int, int, bytes]] = []
    for pm in pixmaps:
        png = _pixmap_to_png_bytes(pm)
        w = pm.width() if pm.width() < 256 else 0
        h = pm.height() if pm.height() < 256 else 0
        entries.append((w, h, png))

    header = struct.pack("<HHH", 0, 1, len(entries))
    offset = 6 + 16 * len(entries)
    directory = bytearray()
    payload = bytearray()
    for w, h, png in entries:
        directory.extend(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(png), offset))
        payload.extend(png)
        offset += len(png)

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(header + bytes(directory) + bytes(payload))


def generate_asset_files(assets_dir: str | Path, ext_dir: str | Path) -> None:
    """Generate assets/idm.ico, assets/idm.png, and browser_extension icons if missing."""
    assets_path = Path(assets_dir)
    ext_path = Path(ext_dir)
    assets_path.mkdir(parents=True, exist_ok=True)
    ext_path.mkdir(parents=True, exist_ok=True)

    ico_path = assets_path / "idm.ico"
    if not ico_path.exists():
        ico_pms = [_paint_icon("app_logo", sz, "classic") for sz in (16, 32, 48, 64, 128)]
        _write_ico_from_pixmaps(ico_pms, ico_path)

    png_app_path = assets_path / "idm.png"
    if not png_app_path.exists():
        pm_app = _paint_icon("app_logo", 256, "classic")
        pm_app.save(str(png_app_path), "PNG")

    for sz in (16, 48, 128):
        png_path = ext_path / f"icon{sz}.png"
        if not png_path.exists():
            pm = _paint_icon("app_logo", sz, "classic")
            pm.save(str(png_path), "PNG")
