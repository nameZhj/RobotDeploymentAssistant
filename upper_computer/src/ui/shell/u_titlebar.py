# @file: src/ui/shell/u_titlebar.py
# @brief: 32px top navigation header housing the 4 core workspace tabs and global Device/Scene/Help actions.
# @exports: PAGE_DEFS, UTitlebar

from __future__ import annotations

from typing import Dict, Optional, Tuple
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from src.ui.design_system.tokens import C_BORDER, C_CARD, C_DANGER, C_OK, C_TEXT_2, C_WARN, H_HEADER
from src.ui.design_system.u_buttons import UButton

# 网络配网 / License / 运维功能统一由主页「网络管理」承担，Studio 不再提供独立的系统设置页。
PAGE_DEFS: Tuple[Tuple[str, str], ...] = (
    ("choreography", "舞蹈编排"),
    ("formation", "队形规划"),
    ("mapping", "遥控建图"),
    ("monitoring", "表演监测"),
)


class UTitlebar(QFrame):
    """Exact 32px top shell bar housing workspace tabs and global toolbar actions."""

    pageSelected = Signal(str)
    deviceOverviewClicked = Signal()
    sceneMenuClicked = Signal()
    teleopToggleRequested = Signal(bool)
    globalEstopClicked = Signal()
    clearEstopClicked = Signal()
    helpMenuClicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("UTitlebar")
        self.setFixedHeight(H_HEADER)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 10, 0)
        layout.setSpacing(6)

        self._btn_group = QButtonGroup(self)
        self._btn_group.setExclusive(True)
        self._tab_buttons: Dict[str, QPushButton] = {}
        for key, label in PAGE_DEFS:
            btn = QPushButton(label, self)
            btn.setProperty("uNavTab", True)
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedHeight(H_HEADER)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setMinimumWidth(btn.sizeHint().width() + 8)
            btn.clicked.connect(lambda _c=False, k=key: self.pageSelected.emit(k))
            self._btn_group.addButton(btn)
            self._tab_buttons[key] = btn
            layout.addWidget(btn)

        layout.addStretch(1)

        self.target_banner_lbl = QLabel("受控: 未配置", self)
        self.target_banner_lbl.setToolTip("当前全局受控目标（建图页严格仅控单机）")
        self.set_target_banner("受控: 未配置", "neutral")
        layout.addWidget(self.target_banner_lbl)

        self.btn_global_estop = UButton(
            "全队急停", variant="danger", size="xs", tooltip="无视当前勾选，向全部在线机器人下发全局急停", parent=self,
        )
        self.btn_global_estop.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_global_estop.clicked.connect(self.globalEstopClicked.emit)
        layout.addWidget(self.btn_global_estop)

        self.btn_clear_estop = UButton(
            "复位急停", variant="ghost", size="xs", tooltip="解除全部在线机器人的急停锁定 (CLEAR_ESTOP)", parent=self,
        )
        self.btn_clear_estop.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_clear_estop.clicked.connect(self.clearEstopClicked.emit)
        layout.addWidget(self.btn_clear_estop)

        self.btn_devices = UButton("设备总览", variant="default", size="xs", icon_name="robots", parent=self)
        self.btn_devices.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_devices.clicked.connect(self.deviceOverviewClicked.emit)
        layout.addWidget(self.btn_devices)

        self.btn_scene = UButton("场景配置", variant="default", size="xs", icon_name="map", parent=self)
        self.btn_scene.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_scene.clicked.connect(self.sceneMenuClicked.emit)
        layout.addWidget(self.btn_scene)

        self.btn_teleop = UButton(
            "启动遥控", variant="default", size="xs", tooltip="开启/关闭全局键盘遥控（W/A/S/D/Q/E/空格/1/2）", parent=self,
        )
        self.btn_teleop.setCheckable(True)
        self.btn_teleop.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_teleop.clicked.connect(lambda checked: self.teleopToggleRequested.emit(bool(checked)))
        layout.addWidget(self.btn_teleop)

        self.btn_help = UButton("帮助", variant="ghost", size="xs", parent=self)
        self.btn_help.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_help.clicked.connect(self.helpMenuClicked.emit)
        layout.addWidget(self.btn_help)

        self.set_active_page("choreography")

    def set_target_banner(self, text: str, tone: str = "neutral") -> None:
        colors = {"ok": C_OK, "warn": C_WARN, "danger": C_DANGER, "neutral": C_TEXT_2}
        fg = colors.get(tone, C_TEXT_2)
        bd = fg if tone in ("ok", "warn", "danger") else C_BORDER
        self.target_banner_lbl.setText(text)
        self.target_banner_lbl.setStyleSheet(
            f"color: {fg}; background: {C_CARD}; border: 1px solid {bd}; "
            "border-radius: 4px; padding: 2px 8px; font-size: 11px; font-weight: 600;"
        )

    def set_teleop_active(self, active: bool) -> None:
        self.btn_teleop.blockSignals(True)
        self.btn_teleop.setChecked(bool(active))
        self.btn_teleop.setText("关闭遥控" if active else "启动遥控")
        self.btn_teleop.set_variant("danger" if active else "default")
        self.btn_teleop.blockSignals(False)

    def set_active_page(self, page_key: str) -> None:
        btn = self._tab_buttons.get(page_key)
        if btn is not None:
            btn.setChecked(True)
