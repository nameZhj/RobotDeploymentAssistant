# @file: src/ui/home/home_navbar.py
# @brief: Top navigation bar displaying the LingCrew Stage lockup, fleet status pill, and action buttons.
# @exports: HomeNavbar

from __future__ import annotations

from typing import Dict, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from src.ui.design_system.brand_assets import BRAND_LOCKUP_STAGE, make_brand_label


class HomeNavbar(QFrame):
    """Top navigation bar mirroring web/components/navbar.html 1:1."""

    openWizardRequested = Signal()
    openStudioRequested = Signal()
    openOpsTabRequested = Signal(str)
    settingsMenuToggled = Signal()

    _BADGE_STYLES: Dict[str, Dict[str, str]] = {
        "connected": {
            "border": "rgba(34, 197, 94, 102)",
            "bg": "rgba(34, 197, 94, 31)",
            "fg": "#4ade80",
            "dot": "#10b981",
        },
        "disconnected": {
            "border": "rgba(239, 68, 68, 89)",
            "bg": "rgba(239, 68, 68, 26)",
            "fg": "#f87171",
            "dot": "#ef4444",
        },
        "warning": {
            "border": "rgba(245, 158, 11, 102)",
            "bg": "rgba(245, 158, 11, 31)",
            "fg": "#fbbf24",
            "dot": "#f59e0b",
        },
        "connecting": {
            "border": "rgba(245, 158, 11, 102)",
            "bg": "rgba(245, 158, 11, 31)",
            "fg": "#fbbf24",
            "dot": "#f59e0b",
        },
    }

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("HomeNavbar")
        self.setStyleSheet(
            "QFrame#HomeNavbar { background-color: #1D302E; "
            "border: none; border-bottom: 1px solid #3D514D; }"
        )
        root = QHBoxLayout(self)
        root.setContentsMargins(24, 12, 24, 12)
        root.setSpacing(16)

        brand = QWidget(self)
        brand.setStyleSheet("background: transparent;")
        brand_lay = QHBoxLayout(brand)
        brand_lay.setContentsMargins(0, 0, 0, 0)
        brand_lay.setSpacing(0)
        brand_lay.addWidget(make_brand_label(BRAND_LOCKUP_STAGE, height_px=28, parent=brand))
        root.addWidget(brand)
        root.addStretch(1)

        right = QHBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(14)

        self._status_badge = QFrame(self)
        self._status_badge.setToolTip("机器人连接状态")
        self._status_badge.setFixedHeight(36)
        sb_lay = QHBoxLayout(self._status_badge)
        sb_lay.setContentsMargins(12, 0, 12, 0)
        sb_lay.setSpacing(7)
        self._status_dot = QFrame(self._status_badge)
        self._status_dot.setFixedSize(8, 8)
        self._status_label = QLabel("未连接", self._status_badge)
        sb_lay.addWidget(self._status_dot)
        sb_lay.addWidget(self._status_label)
        right.addWidget(self._status_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        actions_zone = QFrame(self)
        actions_zone.setStyleSheet(
            "QFrame { background: transparent; border: none; }"
        )
        act_lay = QHBoxLayout(actions_zone)
        act_lay.setContentsMargins(0, 2, 0, 2)
        act_lay.setSpacing(8)

        self._btn_wizard = self._make_btn(
            actions_zone, "一键部署向导",
            "background: transparent; border: 1px solid #A79474; color: #F3DCB2; font-weight: 600;",
        )
        self._btn_studio = self._make_btn(
            actions_zone, "舞台编导",
            "background: #FFBE8C; border: 1px solid #FFBE8C; color: #2B211C; font-weight: 700;",
            tooltip="打开舞台编导桌面工作台（含 3D 预览、建图导航、队形与任务链编排）",
        )
        self._btn_network = self._make_btn(
            actions_zone, "网络管理",
            "background: #293F3B; border: 1px solid #3D514D; color: #F2F3EA; font-weight: 600;",
            tooltip="机器人网络与 Wi-Fi 无线连接配置管理",
        )
        self._btn_settings = self._make_btn(
            actions_zone, "设置 ▾",
            "background: transparent; border: 1px solid transparent; color: #B2C4BC; font-weight: 600; padding: 6px 12px;",
        )

        self._btn_wizard.clicked.connect(self.openWizardRequested.emit)
        self._btn_studio.clicked.connect(self.openStudioRequested.emit)
        self._btn_network.clicked.connect(lambda: self.openOpsTabRequested.emit("tab-network"))
        self._btn_settings.clicked.connect(self.settingsMenuToggled.emit)

        for btn in (self._btn_wizard, self._btn_studio, self._btn_network, self._btn_settings):
            act_lay.addWidget(btn)
        right.addWidget(actions_zone)
        root.addLayout(right)
        self.set_connection_status("disconnected", "未连接")

    @staticmethod
    def _make_btn(parent: QWidget, text: str, extra_css: str, tooltip: str = "") -> QPushButton:
        btn = QPushButton(text, parent)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if tooltip:
            btn.setToolTip(tooltip)
        btn.setStyleSheet(
            f"QPushButton {{ border-radius: 3px; min-height: 24px; font-size: 12px; padding: 5px 12px; {extra_css} }}"
            "QPushButton:hover { border-color: #FFBE8C; }"
        )
        return btn

    @property
    def settings_button(self) -> QPushButton:
        return self._btn_settings

    def set_connection_status(self, state: str, text: str) -> None:
        pal = self._BADGE_STYLES.get(state, self._BADGE_STYLES["disconnected"])
        self._status_badge.setStyleSheet(
            f"QFrame {{ background-color: {pal['bg']}; border: 1px solid {pal['border']}; border-radius: 3px; }}"
        )
        self._status_dot.setStyleSheet(
            f"QFrame {{ background-color: {pal['dot']}; border: none; border-radius: 4px; }}"
        )
        self._status_label.setText(text)
        self._status_label.setStyleSheet(
            f"QLabel {{ color: {pal['fg']}; font-size: 12px; font-weight: 600; background: transparent; border: none; }}"
        )

    def update_fleet_status(self, online_count: int, total_count: int) -> None:
        if total_count <= 0 or online_count <= 0:
            self.set_connection_status("disconnected", "未连接")
        elif online_count >= total_count:
            self.set_connection_status("connected", "已连接")
        else:
            self.set_connection_status("connected", f"已连接 ({online_count}/{total_count})")
