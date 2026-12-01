# @file: src/ui/shell/global_teleop_manager.py
# @brief: App-wide global teleop coordinator toggled from the top titlebar, active across every workspace page.
# @exports: GlobalTeleopManager

from __future__ import annotations

from typing import Optional, Tuple
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QWidget

from src.core.event_bus import StudioEvent
from src.network.robot_fleet_registry import get_fleet_registry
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
            is_active=self.is_active,
            exit_nav_on_posture=False,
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

    def _resolve_target(self) -> Tuple[str, str]:
        sc = self.state.slam_client.state
        if getattr(sc, "active", False) and str(getattr(sc, "robot_ip", "") or "").strip():
            return str(sc.target_id or "A").upper(), str(sc.robot_ip).strip()
        if self._preferred_ip:
            return (self._preferred_tid or "A").upper(), self._preferred_ip
        for tr in self.state.tracks:
            ip = str(getattr(tr, "robot_ip", "") or "").strip()
            if ip:
                return str(getattr(tr, "target_id", "A") or "A").upper(), ip
        try:
            for item in get_fleet_registry().list_robots(selected_only=True):
                ip = str(item.get("ip") or "").strip()
                if ip:
                    return str(item.get("id") or "A").upper(), ip
        except Exception:
            pass
        return "A", ""

    def is_active(self) -> bool:
        return bool(self._active)

    def set_preferred_target(self, target_id: str, robot_ip: str) -> None:
        self._preferred_tid = str(target_id or "A").strip().upper()
        self._preferred_ip = str(robot_ip or "").strip()

    def set_active(self, active: bool, silent: bool = False) -> bool:
        want = bool(active)
        app = QApplication.instance()
        if want:
            tid, ip = self._resolve_target()
            if not ip:
                self._active = False
                self.activeChanged.emit(False)
                self.state.bus.publish(StudioEvent.GLOBAL_TELEOP_CHANGED, False)
                self.state.notify("请先添加并配置机器人设备地址后再启动遥控", "warn")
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
                self.state.notify(
                    f"全局遥控已启动（目标: {tid}），当前可在任意界面使用 W/A/S/D/Q/E/空格/1/2 遥控",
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

    def handle_pad_press(self, tok: str) -> bool:
        if not self._active:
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
