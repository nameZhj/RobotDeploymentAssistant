# @file: src/ui/shell/global_teleop_manager.py
# @brief: App-wide global teleop coordinator toggled from the top titlebar, active across every workspace page.
# @exports: GlobalTeleopManager

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QWidget

from src.core.event_bus import StudioEvent
from src.network.fleet_selection_store import get_fleet_selection_store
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
    targetChanged = Signal()
    emergencyStopRequested = Signal()

    def __init__(self, state: StudioStateService, host_window: QWidget, parent: Optional[QObject] = None) -> None:
        super().__init__(parent or host_window)
        self.state = state
        self._host = host_window
        self._active = False
        self._mapping_exclusive = False
        self._single_exclusive = False
        self._solo_tid = ""
        self._solo_scope_active = True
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
            on_emergency_stop=self.emergencyStopRequested.emit,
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
        m_active = bool(getattr(sc, "active", False))
        eff_solo = self._solo_tid if self._solo_scope_active else ""
        if self._single_exclusive and not self.is_mapping_exclusive():
            eff_tid, eff_ip = self._preferred_tid, self._preferred_ip
        else:
            eff_tid = self._preferred_tid if self.is_mapping_exclusive() else (self._preferred_tid or eff_solo)
            eff_ip = self._preferred_ip if self._preferred_tid else ""
        return resolve_teleop_targets(
            preferred_tid=eff_tid,
            preferred_ip=eff_ip,
            mapping_active=m_active,
            mapping_tid=(str(getattr(sc, "target_id", "") or "") if m_active else ""),
            mapping_ip=(str(getattr(sc, "robot_ip", "") or "") if m_active else ""),
            tracks=self.state.tracks,
            mapping_exclusive=self._mapping_exclusive,
            single_exclusive=bool(self._single_exclusive and not self.is_mapping_exclusive()),
        )

    def _resolve_target(self) -> Tuple[str, str]:
        tstr, ip, _ = self._resolve_bundle()
        return (tstr or "A"), ip

    def is_active(self) -> bool:
        return bool(self._active)

    def set_mapping_exclusive(self, enabled: bool) -> None:
        self._mapping_exclusive = bool(enabled)
        self.targetChanged.emit()

    def set_solo_target(self, target_id: str) -> None:
        """Select a single robot for Choreography teleop without mutating Homepage group selection."""
        self._solo_tid = str(target_id or "").strip().upper()
        self.targetChanged.emit()

    def clear_solo_target(self) -> None:
        """Return Choreography teleop to Homepage-synchronized group mode."""
        self._solo_tid = ""
        self.targetChanged.emit()

    def get_solo_target(self) -> str:
        return self._solo_tid

    def set_solo_scope_active(self, active: bool) -> None:
        """Restrict Solo override to the Choreography page without erasing the selected Solo target."""
        want = bool(active)
        if self._solo_scope_active != want:
            self._solo_scope_active = want
            self.targetChanged.emit()

    def is_mapping_exclusive(self) -> bool:
        return bool(self._mapping_exclusive or getattr(self.state.slam_client.state, "active", False))

    def active_target_summary(self) -> Tuple[str, str]:
        store = get_fleet_selection_store()
        conflicts = store.get_all_identity_conflicts()
        tstr, ip, _ = self._resolve_bundle()
        if conflicts:
            return f"身份冲突: {','.join(sorted(conflicts.keys()))}", "danger"
        if not ip:
            return "受控: 未配置目标", "neutral"
        if self.is_mapping_exclusive():
            return f"建图单控: {tstr}", "warn"
        if self._preferred_tid or (self._solo_tid and self._solo_scope_active):
            return f"单控: {tstr}", "warn"
        cnt = len([x for x in tstr.split(",") if x.strip()])
        return (f"受控: {tstr} ({cnt}台)" if cnt > 1 else f"受控: {tstr}"), "ok"

    def set_preferred_target(self, target_id: str, robot_ip: str = "") -> None:
        ntid, nip = str(target_id or "A").strip().upper(), str(robot_ip or "").strip()
        changed = (ntid != self._preferred_tid) or (nip != self._preferred_ip)
        self._preferred_tid, self._preferred_ip = ntid, nip
        if self.is_mapping_exclusive():
            get_fleet_selection_store().set_mapping_robot_id(self._preferred_tid)
        if changed:
            self.targetChanged.emit()

    def set_single_robot_lock(self, enabled: bool, target_id: str = "", robot_ip: str = "") -> None:
        """Strictly lock global teleop to one robot (or release the lock), stopping active motion first."""
        if self._active:
            self.release_all(send_stop=True)
        if enabled:
            raw_tid = str(target_id or "").strip().upper()
            clean_tid = raw_tid.split(",", 1)[0].strip() if "," in raw_tid else raw_tid
            if clean_tid == "ALL":
                clean_tid = ""
            self._single_exclusive = True
            self._preferred_tid = clean_tid
            self._preferred_ip = str(robot_ip or "").strip() if clean_tid else ""
        else:
            self._single_exclusive = False
            self._preferred_tid = ""
            self._preferred_ip = ""
        self.targetChanged.emit()

    def clear_preferred_target(self) -> None:
        changed = bool(self._preferred_tid or self._preferred_ip)
        self._preferred_tid = ""
        self._preferred_ip = ""
        if changed:
            self.targetChanged.emit()

    def register_pad_buttons(self, buttons: Dict[str, Any], variant: str = "primary") -> None:
        self.controller.attach_pad_buttons(buttons, variant=variant)

    def unregister_pad_buttons(self, buttons: Dict[str, Any]) -> None:
        self.controller.detach_pad_buttons(buttons)

    def rearm(self) -> None:
        """Re-arm controller pool and clear stale target overrides when reusing a closed Studio window."""
        self.controller.rearm()
        self._single_exclusive = False
        self.clear_preferred_target()
        self._solo_tid = ""
        self._active = False
        self.activeChanged.emit(False)
        self.targetChanged.emit()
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
