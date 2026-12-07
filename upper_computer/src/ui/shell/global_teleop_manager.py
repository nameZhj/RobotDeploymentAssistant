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
        self._mapping_tid = ""
        self._mapping_ip = ""
        self._single_exclusive = False
        self._single_tid = ""
        self._single_ip = ""
        self._solo_tid = ""
        self._solo_scope_active = True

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
        if bool(getattr(sc, "active", False)):
            return resolve_teleop_targets(
                preferred_tid=self._mapping_tid, preferred_ip=self._mapping_ip,
                mapping_active=True, mapping_tid=str(getattr(sc, "target_id", "") or ""),
                mapping_ip=str(getattr(sc, "robot_ip", "") or ""), tracks=self.state.tracks, mapping_exclusive=True,
            )
        if self._mapping_exclusive:
            return resolve_teleop_targets(
                preferred_tid=self._mapping_tid, preferred_ip=self._mapping_ip,
                tracks=self.state.tracks, mapping_exclusive=True,
            )
        if self._single_exclusive:
            return resolve_teleop_targets(
                preferred_tid=self._single_tid, preferred_ip=self._single_ip,
                tracks=self.state.tracks, single_exclusive=True,
            )
        eff_solo = self._solo_tid if self._solo_scope_active else ""
        return resolve_teleop_targets(
            preferred_tid=eff_solo, preferred_ip="", tracks=self.state.tracks,
            mapping_exclusive=False, single_exclusive=False,
        )

    def _resolve_target(self) -> Tuple[str, str]:
        tstr, ip, _ = self._resolve_bundle()
        return (tstr or "A"), ip

    def is_active(self) -> bool:
        return bool(self._active)

    def set_mapping_exclusive(self, enabled: bool) -> None:
        want = bool(enabled)
        if want == self._mapping_exclusive:
            return
        if self._active and not getattr(self.state.slam_client.state, "active", False):
            self.release_all(send_stop=True)
        self._mapping_exclusive = want
        self.targetChanged.emit()

    def notify_mapping_state_changed(self, active: bool) -> None:
        """Stop motion on transition back to fleet mode when mapping exits outside mapping page."""
        if not bool(active) and self._active and not self._mapping_exclusive:
            self.release_all(send_stop=True)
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
        if bool(getattr(self.state.slam_client.state, "active", False)):
            return (f"建图单控: G1-{tstr}", "warn") if ip else ("建图单控: 未配置目标", "neutral")
        if self._mapping_exclusive:
            return (f"建图页单控: G1-{tstr}", "warn") if ip else ("建图页单控: 未配置目标", "neutral")
        if self._single_exclusive:
            return (f"单控锁定: G1-{tstr}", "warn") if ip else ("单控锁定: 未配置目标", "neutral")
        if not ip:
            return ("未勾选受控机器人" if store.get_robots() else "受控: 未配置目标"), "neutral"
        if self._solo_tid and self._solo_scope_active:
            return f"单控: {tstr}", "warn"
        cnt = len([x for x in tstr.split(",") if x.strip()])
        return (f"群控: {tstr} ({cnt}台)" if cnt > 1 else f"单机: {tstr}"), "ok"

    def set_mapping_target(self, target_id: str, robot_ip: str = "") -> None:
        """Bind mapping-mode single-robot target without ever affecting non-mapping group teleop."""
        raw = str(target_id or "").strip().upper()
        ntid = "" if raw == "ALL" else (raw.split(",", 1)[0].strip() if "," in raw else raw)
        nip = str(robot_ip or "").strip() if ntid else ""
        changed = (ntid != self._mapping_tid) or (nip != self._mapping_ip)
        if changed and self._active and self.is_mapping_exclusive() and not getattr(self.state.slam_client.state, "active", False):
            self.release_all(send_stop=True)
        self._mapping_tid, self._mapping_ip = ntid, nip
        if ntid:
            get_fleet_selection_store().set_mapping_robot_id(ntid)
        if changed:
            self.targetChanged.emit()

    def set_preferred_target(self, target_id: str, robot_ip: str = "") -> None:
        self.set_mapping_target(target_id, robot_ip)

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
            self._single_tid = clean_tid
            self._single_ip = str(robot_ip or "").strip() if clean_tid else ""
        else:
            self._single_exclusive = False
            self._single_tid = ""
            self._single_ip = ""
        self.targetChanged.emit()

    def clear_preferred_target(self) -> None:
        changed = bool(self._mapping_tid or self._mapping_ip)
        self._mapping_tid = ""
        self._mapping_ip = ""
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
        self._single_tid = ""
        self._single_ip = ""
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
                msg = (
                    "请先在顶部「受控机群」栏勾选至少一台机器人后再启动遥控"
                    if (get_fleet_selection_store().get_robots() and not self.is_mapping_exclusive() and not self._single_exclusive)
                    else "请先在主页或设备总览添加并配置机器人 IP 后再启动遥控"
                )
                self.state.notify(msg, "warn")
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
