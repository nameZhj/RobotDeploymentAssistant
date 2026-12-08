# @file: src/ui/home/home_teleop_binder.py
# @brief: Home keyboard/mouse 5Hz dual-track teleop binder reusing UnifiedQtTeleopController, UnifiedTeleopKeyFilter, and global E-Stop.
# @exports: HomeTeleopBinder

from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

from PySide6.QtCore import QEvent, QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QLineEdit, QPlainTextEdit, QTextEdit, QWidget

from src.protocol.teleop_bridge import dispatch_global_estop_all, dispatch_teleop_command
from src.protocol.teleop_control import TELEOP_ONE_SHOT_KEYS, TELEOP_ROTATION_KEYS, TELEOP_TRANSLATION_KEYS, normalize_qt_key
from src.ui.common.async_task import run_in_background
from src.ui.common.teleop_key_filter import UnifiedTeleopKeyFilter, clear_stray_input_focus
from src.ui.common.unified_teleop_controller import UnifiedQtTeleopController
from src.ui.home.home_modals import PassiveConfirmModal
from src.ui.home.posture_motion_cards import MotionDpadCard, PostureControlCard

_HEALTH_TRIGGER_HEADS = frozenset({"STAND", "GAIT", "PASSIVE", "STOP", "EMERGENCY", "RELEASE", "DANCE"})


class _CtrlShortcutFilter(QObject):
    """Forwards Ctrl+1..9 and Ctrl+A shortcuts to FleetTargetBanner when Home is safely focused."""

    def __init__(self, host: QWidget, is_active: Callable[[], bool], handler: Callable[[int, Qt.KeyboardModifier], bool], parent: QObject) -> None:
        super().__init__(parent)
        self._host, self._is_active, self._handler = host, is_active, handler

    def eventFilter(self, _obj: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.KeyPress or not self._host.isVisible() or not self._is_active():
            return False
        win = self._host.window()
        if win is not None and not win.isActiveWindow():
            return False
        if QApplication.activeModalWidget() is not None or isinstance(QApplication.focusWidget(), (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
            return False
        return bool(self._handler(event.key(), event.modifiers()))


class HomeTeleopBinder(QObject):
    """Connects left-column Home cards & application keyboard events to UnifiedQtTeleopController."""

    terminalLog = Signal(str, str)
    healthRefreshRequested = Signal()

    def __init__(
        self,
        host_widget: QWidget,
        posture_card: PostureControlCard,
        motion_card: MotionDpadCard,
        target_resolver: Callable[[], Tuple[str, str, Dict[str, Any]]],
        is_active: Optional[Callable[[], bool]] = None,
        toast_mgr: Optional[Any] = None,
        ctrl_shortcut_handler: Optional[Callable[[int, Qt.KeyboardModifier], bool]] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent or host_widget)
        self._host, self._posture, self._motion = host_widget, posture_card, motion_card
        self._target_resolver, self._toast_mgr = target_resolver, toast_mgr
        self._is_active = is_active or (lambda: host_widget.isVisible())
        self._closing = False
        self._mouse_held: set[str] = set()
        self._passive_modal: Optional[PassiveConfirmModal] = None

        self.teleop = UnifiedQtTeleopController(
            http_client=None,
            target_resolver=lambda: ("A", ""),
            is_active=self._is_active,
            pad_buttons=motion_card.pad_buttons(),
            exit_nav_on_posture=True,
            on_frame_sent=lambda line: self.terminalLog.emit("tx", f"[HTTP TX] {line}"),
            parent=self,
            target_bundle_resolver=target_resolver,
            use_shared_bridge=True,
            on_emergency_stop=self.trigger_global_estop,
        )
        self.teleop.attach_pad_buttons(posture_card.pad_buttons())
        self.teleop.errorOccurred.connect(lambda msg: self.terminalLog.emit("error", msg))

        self._ctrl_filter = _CtrlShortcutFilter(host_widget, self._is_active, ctrl_shortcut_handler, self) if ctrl_shortcut_handler else None
        self._key_filter = UnifiedTeleopKeyFilter(host_widget, self.teleop, self._is_active, parent=self)
        if (app := QApplication.instance()) is not None:
            if self._ctrl_filter is not None:
                app.installEventFilter(self._ctrl_filter)
            app.installEventFilter(self._key_filter)

        posture_card.commandTriggered.connect(self._on_posture_cmd)
        motion_card.holdPressed.connect(self._on_hold_pressed)
        motion_card.holdReleased.connect(self._on_hold_released)
        motion_card.emergencyStopClicked.connect(lambda: (self._flash_key("Space"), self.trigger_global_estop()))
        motion_card.customCommandSubmitted.connect(self._on_custom_cmd)
        self.destroyed.connect(self.cleanup)

    @staticmethod
    def is_supported_key_token(token: str) -> bool:
        t = (token or "").strip()
        if t in TELEOP_ONE_SHOT_KEYS or t in TELEOP_TRANSLATION_KEYS or t in TELEOP_ROTATION_KEYS:
            return True
        return normalize_qt_key(0, t) != ""

    def _flash_key(self, key_tok: str) -> None:
        self._posture.set_key_active(key_tok, True)
        self._motion.set_key_active(key_tok, True)
        QTimer.singleShot(200, lambda: self._clear_flash(key_tok))

    def _clear_flash(self, key_tok: str) -> None:
        if not self._closing:
            self._posture.set_key_active(key_tok, False)
            self._motion.set_key_active(key_tok, False)

    def _on_posture_cmd(self, cmd: str) -> None:
        clear_stray_input_focus()
        if cmd == "STOP":
            self._flash_key("Space")
            return self.trigger_global_estop()
        if cmd == "PASSIVE":
            return self.open_passive_confirm()
        if cmd == "STAND":
            self._flash_key("1")
        elif cmd == "GAIT":
            self._flash_key("2")
        self.send_command(cmd, exit_nav=True)

    def _on_custom_cmd(self, cmd: str) -> None:
        clear_stray_input_focus()
        upper = cmd.strip().upper()
        if upper == "STOP":
            return self.trigger_global_estop()
        if upper == "PASSIVE":
            return self.open_passive_confirm()
        self.send_command(upper)

    def _on_hold_pressed(self, tok: str) -> None:
        clear_stray_input_focus()
        self._mouse_held.add(tok)
        self.teleop.handle_key_press(0, tok, is_repeat=False, bypass_focus_check=True)

    def _on_hold_released(self, tok: str) -> None:
        if tok not in self._mouse_held:
            return
        self._mouse_held.discard(tok)
        self.teleop.handle_key_release(0, tok, is_repeat=False, bypass_focus_check=True)

    def clear_all_movement(self, send_stop: bool = True) -> None:
        self._mouse_held.clear()
        self.teleop.release_all(send_stop=send_stop)

    def open_passive_confirm(self) -> None:
        self.clear_all_movement(send_stop=False)
        if self._passive_modal is None:
            self._passive_modal = PassiveConfirmModal(self._host)
        if self._passive_modal.exec():
            self.send_command("PASSIVE")

    def trigger_global_estop(self) -> None:
        self.clear_all_movement(send_stop=False)
        self.terminalLog.emit("error", "[GLOBAL E-STOP] 无视勾选态，正在向全部在线机器人下发全局急停...")
        run_in_background(dispatch_global_estop_all, on_done=self._on_estop_done, on_error=self._on_estop_err)

    def _on_estop_done(self, res: Any) -> None:
        if self._closing:
            return
        ok = bool(isinstance(res, dict) and res.get("ok"))
        msg = (res.get("msg") if isinstance(res, dict) else "") or "全局急停已触发"
        self.terminalLog.emit("tx" if ok else "error", f"[GLOBAL E-STOP] {msg}")
        if self._toast_mgr is not None:
            tip = "全队急停已下发至全部机器人（可按 1 解锁站立或点击卡片「复位」解除锁定）" if ok else msg
            self._toast_mgr.show_toast(tip, "warning" if ok else "error")
        QTimer.singleShot(350, self._emit_health_refresh)

    def _on_estop_err(self, err: str) -> None:
        if not self._closing:
            self.terminalLog.emit("error", f"[GLOBAL E-STOP] 异常: {err}")

    def send_command(self, command_str: str, exit_nav: Optional[bool] = None) -> None:
        cmd = (command_str or "").strip().upper()
        if not cmd:
            return
        target_str, first_ip, tmap = self._target_resolver()
        if not target_str:
            return self.terminalLog.emit("error", f"[HTTP WARN] 未选中任何受控目标！请先添加或勾选机器人（拟下发: {cmd}）")
        head = cmd.split(",", 1)[0]
        run_in_background(
            lambda: dispatch_teleop_command(target_str, cmd, robot_ip=first_ip, targets_map=tmap, exit_nav=exit_nav),
            on_done=lambda res: self._on_cmd_done(target_str, cmd, head, res),
            on_error=lambda err: (None if self._closing else self.terminalLog.emit("error", f"[HTTP ERROR] {target_str}|{cmd}: {err}")),
        )

    def _on_cmd_done(self, target_str: str, cmd: str, head: str, res: Any) -> None:
        if self._closing:
            return
        if isinstance(res, dict) and (res.get("success") or res.get("ok")):
            rows = res.get("results") if isinstance(res.get("results"), list) else []
            exited = any(isinstance(r, dict) and (r.get("data") or {}).get("nav_exited") for r in rows)
            tag = " [已退出导航进入遥控模式]" if exited else ""
            if res.get("sync_mode") == "TWO_PHASE_EXEC_AT":
                lead_ms = int(res.get("lead_time_ms") or 400)
                self.terminalLog.emit("rx", f"[SYNC DANCE] {target_str} 两阶段齐步调度 ({lead_ms}ms 后同步起跳)")
            elif res.get("all_ok") is False and rows:
                for r in rows:
                    lvl = "tx" if r.get("ok") else "error"
                    pfx = "[HTTP TX]" if r.get("ok") else "[HTTP REJECT]"
                    self.terminalLog.emit(lvl, f"{pfx} {r.get('target')}|{cmd} -> {r.get('msg')}")
            else:
                self.terminalLog.emit("tx", f"[HTTP TX] {target_str}|{cmd}{tag} -> {res.get('msg') or 'OK'}")
            if head in _HEALTH_TRIGGER_HEADS:
                QTimer.singleShot(350, self._emit_health_refresh)
        else:
            msg = res.get("msg") if isinstance(res, dict) else "下位机 HTTP 不可达"
            self.terminalLog.emit("error", f"[HTTP FAIL] {target_str}|{cmd} -> {msg or '下位机 HTTP 不可达'}")

    def _emit_health_refresh(self) -> None:
        if not self._closing:
            self.healthRefreshRequested.emit()

    def cleanup(self) -> None:
        if self._closing:
            return
        self._closing = True
        if (app := QApplication.instance()) is not None:
            app.removeEventFilter(self._key_filter)
            if self._ctrl_filter is not None:
                app.removeEventFilter(self._ctrl_filter)
        self._mouse_held.clear()
        self.teleop.release_all(send_stop=False)
        self.teleop.shutdown()
