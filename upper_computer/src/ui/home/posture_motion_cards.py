# @file: src/ui/home/posture_motion_cards.py
# @brief: Left-column PostureControlCard (2x2 posture grid) and MotionDpadCard (3x3 D-Pad, Q/E turn, custom command bar).
# @exports: PostureControlCard, MotionDpadCard

from __future__ import annotations

from typing import Any, Dict, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget


class _HomeCmdButton(QPushButton):
    """Teleop-aware button supporting keyActive highlight and safe leave cancellation."""

    mouseLeft = Signal()

    def __init__(self, danger: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._danger = danger
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("keyActive", False)
        self._apply_style()

    def _apply_style(self) -> None:
        if self._danger:
            self.setStyleSheet(
                "QPushButton { background: rgba(255, 150, 143, 36); border: 1px solid rgba(255, 150, 143, 96); "
                "border-radius: 3px; padding: 6px 8px; color: #FF968F; }"
                "QPushButton:hover { background: rgba(255, 150, 143, 72); border-color: #FF968F; }"
                "QPushButton[keyActive=\"true\"] { background: rgba(255, 150, 143, 120); border-color: #FF968F; }"
            )
        else:
            self.setStyleSheet(
                "QPushButton { background: rgba(41, 63, 59, 160); border: 1px solid rgba(130, 150, 141, 51); "
                "border-radius: 3px; padding: 6px 8px; color: #f1f5f9; }"
                "QPushButton:hover { background: rgba(255, 190, 140, 44); border-color: #FFBE8C; }"
                "QPushButton[keyActive=\"true\"] { background: rgba(255, 190, 140, 96); border-color: #FFBE8C; }"
            )

    def set_key_active(self, active: bool) -> None:
        if bool(self.property("keyActive")) != bool(active):
            self.setProperty("keyActive", bool(active))
            self.style().polish(self)

    def set_variant(self, variant: str) -> None:
        self.set_key_active(str(variant or "default") != "default")

    def leaveEvent(self, event: Any) -> None:
        self.mouseLeft.emit()
        super().leaveEvent(event)


def _transparent_lbl(text: str, css: str, parent: QWidget) -> QLabel:
    lbl = QLabel(text, parent)
    lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
    lbl.setStyleSheet(f"{css} background: transparent; border: none;")
    return lbl


def _card_header(parent: QFrame, title: str) -> QVBoxLayout:
    parent.setProperty("homeCard", True)
    lay = QVBoxLayout(parent)
    lay.setContentsMargins(14, 12, 14, 12)
    lay.setSpacing(10)
    hdr = QLabel(title, parent)
    hdr.setStyleSheet("font-size: 14px; font-weight: 700; color: #F2F3EA;")
    lay.addWidget(hdr)
    return lay


class PostureControlCard(QFrame):
    """Left-top 2x2 posture command grid mirroring tab_robot_control.html L55-89."""

    commandTriggered = Signal(str)

    _SPECS = (
        (0, 0, "1", "解锁站立", "退出导航并站立", "STAND", "1", False, "", "#FFBE8C"),
        (0, 1, "2", "激活步态", "退出导航进入遥控", "GAIT", "2", False, "", "#FFBE8C"),
        (1, 0, "!", "趴下卸力", "阻尼保护（需点击确认）", "PASSIVE", "", False, "趴下卸力（仅支持点击按钮并在确认后执行）", "#ff6b6b"),
        (1, 1, "空格", "全队急停", "向全部机器人下发急停", "STOP", "Space", True, "", "#FF968F"),
    )

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("PostureControlCard")
        self._key_btns: Dict[str, _HomeCmdButton] = {}
        root = _card_header(self, "基础姿态")
        grid = QGridLayout()
        grid.setSpacing(6)
        for row, col, badge_txt, title_txt, sub_txt, cmd, key_tok, danger, tip, badge_fg in self._SPECS:
            btn = _HomeCmdButton(danger=danger, parent=self)
            btn.setMinimumHeight(48)
            if tip:
                btn.setToolTip(tip)
            b_lay = QHBoxLayout(btn)
            b_lay.setContentsMargins(9, 6, 9, 6)
            b_lay.setSpacing(8)
            badge = _transparent_lbl(
                badge_txt,
                f"background: rgba(0,0,0,102); border: 1px solid rgba(130, 150, 141, 51); border-radius: 3px; "
                f"color: {badge_fg}; font-family: Consolas, monospace; font-size: 11px; font-weight: 700; padding: 2px 5px;",
                btn,
            )
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setMinimumWidth(22)
            info = QWidget(btn)
            info.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            info.setStyleSheet("background: transparent;")
            il = QVBoxLayout(info)
            il.setContentsMargins(0, 0, 0, 0)
            il.setSpacing(1)
            il.addWidget(_transparent_lbl(title_txt, f"font-size: 12px; font-weight: 700; color: {'#FF968F' if danger else '#f1f5f9'};", info))
            il.addWidget(_transparent_lbl(sub_txt, "font-size: 10px; color: #7F968C;", info))
            b_lay.addWidget(badge)
            b_lay.addWidget(info, 1)
            btn.clicked.connect(lambda _=False, c=cmd: self.commandTriggered.emit(c))
            if key_tok:
                self._key_btns[key_tok] = btn
            grid.addWidget(btn, row, col)
        root.addLayout(grid)

    def pad_buttons(self) -> Dict[str, _HomeCmdButton]:
        return dict(self._key_btns)

    def set_key_active(self, key_name: str, active: bool) -> None:
        if (btn := self._key_btns.get(key_name)) is not None:
            btn.set_key_active(active)


class MotionDpadCard(QFrame):
    """Left-bottom 3x3 D-Pad, Q/E turn row, and custom command input bar."""

    holdPressed = Signal(str)
    holdReleased = Signal(str)
    emergencyStopClicked = Signal()
    customCommandSubmitted = Signal(str)

    _DPAD_SPECS = (
        (0, 1, "▲", "W", "w", "前进 (W)", False),
        (1, 0, "◀", "A", "a", "向左平移 (A)", False),
        (1, 1, "■", "Space", "Space", "全队急停 (空格)", True),
        (1, 2, "▶", "D", "d", "向右平移 (D)", False),
        (2, 1, "▼", "S", "s", "后退 (S)", False),
    )

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("MotionDpadCard")
        self._key_btns: Dict[str, _HomeCmdButton] = {}
        root = _card_header(self, "移动与转向控制")

        dpad_wrap = QHBoxLayout()
        dpad_wrap.addStretch(1)
        dpad_grid = QGridLayout()
        dpad_grid.setSpacing(6)
        for r, c, icon_txt, key_txt, tok, tip, danger in self._DPAD_SPECS:
            btn = _HomeCmdButton(danger=danger, parent=self)
            btn.setFixedSize(72, 64)
            btn.setToolTip(tip)
            vl = QVBoxLayout(btn)
            vl.setContentsMargins(4, 4, 4, 4)
            vl.setSpacing(1)
            vl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ic = _transparent_lbl(icon_txt, "font-size: 18px; color: #ffffff;", btn)
            ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            kl = _transparent_lbl(key_txt, f"font-size: 11px; font-weight: 700; font-family: Consolas, monospace; color: {'#FF968F' if danger else '#FFBE8C'};", btn)
            kl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            vl.addWidget(ic)
            vl.addWidget(kl)
            if danger:
                btn.clicked.connect(self.emergencyStopClicked.emit)
            else:
                self._bind_hold_btn(btn, tok)
            self._key_btns[tok] = btn
            dpad_grid.addWidget(btn, r, c)
        dpad_wrap.addLayout(dpad_grid)
        dpad_wrap.addStretch(1)
        root.addLayout(dpad_wrap, 1)

        turn_row = QHBoxLayout()
        turn_row.setSpacing(8)
        for icon_txt, label_txt, tok, tip in (
            ("↺", "左转 (Q)", "q", "原地左转 (Q)"),
            ("↻", "右转 (E)", "e", "原地右转 (E)"),
        ):
            btn = _HomeCmdButton(danger=False, parent=self)
            btn.setMinimumHeight(38)
            btn.setToolTip(tip)
            hl = QHBoxLayout(btn)
            hl.setContentsMargins(8, 6, 8, 6)
            hl.setSpacing(6)
            hl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hl.addWidget(_transparent_lbl(icon_txt, "font-size: 16px; color: #FFBE8C;", btn))
            hl.addWidget(_transparent_lbl(label_txt, "font-size: 13px; font-weight: 600; color: #f1f5f9;", btn))
            self._bind_hold_btn(btn, tok)
            self._key_btns[tok] = btn
            turn_row.addWidget(btn, 1)
        root.addLayout(turn_row)

        cmd_bar = QFrame(self)
        cmd_bar.setStyleSheet("QFrame { background-color: rgba(29, 48, 46, 230); border: 1px solid rgba(130, 150, 141, 51); border-radius: 3px; }")
        cl = QHBoxLayout(cmd_bar)
        cl.setContentsMargins(8, 3, 4, 3)
        cl.setSpacing(6)
        self.prefix_lbl = QLabel("ALL|", cmd_bar)
        self.prefix_lbl.setStyleSheet("color: #FFBE8C; font-family: Consolas, monospace; font-size: 12px; font-weight: 700; background: transparent; border: none;")
        self.custom_input = QLineEdit(cmd_bar)
        self.custom_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.custom_input.setPlaceholderText("自定义指令")
        self.custom_input.setStyleSheet("QLineEdit { background: transparent; border: none; padding: 4px 2px; color: #F2F3EA; font-size: 12px; }")
        self.custom_input.returnPressed.connect(self._submit_custom)
        self.btn_send = QPushButton("发送", cmd_bar)
        self.btn_send.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_send.setProperty("homeBtn", "primary")
        self.btn_send.setStyleSheet("padding: 4px 12px; font-size: 12px;")
        self.btn_send.clicked.connect(self._submit_custom)
        cl.addWidget(self.prefix_lbl)
        cl.addWidget(self.custom_input, 1)
        cl.addWidget(self.btn_send)
        root.addWidget(cmd_bar)

    def _bind_hold_btn(self, btn: _HomeCmdButton, tok: str) -> None:
        btn.pressed.connect(lambda t=tok: self.holdPressed.emit(t))
        btn.released.connect(lambda t=tok: self.holdReleased.emit(t))
        btn.mouseLeft.connect(lambda t=tok: self.holdReleased.emit(t))

    def _submit_custom(self) -> None:
        cmd = self.custom_input.text().strip()
        self.custom_input.clearFocus()
        if cmd:
            self.custom_input.clear()
            self.customCommandSubmitted.emit(cmd)

    def pad_buttons(self) -> Dict[str, _HomeCmdButton]:
        return dict(self._key_btns)

    def set_key_active(self, key_name: str, active: bool) -> None:
        if (btn := self._key_btns.get(key_name)) is not None:
            btn.set_key_active(active)

    def set_target_prefix(self, text: str) -> None:
        self.prefix_lbl.setText(str(text or "ALL|"))

    def clear_input_focus(self) -> None:
        self.custom_input.clearFocus()
