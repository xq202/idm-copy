"""Application themes (Classic IDM, Modern Light, Dark Mode) built on Qt Fusion."""

from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

THEMES: dict[str, dict[str, str]] = {
    "classic": {
        "window_bg": "#eef3f9",
        "panel_bg": "#ffffff",
        "alt_row": "#f8fbff",
        "text": "#111827",
        "muted": "#4b5563",
        "border": "#b5c4d8",
        "header_top": "#fbfdff",
        "header_bot": "#e3ebf6",
        "toolbar_top": "#fbfdff",
        "toolbar_bot": "#dce6f4",
        "selection_bg": "#cde2fa",
        "selection_text": "#0f172a",
        "hover_bg": "#eef5fe",
        "accent": "#1d6fd8",
        "status_bar_bg": "#e6edf6",
        "input_bg": "#ffffff",
        "btn_top": "#ffffff",
        "btn_bot": "#e7eef7",
    },
    "light": {
        "window_bg": "#f4f6f9",
        "panel_bg": "#ffffff",
        "alt_row": "#fafbfd",
        "text": "#18181b",
        "muted": "#52525b",
        "border": "#d4d4d8",
        "header_top": "#ffffff",
        "header_bot": "#f4f4f5",
        "toolbar_top": "#ffffff",
        "toolbar_bot": "#f1f5f9",
        "selection_bg": "#dbeafe",
        "selection_text": "#1e3a8a",
        "hover_bg": "#f1f5f9",
        "accent": "#2563eb",
        "status_bar_bg": "#f1f5f9",
        "input_bg": "#ffffff",
        "btn_top": "#ffffff",
        "btn_bot": "#f4f4f5",
    },
    "dark": {
        "window_bg": "#1c2128",
        "panel_bg": "#22272e",
        "alt_row": "#262c34",
        "text": "#e6edf3",
        "muted": "#9aa4b2",
        "border": "#3b434d",
        "header_top": "#2d333b",
        "header_bot": "#252b32",
        "toolbar_top": "#2b3139",
        "toolbar_bot": "#22272e",
        "selection_bg": "#1f4b7a",
        "selection_text": "#f0f6fc",
        "hover_bg": "#2d343e",
        "accent": "#58a6ff",
        "status_bar_bg": "#1e232a",
        "input_bg": "#1b2026",
        "btn_top": "#323841",
        "btn_bot": "#292e36",
    },
}


def get_theme_tokens(theme_name: str) -> dict[str, str]:
    return THEMES.get(theme_name, THEMES["classic"])


def apply_theme(app: QApplication, theme_name: str) -> None:
    """Apply Fusion palette and QSS styling to the entire QApplication."""
    tokens = get_theme_tokens(theme_name)
    app.setStyle("Fusion")

    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(tokens["window_bg"]))
    pal.setColor(QPalette.WindowText, QColor(tokens["text"]))
    pal.setColor(QPalette.Base, QColor(tokens["panel_bg"]))
    pal.setColor(QPalette.AlternateBase, QColor(tokens["alt_row"]))
    pal.setColor(QPalette.ToolTipBase, QColor(tokens["panel_bg"]))
    pal.setColor(QPalette.ToolTipText, QColor(tokens["text"]))
    pal.setColor(QPalette.Text, QColor(tokens["text"]))
    pal.setColor(QPalette.Button, QColor(tokens["btn_bot"]))
    pal.setColor(QPalette.ButtonText, QColor(tokens["text"]))
    pal.setColor(QPalette.Highlight, QColor(tokens["selection_bg"]))
    pal.setColor(QPalette.HighlightedText, QColor(tokens["selection_text"]))
    pal.setColor(QPalette.Mid, QColor(tokens["border"]))
    app.setPalette(pal)

    qss = f"""
    QWidget {{
        font-family: "Segoe UI", "Ubuntu", "Cantarell", "Noto Sans", "DejaVu Sans", "Tahoma", sans-serif;
        font-size: 9pt;
    }}
    QMainWindow, QDialog {{
        background-color: {tokens["window_bg"]};
        color: {tokens["text"]};
    }}
    QMenuBar {{
        background-color: {tokens["window_bg"]};
        color: {tokens["text"]};
        border-bottom: 1px solid {tokens["border"]};
        padding: 1px 4px;
    }}
    QMenuBar::item {{
        padding: 4px 8px;
        background: transparent;
        border-radius: 3px;
    }}
    QMenuBar::item:selected {{
        background-color: {tokens["selection_bg"]};
        color: {tokens["selection_text"]};
    }}
    QMenu {{
        background-color: {tokens["panel_bg"]};
        color: {tokens["text"]};
        border: 1px solid {tokens["border"]};
        padding: 4px;
    }}
    QMenu::item {{
        padding: 5px 24px 5px 12px;
        border-radius: 3px;
    }}
    QMenu::item:selected {{
        background-color: {tokens["selection_bg"]};
        color: {tokens["selection_text"]};
    }}
    QToolBar#IDMToolbar {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 {tokens["toolbar_top"]}, stop:1 {tokens["toolbar_bot"]});
        border-bottom: 1px solid {tokens["border"]};
        spacing: 2px;
        padding: 3px 6px;
    }}
    QToolButton {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 3px;
        padding: 2px 4px;
        color: {tokens["text"]};
    }}
    QToolButton:hover {{
        background-color: {tokens["hover_bg"]};
        border: 1px solid {tokens["border"]};
    }}
    QToolButton:pressed, QToolButton:checked {{
        background-color: {tokens["selection_bg"]};
        border: 1px solid {tokens["accent"]};
    }}
    QToolButton:disabled {{
        color: {tokens["muted"]};
    }}
    QTreeWidget, QTableView, QTableWidget, QListWidget {{
        background-color: {tokens["panel_bg"]};
        alternate-background-color: {tokens["alt_row"]};
        color: {tokens["text"]};
        border: 1px solid {tokens["border"]};
        gridline-color: {tokens["alt_row"]};
        selection-background-color: {tokens["selection_bg"]};
        selection-color: {tokens["selection_text"]};
        outline: 0;
    }}
    QTreeWidget::item, QListWidget::item {{
        padding: 3px 4px;
    }}
    QTreeWidget::item:hover {{
        background-color: {tokens["hover_bg"]};
    }}
    QTreeWidget::item:selected, QTableView::item:selected {{
        background-color: {tokens["selection_bg"]};
        color: {tokens["selection_text"]};
    }}
    QHeaderView::section {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 {tokens["header_top"]}, stop:1 {tokens["header_bot"]});
        color: {tokens["text"]};
        border: none;
        border-right: 1px solid {tokens["border"]};
        border-bottom: 1px solid {tokens["border"]};
        padding: 4px 8px;
        font-weight: 600;
    }}
    QPushButton {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 {tokens["btn_top"]}, stop:1 {tokens["btn_bot"]});
        color: {tokens["text"]};
        border: 1px solid {tokens["border"]};
        border-radius: 3px;
        padding: 5px 14px;
        min-height: 22px;
    }}
    QPushButton:hover {{
        border-color: {tokens["accent"]};
    }}
    QPushButton:pressed {{
        background-color: {tokens["selection_bg"]};
    }}
    QPushButton:disabled {{
        color: {tokens["muted"]};
    }}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTimeEdit, QTextEdit, QPlainTextEdit {{
        background-color: {tokens["input_bg"]};
        color: {tokens["text"]};
        border: 1px solid {tokens["border"]};
        border-radius: 3px;
        padding: 3px 6px;
    }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QTextEdit:focus {{
        border-color: {tokens["accent"]};
    }}
    QTabWidget::pane {{
        border: 1px solid {tokens["border"]};
        background-color: {tokens["window_bg"]};
        top: -1px;
    }}
    QTabBar::tab {{
        background: {tokens["header_bot"]};
        color: {tokens["text"]};
        border: 1px solid {tokens["border"]};
        padding: 5px 12px;
        margin-right: 2px;
        border-top-left-radius: 3px;
        border-top-right-radius: 3px;
    }}
    QTabBar::tab:selected {{
        background: {tokens["panel_bg"]};
        border-bottom-color: {tokens["panel_bg"]};
        font-weight: 600;
    }}
    QGroupBox {{
        border: 1px solid {tokens["border"]};
        border-radius: 4px;
        margin-top: 8px;
        padding-top: 8px;
        font-weight: 600;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 4px;
    }}
    QStatusBar {{
        background-color: {tokens["status_bar_bg"]};
        color: {tokens["text"]};
        border-top: 1px solid {tokens["border"]};
    }}
    QStatusBar::item {{
        border: none;
    }}
    QProgressBar {{
        border: 1px solid {tokens["border"]};
        border-radius: 2px;
        text-align: center;
        background-color: {tokens["panel_bg"]};
        color: {tokens["text"]};
    }}
    QProgressBar::chunk {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 #5cb8ff, stop:1 #1e73d6);
    }}
    QSplitter::handle {{
        background-color: {tokens["border"]};
        width: 2px;
    }}
    """
    app.setStyleSheet(qss)
