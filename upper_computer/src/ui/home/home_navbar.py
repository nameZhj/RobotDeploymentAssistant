# @file: src/ui/home/home_navbar.py
# @brief: Top glassmorphic navigation bar mirroring navbar.html with brand glow, fleet status pill, and action capsule.
# @exports: HomeNavbar

from __future__ import annotations

from typing import Any, Dict, Optional

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from src.ui.home.home_theme import resolve_home_asset


class _GradientBrandTitle(QWidget):
    """Paints the navbar brand title with a horizontal #ffffff -> #00f0ff gradient."""

    def __init__(self, text: str = "VSISLAB 机器人助手", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._text = text
        self._font = QFont("Microsoft YaHei UI", 14, QFont.Weight.Bold)
        self._font.setPixelSize(18)
        self._font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.5)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self._font)
        return QSize(fm.horizontalAdvance(self._text) + 6, max(28, fm.height() + 4))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setFont(self._font)
        grad = QLinearGradient(0.0, 0.0, float(max(1, self.width())), 0.0)
        grad.setColorAt(0.0, QColor("#ffffff"))
        grad.setColorAt(1.0, QColor("#00f0ff"))
        painter.setPen(QPen(QBrush(grad), 1.0))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._text)


def _rounded_logo_pixmap(size_px: int = 36, radius_px: int = 8) -> Optional[QPixmap]:
    asset = resolve_home_asset("app_icon.png")
    if asset is None:
        return None
    src = QPixmap(str(asset))
    if src.isNull():
        return None
    scaled = src.scaled(size_px, size_px, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
    out = QPixmap(size_px, size_px)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0.0, 0.0, float(size_px), float(size_px)), float(radius_px), float(radius_px))
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, scaled)
    painter.end()
    return out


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
            "QFrame#HomeNavbar { background-color: rgba(17, 24, 39, 217); "
            "border: none; border-bottom: 1px solid rgba(59, 130, 246, 51); }"
        )
        root = QHBoxLayout(self)
        root.setContentsMargins(24, 12, 24, 12)
        root.setSpacing(16)

        brand = QWidget(self)
        brand.setStyleSheet("background: transparent;")
        brand_lay = QHBoxLayout(brand)
        brand_lay.setContentsMargins(0, 0, 0, 0)
        brand_lay.setSpacing(12)
        logo = QLabel(brand)
        logo.setFixedSize(36, 36)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setStyleSheet("border-radius: 8px; background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #00d2ff, stop:1 #8b5cf6);")
        if (pix := _rounded_logo_pixmap(36, 8)) is not None:
            logo.setPixmap(pix)
        else:
            logo.setText("V")
        glow = QGraphicsDropShadowEffect(logo)
        glow.setBlurRadius(14)
        glow.setOffset(0, 0)
        glow.setColor(QColor(0, 210, 255, 110))
        logo.setGraphicsEffect(glow)
        brand_lay.addWidget(logo)
        brand_lay.addWidget(_GradientBrandTitle("VSISLAB 机器人助手", brand))
        root.addWidget(brand)
        root.addStretch(1)

        right = QHBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(14)

        status_zone = QFrame(self)
        status_zone.setStyleSheet(
            "QFrame { background-color: rgba(15, 23, 42, 184); "
            "border: 1px solid rgba(255, 255, 255, 20); border-radius: 10px; }"
        )
        sz_lay = QHBoxLayout(status_zone)
        sz_lay.setContentsMargins(6, 4, 6, 4)
        self._status_badge = QFrame(status_zone)
        self._status_badge.setToolTip("机器人连接状态")
        sb_lay = QHBoxLayout(self._status_badge)
        sb_lay.setContentsMargins(10, 3, 10, 3)
        sb_lay.setSpacing(7)
        self._status_dot = QFrame(self._status_badge)
        self._status_dot.setFixedSize(8, 8)
        self._status_label = QLabel("未连接", self._status_badge)
        sb_lay.addWidget(self._status_dot)
        sb_lay.addWidget(self._status_label)
        sz_lay.addWidget(self._status_badge)
        right.addWidget(status_zone)

        actions_zone = QFrame(self)
        actions_zone.setStyleSheet(
            "QFrame { background-color: rgba(0, 0, 0, 89); "
            "border: 1px solid rgba(255, 255, 255, 20); border-radius: 10px; }"
        )
        act_lay = QHBoxLayout(actions_zone)
        act_lay.setContentsMargins(12, 5, 12, 5)
        act_lay.setSpacing(10)

        self._btn_wizard = self._make_btn(
            actions_zone, "一键部署向导",
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(0, 210, 255, 51), stop:1 rgba(139, 92, 246, 51)); "
            "border: 1px solid rgba(0, 210, 255, 102); color: #00f0ff; font-weight: 600;",
        )
        self._btn_studio = self._make_btn(
            actions_zone, "舞台编导",
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(30, 111, 255, 89), stop:1 rgba(147, 51, 234, 89)); "
            "border: 1px solid rgba(96, 165, 250, 204); color: #93c5fd; font-weight: 700;",
            tooltip="打开舞台编导桌面工作台（含 3D 预览、建图导航、队形与任务链编排）",
        )
        studio_glow = QGraphicsDropShadowEffect(self._btn_studio)
        studio_glow.setBlurRadius(14)
        studio_glow.setOffset(0, 0)
        studio_glow.setColor(QColor(59, 130, 246, 95))
        self._btn_studio.setGraphicsEffect(studio_glow)

        self._btn_network = self._make_btn(
            actions_zone, "网络管理",
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(16, 185, 129, 56), stop:1 rgba(6, 182, 212, 56)); "
            "border: 1px solid rgba(52, 211, 153, 128); color: #6ee7b7; font-weight: 600;",
            tooltip="机器人网络与 Wi-Fi 无线连接配置管理",
        )
        self._btn_settings = self._make_btn(
            actions_zone, "设置 ▾",
            "background: rgba(31, 41, 55, 217); border: 1px solid rgba(59, 130, 246, 51); "
            "color: #00f0ff; font-weight: 600; padding: 6px 14px;",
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
            f"QPushButton {{ border-radius: 6px; min-height: 24px; font-size: 12px; padding: 5px 12px; {extra_css} }}"
            "QPushButton:hover { border-color: #00f0ff; }"
        )
        return btn

    @property
    def settings_button(self) -> QPushButton:
        return self._btn_settings

    def set_connection_status(self, state: str, text: str) -> None:
        pal = self._BADGE_STYLES.get(state, self._BADGE_STYLES["disconnected"])
        self._status_badge.setStyleSheet(
            f"QFrame {{ background-color: {pal['bg']}; border: 1px solid {pal['border']}; border-radius: 8px; }}"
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
