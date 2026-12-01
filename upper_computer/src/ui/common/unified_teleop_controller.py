# @file: src/ui/common/unified_teleop_controller.py
# @brief: Unified Qt 5Hz teleop controller & key filter matching homepage parallel non-blocking G1 HTTP command semantics.
# @exports: UnifiedQtTeleopController, UnifiedTeleopKeyFilter, clear_stray_input_focus

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import time
from typing import Any, Callable, Dict, Optional, Tuple
from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QComboBox, QDialog, QLineEdit, QPlainTextEdit, QTextEdit

from src.core.diag_logger import log_diag_event
from src.protocol.teleop_control import (
    TELEOP_ROTATION_KEYS, TELEOP_TICK_INTERVAL_MS, TELEOP_TRANSLATION_KEYS,
    TeleopKeyController, TeleopSessionSequencer, normalize_qt_key, parse_teleop_command,
)

_TEXT_INPUT_TYPES = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)
_BLOCK_MODS = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier


def _is_text_input_widget(obj: object) -> bool:
    cur = obj
    for _ in range(3):
        if cur is None:
            return False
        if isinstance(cur, _TEXT_INPUT_TYPES):
            return True
        parent_fn = getattr(cur, "parent", None)
        cur = parent_fn() if callable(parent_fn) else None
    return False


def clear_stray_input_focus() -> None:
    """Clear focus when an editable field/dropdown is holding keyboard events unintentionally."""
    fw = QApplication.focusWidget()
    if isinstance(fw, (*_TEXT_INPUT_TYPES, QComboBox)):
        fw.clearFocus()


class UnifiedQtTeleopController(QObject):
    """Homepage-identical dual-track parallel 5Hz HTTP teleop controller without global QThreadPool blocking."""

    errorOccurred = Signal(str)

    def __init__(
        self,
        http_client: Any,
        target_resolver: Callable[[], Tuple[str, str]],
        is_active: Callable[[], bool],
        is_input_focused: Callable[[], bool] = lambda: False,
        pad_buttons: Optional[Dict[str, Any]] = None,
        active_variant: str = "primary",
        exit_nav_on_posture: bool = False,
        on_frame_sent: Optional[Callable[[str], None]] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._http, self._target_resolver, self._is_active = http_client, target_resolver, is_active
        self._is_input_focused = is_input_focused
        self._pad_buttons = pad_buttons if pad_buttons is not None else {}
        self._active_variant, self._exit_nav, self._on_frame_sent = active_variant, bool(exit_nav_on_posture), on_frame_sent
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="TeleopHTTP")
        self._shutting_down = False

        self._cmd_gen: int = 0
        self._seq = TeleopSessionSequencer()
        self._track_busy: Dict[str, bool] = {"translation": False, "rotation": False}
        self._track_gen: Dict[str, int] = {"translation": 0, "rotation": 0}
        self._track_started: Dict[str, float] = {"translation": 0.0, "rotation": 0.0}
        self.ctrl = TeleopKeyController()
        self.timer = QTimer(self)
        self.timer.setInterval(TELEOP_TICK_INTERVAL_MS)
        self.timer.timeout.connect(self._send_active_tick)
        self.destroyed.connect(self.shutdown)

    def _submit(self, fn: Callable[[], None]) -> None:
        if not self._shutting_down:
            try:
                self._pool.submit(fn)
            except RuntimeError:
                pass

    def _is_track_busy(self, track: str) -> bool:
        if self._track_busy.get(track) and (time.monotonic() - self._track_started.get(track, 0.0)) > 1.5:
            self._track_busy[track] = False
        return bool(self._track_busy.get(track))

    def _set_btn_active(self, tok: str, active: bool) -> None:
        btn = self._pad_buttons.get(tok)
        if btn is not None and tok != "Space":
            btn.set_variant(self._active_variant if active else "default")

    def _dispatch_cmd(
        self, tid: str, ip: str, cmd_str: str, exit_nav: bool, timeout_s: float, notify_fail: bool,
        teleop_meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        try:
            cmd, params = parse_teleop_command(cmd_str)
            resp = self._http.send_command(ip, tid, cmd, params, exit_nav=exit_nav, timeout_override=timeout_s, teleop_meta=teleop_meta)
            if resp.ok and self._on_frame_sent is not None: self._on_frame_sent(f"{tid}|{cmd_str}")
            elif not resp.ok and (notify_fail or resp.status_code): self.errorOccurred.emit(f"遥控指令 {cmd_str} 下发失败: {resp.message}")
        except Exception as ex:
            if notify_fail: self.errorOccurred.emit(f"遥控指令异常: {ex}")

    def _send_track_cmd(self, track: str, cmd_str: str, force: bool = False) -> None:
        if not force and self._is_track_busy(track): return
        tid, ip = self._target_resolver()
        if not ip:
            if force: self.errorOccurred.emit("请先添加并配置机器人设备地址")
            return
        gen, tmeta = self._cmd_gen, self._seq.next_meta()
        self._track_gen[track] += 1; tgen = self._track_gen[track]
        self._track_busy[track], self._track_started[track] = True, time.monotonic()

        def _bg() -> None:
            try:
                if gen == self._cmd_gen:
                    self._dispatch_cmd(tid, ip, cmd_str, False, 1.8, force, teleop_meta=tmeta)
            finally:
                if self._track_gen.get(track) == tgen: self._track_busy[track] = False

        self._submit(_bg)

    def send_cmd_async(self, cmd_str: str, movement_tick: bool = False) -> None:
        if cmd_str.strip().upper() == "STOP":
            self.send_stop_async(emergency=False)
            return
        tid, ip = self._target_resolver()
        if not ip:
            self.errorOccurred.emit("请先添加并配置机器人设备地址")
            return
        cmd, _ = parse_teleop_command(cmd_str)
        exit_nav = bool(self._exit_nav and cmd in ("STAND", "GAIT"))
        self._submit(lambda: self._dispatch_cmd(tid, ip, cmd_str, exit_nav, 2.0, not movement_tick))

    def send_stop_async(self, emergency: bool = False) -> None:
        self._cmd_gen += 1
        for trk in ("translation", "rotation"):
            self._track_gen[trk] += 1; self._track_busy[trk] = False
        tid, ip = self._target_resolver()
        if not ip: return
        gen, tmeta = self._cmd_gen, self._seq.next_meta()
        log_diag_event("TELEOP_INPUT", f"send_stop emergency={emergency}", session=tmeta["teleop_session"], seq=tmeta["teleop_seq"], target=tid)

        def _bg() -> None:
            try:
                if not emergency and gen != self._cmd_gen: return
                stop_res = self._http.send_stop(ip, emergency=emergency, timeout_override=2.0, teleop_meta=tmeta)
                if not emergency:
                    if self._on_frame_sent is not None and stop_res.ok: self._on_frame_sent(f"{tid}|STOP")
                    if not stop_res.ok: self.errorOccurred.emit(stop_res.message or "STOP 下发失败")
                    return
                if not stop_res.ok and stop_res.status_code == 0:
                    self.errorOccurred.emit(f"急停 STOP 失败: {stop_res.message}"); return
                stand_res = self._http.send_command(ip, tid, "STAND", [], exit_nav=self._exit_nav, timeout_override=2.0)
                if self._on_frame_sent is not None and stop_res.ok and stand_res.ok: self._on_frame_sent(f"{tid}|STOP->STAND")
                elif not (stop_res.ok and stand_res.ok): self.errorOccurred.emit(stand_res.message or stop_res.message or "急停失败")
            except Exception as ex:
                self.errorOccurred.emit(f"遥控停止异常: {ex}")

        self._submit(_bg)

    def _send_active_tick(self) -> None:
        if not self._is_active():
            self.release_all(send_stop=False)
            return
        if self.ctrl.active_translation:
            cmd = TELEOP_TRANSLATION_KEYS.get(self.ctrl.active_translation[-1])
            if cmd:
                self._send_track_cmd("translation", cmd, force=False)
        if self.ctrl.active_rotation:
            cmd = TELEOP_ROTATION_KEYS.get(self.ctrl.active_rotation[-1])
            if cmd:
                self._send_track_cmd("rotation", cmd, force=False)

    def handle_key_press(self, key_code: int, text: str = "", is_repeat: bool = False, bypass_focus_check: bool = False) -> bool:
        if (not bypass_focus_check and self._is_input_focused()) or not self._is_active():
            return False
        tok = normalize_qt_key(key_code, text)
        res = self.ctrl.key_press(tok, is_repeat=is_repeat)
        if not res["handled"] or is_repeat:
            return bool(res["handled"])
        self._set_btn_active(tok, True)
        log_diag_event("TELEOP_INPUT", f"press src={'pad' if bypass_focus_check else 'key'} tok={tok}", key_code=key_code, active=self.ctrl.active_tokens())
        if res["emergency_stop"]:
            self.timer.stop()
            for k in list(self._pad_buttons):
                self._set_btn_active(k, False)
            self.send_stop_async(emergency=True)
            return True
        if res["kind"] == "one_shot":
            for cmd in res["commands"]:
                self.send_cmd_async(cmd, movement_tick=False)
            return True
        if res["kind"] == "translation" and (cmd := TELEOP_TRANSLATION_KEYS.get(tok)):
            self._send_track_cmd("translation", cmd, force=True)
        elif res["kind"] == "rotation" and (cmd := TELEOP_ROTATION_KEYS.get(tok)):
            self._send_track_cmd("rotation", cmd, force=True)
        if not self.timer.isActive():
            self.timer.start()
        return True

    def handle_key_release(self, key_code: int, text: str = "", is_repeat: bool = False, bypass_focus_check: bool = False) -> bool:
        if not bypass_focus_check and self._is_input_focused():
            return False
        tok = normalize_qt_key(key_code, text)
        res = self.ctrl.key_release(tok, is_repeat=is_repeat)
        if not res["handled"]:
            return False
        self._set_btn_active(tok, False)
        log_diag_event("TELEOP_INPUT", f"release src={'pad' if bypass_focus_check else 'key'} tok={tok}", stop=res["send_soft_stop"], active=self.ctrl.active_tokens())
        if res["stop_timer"]:
            self.timer.stop()
        if res["send_soft_stop"] and self._is_active():
            self.send_stop_async(emergency=False)
        return True

    def release_all(self, send_stop: bool = True) -> None:
        self._cmd_gen += 1
        self.timer.stop()
        had = self.ctrl.clear()
        if had: log_diag_event("TELEOP_INPUT", f"release_all send_stop={send_stop}", session=self._seq.session_id)
        for k in list(self._pad_buttons):
            self._set_btn_active(k, False)
        if send_stop and had and self._is_active():
            self.send_stop_async(emergency=False)

    def shutdown(self, _=None) -> None:
        if not self._shutting_down:
            self._shutting_down = True
            self.timer.stop()
            self._pool.shutdown(wait=False, cancel_futures=True)


class UnifiedTeleopKeyFilter(QObject):
    """Window/modal-safe application key & focus filter shared across global teleop, SLAM mapping, and waypoints."""

    def __init__(
        self,
        host_widget,
        teleop: UnifiedQtTeleopController,
        is_teleop_active: Callable[[], bool],
        modal_owner: Optional[QDialog] = None,
        allow_non_message_modals: bool = False,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent or host_widget)
        self._host, self._teleop, self._is_active = host_widget, teleop, is_teleop_active
        self._modal, self._allow_sub_modals = modal_owner, bool(allow_non_message_modals)

    def eventFilter(self, _obj, event) -> bool:
        et = event.type()
        win = self._modal or self._host.window()
        if et == QEvent.Type.ApplicationDeactivate or (not self._allow_sub_modals and et == QEvent.Type.WindowDeactivate and (win is None or _obj is win)):
            self._teleop.release_all(send_stop=True); return False
        if not self._host.isVisible() or not self._is_active():
            return False
        if et == QEvent.Type.WindowActivate and (win is None or _obj is win):
            clear_stray_input_focus(); return False
        modal = QApplication.activeModalWidget()
        if self._allow_sub_modals and modal is not None:
            is_msg = getattr(modal, "choice_key", None) is not None or modal.metaObject().className() in ("QFileDialog", "QMessageBox", "UMessageDialog")
            if is_msg or not modal.isActiveWindow():
                if not self._teleop.ctrl.is_idle() or self._teleop.timer.isActive():
                    self._teleop.release_all(send_stop=True)
                return False
        elif (win is not None and not win.isActiveWindow()) or (self._modal is None and modal is not None) or (self._modal is not None and modal is not None and modal is not self._modal):
            return False
        if et == QEvent.Type.MouseButtonPress and not _is_text_input_widget(_obj):
            clear_stray_input_focus(); return False
        if et not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return False
        if isinstance(QApplication.focusWidget(), _TEXT_INPUT_TYPES):
            if not self._teleop.ctrl.is_idle() or self._teleop.timer.isActive():
                self._teleop.release_all(send_stop=True)
            return False
        if et == QEvent.Type.ShortcutOverride:
            if not (event.modifiers() & _BLOCK_MODS) and normalize_qt_key(event.key(), event.text()):
                event.accept(); return True
            return False
        if et == QEvent.Type.KeyPress:
            return False if (event.modifiers() & _BLOCK_MODS) else self._teleop.handle_key_press(event.key(), event.text(), is_repeat=event.isAutoRepeat())
        return self._teleop.handle_key_release(event.key(), event.text(), is_repeat=event.isAutoRepeat())
