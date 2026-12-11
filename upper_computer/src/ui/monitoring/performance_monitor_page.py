# @file: src/ui/monitoring/performance_monitor_page.py
# @brief: Streamlined single-bar Live Show Monitor & Field Operations workspace synced strictly to real robot poses.
# @exports: PerformanceMonitorPage

from __future__ import annotations

import math
import time
from typing import Any, Dict, Tuple
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QStackedWidget, QTableWidgetItem, QVBoxLayout, QWidget

from src.core.event_bus import StudioEvent
from src.core.settings import get_settings
from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.robot_fleet_registry import get_fleet_registry
from src.services.playback_coordinator import PlaybackCoordinator
from src.services.studio_state_service import StudioStateService
from src.ui.choreography.stage_canvas_2d import StageCanvas2D
from src.ui.design_system.tokens import FONT_MONO
from src.ui.design_system.u_buttons import UBadge, UButton, UIconButton, USegmented
from src.ui.design_system.u_inputs import USelect
from src.ui.design_system.u_panels import UPanel, UTable
from src.ui.mapping.nav_relocalize_helper import format_authority_cn, format_motion_state_cn
from src.ui.monitoring.live_nav_ops_mixin import LiveNavOpsMixin
from src.ui.monitoring.show_control_mixin import ShowControlMixin
from src.viewport3d.stage_viewport_3d import StageViewport3D


class PerformanceMonitorPage(QWidget, ShowControlMixin, LiveNavOpsMixin):
    """Unified one-click Live Show Console & Real Field Monitor (start/stop, pause/resume, estop, relocalize, click-to-go)."""

    _callbackSignal = Signal(object)
    _fleetChangedSignal = Signal()

    def __init__(self, state: StudioStateService, playback: PlaybackCoordinator, parent=None) -> None:
        super().__init__(parent)
        self.state = state
        self.playback = playback
        self._active_run_id: str = "9001"
        self._show_state: str = "idle"
        self._health_cache: Dict[str, str] = {}
        self._latest_health: Dict[str, Any] = {}
        self._last_prog_log_mono: Dict[str, float] = {}

        root = QVBoxLayout(self); root.setContentsMargins(6, 6, 6, 6); root.setSpacing(6)
        bar = UPanel(title="演出与现场控制", parent=self, help_text="点击「开始演出」即可自动完成定位与流程编排并启动演出；支持「暂停/继续」、「急停」、机器人「重定位」及 2D 地图「指点前往」。")
        bar.setFixedHeight(88); bl = QHBoxLayout(); bl.setSpacing(8)
        self.play_b = UButton("开始演出", variant="primary", size="sm", icon_name="play", parent=bar.body_widget); self.play_b.clicked.connect(self._cmd_start_show); self.play_stop_b = self.play_b
        self.stop_b = UButton("停止演出", variant="default", size="sm", parent=bar.body_widget); self.stop_b.clicked.connect(self._cmd_stop_show)
        self.pause_resume_b = UButton("暂停", variant="default", size="sm", parent=bar.body_widget); self.pause_resume_b.setEnabled(False); self.pause_resume_b.clicked.connect(self._on_toggle_pause_resume)
        self.emg_b = UButton("急停", variant="danger", size="sm", parent=bar.body_widget); self.emg_b.clicked.connect(self._cmd_emergency)
        self.clear_emg_b = UButton("复位急停", variant="ghost", size="sm", tooltip="解除全部在线机器人的急停锁定 (CLEAR_ESTOP)", parent=bar.body_widget); self.clear_emg_b.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.clear_emg_b.clicked.connect(self._cmd_clear_estop)
        self.phase_badge = UBadge("待命", tone="neutral", parent=bar.body_widget)

        self.nav_target_sel = USelect([], bar.body_widget); self.nav_target_sel.setMinimumWidth(120)
        self.btn_relocalize = UButton("重定位", variant="default", size="sm", parent=bar.body_widget); self.btn_relocalize.clicked.connect(self._toggle_relocalize_tool)
        self.btn_restart_loc = UButton("重启定位", variant="default", size="sm", tooltip="调度下位机执行 sudo /opt/vsis_nav/navctl restart localization", parent=bar.body_widget)
        self.btn_restart_loc.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.btn_restart_loc.clicked.connect(self._cmd_restart_localization)
        self.btn_tool_goal = UButton("指点前往", variant="default", size="sm", parent=bar.body_widget); self.btn_tool_goal.clicked.connect(self._toggle_goal_tool)
        self.ping_b = UButton("刷新状态", variant="ghost", size="sm", icon_name="refresh", parent=bar.body_widget); self.ping_b.clicked.connect(self.refresh_fleet_health)

        for w in (self.play_b, self.stop_b, self.pause_resume_b, self.emg_b, self.clear_emg_b, self.phase_badge): bl.addWidget(w)
        bl.addStretch(1)
        for w in (self.nav_target_sel, self.btn_relocalize, self.btn_restart_loc, self.btn_tool_goal, self.ping_b): bl.addWidget(w)
        bar.body_layout.addLayout(bl); root.addWidget(bar)

        mid = QHBoxLayout(); mid.setSpacing(6)
        vp_panel = UPanel(title="演出现场", header_widgets=[], parent=self, help_text="实时显示连接机器人的真实舞台位置；可在右上角切换 3D 现场或 2D 地图视角。")
        self.mode_switch = USegmented(["3D 现场", "2D 地图"], default="3D 现场", parent=vp_panel)
        self.reset_b = UIconButton("home", tooltip="重置视角", size=24, parent=vp_panel)
        hdr = vp_panel.header_bar.layout(); hdr.addWidget(self.reset_b); hdr.addWidget(self.mode_switch)

        self.stage_stack = QStackedWidget(vp_panel.body_widget)
        self.viewport = StageViewport3D(state, self.stage_stack); self.viewport.live_only_mode = True
        self.map2d = StageCanvas2D(state, self.stage_stack); self.map2d.live_only_mode = True
        self.stage_stack.addWidget(self.viewport); self.stage_stack.addWidget(self.map2d); self.stage_stack.setCurrentIndex(0)
        vp_panel.body_layout.addWidget(self.stage_stack, 1); mid.addWidget(vp_panel, 2)

        right = UPanel(title="机群状态与日志", parent=self); right.setFixedWidth(440)
        self.table = UTable(["机器人", "当前位置", "安全距离 / 进度", "状态"], stretch_col=2, parent=right.body_widget)
        self.log_box = QPlainTextEdit(right.body_widget); self.log_box.setReadOnly(True); self.log_box.setMaximumBlockCount(1000)
        self.log_box.setStyleSheet(f"font-family: {FONT_MONO}; font-size: 11px;")
        right.body_layout.addWidget(self.table, 1); right.body_layout.addWidget(QLabel("运行日志:", right.body_widget)); right.body_layout.addWidget(self.log_box, 1)
        mid.addWidget(right); root.addLayout(mid, 1)

        self._ui_refresh_timer = QTimer(self); self._ui_refresh_timer.setSingleShot(True); self._ui_refresh_timer.setInterval(100)
        self._ui_refresh_timer.timeout.connect(self._flush_ui_refresh)

        self.mode_switch.currentChanged.connect(self._on_view_mode_changed)
        self.reset_b.clicked.connect(lambda: self.viewport.reset_view("iso") if self.stage_stack.currentIndex() == 0 else self.map2d.reset_view())
        self.nav_target_sel.currentIndexChanged.connect(lambda _i: (self.sync_live_nav_stream(), self._ensure_live_localization_bg()))
        self.map2d.initialPoseRequested.connect(self._send_initialpose); self.map2d.navGoalRequested.connect(self._send_nav_goal)

        self._callbackSignal.connect(self._on_http_callback, Qt.ConnectionType.QueuedConnection)
        self._fleetChangedSignal.connect(self._on_fleet_selection_changed, Qt.ConnectionType.QueuedConnection)
        self._fleet_cb = lambda _s: self._emit_fleet_changed()
        get_fleet_selection_store().subscribe(self._fleet_cb)
        self._bus_subs = [
            state.bus.subscribe(StudioEvent.TRACKS_UPDATED, lambda _p: (self.refresh_nav_targets(), self.sync_live_nav_stream(), self._refresh_table())),
            state.bus.subscribe(StudioEvent.MAP_LOADED, lambda _p: (self._refresh_map_level_tf(), self._schedule_ui_refresh(immediate=True))),
            state.bus.subscribe(StudioEvent.LIVE_POSE_UPDATED, lambda _p: self._schedule_ui_refresh()),
            state.bus.subscribe(StudioEvent.TIMELINE_UPDATED, lambda _p: self._schedule_ui_refresh()),
            state.bus.subscribe(StudioEvent.COLLISION_UPDATED, lambda _p: self._schedule_ui_refresh()),
            state.bus.subscribe(StudioEvent.ROBOT_TELEMETRY_UPDATED, self._emit_telemetry_cb),
        ]
        self.destroyed.connect(self._cleanup_subs); self._init_live_nav_ops(); self._sync_show_buttons("idle"); self._refresh_table()

    def _cleanup_subs(self) -> None:
        self._ui_refresh_timer.stop()
        get_fleet_selection_store().unsubscribe(self._fleet_cb)
        for sub in getattr(self, "_bus_subs", ()):
            self.state.bus.unsubscribe(sub.topic, sub.callback)
        self._bus_subs = []

    def _emit_telemetry_cb(self, evt: object) -> None:
        try: self._callbackSignal.emit(evt)
        except RuntimeError: pass

    def _on_view_mode_changed(self, m: str) -> None:
        self.stage_stack.setCurrentIndex(0 if "3D" in m else 1)
        self._sync_live_3d_poses(); self._sync_live_nav_overlay_from_store()

    def _schedule_ui_refresh(self, immediate: bool = False) -> None:
        if not self.isVisible(): return
        if immediate:
            self._ui_refresh_timer.stop(); self._flush_ui_refresh()
        elif not self._ui_refresh_timer.isActive():
            self._ui_refresh_timer.start()

    def _flush_ui_refresh(self) -> None:
        self._sync_live_3d_poses(); self._sync_live_nav_overlay_from_store()
        if self._show_state == "idle": self._sync_show_buttons("idle")
        self._sync_lock_badge_recovery(); self._refresh_table()

    def _sync_lock_badge_recovery(self) -> None:
        if self._show_state != "idle" or self.phase_badge.text() not in ("安全保护", "安全锁定"):
            return
        cb_map = self.state.callback_listener.latest_by_target
        any_locked = False
        for tr in self.state.tracks:
            tid = tr.target_id.strip().upper()
            rec = self.state.live_poses.get_record(tid)
            cb = cb_map.get(tid) or {}
            if rec is not None and rec.online and rec.robot_state:
                if rec.fault: any_locked = True; break
            elif cb.get("safety_locked") or cb.get("estop_locked"):
                any_locked = True; break
        if not any_locked:
            self.phase_badge.setText("待命"); self.phase_badge.set_tone("neutral")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_nav_targets()
        self._flush_ui_refresh()
        self._ensure_live_localization_bg()

    def hideEvent(self, event) -> None:
        self._ui_refresh_timer.stop()
        super().hideEvent(event)

    # ------------------------------------------------------------------ live callbacks
    def _emit_fleet_changed(self) -> None:
        try: self._fleetChangedSignal.emit()
        except RuntimeError: pass

    def _on_fleet_selection_changed(self) -> None:
        self.refresh_nav_targets(); self._flush_ui_refresh(); self._ensure_live_localization_bg()

    def _on_http_callback(self, evt: object) -> None:
        if isinstance(evt, dict):
            tgt, p = str(evt.get("target_id", "")).upper(), (evt.get("payload", {}) if isinstance(evt.get("payload"), dict) else {})
            ev_name = str(p.get("event", ""))
            state_str = p.get("state") if isinstance(p.get("state"), str) else ""
            title = str(p.get("title", "") or p.get("alias", "") or p.get("code", "") or p.get("status", "") or state_str)
            rsn_up, st_up, rem = str(p.get("reason") or "").upper(), str(p.get("status") or "").upper(), p.get("remaining_distance_m")
            rem_s = f" 距目标 {rem:.2f}m" if isinstance(rem, (int, float)) else ""
            diag_parts = [str(p.get(k) or "") for k in ("motion_state", "nav_input", "local_nav_status") if p.get(k)]
            if isinstance(p.get("path_len"), int) and p["path_len"] >= 0: diag_parts.append(f"路径{p['path_len']}")
            if isinstance(p.get("cmd_vel"), list) and len(p["cmd_vel"]) >= 3: diag_parts.append(f"v={p['cmd_vel'][0]:.2f},{p['cmd_vel'][2]:.2f}")
            diag_s = f" [{'·'.join(diag_parts)}]" if (ev_name == "STEP_PROGRESS" and diag_parts) else ""
            err_val = p.get("error") or p.get("reason")
            is_err = bool(p.get("error")) or ev_name in ("TASK_ERROR", "ROBOT_FAULT", "CHAIN_ABORTED") or (ev_name == "NAV_STATUS_CHANGED" and st_up == "FAILED" and rsn_up not in ("", "USER_CANCEL", "CMD_VEL_TIMEOUT", "TIMEOUT"))
            err_s = (f" ERR:{err_val}" if is_err else f" ({err_val})") if err_val else ""
            skip_log = (ev_name == "ROBOT_STATE_CHANGED" and not title) or (ev_name == "NAV_STATUS_CHANGED" and (rsn_up in ("CMD_VEL_TIMEOUT", "TIMEOUT", "USER_CANCEL") or (st_up == "FAILED" and rsn_up == "FAULT" and not p.get("safety_locked"))))
            if ev_name == "STEP_STATUS":
                phase, msg = str(p.get("phase") or ""), str(p.get("message") or title or "").strip()
                if msg: self.log_box.appendPlainText(f"[导航切换 {tgt}] {msg}")
                if phase == "nav_switching": self.phase_badge.setText("切换导航中..."); self.phase_badge.set_tone("accent")
                elif phase == "nav_ready": self.phase_badge.setText("演出中"); self.phase_badge.set_tone("ok")
            elif not skip_log:
                now_log = time.monotonic()
                if ev_name == "STEP_PROGRESS" and (now_log - self._last_prog_log_mono.get(tgt, 0.0)) < 2.0:
                    pass
                else:
                    if ev_name == "STEP_PROGRESS": self._last_prog_log_mono[tgt] = now_log
                    self.log_box.appendPlainText(f"[HTTP-CB {tgt}] {ev_name} {title}{rem_s}{diag_s}{err_s}".strip())
            cb_rec = self.state.callback_listener.latest_by_target.get(tgt)
            self.state.live_poses.update_from_callback(tgt, p, cb_rec if isinstance(cb_rec, dict) else None)
            if ev_name in ("CHAIN_STOPPED", "CHAIN_COMPLETED", "CHAIN_ABORTED", "TASK_ERROR", "CHAIN_PAUSED") or (ev_name == "ROBOT_FAULT" and p.get("level") in ("ERROR", "FATAL")):
                self.state.live_poses.clear_nav_paths([tgt])
                if tgt == self._active_nav_target_and_ip()[0]: self.map2d._live_nav.active_goal = None
            active_scope = set(getattr(self, "_active_show_tids", None) or ()) or (set(get_fleet_selection_store().get_selected_ids()) if get_fleet_registry().get_robots() else set())
            if active_scope and tgt not in active_scope:
                self._schedule_ui_refresh(); return

            if ev_name == "CHAIN_PAUSED":
                self._sync_show_buttons("paused"); self.phase_badge.setText("已暂停"); self.phase_badge.set_tone("warn")
            elif ev_name == "CHAIN_RESUMED":
                self._sync_show_buttons("running"); self.phase_badge.setText("演出中"); self.phase_badge.set_tone("ok")
            elif ev_name == "ROBOT_FAULT" and p.get("level") in ("ERROR", "FATAL"):
                self.state.arbiter.apply_command(tgt, "EMERGENCY")
                still_choreo = any(self.state.arbiter.get_state(tr.target_id).value == "CHOREO" for tr in self.state.tracks)
                if not still_choreo: self._sync_show_buttons("idle")
                self.phase_badge.setText("安全保护" if not still_choreo else "安全停机中..."); self.phase_badge.set_tone("danger")
            elif ev_name == "ROBOT_STATE_CHANGED" and p.get("state") in ("ESTOP", "FAULT", "MANUAL_OVERRIDE"):
                self.state.arbiter.apply_command(tgt, "EMERGENCY")
                still_choreo = any(self.state.arbiter.get_state(tr.target_id).value == "CHOREO" for tr in self.state.tracks)
                if not still_choreo: self._sync_show_buttons("idle")
                self.phase_badge.setText("安全锁定" if not still_choreo else "安全停机中..."); self.phase_badge.set_tone("danger")
            elif ev_name == "ROBOT_FAULT_CLEARED" and not p.get("safety_locked"):
                cb_map = self.state.callback_listener.latest_by_target
                if not any(isinstance(r, dict) and r.get("safety_locked") for r in cb_map.values()):
                    self.phase_badge.setText("异常已清除"); self.phase_badge.set_tone("ok")
                self._sync_lock_badge_recovery()
            elif ev_name == "ROBOT_STATE_CHANGED" and p.get("state") in ("GAIT", "STAND", "FREE") and not p.get("safety_locked"):
                self._sync_lock_badge_recovery()
            elif ev_name == "TASK_ERROR":
                self.state.arbiter.apply_command(tgt, "STOP")
                still_choreo = any(self.state.arbiter.get_state(tr.target_id).value == "CHOREO" for tr in self.state.tracks)
                if not still_choreo: self._sync_show_buttons("idle")
                self.phase_badge.setText("演出异常" if not still_choreo else "异常停机中..."); self.phase_badge.set_tone("warn")
            elif ev_name == "CHAIN_COMPLETED":
                self.state.arbiter.apply_command(tgt, "STOP")
                still_choreo = any(self.state.arbiter.get_state(tr.target_id).value == "CHOREO" for tr in self.state.tracks)
                if not still_choreo: self._sync_show_buttons("idle")
                self.phase_badge.setText("演出完成" if not still_choreo else f"{tgt} 已完成")
                self.phase_badge.set_tone("ok" if not still_choreo else "accent")
            elif ev_name == "CHAIN_ABORTED":
                cmd = "EMERGENCY" if "EMERGENCY" in str(p.get("reason", "")).upper() else "STOP"
                self.state.arbiter.apply_command(tgt, cmd)
                still_choreo = any(self.state.arbiter.get_state(tr.target_id).value == "CHOREO" for tr in self.state.tracks)
                if not still_choreo: self._sync_show_buttons("idle")
                self.phase_badge.setText("已中止" if not still_choreo else f"{tgt} 已中止")
                self.phase_badge.set_tone("danger" if cmd == "EMERGENCY" else "warn")
        self._schedule_ui_refresh()

    def _sync_live_3d_poses(self) -> None:
        is_3d = self.stage_stack.currentIndex() == 0
        self.state.live_poses.sync_stage_views(None if is_3d else self.map2d, self.viewport if is_3d else None)

    def _set_cell(self, r: int, c: int, text: str) -> None:
        item = self.table.item(r, c)
        if item is None:
            self.table.setItem(r, c, QTableWidgetItem(text))
        elif item.text() != text:
            item.setText(text)

    # ------------------------------------------------------------------ table
    def _refresh_table(self) -> None:
        d_safe = get_settings().stage_defaults.safety_distance_m
        cb_map = self.state.callback_listener.latest_by_target
        live_poses = self.state.live_poses.get_all_stage_poses(selected_only=False)
        sel_set = set(get_fleet_selection_store().get_selected_ids()) if get_fleet_registry().get_robots() else None
        poses_xy: Dict[str, Tuple[float, float, float, bool]] = {
            tr.target_id.upper(): ((*live_poses[tr.target_id.upper()], True) if tr.target_id.upper() in live_poses else (tr.init_x, tr.init_y, tr.init_yaw, False))
            for tr in self.state.tracks
        }
        if self.table.rowCount() != len(self.state.tracks):
            self.table.setRowCount(len(self.state.tracks))
        for r, tr in enumerate(self.state.tracks):
            tid = tr.target_id.upper()
            is_sel = (sel_set is None) or (tid in sel_set)
            x, y, yaw, is_live = poses_xy[tid]
            cb, rec = cb_map.get(tid, {}), self.state.live_poses.get_record(tid)
            if is_sel and is_live:
                min_peer = min((math.hypot(x - ox, y - oy) for ot, (ox, oy, _, is_l) in poses_xy.items() if ot != tid and is_l and (sel_set is None or ot in sel_set)), default=99.0)
                clear_txt = f"告警 ({min_peer:.2f}m<{d_safe:.2f}m)" if min_peer < d_safe else f"安全 ≥{d_safe:.2f}m"
            elif not is_sel:
                clear_txt = "未勾选 (不参演)"
            else:
                clear_txt = "待重定位" if (rec and rec.needs_relocalization) else "未定位/离线"
            rem, conf = cb.get("remaining_distance_m"), cb.get("localization_confidence")
            if isinstance(rem, (int, float)): clear_txt += f" · 余{rem:.2f}m"
            if isinstance(conf, (int, float)): clear_txt += f" · 置信{conf:.2f}"
            auth_cn = format_authority_cn(self.state.arbiter.get_state(tr.target_id).value)
            ms = rec.motion_state if rec and rec.motion_state else str(cb.get("motion_state") or "")
            dance = rec.active_dance if rec and rec.active_dance else str(cb.get("active_dance") or "")
            mode_cn = format_motion_state_cn(ms, dance)
            rs_live = rec.robot_state if (rec and rec.online and isinstance(rec.robot_state, dict)) else None
            fault_s = " · 设备告警" if ((rs_live.get("active_faults") if rs_live else cb.get("active_faults")) or (rec and rec.fault)) else ""
            live_st = "安全锁定" if (rec and rec.fault) else ("在线 · 已定位" if (rec and rec.online and rec.ros_available) else ("在线 · 待定位" if (rec and rec.online) else ""))
            status_txt = cb.get("current_node_title") or live_st or self._health_cache.get(tid) or "已就绪"
            pos_tag = " [实机]" if is_live else (" [未勾选]" if not is_sel else (" [待重定位]" if (rec and rec.needs_relocalization) else " [原点]"))
            self._set_cell(r, 0, f"{tr.name} [{tr.target_id}]")
            self._set_cell(r, 1, f"{x:.2f}, {y:.2f}, {yaw:.2f}{pos_tag}")
            self._set_cell(r, 2, clear_txt)
            self._set_cell(r, 3, f"{auth_cn}" + (f" · {mode_cn}" if mode_cn else "") + f"{fault_s} · {status_txt}")
