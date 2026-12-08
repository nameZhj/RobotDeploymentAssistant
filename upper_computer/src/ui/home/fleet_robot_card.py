# @file: src/ui/home/fleet_robot_card.py
# @brief: Individual robot card widget displaying selection state, hover remove button, status pills, identity rebind, and E-Stop reset.
# @exports: MOTION_STATE_LABELS, format_motion_state_cn, FleetRobotCard

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

MOTION_STATE_LABELS: Dict[str, str] = {
    "PASSIVE": "已卸力", "STAND": "站立中", "STANDING": "站立中", "GAIT": "步态就绪",
    "NAV_ACTIVE": "导航步态", "DANCE": "舞蹈中", "DANCING": "舞蹈中", "ESTOP": "已急停",
    "FAULT": "异常锁定", "MANUAL_OVERRIDE": "手柄接管",
}
_PILLS: Dict[str, Tuple[str, str, bool]] = {
    "neutral": ("rgba(148, 163, 184, 36)", "#9ca3af", False),
    "ok": ("rgba(16, 185, 129, 41)", "#34d399", False),
    "warn": ("rgba(245, 158, 11, 46)", "#fbbf24", False),
    "fatal": ("rgba(239, 68, 68, 61)", "#f87171", True),
}


def format_motion_state_cn(motion_state: Any, active_dance: Any = "") -> str:
    """Convert onboard motion state enum or active dance name to display label."""
    if active_dance:
        return str(active_dance)
    key = str(motion_state or "").strip().upper()
    return MOTION_STATE_LABELS.get(key, key)


class _ManagedCheckBox(QCheckBox):
    """Checkbox whose check state stays synchronized strictly by FleetTargetBanner."""

    def nextCheckState(self) -> None:
        return


class FleetRobotCard(QFrame):
    """Selectable card for one robot endpoint in FleetTargetBanner."""

    cardClicked = Signal(str, bool)
    removeRequested = Signal(str)
    confirmIdentityRequested = Signal(str)
    clearEstopRequested = Signal(str)

    def __init__(
        self, robot: Dict[str, Any], index: int, selected: bool,
        health: Optional[Dict[str, Any]] = None, parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.robot_id = str(robot.get("id") or "").strip().upper()
        self.robot_ip = str(robot.get("ip") or "").strip()
        self.robot_port = int(robot.get("port") or 8090)
        self._index, self._selected, self._health = index, bool(selected), health
        self.setObjectName("FleetRobotCard")
        self.setMinimumWidth(148)
        self.setMaximumWidth(220)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(3)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self._checkbox = _ManagedCheckBox(self)
        self._checkbox.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._checkbox.setStyleSheet(
            "QCheckBox::indicator { width: 14px; height: 14px; border-radius: 3px; border: 1px solid rgba(148,163,184,140); background: rgba(15,23,42,180); }"
            "QCheckBox::indicator:checked { background: #00d2ff; border-color: #00f0ff; }"
        )
        self._checkbox.clicked.connect(lambda: self.cardClicked.emit(self.robot_id, True))
        lbl_role = QLabel("机器人", self)
        lbl_role.setStyleSheet("color: #9ca3af; font-size: 11px; background: transparent; border: none;")

        self._btn_remove = QPushButton("✕", self)
        self._btn_remove.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_remove.setFixedSize(20, 20)
        self._btn_remove.setToolTip(f"移除 Robot {self.robot_id}")
        self._btn_remove.setStyleSheet(
            "QPushButton { background: transparent; border: none; color: #9ca3af; font-size: 12px; padding: 0; border-radius: 4px; }"
            "QPushButton:hover { background: rgba(239, 68, 68, 60); color: #f87171; }"
        )
        self._btn_remove.setVisible(False)
        self._btn_remove.clicked.connect(lambda: self.removeRequested.emit(self.robot_id))
        for w in (self._checkbox, lbl_role):
            top.addWidget(w)
        top.addStretch(1)
        top.addWidget(self._btn_remove)
        root.addLayout(top)

        self._id_lbl = QLabel(f"Robot {self.robot_id}", self)
        self._id_lbl.setStyleSheet("color: #f9fafb; font-size: 17px; font-weight: 700; background: transparent; border: none;")
        root.addWidget(self._id_lbl)

        ip_text = (f"{self.robot_ip}:{self.robot_port}" if self.robot_port != 8090 else self.robot_ip) if self.robot_ip else "未配置 IP"
        self._ip_lbl = QLabel(ip_text, self)
        self._ip_lbl.setStyleSheet("color: #94a3b8; font-size: 11px; font-family: Consolas, monospace; background: transparent; border: none;")
        self._ip_lbl.setToolTip(f"http://{self.robot_ip}:{self.robot_port}" if self.robot_ip else "未配置设备 IP")
        root.addWidget(self._ip_lbl)

        sub = QHBoxLayout()
        sub.setContentsMargins(0, 0, 0, 0)
        self._online_lbl = QLabel(self)
        self._online_lbl.setStyleSheet("color: #9ca3af; font-size: 11px; background: transparent; border: none;")
        self._shortcut_lbl = QLabel(self)
        self._shortcut_lbl.setStyleSheet("color: #6b7280; font-size: 11px; font-family: Consolas, monospace; background: transparent; border: none;")
        sub.addWidget(self._online_lbl)
        sub.addStretch(1)
        sub.addWidget(self._shortcut_lbl)
        root.addLayout(sub)

        self._state_wrap = QWidget(self)
        self._state_wrap.setStyleSheet("background: transparent;")
        self._state_lay = QVBoxLayout(self._state_wrap)
        self._state_lay.setContentsMargins(0, 4, 0, 0)
        self._state_lay.setSpacing(4)
        root.addWidget(self._state_wrap)
        self.update_state(index=index, selected=selected, health=health)

    def update_state(self, index: int, selected: bool, health: Optional[Dict[str, Any]] = None) -> None:
        self._index, self._selected, self._health = index, bool(selected), health
        self._checkbox.setChecked(self._selected)
        self._shortcut_lbl.setText(f"Ctrl+{index + 1}")
        tag = "检测中" if health is None else ("已连接" if health.get("online") else "未连接")
        self._online_lbl.setText(tag)
        self._apply_card_style()
        self._rebuild_state_row()

    def _apply_card_style(self) -> None:
        locked = bool(self._health and self._health.get("safety_locked"))
        sel_bg = "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(0, 210, 255, 64), stop:1 rgba(15, 23, 42, 242))"
        bg = sel_bg if self._selected else "rgba(30, 41, 59, 128)"
        border = "rgba(239, 68, 68, 217)" if locked else ("#00f0ff" if self._selected else "rgba(59, 130, 246, 51)")
        self.setStyleSheet(
            f"QFrame#FleetRobotCard {{ background: {bg}; border: 1px solid {border}; border-radius: 8px; }}"
            "QFrame#FleetRobotCard:hover { background: rgba(0, 210, 255, 31); border-color: #00f0ff; }"
        )

    def _add_pill_row(self, text: str, variant: str, btn_text: str = "", btn_slot: Any = None) -> None:
        row = QWidget(self._state_wrap)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(4)
        bg, fg, bold = _PILLS.get(variant, _PILLS["neutral"])
        pill = QLabel(text, row)
        pill.setStyleSheet(
            f"QLabel {{ background-color: {bg}; color: {fg}; border: none; border-radius: 4px; "
            f"padding: 1px 5px; font-size: 10px; font-family: Consolas, monospace; font-weight: {'700' if bold else '500'}; }}"
        )
        rl.addWidget(pill)
        if btn_text and btn_slot is not None:
            btn = QPushButton(btn_text, row)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                "QPushButton { background: rgba(255,255,255,24); border: 1px solid rgba(255,255,255,45); color: #f9fafb; "
                "border-radius: 4px; padding: 1px 6px; font-size: 10px; } QPushButton:hover { border-color: #00f0ff; color: #00f0ff; }"
            )
            btn.clicked.connect(btn_slot)
            rl.addWidget(btn)
        rl.addStretch(1)
        self._state_lay.addWidget(row)

    def _rebuild_state_row(self) -> None:
        while self._state_lay.count() > 0:
            item = self._state_lay.takeAt(0)
            if item.widget() is not None:
                w = item.widget()
                w.setParent(None)
                w.deleteLater()
        h = self._health
        if not h or not h.get("online"):
            self._state_wrap.setVisible(False)
            return

        mode_txt = format_motion_state_cn(h.get("motion_state"), h.get("active_dance"))
        if mode_txt:
            variant = "fatal" if h.get("safety_locked") else ("ok" if str(h.get("motion_state") or "").upper() in ("GAIT", "NAV_ACTIVE", "STAND", "STANDING") else "neutral")
            self._add_pill_row(mode_txt, variant)
        if h.get("identity_conflict"):
            self._add_pill_row("身份冲突(IP漂移)", "fatal", "确认重绑", lambda: self.confirmIdentityRequested.emit(self.robot_id))
        if h.get("estop_locked"):
            self._add_pill_row("急停锁定", "fatal", "复位", lambda: self.clearEstopRequested.emit(self.robot_id))
        faults = h.get("active_faults") or []
        if h.get("safety_locked") or any(isinstance(f, dict) and f.get("level") in ("ERROR", "FATAL") for f in faults):
            self._add_pill_row("异常告警", "fatal")
        self._state_wrap.setVisible(self._state_lay.count() > 0)

    def enterEvent(self, event: Any) -> None:
        self._btn_remove.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:
        self._btn_remove.setVisible(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            mods = event.modifiers()
            self.cardClicked.emit(self.robot_id, bool(mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier)))
            event.accept()
            return
        super().mousePressEvent(event)
