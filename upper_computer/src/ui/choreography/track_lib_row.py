# @file: src/ui/choreography/track_lib_row.py
# @brief: Trajectory Library row widget with visibility checkbox, drag-drop, edit, and delete controls.
# @exports: TrajectoryRowWidget

from __future__ import annotations

import json
from typing import Optional
from PySide6.QtCore import QMimeData, QPoint, Qt, Signal
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QWidget,
)

from src.domain.trajectory_entities import TrajectoryEntity
from src.ui.design_system.tokens import (
    C_ACCENT,
    C_ACCENT_DIM,
    C_CARD,
    C_CONTROL_HOVER,
    C_TEXT_1,
    C_TEXT_2,
    FONT_MONO,
    LINE,
)
from src.ui.design_system.u_buttons import UIconButton


class TrajectoryRowWidget(QFrame):
    """Saved trajectory card featuring map visibility checkbox, edit/delete actions, and Qt drag-to-timeline."""

    editRequested = Signal(int)
    deleteRequested = Signal(int)
    visibilityToggled = Signal(int, bool)
    clicked = Signal(int)

    def __init__(
        self,
        traj: TrajectoryEntity,
        mime_type: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.traj = traj
        self._mime_type = mime_type
        self._drag_start: Optional[QPoint] = None
        self.setFixedHeight(34)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.set_selected(False)
        hl = QHBoxLayout(self)
        hl.setContentsMargins(6, 0, 4, 0)
        hl.setSpacing(4)

        self.vis_chk = QCheckBox(self)
        self.vis_chk.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.vis_chk.setChecked(traj.visible_on_map)
        self.vis_chk.setToolTip("显示 / 隐藏该轨迹在 2D/3D 地图上的预览")
        self.vis_chk.toggled.connect(lambda ch: self.visibilityToggled.emit(self.traj.id or 0, ch))
        hl.addWidget(self.vis_chk)

        no_lbl = QLabel(f"#{traj.no}", self)
        no_lbl.setStyleSheet(f"font-family: {FONT_MONO}; font-size: 11px; color: {C_TEXT_2}; border: none;")
        hl.addWidget(no_lbl)

        name_lbl = QLabel(traj.name, self)
        name_lbl.setStyleSheet(f"font-size: 12px; color: {C_TEXT_1}; border: none;")
        hl.addWidget(name_lbl, 1)

        edit_b = UIconButton("edit", tooltip="编辑 2D 样条", size=20, color=C_TEXT_2, parent=self)
        edit_b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        edit_b.clicked.connect(lambda: self.editRequested.emit(self.traj.id or 0))
        hl.addWidget(edit_b)

        del_b = UIconButton("trash", tooltip="删除轨迹", size=20, color=C_TEXT_2, parent=self)
        del_b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        del_b.clicked.connect(lambda: self.deleteRequested.emit(self.traj.id or 0))
        hl.addWidget(del_b)

    def set_selected(self, selected: bool) -> None:
        bg = C_ACCENT_DIM if selected else C_CARD
        border = C_ACCENT if selected else LINE
        self.setStyleSheet(
            f"TrajectoryRowWidget {{ background: {bg}; border: 1px solid {border}; border-radius: 4px; }}"
            f"TrajectoryRowWidget:hover {{ background: {C_ACCENT_DIM if selected else C_CONTROL_HOVER}; }}"
        )

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag_start = e.position().toPoint()
            self.clicked.emit(self.traj.id or 0)
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e) -> None:
        if self._drag_start and (e.position().toPoint() - self._drag_start).manhattanLength() >= 6:
            drag = QDrag(self)
            mime = QMimeData()
            payload = {
                "block_type": "trajectory",
                "ref_id": self.traj.id or 0,
                "code_no": str(self.traj.no),
                "title": self.traj.name,
                "duration": float(self.traj.duration),
            }
            mime.setData(self._mime_type, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.CopyAction)
            self._drag_start = None

    def mouseDoubleClickEvent(self, _e) -> None:
        self.editRequested.emit(self.traj.id or 0)
