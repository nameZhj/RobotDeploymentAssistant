# @file: src/ui/choreography/action_lib_widgets.py
# @brief: Draggable action row and collapsible homepage-style action group card for ActionLibPanel.
# @exports: format_action_display_name, has_bound_npz, DraggableActionRow, ActionGroupCard

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Optional
from PySide6.QtCore import QEvent, QMimeData, QPoint, Qt, Signal
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from src.core.paths import get_paths
from src.domain.action_entities import ActionEntity
from src.ui.choreography.track_lib_panel import BLOCK_MIME_TYPE
from src.ui.design_system.svg_icons import render_svg_icon
from src.ui.design_system.tokens import (
    C_SHEET,
    C_SHEET_DIVIDER,
    C_SHEET_EMPHASIS,
    C_SHEET_HOVER,
    C_SHEET_TEXT,
    C_SHEET_TEXT_2,
    H_BTN_XS,
)
from src.ui.design_system.u_buttons import UIconButton

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def format_action_display_name(action: ActionEntity) -> str:
    """Show clean Chinese name when present, otherwise single English dance name without duplication."""
    raw_name = (action.name or "").strip()
    code = (action.lrmp_code or "").strip()
    if _CJK_RE.search(raw_name):
        cleaned = raw_name
        if code:
            cleaned = re.sub(rf"\s*[（(]\s*{re.escape(code)}\s*[)）]\s*$", "", cleaned, flags=re.IGNORECASE).strip()
            cleaned = re.sub(rf"[\s\-_/]+{re.escape(code)}\s*$", "", cleaned, flags=re.IGNORECASE).strip()
        stripped = re.sub(r"\s*[（(]\s*[A-Za-z0-9_\-\s]+\s*[)）]\s*$", "", cleaned).strip()
        return stripped or cleaned or raw_name
    return code or raw_name or str(action.no)


def has_bound_npz(action: ActionEntity) -> bool:
    """Return True when action binds an existing local .npz motion asset."""
    mp = str(action.motion_file_path or "").strip()
    if not mp.lower().endswith(".npz"):
        return False
    p = Path(mp)
    return p.is_file() if p.is_absolute() else (get_paths().root_dir / p).is_file()


class DraggableActionRow(QFrame):
    """Single action item supporting drag onto timeline, NPZ dance upload/binding, and edit."""

    bindMotionRequested = Signal(object)
    editRequested = Signal(object)

    def __init__(self, action: ActionEntity, parent=None) -> None:
        super().__init__(parent)
        self.action = action
        self._drag_start: Optional[QPoint] = None
        self.setFixedHeight(32)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setStyleSheet(
            f"DraggableActionRow {{ background: transparent; border: none; border-bottom: 1px solid {C_SHEET_DIVIDER}; border-radius: 0px; }}"
            f"DraggableActionRow:hover {{ background: {C_SHEET_HOVER}; }}"
        )
        hl = QHBoxLayout(self)
        hl.setContentsMargins(8, 0, 4, 0)
        hl.setSpacing(4)

        display_name = format_action_display_name(action)
        bound_npz = has_bound_npz(action)
        npz_name = Path(action.motion_file_path).name if bound_npz else ""
        tip_base = f"{display_name} ({action.lrmp_code})" if action.lrmp_code and action.lrmp_code != display_name else display_name
        self.setToolTip(f"{tip_base}\n预览舞蹈: {npz_name}" if bound_npz else tip_base)

        name_lbl = QLabel(display_name, self)
        name_lbl.setStyleSheet(f"font-size: 12px; color: {C_SHEET_TEXT}; border: none; background: transparent;")
        hl.addWidget(name_lbl, 1)

        up_tip = f"重新上传 .npz 舞蹈文件（当前已绑定: {npz_name}）" if bound_npz else "上传 .npz 舞蹈文件绑定预览（未绑定将播放默认舞蹈）"
        up_b = UIconButton("folder", tooltip=up_tip, size=20, color=C_SHEET_EMPHASIS if bound_npz else C_SHEET_TEXT_2, parent=self)
        up_b.clicked.connect(lambda: self.bindMotionRequested.emit(self.action))
        ed_b = UIconButton("edit", tooltip="编辑动作参数", size=20, color=C_SHEET_TEXT_2, parent=self)
        ed_b.clicked.connect(lambda: self.editRequested.emit(self.action))
        for b in (up_b, ed_b):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            hl.addWidget(b)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag_start = e.position().toPoint()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e) -> None:
        if self._drag_start and (e.position().toPoint() - self._drag_start).manhattanLength() >= 6:
            drag = QDrag(self)
            mime = QMimeData()
            payload = {
                "block_type": "action",
                "ref_id": self.action.id or 0,
                "code_no": self.action.lrmp_code or str(self.action.no),
                "title": format_action_display_name(self.action),
                "duration": float(self.action.duration),
            }
            mime.setData(BLOCK_MIME_TYPE, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.CopyAction)
            self._drag_start = None


class ActionGroupCard(QFrame):
    """Collapsible action group card styled after homepage category headers with left accent bar."""

    toggled = Signal(str, bool)

    def __init__(
        self,
        group_id: str,
        title: str,
        item_count: int,
        expanded: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.group_id = group_id
        self._expanded = expanded
        self.setStyleSheet(
            f"ActionGroupCard {{ background: {C_SHEET}; border: none; border-bottom: 1px solid {C_SHEET_DIVIDER}; border-radius: 0px; }}"
        )
        main_l = QVBoxLayout(self)
        main_l.setContentsMargins(0, 0, 0, 0)
        main_l.setSpacing(0)

        self._head = QFrame(self)
        self._head.setObjectName("actionGroupHeader")
        self._head.setFixedHeight(30)
        self._head.setCursor(Qt.CursorShape.PointingHandCursor)
        self._head.setStyleSheet(
            f"QFrame#actionGroupHeader {{ background: {C_SHEET}; border: none; border-radius: 0px; }}"
            f"QFrame#actionGroupHeader:hover {{ background: {C_SHEET_HOVER}; }}"
        )
        hl = QHBoxLayout(self._head)
        hl.setContentsMargins(4, 0, 6, 0)
        hl.setSpacing(6)

        self.toggle_btn = UIconButton(
            "chevron_down" if expanded else "chevron_right",
            tooltip="展开 / 折叠分组",
            size=H_BTN_XS,
            color=C_SHEET_TEXT_2,
            parent=self._head,
        )
        self.toggle_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.toggle_btn.clicked.connect(self.toggle)
        hl.addWidget(self.toggle_btn)

        accent_bar = QFrame(self._head)
        accent_bar.setFixedSize(3, 10)
        accent_bar.setStyleSheet(f"background: {C_SHEET_EMPHASIS}; border: none;")
        hl.addWidget(accent_bar)

        self.title_label = QLabel(title, self._head)
        self.title_label.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {C_SHEET_TEXT}; border: none; background: transparent;")
        hl.addWidget(self.title_label, 1)

        count_badge = QLabel(f"{item_count}项", self._head)
        count_badge.setStyleSheet(f"color: {C_SHEET_EMPHASIS}; font-size: 11px; font-weight: 700; padding: 0 4px; border: none; background: transparent;")
        hl.addWidget(count_badge)

        for w in (self._head, accent_bar, self.title_label, count_badge):
            w.installEventFilter(self)
        main_l.addWidget(self._head)

        self.content_holder = QWidget(self)
        self.content_holder.setStyleSheet(f"background: {C_SHEET}; border: none;")
        self.content_layout = QVBoxLayout(self.content_holder)
        self.content_layout.setContentsMargins(4, 0, 2, 2)
        self.content_layout.setSpacing(0)
        self.content_holder.setVisible(expanded)
        main_l.addWidget(self.content_holder)

    def eventFilter(self, watched, event) -> bool:
        if (
            event.type() == QEvent.Type.MouseButtonRelease
            and getattr(event, "button", lambda: None)() == Qt.MouseButton.LeftButton
            and watched is not self.toggle_btn
        ):
            self.toggle()
            return True
        return super().eventFilter(watched, event)

    def toggle(self) -> None:
        self._expanded = not self._expanded
        self.content_holder.setVisible(self._expanded)
        self.toggle_btn.setIcon(
            render_svg_icon("chevron_down" if self._expanded else "chevron_right", color=C_SHEET_TEXT_2, size=12)
        )
        self.toggled.emit(self.group_id, self._expanded)
