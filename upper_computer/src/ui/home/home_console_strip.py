# @file: src/ui/home/home_console_strip.py
# @brief: Hover-copy overlay wrapper and collapsible Ops console strip with persisted expansion state.
# @exports: load_ops_console_expanded, save_ops_console_expanded, ConsoleCopyOverlay, ExpandableConsoleStrip

from __future__ import annotations

import html
import json
import logging
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QEvent, QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.core.paths import get_paths
from src.ui.home.home_theme import copy_text_to_clipboard

_logger = logging.getLogger(__name__)
_LEVEL_COLORS = {
    "info": "#94a3b8",
    "success": "#4ade80",
    "warn": "#fbbf24",
    "error": "#f87171",
}


def _prefs_path() -> Path:
    return get_paths().runtime_dir / "home_ui_prefs.json"


def load_ops_console_expanded() -> bool:
    """Load persisted Ops console strip expanded state."""
    path = _prefs_path()
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return bool(data.get("ops_console_expanded", False))
    except Exception as exc:
        _logger.warning("Failed reading %s: %s", path, exc)
        return False


def save_ops_console_expanded(expanded: bool) -> None:
    """Persist Ops console strip expanded state into isolated runtime preferences."""
    path = _prefs_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if not isinstance(data, dict):
            data = {}
        data["ops_console_expanded"] = bool(expanded)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        _logger.warning("Failed saving %s: %s", path, exc)


class ConsoleCopyOverlay(QWidget):
    """Wraps a QPlainTextEdit with a floating top-right hover copy button."""

    def __init__(
        self,
        editor: QPlainTextEdit,
        toast_mgr: Optional[Any] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.editor = editor
        self._toast_mgr = toast_mgr
        self._hovered = False
        self._copied = False
        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.timeout.connect(self._restore_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(editor)

        self._btn = QPushButton("复制控制台输出", self)
        self._btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn.setToolTip("复制当前控制台中的所有日志与错误输出")
        self._btn.clicked.connect(self._on_copy)
        self._apply_btn_style()
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.destroyed.connect(self._reset_timer.stop)

    def _apply_btn_style(self) -> None:
        if self._copied:
            self._btn.setText("已复制")
            self._btn.setStyleSheet(
                "QPushButton { background-color: rgba(13, 17, 23, 230); border: 1px solid #10b981; "
                "color: #10b981; font-size: 11px; padding: 3px 8px; border-radius: 4px; }"
            )
            return
        alpha = 230 if self._hovered else 110
        self._btn.setText("复制控制台输出")
        self._btn.setStyleSheet(
            f"QPushButton {{ background-color: rgba(13, 17, 23, {alpha}); "
            "border: 1px solid rgba(0, 240, 255, 76); color: #00f0ff; "
            "font-size: 11px; padding: 3px 8px; border-radius: 4px; }"
            "QPushButton:hover { background-color: rgba(0, 240, 255, 64); border-color: #00f0ff; }"
        )

    def _on_copy(self) -> None:
        if copy_text_to_clipboard(self.editor.toPlainText(), self._toast_mgr, "控制台输出内容已复制"):
            self._copied = True
            self._apply_btn_style()
            self._position_btn()
            self._reset_timer.start(1500)

    def _restore_btn(self) -> None:
        self._copied = False
        self._apply_btn_style()
        self._position_btn()

    def _position_btn(self) -> None:
        self._btn.adjustSize()
        self._btn.move(max(6, self.width() - self._btn.width() - 12), 6)
        self._btn.raise_()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._position_btn()

    def enterEvent(self, event: Any) -> None:
        self._hovered = True
        self._apply_btn_style()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:
        self._hovered = False
        self._apply_btn_style()
        super().leaveEvent(event)


class ExpandableConsoleStrip(QFrame):
    """Ops console strip defaulting to 126px with persisted 62% expanded drawer toggle."""

    expandedChanged = Signal(bool)

    def __init__(
        self,
        title: str = "实时输出控制台",
        hint: str = "",
        toast_mgr: Optional[Any] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("homeCard", True)
        self._expanded = load_ops_console_expanded()
        self._toast_mgr = toast_mgr

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 10)
        lay.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        title_lbl = QLabel(title, self)
        title_lbl.setStyleSheet("font-size: 13px; font-weight: 600; color: #f9fafb;")
        hdr.addWidget(title_lbl)
        if hint:
            hint_lbl = QLabel(hint, self)
            hint_lbl.setStyleSheet("font-size: 11px; color: #6b7280;")
            hdr.addWidget(hint_lbl)
        hdr.addStretch(1)

        self.clear_btn = QPushButton("清空", self)
        self.clear_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clear_btn.clicked.connect(self.clear_console)
        self.toggle_btn = QPushButton(self)
        self.toggle_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.toggle_btn.setMinimumWidth(76)
        self.toggle_btn.clicked.connect(lambda: self.set_expanded(not self._expanded, persist=True))
        hdr.addWidget(self.clear_btn)
        hdr.addWidget(self.toggle_btn)
        lay.addLayout(hdr)

        self.console = QPlainTextEdit(self)
        self.console.setReadOnly(True)
        self.console.setProperty("homeConsole", True)
        self.copy_wrapper = ConsoleCopyOverlay(self.console, toast_mgr=toast_mgr, parent=self)
        lay.addWidget(self.copy_wrapper, 1)

        self.set_expanded(self._expanded, persist=False)

    def append_line(self, text: str, level: str = "info") -> None:
        color = _LEVEL_COLORS.get(level, "#cbd5e1")
        safe = html.escape(str(text)).replace("\n", "<br>")
        self.console.appendHtml(f'<span style="color:{color};">{safe}</span>')
        bar = self.console.verticalScrollBar()
        if bar is not None:
            bar.setValue(bar.maximum())

    def clear_console(self) -> None:
        self.console.clear()

    def plain_text(self) -> str:
        return self.console.toPlainText()

    def set_expanded(self, expanded: bool, persist: bool = False) -> None:
        self._expanded = bool(expanded)
        self.toggle_btn.setText("⤡ 收起" if self._expanded else "⤢ 展开")
        self.setMinimumHeight(126)
        if not self._expanded:
            self.setMaximumHeight(126)
        else:
            ph = self.parentWidget().height() if self.parentWidget() is not None else 0
            parent_h = ph if ph >= 320 else 680
            target_h = max(220, int(parent_h * 0.62))
            self.setMaximumHeight(target_h)
            self.setMinimumHeight(target_h)
        if persist:
            save_ops_console_expanded(self._expanded)
        self.expandedChanged.emit(self._expanded)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        if self._expanded:
            ph = self.parentWidget().height() if self.parentWidget() is not None else 0
            if ph >= 320:
                target_h = max(220, int(ph * 0.62))
                self.setMinimumHeight(target_h)
                self.setMaximumHeight(target_h)
