# @file: src/ui/shell/studio_fleet_card.py
# @brief: Compact 36px outer-bar robot card showing ID, IP underneath, & checkbox with click-to-toggle selection.
# @exports: StudioFleetCard

from __future__ import annotations

from typing import Any, Dict, Optional
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QCheckBox, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QVBoxLayout, QWidget

from src.ui.design_system.tokens import C_ACCENT, C_BASE, C_CONTROL, C_CONTROL_HOVER, C_DANGER, C_PANEL, C_TEXT_1, C_TEXT_2, C_TEXT_3, LINE, LINE_STRONG
from src.ui.mapping.nav_relocalize_helper import format_motion_state_cn


class StudioFleetCard(QFrame):
    """Compact sleek 26px robot selector pill (checkbox + model label + subtle remove)."""

    toggled = Signal(str)
    removeClicked = Signal(str)
    rebindClicked = Signal(str)
    clearEstopClicked = Signal(str)

    def __init__(
        self,
        robot: Dict[str, Any],
        selected: bool,
        health: Optional[Dict[str, Any]] = None,
        conflict: Optional[Dict[str, Any]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.robot_id = str(robot.get("id") or "").strip().upper()
        self.robot_ip = str(robot.get("ip") or "").strip()
        self._has_conflict, self._estop_locked = False, False

        self.setObjectName("StudioFleetPill")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(36)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(7, 0, 5, 0)
        lay.setSpacing(5)

        self.chk = QCheckBox(self)
        self.chk.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.chk.setStyleSheet(
            "QCheckBox { spacing: 0px; background: transparent; }"
            f"QCheckBox::indicator {{ width: 13px; height: 13px; border-radius: 2px; border: 1px solid {LINE_STRONG}; background: {C_BASE}; }}"
            f"QCheckBox::indicator:checked {{ background: {C_ACCENT}; border-color: {C_ACCENT}; }}"
        )
        self.chk.clicked.connect(lambda _c: self.toggled.emit(self.robot_id))

        info_wrap = QWidget(self)
        info_wrap.setStyleSheet("background: transparent;")
        info_lay = QVBoxLayout(info_wrap)
        info_lay.setContentsMargins(0, 1, 0, 1)
        info_lay.setSpacing(0)

        self._model_lbl = QLabel("", info_wrap)
        self._ip_lbl = QLabel("", info_wrap)
        self._ip_lbl.setStyleSheet(f"color: {C_TEXT_2}; font-size: 9px; font-family: Consolas, monospace; background: transparent;")
        info_lay.addWidget(self._model_lbl)
        info_lay.addWidget(self._ip_lbl)

        rm_btn = QPushButton("×", self)
        rm_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        rm_btn.setFixedSize(14, 14)
        rm_btn.setToolTip(f"移除 G1-{self.robot_id}")
        rm_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {C_TEXT_3}; border: none; font-size: 12px; font-weight: 600; padding: 0px; }}"
            f"QPushButton:hover {{ color: {C_DANGER}; }}"
        )
        rm_btn.clicked.connect(lambda: self.removeClicked.emit(self.robot_id))

        lay.addWidget(self.chk)
        lay.addWidget(info_wrap)
        lay.addWidget(rm_btn)
        self.update_state(robot, selected, health=health, conflict=conflict)

    def update_state(
        self, robot: Dict[str, Any], selected: bool, health: Optional[Dict[str, Any]] = None, conflict: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Refresh selection state, IP, health/fault styling, and tooltip in-place without recreating widgets."""
        self.robot_ip = str(robot.get("ip") or "").strip()
        h = health if isinstance(health, dict) else {}
        self._has_conflict = bool(conflict) or bool(h.get("identity_conflict"))
        self._estop_locked = bool(h.get("estop_locked"))
        alert = bool(h.get("safety_locked")) or self._estop_locked or self._has_conflict

        bg = C_CONTROL if selected else C_PANEL
        bg_hover = C_CONTROL_HOVER if selected else C_CONTROL
        border = C_DANGER if alert else (LINE_STRONG if selected else LINE)
        left_bd = C_DANGER if alert else (C_ACCENT if selected else border)
        hover_border = C_DANGER if alert else (C_ACCENT if selected else LINE_STRONG)
        self.setStyleSheet(
            f"#StudioFleetPill {{ background: {bg}; border: 1px solid {border}; border-left: 2px solid {left_bd}; border-radius: 3px; }}"
            f"#StudioFleetPill:hover {{ background: {bg_hover}; border-color: {hover_border}; }}"
        )
        self.chk.blockSignals(True); self.chk.setChecked(selected); self.chk.blockSignals(False)
        self._model_lbl.setText(f"G1-{self.robot_id}")
        self._model_lbl.setStyleSheet(f"color: {C_TEXT_1}; font-size: 11px; font-weight: {'700' if selected else '500'}; background: transparent;")
        self._ip_lbl.setText(self.robot_ip or "未配置 IP")

        online = bool(h.get("online"))
        state_s = "在线" if online else ("离线" if h else "检测中")
        mode_s = format_motion_state_cn(str(h.get("motion_state") or ""), str(h.get("active_dance") or ""))
        extra_s = f" · {mode_s}" if (online and mode_s) else ""
        warn_s = "\n⚠ 设备存在急停/安全锁定或身份冲突，右键可快速复位或重绑" if alert else ""
        self.setToolTip(f"G1-{self.robot_id} ({self.robot_ip or '未配IP'}) · {state_s}{extra_s}\n点击选中/取消选中{warn_s}")

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggled.emit(self.robot_id)
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton and (self._estop_locked or self._has_conflict):
            menu = QMenu(self)
            a_rebind = menu.addAction("确认重绑设备指纹") if self._has_conflict else None
            a_clear = menu.addAction("复位急停锁定 (CLEAR_ESTOP)") if self._estop_locked else None
            chosen = menu.exec(event.globalPosition().toPoint())
            if chosen is not None and chosen == a_rebind:
                self.rebindClicked.emit(self.robot_id)
            elif chosen is not None and chosen == a_clear:
                self.clearEstopClicked.emit(self.robot_id)
            event.accept()
            return
        super().mousePressEvent(event)
