# @file: src/ui/home/ops_tab_tutorial.py
# @brief: Ops Center Tab 7 rendering remote_guide.svg via QSvgWidget and Wi-Fi HTTP :8090 control command table.
# @exports: OpsTabTutorial

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from src.ui.home.home_theme import resolve_home_asset

try:
    from PySide6.QtSvgWidgets import QSvgWidget
except ImportError:  # pragma: no cover - runtime safety fallback
    QSvgWidget = None  # type: ignore[misc, assignment]

_CMD_ROWS = (
    ("STAND", "键盘 1 / L1+START", "进入固定站立姿态（已处于导航时自动退出导航）"),
    ("GAIT", "键盘 2 / R1+START", "进入步态平衡状态，允许移动或触发舞蹈动作"),
    ("FORWARD,<t> / BACKWARD,<t>", "W / S", "前进 / 后退（A / D 左右平移，Q / E 原地转向）"),
    ("DANCE,<别名>", "动作面板点击", "执行机载授权舞蹈动作（别名与机载列表自动同步）"),
    ("STOP", "空格 / B 键", "停止速度并恢复稳定站立（急停立即归零）"),
    ("PASSIVE", "趴下卸力按钮（需确认）", "阻尼卸力保护：仅在安全着地或架起时确认执行"),
)


class OpsTabTutorial(QWidget):
    """Tab 7 mirroring #tab-tutorial (remote_guide.svg + Wi-Fi HTTP :8090 guide table)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.has_svg_widget = False
        cols = QHBoxLayout(self); cols.setContentsMargins(0, 0, 0, 0); cols.setSpacing(12)

        # Left card: SVG remote diagram
        c_left = QFrame(self); c_left.setProperty("homeCard", True)
        ll = QVBoxLayout(c_left); ll.setContentsMargins(16, 12, 16, 12); ll.setSpacing(10)
        tl = QLabel("宇树物理遥控器按键图解", c_left); tl.setStyleSheet("font-size: 14px; font-weight: 700; color: #f9fafb;")
        ll.addWidget(tl)

        svg_wrap = QFrame(c_left); svg_wrap.setStyleSheet("background: rgba(0,0,0,102); border: 1px solid #1e293b; border-radius: 8px;")
        sl = QVBoxLayout(svg_wrap); sl.setContentsMargins(12, 12, 12, 12); sl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        svg_path = resolve_home_asset("remote_guide.svg")
        if QSvgWidget is not None and svg_path is not None and svg_path.is_file():
            self.svg_widget = QSvgWidget(str(svg_path), svg_wrap)
            if (rend := self.svg_widget.renderer()) is not None:
                rend.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
            self.svg_widget.setMinimumSize(460, 280)
            sl.addWidget(self.svg_widget, 1)
            self.has_svg_widget = True
        else:
            self.svg_widget = None
            fb = QLabel("未能加载遥控器矢量图解 (assets/remote_guide.svg)", svg_wrap)
            fb.setStyleSheet("color: #94a3b8; font-size: 13px;"); sl.addWidget(fb)
        ll.addWidget(svg_wrap, 1)

        # Right card: Sequence + command table
        c_right = QFrame(self); c_right.setProperty("homeCard", True)
        rl = QVBoxLayout(c_right); rl.setContentsMargins(16, 12, 16, 12); rl.setSpacing(10)
        tr = QLabel("操作顺序与 Wi-Fi HTTP 指令表", c_right); tr.setStyleSheet("font-size: 14px; font-weight: 700; color: #f9fafb;")
        seq = QLabel("<b>标准控制顺序：</b> 站立 (STAND) -&gt; 步态 (GAIT) -&gt; 移动 / 舞蹈 -&gt; 停止 (STOP)（日常控制走 Wi-Fi 局域网 HTTP :8090，无需 SSH 或 LoRa）", c_right)
        seq.setWordWrap(True); seq.setStyleSheet("font-size: 12px; color: #93c5fd;")
        rl.addWidget(tr); rl.addWidget(seq)

        tbl = QTableWidget(len(_CMD_ROWS), 3, c_right)
        tbl.setHorizontalHeaderLabels(["HTTP 指令", "对应快捷键 / 手柄", "功能说明"])
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        tbl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        tbl.verticalHeader().setVisible(False)
        tbl.setWordWrap(True)
        tbl.setStyleSheet("QTableWidget { background: rgba(15,23,42,140); border: 1px solid #1e293b; border-radius: 6px; gridline-color: #1e293b; color: #e2e8f0; } QHeaderView::section { background: #1e293b; color: #94a3b8; border: none; padding: 6px; font-weight: 700; }")
        hh = tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for row_idx, (cmd, key, desc) in enumerate(_CMD_ROWS):
            tbl.setRowHeight(row_idx, 46)
            tbl.setItem(row_idx, 0, QTableWidgetItem(cmd))
            tbl.setItem(row_idx, 1, QTableWidgetItem(key))
            item_desc = QTableWidgetItem(desc)
            if cmd == "PASSIVE":
                item_desc.setForeground(Qt.GlobalColor.red)
            tbl.setItem(row_idx, 2, item_desc)
        self.cmd_table = tbl
        rl.addWidget(tbl, 1)

        cols.addWidget(c_left, 1); cols.addWidget(c_right, 1)

    def on_activated(self) -> None: pass
    def on_deactivated(self) -> None: pass
    def cleanup(self) -> None: pass
