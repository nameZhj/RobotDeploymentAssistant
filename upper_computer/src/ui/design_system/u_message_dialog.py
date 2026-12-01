# @file: src/ui/design_system/u_message_dialog.py
# @brief: Dark-themed frameless Chinese modal message, confirmation, text-input, and item-select dialogs.
# @exports: UMessageDialog, show_confirm_dialog, show_alert_dialog, show_choice_dialog, show_text_input_dialog, show_item_select_dialog

from __future__ import annotations

from typing import Optional, Sequence, Tuple
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget

from src.ui.design_system.tokens import (
    C_ACCENT_BRIGHT,
    C_CARD,
    C_DANGER,
    C_FLOAT,
    C_FLOAT_EDGE,
    C_PANEL,
    C_TEXT_1,
    C_WARN,
    H_BTN,
    LINE,
)
from src.ui.design_system.u_buttons import UButton, UIconButton

_TONE_DOT = {"info": C_ACCENT_BRIGHT, "warn": C_WARN, "danger": C_DANGER}


class UMessageDialog(QDialog):
    """Dark-themed frameless Chinese modal dialog replacing native QMessageBox popups."""

    def __init__(
        self,
        title: str,
        message: str,
        buttons: Sequence[Tuple[str, str, str]],
        tone: str = "info",
        parent: Optional[QWidget] = None,
        input_widget: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.choice_key: str = "cancel"
        self._drag_pos: Optional[QPoint] = None
        self._input_widget: Optional[QWidget] = input_widget
        self.setProperty("uDialog", True)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumWidth(420)
        self.setMaximumWidth(540)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        card = QFrame(self)
        card.setObjectName("msgCard")
        card.setStyleSheet(
            f"QFrame#msgCard {{ background-color: {C_FLOAT}; border: 1px solid {C_FLOAT_EDGE}; border-radius: 10px; }}"
        )
        outer.addWidget(card)

        cl = QVBoxLayout(card)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)

        head = QFrame(card)
        head.setFixedHeight(42)
        head.setStyleSheet(
            f"QFrame {{ background: {C_CARD}; border-top-left-radius: 10px; border-top-right-radius: 10px; border-bottom: 1px solid {LINE}; }}"
        )
        hl = QHBoxLayout(head)
        hl.setContentsMargins(16, 0, 10, 0)
        hl.setSpacing(8)
        dot = QLabel(head)
        dot.setFixedSize(8, 8)
        dot.setStyleSheet(f"background: {_TONE_DOT.get(tone, C_ACCENT_BRIGHT)}; border-radius: 4px; border: none;")
        t_lbl = QLabel(title, head)
        t_lbl.setStyleSheet(f"color: {C_TEXT_1}; font-size: 13px; font-weight: 600; background: transparent; border: none;")
        x_btn = UIconButton("close", tooltip="关闭", size=24, parent=head)
        x_btn.clicked.connect(lambda: self._finish("cancel", accepted=False))
        hl.addWidget(dot)
        hl.addWidget(t_lbl)
        hl.addStretch(1)
        hl.addWidget(x_btn)
        cl.addWidget(head)

        body = QWidget(card)
        bl = QVBoxLayout(body)
        bl.setContentsMargins(20, 18, 20, 18)
        bl.setSpacing(10)
        msg_lbl = QLabel(message, body)
        msg_lbl.setWordWrap(True)
        msg_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        msg_lbl.setStyleSheet(f"color: {C_TEXT_1}; font-size: 13px; line-height: 1.5; background: transparent; border: none;")
        bl.addWidget(msg_lbl)
        if input_widget is not None:
            input_widget.setParent(body)
            bl.addWidget(input_widget)
        cl.addWidget(body)

        foot = QFrame(card)
        foot.setFixedHeight(52)
        foot.setStyleSheet(
            f"QFrame {{ background: {C_PANEL}; border-bottom-left-radius: 10px; border-bottom-right-radius: 10px; border-top: 1px solid {LINE}; }}"
        )
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(16, 0, 16, 0)
        fl.setSpacing(8)
        fl.addStretch(1)
        self._btns: dict[str, UButton] = {}
        self._primary_key: str = ""
        for key, text, var in buttons:
            b = UButton(text, variant=var, size="sm", parent=foot)
            b.setFixedHeight(H_BTN)
            b.clicked.connect(lambda _c=False, k=key: self._finish(k, accepted=(k != "cancel")))
            self._btns[key] = b
            if key != "cancel" and not self._primary_key:
                self._primary_key = key
            fl.addWidget(b)
        cl.addWidget(foot)
        self.adjustSize()

    def _finish(self, key: str, accepted: bool) -> None:
        self.choice_key = key
        self.accept() if accepted else self.reject()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        p = self.parentWidget()
        win = p.window() if p is not None else None
        if win is not None and win.isVisible():
            geo = win.frameGeometry()
            self.move(geo.center() - self.rect().center())
        if self._input_widget is not None:
            self._input_widget.setFocus()
            if isinstance(self._input_widget, QLineEdit):
                self._input_widget.selectAll()

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() <= 52:
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e) -> None:
        if self._drag_pos is not None and (e.buttons() & Qt.MouseButton.LeftButton):
            self.move(e.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_Escape:
            self._finish("cancel", accepted=False)
            return
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._primary_key:
            self._finish(self._primary_key, accepted=True)
            return
        super().keyPressEvent(e)


def show_confirm_dialog(
    parent: Optional[QWidget],
    title: str,
    message: str,
    confirm_text: str = "确认",
    cancel_text: str = "取消",
    danger: bool = False,
    tone: str = "info",
) -> bool:
    """Display dark-themed Chinese confirmation modal and return True only when confirmed."""
    dlg = UMessageDialog(
        title, message,
        [("cancel", cancel_text, "default"), ("primary", confirm_text, "danger" if danger else "primary")],
        tone=("danger" if danger and tone == "info" else tone), parent=parent,
    )
    return dlg.exec() == QDialog.DialogCode.Accepted and dlg.choice_key == "primary"


def show_alert_dialog(
    parent: Optional[QWidget],
    title: str,
    message: str,
    confirm_text: str = "我知道了",
    tone: str = "warn",
) -> None:
    """Display dark-themed Chinese notice/warning modal."""
    UMessageDialog(title, message, [("primary", confirm_text, "primary")], tone=tone, parent=parent).exec()


def show_choice_dialog(
    parent: Optional[QWidget],
    title: str,
    message: str,
    primary_text: str,
    secondary_text: str,
    cancel_text: str = "取消",
    tone: str = "info",
) -> str:
    """Display 3-choice Chinese modal and return 'primary', 'secondary', or 'cancel'."""
    dlg = UMessageDialog(
        title, message,
        [("cancel", cancel_text, "default"), ("secondary", secondary_text, "default"), ("primary", primary_text, "primary")],
        tone=tone, parent=parent,
    )
    return dlg.choice_key if dlg.exec() == QDialog.DialogCode.Accepted else "cancel"


_FIELD_CSS = (
    f"background: {C_CARD}; color: {C_TEXT_1}; border: 1px solid {LINE}; border-radius: 6px; padding: 6px 10px; font-size: 13px;"
)


def show_text_input_dialog(
    parent: Optional[QWidget],
    title: str,
    label: str,
    text: str = "",
    placeholder: str = "",
    confirm_text: str = "确定",
    cancel_text: str = "取消",
) -> Tuple[str, bool]:
    """Display dark-themed Chinese single-line input modal and return (text, ok)."""
    edit = QLineEdit(text)
    if placeholder:
        edit.setPlaceholderText(placeholder)
    edit.setMinimumHeight(34)
    edit.setStyleSheet(_FIELD_CSS)
    dlg = UMessageDialog(
        title, label, [("cancel", cancel_text, "default"), ("primary", confirm_text, "primary")],
        parent=parent, input_widget=edit,
    )
    ok = dlg.exec() == QDialog.DialogCode.Accepted and dlg.choice_key == "primary"
    return edit.text(), ok


def show_item_select_dialog(
    parent: Optional[QWidget],
    title: str,
    label: str,
    items: Sequence[str],
    current_index: int = 0,
    confirm_text: str = "确定",
    cancel_text: str = "取消",
) -> Tuple[str, bool]:
    """Display dark-themed Chinese dropdown selection modal and return (selected_text, ok)."""
    combo = QComboBox()
    combo.addItems(list(items))
    if 0 <= current_index < len(items):
        combo.setCurrentIndex(current_index)
    combo.setMinimumHeight(34)
    combo.setStyleSheet(_FIELD_CSS)
    dlg = UMessageDialog(
        title, label, [("cancel", cancel_text, "default"), ("primary", confirm_text, "primary")],
        parent=parent, input_widget=combo,
    )
    ok = dlg.exec() == QDialog.DialogCode.Accepted and dlg.choice_key == "primary"
    return combo.currentText(), ok
