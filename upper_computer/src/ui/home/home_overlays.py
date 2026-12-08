# @file: src/ui/home/home_overlays.py
# @brief: Delayed 500ms blocking progress overlay, filtered toast stack, and single-layer '?' help bubble.
# @exports: BlockingProgressOverlay, ToastManager, HelpBubbleIcon

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QTimer, Qt
from PySide6.QtGui import QColor, QCursor, QFontMetrics, QGuiApplication, QLinearGradient, QPainter
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from src.ui.home.home_theme import copy_text_to_clipboard


def _mk_lbl(parent: QWidget, text: str, css: str, wrap: bool = False) -> QLabel:
    lbl = QLabel(text, parent)
    lbl.setWordWrap(wrap)
    lbl.setStyleSheet(f"{css} background: transparent; border: none;")
    return lbl


class _SlidingCyanBar(QWidget):
    """Animated 8px horizontal indeterminate progress bar matching .global-blocking-bar."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(8)
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._advance)

    def set_running(self, running: bool) -> None:
        if running and not self._timer.isActive():
            self._phase = 0.0
            self._timer.start()
        elif not running and self._timer.isActive():
            self._timer.stop()

    def _advance(self) -> None:
        self._phase = (self._phase + 0.028) % 1.0
        self.update()

    def paintEvent(self, _event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#1e293b"))
        p.drawRoundedRect(self.rect(), 4.0, 4.0)
        w = max(1, self.width())
        chunk_w = max(24, int(w * 0.42))
        x = int((-0.42 + 1.52 * self._phase) * w)
        grad = QLinearGradient(x, 0, x + chunk_w, 0)
        grad.setColorAt(0.0, QColor("#00d2ff"))
        grad.setColorAt(1.0, QColor("#38bdf8"))
        p.setBrush(grad)
        p.drawRoundedRect(QRect(x, 0, chunk_w, self.height()), 4.0, 4.0)


class BlockingProgressOverlay(QWidget):
    """Modal blocking overlay shown only when a non-silent task runs >= 500ms."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._seq, self._tokens = 0, {}  # type: ignore[var-annotated]
        self._tokens: Dict[int, Dict[str, Any]] = {}
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(100)
        self._tick_timer.timeout.connect(self._refresh)
        self.hide()
        parent.installEventFilter(self)

        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card = QFrame(self)
        card.setFixedWidth(400)
        card.setStyleSheet("QFrame { background-color: #111827; border: 1px solid rgba(56, 189, 248, 115); border-radius: 12px; }")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(24, 20, 24, 20)
        c_lay.setSpacing(8)
        self._msg_lbl = _mk_lbl(card, "正在与设备通信...", "font-size: 13px; color: #94a3b8;", wrap=True)
        self._bar = _SlidingCyanBar(card)
        self._elapsed_lbl = _mk_lbl(card, "已等待 0.5s", "font-size: 12px; color: #38bdf8; font-family: Consolas, monospace;")
        for w in (_mk_lbl(card, "正在处理", "font-size: 15px; font-weight: 600; color: #f8fafc;"), self._msg_lbl, self._bar, self._elapsed_lbl):
            c_lay.addWidget(w)
        lay.addWidget(card)
        self.destroyed.connect(self.cleanup)

    def paintEvent(self, _event: Any) -> None:
        QPainter(self).fillRect(self.rect(), QColor(6, 10, 18, 184))

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self.parent() and event.type() == QEvent.Type.Resize and self.isVisible():
            self.setGeometry(self.parentWidget().rect())
        return super().eventFilter(obj, event)

    def begin_wait(self, label: str = "正在与设备通信...", silent: bool = False) -> Optional[int]:
        if silent:
            return None
        self._seq += 1
        tid = self._seq
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda k=tid: self._on_delay_expired(k))
        self._tokens[tid] = {"label": label or "正在与设备通信...", "start": time.monotonic(), "shown": False, "timer": timer}
        timer.start(500)
        return tid

    def _on_delay_expired(self, tid: int) -> None:
        if (rec := self._tokens.get(tid)) is not None:
            rec["shown"] = True
            self._refresh()

    def end_wait(self, token_id: Optional[int]) -> None:
        rec = None if token_id is None else self._tokens.pop(token_id, None)
        if rec is not None:
            rec["timer"].stop(); rec["timer"].deleteLater()
            self._refresh()

    def _refresh(self) -> None:
        shown = [v for v in self._tokens.values() if v["shown"]]
        if not shown:
            self._tick_timer.stop(); self._bar.set_running(False); self.hide(); return
        oldest = min(shown, key=lambda v: v["start"])
        self._msg_lbl.setText(str(oldest["label"]))
        self._elapsed_lbl.setText(f"已等待 {max(0.5, time.monotonic() - oldest['start']):.1f}s")
        if self.parentWidget() is not None:
            self.setGeometry(self.parentWidget().rect())
        self._bar.set_running(True); self.raise_(); self.show()
        if not self._tick_timer.isActive():
            self._tick_timer.start()

    def cleanup(self) -> None:
        self._tick_timer.stop(); self._bar.set_running(False)
        for rec in list(self._tokens.values()):
            rec["timer"].stop(); rec["timer"].deleteLater()
        self._tokens.clear(); self.hide()


class _ToastCard(QFrame):
    """Single bottom-right toast banner with optional copy action."""

    _BORDERS = {"success": "#10b981", "error": "#ef4444", "warning": "#f59e0b", "info": "#00d2ff"}
    _BGS = {"error": "rgba(30, 15, 20, 242)", "warning": "rgba(30, 25, 15, 242)"}

    def __init__(self, parent: QWidget, msg: str, toast_type: str, mgr: "ToastManager", show_copy: bool) -> None:
        super().__init__(parent)
        self.setMaximumWidth(480)
        border, bg = self._BORDERS.get(toast_type, "#00d2ff"), self._BGS.get(toast_type, "rgba(17, 24, 39, 242)")
        self.setStyleSheet(f"_ToastCard {{ background-color: {bg}; border: 1px solid rgba(59, 130, 246, 51); border-left: 4px solid {border}; border-radius: 6px; }}")
        lay = QHBoxLayout(self); lay.setContentsMargins(14, 10, 14, 10); lay.setSpacing(12)
        lbl = _mk_lbl(self, msg, "color: #ffffff; font-size: 13px;", wrap=True)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(lbl, 1)
        if show_copy and (toast_type in ("error", "warning") or len(msg) > 25):
            btn = QPushButton("复制", self)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setStyleSheet("QPushButton { background: rgba(255,255,255,20); border: 1px solid rgba(255,255,255,38); color: #94a3b8; padding: 2px 8px; border-radius: 4px; font-size: 11px; } QPushButton:hover { color: #00f0ff; border-color: #00f0ff; }")
            btn.clicked.connect(lambda: copy_text_to_clipboard(msg, mgr, "消息内容已复制"))
            lay.addWidget(btn)


class ToastManager(QObject):
    """Bottom-right toast manager preserving api.js routine-success suppression."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._host, self._cards, self._timers = parent, [], []
        parent.installEventFilter(self)
        self.destroyed.connect(self.cleanup)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._host and event.type() == QEvent.Type.Resize and self._cards:
            self._relayout()
        return super().eventFilter(obj, event)

    def show_toast(self, msg: str, toast_type: str = "info", duration_ms: int = 3500, show_copy: bool = True) -> None:
        text = str(msg or "")
        if toast_type in ("success", "info") and "复制" not in text:
            return
        card = _ToastCard(self._host, text, toast_type, self, show_copy)
        self._cards.append(card); card.show(); self._relayout()
        timer = QTimer(self); timer.setSingleShot(True)
        timer.timeout.connect(lambda c=card, t=timer: self._dismiss(c, t))
        self._timers.append(timer)
        timer.start(max(500, int(duration_ms)))

    def _dismiss(self, card: _ToastCard, timer: QTimer) -> None:
        if timer in self._timers:
            self._timers.remove(timer)
        timer.deleteLater()
        if card in self._cards:
            self._cards.remove(card)
        card.hide(); card.deleteLater(); self._relayout()

    def _relayout(self) -> None:
        margin, gap, y = 24, 10, self._host.height() - 24
        for card in reversed(self._cards):
            card.adjustSize()
            cw = min(480, max(220, card.sizeHint().width()))
            ch = max(36, card.heightForWidth(cw) if card.hasHeightForWidth() else card.sizeHint().height())
            card.resize(cw, ch); y -= ch
            card.move(max(margin, self._host.width() - cw - margin), max(margin, y))
            card.raise_(); y -= gap

    def cleanup(self) -> None:
        for t in list(self._timers): t.stop(); t.deleteLater()
        self._timers.clear()
        for c in list(self._cards): c.hide(); c.deleteLater()
        self._cards.clear()


class _HomeHelpPopup(QFrame):
    """Single-layer 360px dark cyber help card matching .help-tooltip-bubble."""

    def __init__(self, text: str) -> None:
        super().__init__(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFixedWidth(360)
        self.setStyleSheet("_HomeHelpPopup { background-color: rgba(15, 23, 42, 245); border: 1px solid rgba(0, 210, 255, 89); border-radius: 8px; }")
        lay = QVBoxLayout(self); lay.setContentsMargins(14, 12, 14, 12)
        lbl = _mk_lbl(self, text, "color: #f9fafb; font-size: 12px;", wrap=True)
        lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop); lbl.setFixedWidth(332); lay.addWidget(lbl)
        self.ensurePolished(); lbl.ensurePolished()
        fm_h = QFontMetrics(lbl.font()).boundingRect(QRect(0, 0, 332, 10000), Qt.TextFlag.TextWordWrap, text).height()
        text_h = max(fm_h, lbl.heightForWidth(332), lbl.sizeHint().height()) + 8
        lbl.setMinimumHeight(text_h); self.setFixedSize(360, text_h + 24)


class HelpBubbleIcon(QWidget):
    """18x18 circular '?' icon displaying a single-layer tooltip card on hover or click."""

    def __init__(self, help_text: str, align_right: bool = True, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._help_text, self._align_right, self._popup = help_text.strip(), align_right, None
        self._app_filter_installed = False
        self.setFixedSize(18, 18); self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.WhatsThisCursor); self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        lay = QHBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0)
        self._circle = QLabel("?", self); self._circle.setAlignment(Qt.AlignmentFlag.AlignCenter); self._circle.setFixedSize(18, 18)
        lay.addWidget(self._circle); self._toggle_popup(False, show=False)
        self.destroyed.connect(self._hide_popup)

    def _toggle_popup(self, active: bool, show: Optional[bool] = None) -> None:
        bg, bd, fg = ("rgba(0, 210, 255, 64)", "#38bdf8", "#ffffff") if active else ("rgba(0, 210, 255, 31)", "rgba(0, 210, 255, 102)", "#00f0ff")
        self._circle.setStyleSheet(f"QLabel {{ background-color: {bg}; border: 1px solid {bd}; color: {fg}; border-radius: 9px; font-size: 11px; font-weight: 700; font-family: Consolas, monospace; }}")
        if show is True and self._help_text:
            if self._popup is None:
                self._popup = _HomeHelpPopup(self._help_text)
            anchor = self.mapToGlobal(QPoint(self.width() if self._align_right else 0, self.height() + 8))
            px, py = (anchor.x() - self._popup.width()) if self._align_right else anchor.x(), anchor.y()
            scr = QGuiApplication.screenAt(anchor) or self.screen()
            if scr is not None:
                geo = scr.availableGeometry()
                px = max(geo.left() + 6, min(px, geo.right() - self._popup.width() - 6))
                py = max(geo.top() + 6, min(py, geo.bottom() - self._popup.height() - 6))
            self._popup.move(px, py); self._popup.show()
            if not self._app_filter_installed and (app := QApplication.instance()) is not None:
                app.installEventFilter(self); self._app_filter_installed = True
        elif show is False:
            self._hide_popup()

    def _hide_popup(self) -> None:
        if self._app_filter_installed and (app := QApplication.instance()) is not None:
            try: app.removeEventFilter(self)
            except RuntimeError: pass
            self._app_filter_installed = False
        if self._popup is not None:
            self._popup.hide(); self._popup.deleteLater(); self._popup = None

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if self._popup is not None:
            et = event.type()
            if et in (QEvent.Type.WindowDeactivate, QEvent.Type.ApplicationDeactivate, QEvent.Type.Wheel, QEvent.Type.NonClientAreaMouseButtonPress):
                self._toggle_popup(False, show=False)
            elif et in (QEvent.Type.Move, QEvent.Type.Resize) and obj is self.window():
                self._toggle_popup(False, show=False)
            elif et == QEvent.Type.KeyPress and hasattr(event, "key") and event.key() == Qt.Key.Key_Escape:
                self._toggle_popup(False, show=False)
            elif et == QEvent.Type.MouseButtonPress and obj not in (self, self._circle):
                self._toggle_popup(False, show=False)
        return False

    def mousePressEvent(self, e: Any) -> None:
        showing = self._popup is not None and self._popup.isVisible()
        self._toggle_popup(not showing, show=not showing); super().mousePressEvent(e)

    def enterEvent(self, e: Any) -> None:
        if self.isVisible() and self.rect().contains(self.mapFromGlobal(QCursor.pos())):
            self._toggle_popup(True, show=True)
        super().enterEvent(e)

    def leaveEvent(self, e: Any) -> None: self._toggle_popup(False, show=False); super().leaveEvent(e)
    def hideEvent(self, e: Any) -> None: self._hide_popup(); super().hideEvent(e)
