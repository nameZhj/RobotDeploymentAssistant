# @file: src/ui/shell/u_titlebar.py
# @brief: 32px top navigation header housing the LingCrew Stage lockup, 4 workspace tabs, and global actions.
# @exports: PAGE_DEFS, UTitlebar

from __future__ import annotations

from typing import Dict, Optional, Tuple
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QButtonGroup, QFrame, QHBoxLayout, QPushButton, QWidget

from src.ui.design_system.brand_assets import BRAND_LOCKUP_STAGE, make_brand_label
from src.ui.design_system.svg_icons import render_svg_icon
from src.ui.design_system.tokens import C_ON_ACCENT, C_TEXT_2, H_HEADER
from src.ui.design_system.u_buttons import UButton

# 网络配网 / License / 运维功能统一由主页「网络管理」承担，Studio 不再提供独立的系统设置页。
PAGE_DEFS: Tuple[Tuple[str, str], ...] = (
    ("choreography", "舞蹈编排"),
    ("formation", "队形规划"),
    ("mapping", "遥控建图"),
    ("monitoring", "表演监测"),
)

_PAGE_ICONS: Dict[str, str] = {
    "choreography": "dance",
    "formation": "group",
    "mapping": "chart",
    "monitoring": "pulse",
}


class UTitlebar(QFrame):
    """Exact 32px top shell bar housing workspace tabs and global toolbar actions."""

    pageSelected = Signal(str)
    deviceOverviewClicked = Signal()
    sceneMenuClicked = Signal()
    teleopToggleRequested = Signal(bool)
    helpMenuClicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("UTitlebar")
        self.setFixedHeight(H_HEADER)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 10, 0)
        layout.setSpacing(4)

        left_strip = QWidget(self)
        left_strip.setObjectName("uTitlebarLeft")
        left_strip.setStyleSheet("QWidget#uTitlebarLeft { background: transparent; border: none; }")
        left_lay = QHBoxLayout(left_strip)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(0)
        self._brand_widget = QFrame(left_strip)
        self._brand_widget.setFixedHeight(H_HEADER)
        self._brand_widget.setStyleSheet("QFrame { background: transparent; border: none; }")
        bl = QHBoxLayout(self._brand_widget)
        bl.setContentsMargins(10, 0, 12, 0)
        bl.addWidget(make_brand_label(BRAND_LOCKUP_STAGE, height_px=18, parent=self._brand_widget))
        left_lay.addWidget(self._brand_widget)

        self._btn_group = QButtonGroup(self)
        self._btn_group.setExclusive(True)
        self._tab_buttons: Dict[str, QPushButton] = {}
        for key, label in PAGE_DEFS:
            btn = QPushButton(label, left_strip)
            btn.setProperty("uNavTab", True)
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedHeight(H_HEADER)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setIcon(render_svg_icon(_PAGE_ICONS.get(key, "dance"), color=C_TEXT_2, size=15))
            btn.setIconSize(QSize(15, 15))
            btn.setMinimumWidth(btn.sizeHint().width() + 10)
            btn.clicked.connect(lambda _c=False, k=key: self.pageSelected.emit(k))
            self._btn_group.addButton(btn)
            self._tab_buttons[key] = btn
            left_lay.addWidget(btn)
        layout.addWidget(left_strip)

        layout.addStretch(1)

        self.btn_devices = UButton("设备总览", variant="ghost", size="xs", icon_name="bot", parent=self)
        self.btn_devices.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_devices.clicked.connect(self.deviceOverviewClicked.emit)
        layout.addWidget(self.btn_devices)

        self.btn_scene = UButton("场景配置", variant="ghost", size="xs", icon_name="stage", parent=self)
        self.btn_scene.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_scene.clicked.connect(self.sceneMenuClicked.emit)
        layout.addWidget(self.btn_scene)

        self.btn_teleop = UButton(
            "启动遥控", variant="device", size="xs", icon_name="control",
            tooltip="开启/关闭全局键盘遥控（W/A/S/D/Q/E/空格/1/2）", parent=self,
        )
        self.btn_teleop.setCheckable(True)
        self.btn_teleop.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_teleop.clicked.connect(lambda checked: self.teleopToggleRequested.emit(bool(checked)))
        layout.addWidget(self.btn_teleop)

        self.btn_help = UButton("帮助", variant="ghost", size="xs", icon_name="help", parent=self)
        self.btn_help.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_help.clicked.connect(self.helpMenuClicked.emit)
        layout.addWidget(self.btn_help)

        self.set_active_page("choreography")

    def set_teleop_active(self, active: bool) -> None:
        self.btn_teleop.blockSignals(True)
        self.btn_teleop.setChecked(bool(active))
        self.btn_teleop.setText("关闭遥控" if active else "启动遥控")
        self.btn_teleop.set_variant("danger" if active else "device")
        self.btn_teleop.blockSignals(False)

    def set_active_page(self, page_key: str) -> None:
        for k, btn in self._tab_buttons.items():
            active = (k == page_key)
            btn.setChecked(active)
            btn.setIcon(render_svg_icon(_PAGE_ICONS.get(k, "dance"), color=C_ON_ACCENT if active else C_TEXT_2, size=15))
