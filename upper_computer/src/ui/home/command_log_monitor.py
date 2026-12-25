# @file: src/ui/home/command_log_monitor.py
# @brief: 200-line four-color command & receipt terminal monitor with hover copy overlay and clear action.
# @exports: LOG_LEVEL_COLORS, CommandLogMonitor

from __future__ import annotations

from datetime import datetime
import html
from typing import Any, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from src.ui.home.home_console_strip import ConsoleCopyOverlay

LOG_LEVEL_COLORS: Dict[str, str] = {
    "tx": "#FFD3B0",
    "rx": "#8FE1BE",
    "system": "#B2C4BC",
    "error": "#FF968F",
}


class CommandLogMonitor(QFrame):
    """Lower-right 200-line terminal log monitor mirroring .terminal-section."""

    MAX_LINES = 200

    def __init__(self, toast_mgr: Optional[Any] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("CommandLogMonitor")
        self.setStyleSheet(
            "QFrame#CommandLogMonitor { background-color: #050811; "
            "border: 1px solid rgba(130, 150, 141, 51); border-radius: 3px; }"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        hdr = QFrame(self)
        hdr.setStyleSheet(
            "QFrame { background: rgba(29, 48, 46, 180); "
            "border: none; border-bottom: 1px solid rgba(255, 255, 255, 20); "
            "border-top-left-radius: 8px; border-top-right-radius: 8px; }"
        )
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(12, 6, 10, 6)
        title = QLabel("日志监视器", hdr)
        title.setStyleSheet("color: #f1f5f9; font-size: 12px; font-weight: 700; background: transparent; border: none;")
        btn_clear = QPushButton("清空", hdr)
        btn_clear.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_clear.setToolTip("清空日志")
        btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_clear.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,18); border: 1px solid rgba(255,255,255,36); "
            "color: #B2C4BC; font-size: 11px; padding: 2px 10px; border-radius: 3px; }"
            "QPushButton:hover { color: #FF968F; border-color: rgba(255, 150, 143, 140); }"
        )
        btn_clear.clicked.connect(self.clear_logs)
        hl.addWidget(title)
        hl.addStretch(1)
        hl.addWidget(btn_clear)
        root.addWidget(hdr)

        self._editor = QPlainTextEdit(self)
        self._editor.setReadOnly(True)
        self._editor.setMaximumBlockCount(self.MAX_LINES)
        self._editor.setMinimumHeight(90)
        self._editor.setStyleSheet(
            "QPlainTextEdit { background: #050811; border: none; color: #B2C4BC; "
            "font-family: Consolas, 'Courier New', monospace; font-size: 11.5px; padding: 6px 8px; "
            "selection-background-color: rgba(255, 190, 140, 97); selection-color: #ffffff; }"
        )
        self._overlay = ConsoleCopyOverlay(self._editor, toast_mgr=toast_mgr, parent=self)
        root.addWidget(self._overlay, 1)

    def append_log(self, level: str, text: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        color = LOG_LEVEL_COLORS.get(str(level or "").lower(), LOG_LEVEL_COLORS["system"])
        safe_msg = html.escape(str(text or ""))
        self._editor.appendHtml(
            f"<span style='color:#7F968C;font-size:11px;'>[{ts}]</span>&nbsp;"
            f"<span style='color:{color};'>{safe_msg}</span>"
        )
        sb = self._editor.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())

    def clear_logs(self) -> None:
        self._editor.clear()

    def line_count(self) -> int:
        return self._editor.document().blockCount() if self._editor.toPlainText() else 0

    def plain_text(self) -> str:
        return self._editor.toPlainText()
