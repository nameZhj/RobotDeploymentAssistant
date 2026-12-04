# @file: src/ui/common/teleop_key_filter.py
# @brief: Application-wide Qt key & focus event filter shared by global teleop, SLAM mapping, and waypoint helpers.
# @exports: UnifiedTeleopKeyFilter, clear_stray_input_focus

from __future__ import annotations

from typing import Any, Callable, Optional, Tuple
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QComboBox, QDialog, QLineEdit, QPlainTextEdit, QTextEdit, QWidget

from src.protocol.teleop_control import normalize_qt_key

_TEXT_INPUT_TYPES = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)
_BLOCK_MODS = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier


def _is_text_input_widget(obj: object) -> bool:
    cur = obj
    for _ in range(3):
        if cur is None:
            return False
        if isinstance(cur, _TEXT_INPUT_TYPES):
            return True
        pfn = getattr(cur, "parent", None)
        cur = pfn() if callable(pfn) else None
    return False


def _is_combo_or_popup(obj: object) -> bool:
    cur = obj
    for _ in range(6):
        if cur is None:
            return False
        if isinstance(cur, QComboBox):
            return True
        try:
            if isinstance(cur, QWidget) and (cur.windowFlags() & Qt.WindowType.Popup):
                return True
        except Exception:
            pass
        pfn = getattr(cur, "parent", None)
        cur = pfn() if callable(pfn) else None
    return False


def clear_stray_input_focus() -> None:
    """Clear focus when an editable field/dropdown is holding keyboard events unintentionally."""
    fw = QApplication.focusWidget()
    if isinstance(fw, (*_TEXT_INPUT_TYPES, QComboBox)):
        fw.clearFocus()


def _obj_in_window(obj: object, target_win: Optional[QWidget]) -> bool:
    return target_win is not None and (obj is target_win or (isinstance(obj, QWidget) and obj.window() is target_win))


def _event_native_codes(ev: Any) -> Tuple[int, int]:
    try:
        return int(ev.nativeVirtualKey()), int(ev.nativeScanCode())
    except Exception:
        return 0, 0


class UnifiedTeleopKeyFilter(QObject):
    """Window/modal-safe application key & focus filter shared across global teleop, SLAM mapping, and waypoints."""

    def __init__(
        self,
        host_widget,
        teleop: Any,
        is_teleop_active: Callable[[], bool],
        modal_owner: Optional[QDialog] = None,
        allow_non_message_modals: bool = False,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent or host_widget)
        self._host, self._teleop, self._is_active = host_widget, teleop, is_teleop_active
        self._modal, self._allow_sub_modals = modal_owner, bool(allow_non_message_modals)

    def _release_if_busy(self) -> None:
        if not self._teleop.ctrl.is_idle() or self._teleop.timer.isActive():
            self._teleop.release_all(send_stop=True)

    def eventFilter(self, _obj, event) -> bool:
        et, win = event.type(), self._modal or self._host.window()
        if et == QEvent.Type.ApplicationDeactivate or (
            not self._allow_sub_modals and et == QEvent.Type.WindowDeactivate and (win is None or _obj is win)
        ):
            self._release_if_busy()
            return False
        if not self._host.isVisible() or not self._is_active():
            return False
        if et == QEvent.Type.WindowActivate and (win is None or _obj is win):
            clear_stray_input_focus()
            return False
        modal = QApplication.activeModalWidget()
        if self._allow_sub_modals and modal is not None:
            is_msg = getattr(modal, "choice_key", None) is not None or modal.metaObject().className() in (
                "QFileDialog", "QMessageBox", "UMessageDialog",
            )
            if is_msg or (not modal.isActiveWindow() and not _obj_in_window(_obj, modal)):
                self._release_if_busy()
                return False
        elif (
            (win is not None and not win.isActiveWindow() and not _obj_in_window(_obj, win))
            or (self._modal is None and modal is not None)
            or (self._modal is not None and modal is not None and modal is not self._modal)
        ):
            return False
        if et == QEvent.Type.MouseButtonPress and not _is_text_input_widget(_obj) and not _is_combo_or_popup(_obj):
            clear_stray_input_focus()
            return False
        if et not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return False
        if isinstance(QApplication.focusWidget(), _TEXT_INPUT_TYPES):
            self._release_if_busy()
            return False
        vk, sc = _event_native_codes(event)
        if et == QEvent.Type.ShortcutOverride:
            if not (event.modifiers() & _BLOCK_MODS) and normalize_qt_key(
                event.key(), event.text(), native_vk=vk, native_scan_code=sc,
            ):
                event.accept()
                return True
            return False
        if et == QEvent.Type.KeyPress:
            return False if (event.modifiers() & _BLOCK_MODS) else self._teleop.handle_key_press(
                event.key(), event.text(), is_repeat=event.isAutoRepeat(), native_vk=vk, native_scan_code=sc,
            )
        return self._teleop.handle_key_release(
            event.key(), event.text(), is_repeat=event.isAutoRepeat(), native_vk=vk, native_scan_code=sc,
        )
