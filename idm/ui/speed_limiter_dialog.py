"""Global Speed Limiter configuration dialog."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .i18n import tr
from .icons import get_icon


class SpeedLimiterDialog(QDialog):
    """Global bandwidth limiter popup with quick speed presets."""

    def __init__(
        self,
        enabled: bool,
        kbps: int,
        icon_style: str = "classic",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Speed Limiter Settings")
        self.setWindowIcon(get_icon("speed_limiter", icon_style))
        self.setMinimumWidth(380)

        root = QVBoxLayout(self)
        self.enable_chk = QCheckBox(tr("chk_use_limiter"))
        self.enable_chk.setChecked(enabled)
        root.addWidget(self.enable_chk)

        form = QFormLayout()
        self.speed_spin = QSpinBox()
        self.speed_spin.setRange(8, 1_000_000)
        self.speed_spin.setSuffix(" KB/sec")
        self.speed_spin.setValue(max(8, kbps or 1024))
        self.speed_spin.setEnabled(enabled)
        form.addRow(tr("lbl_max_speed_kb"), self.speed_spin)
        root.addLayout(form)

        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Presets:"))
        for val, lbl in ((128, "128 KB/s"), (512, "512 KB/s"), (1024, "1 MB/s"), (5120, "5 MB/s")):
            b = QPushButton(lbl)
            b.clicked.connect(lambda _=False, v=val: self._apply_preset(v))
            preset_row.addWidget(b)
        root.addLayout(preset_row)

        btns = QHBoxLayout()
        btns.addStretch(1)
        ok_btn = QPushButton(tr("btn_ok"))
        ok_btn.setDefault(True)
        cancel_btn = QPushButton(tr("btn_cancel"))
        btns.addWidget(ok_btn)
        btns.addWidget(cancel_btn)
        root.addLayout(btns)

        self.enable_chk.toggled.connect(self.speed_spin.setEnabled)
        ok_btn.clicked.connect(self.accept)
        cancel_btn.clicked.connect(self.reject)

    def _apply_preset(self, kbps: int) -> None:
        self.enable_chk.setChecked(True)
        self.speed_spin.setValue(kbps)

    def result_values(self) -> tuple[bool, int]:
        return self.enable_chk.isChecked(), self.speed_spin.value()
