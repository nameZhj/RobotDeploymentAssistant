# @file: src/ui/common/busy_progress_dialog.py
# @brief: Application-modal blocking progress dialog shown automatically when background robot/PCD operations exceed 500ms.
# @exports: BusyProgressDialog

from __future__ import annotations

import time
from typing import Optional
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMainWindow, QProgressBar, QVBoxLayout, QWidget

from src.ui.design_system.tokens import C_ACCENT, C_FLOAT, C_TEXT_1, C_TEXT_2, FONT_MONO, LINE_STRONG


class BusyProgressDialog(QDialog):
    """Non-dismissible blocking progress overlay displayed after a 500ms response delay."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("正在处理")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setFixedSize(400, 148)
        self.setStyleSheet(
            f"QDialog {{ background: {C_FLOAT}; border: 1px solid {LINE_STRONG}; border-radius: 10px; }}"
            f"QLabel {{ color: {C_TEXT_1}; background: transparent; border: none; }}"
            f"QProgressBar {{ background: #141922; border: 1px solid {LINE_STRONG}; border-radius: 5px; height: 10px; }}"
            f"QProgressBar::chunk {{ background: {C_ACCENT}; border-radius: 4px; }}"
        )

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        self.title_lbl = QLabel("正在执行操作", self)
        self.title_lbl.setStyleSheet("font-size: 13px; font-weight: 600;")
        self.msg_lbl = QLabel("正在与设备通信...", self)
        self.msg_lbl.setWordWrap(True)
        self.msg_lbl.setStyleSheet(f"color: {C_TEXT_2}; font-size: 12px;")

        self.bar = QProgressBar(self)
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)

        self.elapsed_lbl = QLabel("已等待 0.5s", self)
        self.elapsed_lbl.setStyleSheet(f"color: {C_TEXT_2}; font-family: {FONT_MONO}; font-size: 11px;")

        lay.addWidget(self.title_lbl)
        lay.addWidget(self.msg_lbl)
        lay.addWidget(self.bar)
        lay.addWidget(self.elapsed_lbl)

        self._restore_window: Optional[QWidget] = None
        self._started_mono: float = time.monotonic()
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(100)
        self._tick_timer.timeout.connect(self._update_elapsed)

    def _update_elapsed(self) -> None:
        sec = max(0.0, time.monotonic() - self._started_mono)
        self.elapsed_lbl.setText(f"已等待 {sec:.1f}s")

    def _is_usable_window(self, w: Optional[QWidget]) -> Optional[QWidget]:
        if w is None:
            return None
        try:
            win = w.window()
            if win is not None and win is not self and win.isVisible() and not win.isMinimized():
                return win
        except RuntimeError:
            return None
        return None

    def show_for_task(self, message: str, started_mono: float, anchor_window: Optional[QWidget] = None) -> None:
        """Display application-modal progress dialog centered on active screen/window."""
        app = QApplication.instance()
        target = (
            self._is_usable_window(anchor_window)
            or self._is_usable_window(self._restore_window)
            or self._is_usable_window(app.activeWindow() if app is not None else None)
        )
        switched_anchor = target is not None and target is not self._restore_window
        if target is not None:
            self._restore_window = target
        self._started_mono = float(started_mono)
        self.msg_lbl.setText((message or "正在与设备通信...").strip())
        self._update_elapsed()
        if not self._tick_timer.isActive():
            self._tick_timer.start()
        if target is not None and (not self.isVisible() or switched_anchor):
            self.adjustSize()
            self.move(target.frameGeometry().center() - self.rect().center())
        if not self.isVisible():
            self.show()
        self.raise_()

    def hide_modal(self) -> None:
        self._tick_timer.stop()
        if not self.isVisible():
            self._restore_window = None
            return
        app = QApplication.instance()
        qt_was_foreground = app is not None and app.activeWindow() is not None
        target = self._is_usable_window(self._restore_window)
        self._restore_window = None
        self.hide()
        if qt_was_foreground and app is not None:
            if target is None:
                for w in reversed(app.topLevelWidgets()):
                    if w is not self and isinstance(w, QMainWindow) and w.isVisible() and not w.isMinimized():
                        target = w
                        break
            if target is not None:
                target.raise_()
                target.activateWindow()
                def _re_raise(win: QWidget = target) -> None:
                    app_now = QApplication.instance()
                    if app_now is None or app_now.activeWindow() is None:
                        return
                    live = self._is_usable_window(win)
                    if live is not None and app_now.activeWindow() is not live:
                        live.raise_()
                        live.activateWindow()
                QTimer.singleShot(0, _re_raise)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            event.ignore()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        if self._tick_timer.isActive():
            event.ignore()
            return
        super().closeEvent(event)
