# @file: src/ui/modals/teleop_waypoint_helper.py
# @brief: Modal teleop-waypoint helper delegating WASD/QE 5Hz teleop & Space E-stop to UnifiedQtTeleopController.
# @exports: TeleopWaypointPanel

from __future__ import annotations

import math
from typing import Any, Dict, Optional, Tuple
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QApplication, QDialog, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from src.core.event_bus import StudioEvent, Subscription
from src.network.robot_fleet_registry import get_fleet_registry
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import run_in_background
from src.ui.common.unified_teleop_controller import (
    UnifiedQtTeleopController,
    UnifiedTeleopKeyFilter,
    clear_stray_input_focus,
)
from src.ui.design_system.tokens import C_CARD, C_TEXT_2, FONT_MONO, LINE
from src.ui.design_system.u_buttons import UButton
from src.ui.design_system.u_inputs import USelect


class TeleopWaypointPanel(QWidget):
    """Embedded teleop pad + live SSE localization capture panel inside TrajectoryEditorModal."""

    livePoseChanged = Signal(object, str)
    markPointRequested = Signal(float, float, float)
    activeChanged = Signal(bool)

    def __init__(self, state: StudioStateService, owner: QDialog, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.state, self._owner = state, owner
        self._active = False
        self._started_global_teleop = False
        self._active_tid, self._active_ip = "A", ""
        self._latest_pose: Optional[Tuple[float, float, float]] = None
        self._latest_leveled_z: Optional[float] = None
        self._pad_buttons: Dict[str, UButton] = {}
        self._pose_sub: Optional[Subscription] = None
        self._build_ui()

        self.teleop = UnifiedQtTeleopController(
            http_client=state.http_rpc,
            target_resolver=lambda: (self._active_tid, self._active_ip),
            is_active=self.is_active,
            pad_buttons=self._pad_buttons,
            active_variant="accent",
            exit_nav_on_posture=False,
            parent=self,
        )
        self.teleop.errorOccurred.connect(lambda msg: self.state.notify(msg, "warn"))
        self._teleop = self.teleop.ctrl
        self._key_filter = UnifiedTeleopKeyFilter(
            host_widget=self, teleop=self.teleop, is_teleop_active=self.is_active, modal_owner=owner, parent=owner,
        )
        self.destroyed.connect(self._cleanup_panel)
        self.hide()

    def _cleanup_panel(self, _=None) -> None:
        if (gt := getattr(self.state, "global_teleop", None)) is not None:
            gt.unregister_pad_buttons(self._pad_buttons)
        if (app := QApplication.instance()) is not None:
            app.removeEventFilter(self._key_filter)
        if self._pose_sub is not None:
            self.state.bus.unsubscribe(self._pose_sub.topic, self._pose_sub.callback)
            self._pose_sub = None
        self.teleop.shutdown()

    @property
    def latest_leveled_z(self) -> Optional[float]:
        return self._latest_leveled_z

    def _build_ui(self) -> None:
        self.setObjectName("TeleopWpPanel")
        self.setStyleSheet(f"QWidget#TeleopWpPanel {{ background: {C_CARD}; border: 1px solid {LINE}; border-radius: 6px; }}")
        lay = QVBoxLayout(self); lay.setContentsMargins(8, 8, 8, 8); lay.setSpacing(6)
        top = QHBoxLayout(); top.setSpacing(6)
        self.target_sel = USelect([], self); self.target_sel.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.target_sel.currentIndexChanged.connect(self._on_target_changed)
        self.pose_lbl = QLabel("位置获取中...", self)
        self.pose_lbl.setStyleSheet(f"color: {C_TEXT_2}; font-family: {FONT_MONO}; font-size: 11px;")
        top.addWidget(self.target_sel, 1); top.addWidget(self.pose_lbl, 2); lay.addLayout(top)

        pad = QGridLayout(); pad.setSpacing(4)
        for r, c, label, tok in [
            (0, 0, "Q\n左转", "q"), (0, 1, "W\n前进", "w"), (0, 2, "E\n右转", "e"),
            (1, 0, "A\n左移", "a"), (1, 1, "Space\n急停", "Space"), (1, 2, "D\n右移", "d"), (2, 1, "S\n后退", "s"),
        ]:
            btn = UButton(label, variant="danger" if tok == "Space" else "default", size="xs", parent=self)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus); btn.setFixedHeight(36)
            if tok == "Space":
                btn.clicked.connect(lambda: self._on_pad_press("Space"))
            else:
                btn.pressed.connect(lambda t=tok: self._on_pad_press(t))
                btn.released.connect(lambda t=tok: self._on_pad_release(t))
            self._pad_buttons[tok] = btn; pad.addWidget(btn, r, c)
        lay.addLayout(pad)

        act = QHBoxLayout(); act.setSpacing(6)
        self.mark_btn = UButton("打点", variant="primary", size="sm", parent=self)
        self.mark_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.mark_btn.setEnabled(False)
        self.mark_btn.setToolTip("等待获取到当前机器人定位后即可打点"); self.mark_btn.clicked.connect(self._on_mark_clicked)
        self.exit_btn = UButton("退出遥控", variant="default", size="sm", parent=self)
        self.exit_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.exit_btn.clicked.connect(self.stop_teleop)
        act.addWidget(self.mark_btn, 2); act.addWidget(self.exit_btn, 1); lay.addLayout(act)
        self.reload_targets()

    def _on_pad_press(self, tok: str) -> None:
        clear_stray_input_focus()
        if (gt := getattr(self.state, "global_teleop", None)) is not None and gt.is_active():
            gt.handle_pad_press(tok); return
        if tok == "Space":
            self.teleop.handle_key_press(0x20, " ", is_repeat=False, bypass_focus_check=True)
        else:
            self.teleop.handle_key_press(0, tok, is_repeat=False, bypass_focus_check=True)

    def _on_pad_release(self, tok: str) -> None:
        if (gt := getattr(self.state, "global_teleop", None)) is not None and gt.is_active():
            gt.handle_pad_release(tok); return
        self.teleop.handle_key_release(0, tok, is_repeat=False, bypass_focus_check=True)

    def is_active(self) -> bool:
        return self._active

    def reload_targets(self) -> None:
        cur = self.target_sel.current_data()
        reg = get_fleet_registry()
        reg_ips = reg.get_ip_map()
        seen, items = set(), []
        for t in self.state.tracks:
            tid = str(getattr(t, "target_id", "") or "").strip().upper()
            ip = reg_ips.get(tid) or str(getattr(t, "robot_ip", "") or "").strip()
            if tid and ip and tid not in seen:
                seen.add(tid)
                items.append((f"机器人 {tid}", (tid, ip)))
        for r in reg.get_robots():
            tid, ip = str(r.get("id") or "").strip().upper(), str(r.get("ip") or "").strip()
            if tid and ip and tid not in seen:
                seen.add(tid)
                items.append((f"机器人 {tid}", (tid, ip)))
        self.target_sel.blockSignals(True); self.target_sel.clear()
        for label, data in (items or [("未配置机器人", ("A", ""))]):
            self.target_sel.addItem(label, data)
        if cur:
            self.target_sel.set_current_data(cur)
        self.target_sel.blockSignals(False)

    def _selected_target(self) -> Tuple[str, str]:
        d = self.target_sel.current_data()
        return (str(d[0] or "A").upper(), str(d[1] or "").strip()) if isinstance(d, tuple) and len(d) == 2 else ("A", "")

    def set_active(self, active: bool) -> bool:
        if active:
            return self.start_teleop()
        self.stop_teleop()
        return True

    def start_teleop(self) -> bool:
        self.reload_targets()
        tid, ip = self._selected_target()
        if not ip:
            self.state.notify("请先添加并配置机器人连接", "warn"); self._active = False; self.activeChanged.emit(False); return False
        for fw in (self._owner.focusWidget(), QApplication.focusWidget()):
            if fw is not None:
                fw.clearFocus()
        self.teleop.release_all(send_stop=False)
        self._active, self._active_tid, self._active_ip = True, tid, ip
        self._apply_stage_pose(self.state.live_poses.get_stage_pose(tid))
        self.show()
        gt = getattr(self.state, "global_teleop", None)
        if gt is not None:
            self._started_global_teleop = not gt.is_active()
            gt.register_pad_buttons(self._pad_buttons, "accent")
            gt.set_preferred_target(tid, ip)
            gt.set_active(True, silent=True)
        elif (app := QApplication.instance()) is not None:
            app.removeEventFilter(self._key_filter); app.installEventFilter(self._key_filter)
        if self._pose_sub is None:
            self._pose_sub = self.state.bus.subscribe(StudioEvent.LIVE_POSE_UPDATED, self._on_bus_pose_updated)
        run_in_background(lambda: self._prepare_teleop_and_loc(ip), on_done=self._on_gait_ready)
        self.activeChanged.emit(True)
        return True

    def _apply_stage_pose(self, pose_t: Optional[Tuple[float, float, float]]) -> None:
        if pose_t is None:
            self._latest_pose = self._latest_leveled_z = None
            self.mark_btn.setEnabled(False); self.pose_lbl.setText("位置获取中...")
            self.livePoseChanged.emit(None, "")
            return
        sx, sy, syaw = pose_t
        self._latest_pose = (round(sx, 3), round(sy, 3), round(syaw, 4))
        self._latest_leveled_z = self.state.live_poses.get_robot_leveled_z(self._active_tid, default=None)
        self.pose_lbl.setText(f"X:{sx:.2f} Y:{sy:.2f} 朝向:{math.degrees(syaw):.0f}°")
        self.mark_btn.setEnabled(True)
        self.livePoseChanged.emit(self._latest_pose, f"实机 {self._active_tid}")

    def _prepare_teleop_and_loc(self, ip: str) -> Any:
        resp = self.state.http_rpc.ensure_localization(ip, prepare_posture=True, allow_interrupt_mapping=True)
        return self.state.http_rpc.ensure_gait(ip) if getattr(resp, "status_code", 0) == 404 else resp

    def stop_teleop(self) -> None:
        was_active = self._active or self.isVisible()
        self._active = False; self.teleop.release_all(send_stop=True)
        gt = getattr(self.state, "global_teleop", None)
        if gt is not None:
            gt.unregister_pad_buttons(self._pad_buttons)
            gt.clear_preferred_target()
            if self._started_global_teleop:
                gt.set_active(False, silent=True)
        self._started_global_teleop = False
        if (app := QApplication.instance()) is not None:
            app.removeEventFilter(self._key_filter)
        if self._pose_sub is not None:
            self.state.bus.unsubscribe(self._pose_sub.topic, self._pose_sub.callback)
            self._pose_sub = None
        self._latest_pose = self._latest_leveled_z = None
        self.mark_btn.setEnabled(False); self.pose_lbl.setText("位置获取中..."); self.hide()
        self.livePoseChanged.emit(None, "")
        if was_active:
            self.activeChanged.emit(False)

    def _on_target_changed(self, _idx: int) -> None:
        if not self._active:
            return
        self.teleop.release_all(send_stop=True)
        tid, ip = self._selected_target()
        if not ip:
            self.stop_teleop()
            return
        self._active_tid, self._active_ip = tid, ip
        if (gt := getattr(self.state, "global_teleop", None)) is not None:
            gt.set_preferred_target(tid, ip)
        self._apply_stage_pose(self.state.live_poses.get_stage_pose(tid))
        run_in_background(lambda: self._prepare_teleop_and_loc(ip), on_done=self._on_gait_ready)

    def _on_gait_ready(self, res: Any) -> None:
        if self._active and res is not None and not getattr(res, "ok", True):
            self.state.notify("定位或步态未就绪，请检查机器人状态", "warn")

    def _on_bus_pose_updated(self, payload: Any) -> None:
        if not self._active:
            return
        if payload and str(payload).upper() != self._active_tid:
            return
        pose_t = self.state.live_poses.get_stage_pose(self._active_tid)
        if pose_t is not None:
            self._apply_stage_pose(pose_t)

    def _on_mark_clicked(self) -> None:
        if self._latest_pose is not None:
            self.markPointRequested.emit(*self._latest_pose)

    def handle_key_press(self, key_token: str, is_repeat: bool = False) -> bool:
        kc = 0x20 if key_token == "Space" else 0
        return self.teleop.handle_key_press(kc, " " if kc else key_token, is_repeat=is_repeat, bypass_focus_check=True)

    def handle_key_release(self, key_token: str, is_repeat: bool = False) -> bool:
        kc = 0x20 if key_token == "Space" else 0
        return self.teleop.handle_key_release(kc, " " if kc else key_token, is_repeat=is_repeat, bypass_focus_check=True)

    def release_all_keys(self) -> None:
        self.teleop.release_all(send_stop=True)
