# @file: src/ui/shell/global_teleop_manager.py
# @brief: App-wide global teleop coordinator toggled from the top titlebar, active across every workspace page.
# @exports: GlobalTeleopManager

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QWidget

from src.core.event_bus import StudioEvent
from src.protocol.teleop_bridge import resolve_teleop_targets
from src.services.studio_state_service import StudioStateService
from src.ui.common.unified_teleop_controller import (
    UnifiedQtTeleopController,
    UnifiedTeleopKeyFilter,
    clear_stray_input_focus,
)


class GlobalTeleopManager(QObject):
    """Owns global keyboard teleop state across all Studio pages and modals."""

    activeChanged = Signal(bool)

    def __init__(self, state: StudioStateService, host_window: QWidget, parent: Optional[QObject] = None) -> None:
        super().__init__(parent or host_window)
        self.state = state
        self._host = host_window
        self._active = False
        self._preferred_tid = ""
        self._preferred_ip = ""

        self.controller = UnifiedQtTeleopController(
            http_client=state.http_rpc,
            target_resolver=self._resolve_target,
            target_bundle_resolver=self._resolve_bundle,
            is_active=self.is_active,
            is_mapping_active=lambda: bool(self.state.slam_client.state.active),
            exit_nav_on_posture=True,
            use_shared_bridge=True,
            on_frame_sent=self._on_frame_sent,
            parent=self,
        )
        self.controller.errorOccurred.connect(lambda msg: self.state.notify(msg, "warn"))
        self._key_filter = UnifiedTeleopKeyFilter(
            host_widget=host_window,
            teleop=self.controller,
            is_teleop_active=self.is_active,
            modal_owner=None,
            allow_non_message_modals=True,
            parent=self,
        )

    def _on_frame_sent(self, frame: str) -> None:
        self.state.slam_client.state.last_frame_sent = frame

    def _resolve_bundle(self) -> Tuple[str, str, Dict[str, Any]]:
        sc = self.state.slam_client.state
        return resolve_teleop_targets(
            preferred_tid=self._preferred_tid,
            preferred_ip=self._preferred_ip,
            mapping_active=bool(getattr(sc, "active", False)),
            mapping_tid=str(getattr(sc, "target_id", "") or ""),
            mapping_ip=str(getattr(sc, "robot_ip", "") or ""),
            tracks=self.state.tracks,
        )

    def _resolve_target(self) -> Tuple[str, str]:
        tstr, ip, _ = self._resolve_bundle()
        return (tstr or "A"), ip

    def is_active(self) -> bool:
        return bool(self._active)

    def set_preferred_target(self, target_id: str, robot_ip: str = "") -> None:
        self._preferred_tid = str(target_id or "A").strip().upper()
        self._preferred_ip = str(robot_ip or "").strip()

    def clear_preferred_target(self) -> None:
        self._preferred_tid = ""
        self._preferred_ip = ""

    def register_pad_buttons(self, buttons: Dict[str, Any], variant: str = "primary") -> None:
        self.controller.attach_pad_buttons(buttons, variant=variant)

    def unregister_pad_buttons(self, buttons: Dict[str, Any]) -> None:
        self.controller.detach_pad_buttons(buttons)

    def rearm(self) -> None:
        """Re-arm controller pool and clear stale target overrides when reusing a closed Studio window."""
        self.controller.rearm()
        self.clear_preferred_target()
        self._active = False
        self.activeChanged.emit(False)
        self.state.bus.publish(StudioEvent.GLOBAL_TELEOP_CHANGED, False)

    def suspend_for_hide(self) -> None:
        """Deactivate global teleop on window hide without permanently terminating its thread pool."""
        self.set_active(False, silent=True)

    def set_active(self, active: bool, silent: bool = False) -> bool:
        want = bool(active)
        app = QApplication.instance()
        if want:
            self.controller.rearm()
            tstr, ip, tmap = self._resolve_bundle()
            if not ip and not tmap:
                self._active = False
                self.activeChanged.emit(False)
                self.state.bus.publish(StudioEvent.GLOBAL_TELEOP_CHANGED, False)
                self.state.notify("请先在主页或设备总览添加并配置机器人 IP 后再启动遥控", "warn")
                return False
            already = self._active
            self._active = True
            clear_stray_input_focus()
            if app is not None:
                app.removeEventFilter(self._key_filter)
                app.installEventFilter(self._key_filter)
            if not already:
                self.activeChanged.emit(True)
                self.state.bus.publish(StudioEvent.GLOBAL_TELEOP_CHANGED, True)
            if not silent and not already:
                target_desc = tstr if "," in tstr else f"{tstr} @ {ip}"
                self.state.notify(
                    f"全局遥控已启动（目标: {target_desc}），可使用 W/A/S/D/Q/E/空格/1/2 遥控",
                    "ok",
                )
            return True

        was = self._active
        self.controller.release_all(send_stop=was)
        self._active = False
        if app is not None:
            app.removeEventFilter(self._key_filter)
        if was:
            self.activeChanged.emit(False)
            self.state.bus.publish(StudioEvent.GLOBAL_TELEOP_CHANGED, False)
            if not silent:
                self.state.notify("全局遥控已关闭", "info")
        return True

    def toggle(self) -> bool:
        return self.set_active(not self._active)

    def handle_pad_press(self, tok: str, auto_activate: bool = False) -> bool:
        if not self._active:
            if not auto_activate or not self.set_active(True, silent=False):
                return False
        clear_stray_input_focus()
        if tok == "Space":
            return self.controller.handle_key_press(0x20, " ", is_repeat=False, bypass_focus_check=True)
        return self.controller.handle_key_press(0, tok, is_repeat=False, bypass_focus_check=True)

    def handle_pad_release(self, tok: str) -> bool:
        if not self._active:
            return False
        return self.controller.handle_key_release(0, tok, is_repeat=False, bypass_focus_check=True)

    def release_all(self, send_stop: bool = True) -> None:
        self.controller.release_all(send_stop=send_stop)

    def shutdown(self) -> None:
        self.set_active(False, silent=True)
        self.controller.shutdown()
