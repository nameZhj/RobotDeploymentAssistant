# @file: src/ui/mapping/teleop_mapping_dock.py
# @brief: Right 296px Teleop SLAM panel sharing homepage 5Hz G1 keyboard/pad teleop, ClickFocus-safe inputs, and cancel/save actions.
# @exports: TeleopMappingDock

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Optional, Tuple
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QLineEdit, QWidget

from src.core.event_bus import StudioEvent
from src.domain.map_entities import PcdMapEntity
from src.network.fleet_selection_store import get_fleet_selection_store
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import TaskHandle, run_in_background
from src.ui.design_system.tokens import C_TEXT_2, FONT_MONO
from src.ui.design_system.u_buttons import UBadge, UButton
from src.ui.design_system.u_inputs import USelect
from src.ui.design_system.u_panels import UPanel
from src.ui.mapping.pcd_remote_sync import resolve_unique_map_name, suggest_unique_map_name
from src.ui.mapping.teleop_dock_helper import (
    TeleopQtBridge, bind_fleet_targets_refresh, build_mapping_target_entries, persist_slam_pcd_map,
    pick_sole_online_tid, record_saved_map_cas_async, sync_mapping_target_combo, validate_mapping_start_prereqs,
)


class TeleopMappingDock(UPanel):
    """Teleop SLAM panel wired to shared homepage 5Hz movement controls and thin mapping start/cancel/save APIs."""

    slamCloudUpdated = Signal(object, object)  # (xyz, rgb)
    targetChanged = Signal(str, str)  # (target_id, robot_ip)
    mappingActiveChanged = Signal(bool)
    _fleetChangedSignal = Signal()

    def __init__(self, state: StudioStateService, parent: QWidget | None = None) -> None:
        super().__init__(title="遥控建图", header_widgets=[], parent=parent, help_text="与主页移动转向控制一致：W/S 前后、A/D 左右、Q/E 转向、空格急停、1站/2步。开启右上角「启动遥控」后也可在任意页面控制。")
        self.state = state
        self.setFixedWidth(296)
        self.body_layout.setSpacing(8)
        self._teleop_lock, self._pad_buttons, self._raw_cloud_provider = threading.Lock(), {}, None
        self._online_by_ip: Dict[str, bool] = {}
        self._user_picked_target = self._auto_selecting = False
        self._last_auto_sole_tid = ""

        row1 = QHBoxLayout()
        self.target_sel = USelect([], self.body_widget); self.target_sel.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.target_sel.currentIndexChanged.connect(self._on_target_changed)
        self.status_badge = UBadge("未建图", tone="neutral", parent=self.body_widget)
        row1.addWidget(self.target_sel, 1); row1.addWidget(self.status_badge)
        self.body_layout.addLayout(row1)
        self._pose_sync_timer = QTimer(self); self._pose_sync_timer.setSingleShot(True); self._pose_sync_timer.setInterval(250)
        self._pose_sync_timer.timeout.connect(self.sync_default_online_target)
        self._bus_subs = [
            state.bus.subscribe(StudioEvent.TRACKS_UPDATED, lambda _p: self.refresh_targets()),
            state.bus.subscribe(StudioEvent.GLOBAL_STATUS_UPDATED, self._on_global_status),
            state.bus.subscribe(StudioEvent.LIVE_POSE_UPDATED, lambda _p: self._pose_sync_timer.start() if (self.isVisible() and not self._pose_sync_timer.isActive()) else None),
        ]
        self.destroyed.connect(self._cleanup_bus_subs)
        self._fleetChangedSignal.connect(self.refresh_targets, Qt.ConnectionType.QueuedConnection)
        bind_fleet_targets_refresh(self, self._fleetChangedSignal.emit)
        self.refresh_targets()

        row2 = QHBoxLayout()
        self.start_b = UButton("启动建图", variant="primary", size="sm", icon_name="play", parent=self.body_widget)
        self.cancel_b = UButton("取消建图", variant="danger", size="sm", parent=self.body_widget)
        self.start_b.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.cancel_b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.start_b.clicked.connect(self._on_start); self.cancel_b.clicked.connect(self._on_cancel)
        self.stop_b = self.cancel_b; row2.addWidget(self.start_b); row2.addWidget(self.cancel_b)
        self.body_layout.addLayout(row2)

        hint = QLabel("键盘遥控: W/S 前后 · A/D 左右 · Q/E 转向 · 空格急停 · 1站 2步", self.body_widget)
        hint.setWordWrap(True); hint.setStyleSheet(f"color: {C_TEXT_2}; font-size: 11px;")
        self.body_layout.addWidget(hint)

        pad = QGridLayout(); pad.setSpacing(6)
        dirs = (
            (0, 0, "Q 左转", "q"), (0, 1, "W 前进", "w"), (0, 2, "E 右转", "e"),
            (1, 0, "A 左移", "a"), (1, 1, "Space 急停", "Space"), (1, 2, "D 右移", "d"), (2, 1, "S 后退", "s"),
        )
        for r, c, label, tok in dirs:
            btn = UButton(label, variant="danger" if tok == "Space" else "default", size="sm", parent=self.body_widget)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus); self._pad_buttons[tok] = btn
            if tok == "Space":
                btn.clicked.connect(self._on_estop_click)
            else:
                btn.pressed.connect(lambda t=tok: self._on_pad_press(t)); btn.released.connect(lambda t=tok: self._on_pad_release(t))
            pad.addWidget(btn, r, c)
        self.body_layout.addLayout(pad)

        self.pose_lbl = QLabel("当前位置: (0.00m, 0.00m)", self.body_widget)
        self.pose_lbl.setStyleSheet(f"color: {C_TEXT_2}; font-family: {FONT_MONO}; font-size: 11px;")
        self.body_layout.addWidget(self.pose_lbl)

        self.map_name_edit = QLineEdit(suggest_unique_map_name(state), self.body_widget)
        self.map_name_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus); self.map_name_edit.returnPressed.connect(self.map_name_edit.clearFocus)
        self.save_b = UButton("保存建图", variant="primary", size="md", icon_name="save", parent=self.body_widget)
        self.save_b.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.save_b.clicked.connect(self.save_and_register_map)
        self.body_layout.addWidget(self.map_name_edit); self.body_layout.addWidget(self.save_b); self.body_layout.addStretch(1)

        self.key_bridge = TeleopQtBridge(state, self.is_mapping_active, self.map_name_edit.hasFocus, self._pad_buttons, self)
        if (gt := getattr(state, "global_teleop", None)) is not None:
            gt.register_pad_buttons(self._pad_buttons, "primary")
        self._sync_mapping_buttons(False)

    def _sync_mapping_buttons(self, active: bool) -> None:
        self.start_b.setText("建图中" if active else "启动建图"); self.target_sel.setEnabled(not active)
        self.start_b.setEnabled(not active); self.cancel_b.setEnabled(active); self.save_b.setEnabled(active)

    def is_mapping_active(self) -> bool: return bool(self.state.slam_client.state.active)
    def set_raw_cloud_provider(self, provider: Optional[Callable[[], Any]]) -> None: self._raw_cloud_provider = provider

    def _on_global_status(self, payload: Any) -> None:
        if isinstance(payload, dict) and (ip := str(payload.get("ip") or "").strip()) and "online" in payload:
            self._online_by_ip[ip] = bool(payload["online"])
            self.sync_default_online_target()

    def _on_target_changed(self) -> None:
        if not self._auto_selecting: self._user_picked_target = True
        data = self.target_sel.current_data()
        if isinstance(data, tuple) and len(data) >= 2:
            tid, ip = str(data[0] or "").strip().upper(), str(data[1] or "").strip()
            if not self.is_mapping_active():
                self.state.slam_client.state.target_id, self.state.slam_client.state.robot_ip = tid, ip
                p = self.state.live_poses.get_stage_pose(tid)
                self.state.slam_client.state.pose = p if p is not None else (0.0, 0.0, 0.0)
                self.pose_lbl.setText(f"[{tid}] 当前位置: ({p[0]:.2f}m, {p[1]:.2f}m)" if p is not None else f"[{tid}] 当前位置: 等待定位...")
            get_fleet_selection_store().set_mapping_robot_id(tid)
            self.targetChanged.emit(tid, ip)
        QTimer.singleShot(0, self.target_sel.clearFocus)

    def refresh_targets(self) -> None:
        if self.target_sel.view().isVisible(): return
        prev = self.target_sel.current_data()
        pref = get_fleet_selection_store().get_mapping_robot_id()
        if sync_mapping_target_combo(self.target_sel, build_mapping_target_entries(self.state), preferred_tid=pref):
            cur = self.target_sel.current_data()
            if isinstance(cur, tuple) and cur != prev and not self.is_mapping_active():
                self.targetChanged.emit(str(cur[0]), str(cur[1]))
        self.sync_default_online_target()

    def sync_default_online_target(self) -> None:
        if self.is_mapping_active() or self.target_sel.view().isVisible(): return
        sole = pick_sole_online_tid(self.target_sel, self.state.live_poses, self._online_by_ip)
        if not sole: return
        cur = self.target_sel.current_data()
        cur_tid = str(cur[0]).strip().upper() if isinstance(cur, tuple) and cur else ""
        if cur_tid == sole: self._last_auto_sole_tid = sole; return
        if self._user_picked_target: return
        for idx in range(self.target_sel.count()):
            d = self.target_sel.itemData(idx)
            if isinstance(d, tuple) and d and str(d[0]).strip().upper() == sole:
                self._auto_selecting = True; self._last_auto_sole_tid = sole
                try: self.target_sel.setCurrentIndex(idx)
                finally: self._auto_selecting = False
                return

    def _clear_input_focus(self) -> None:
        self.map_name_edit.clearFocus(); self.target_sel.clearFocus()
        if hasattr(self, "key_bridge"): self.key_bridge.clear_stray_input_focus()

    def _on_start(self) -> Optional[TaskHandle]:
        data = self.target_sel.current_data()
        if not isinstance(data, tuple): return self.state.notify("暂无真实机器人轨道，请先添加机器人后再建图", "warn")
        tgt, ip = str(data[0]), str(data[1])
        if (err := validate_mapping_start_prereqs(self.state, tgt)): return self.state.notify(err, "warn")
        self._clear_input_focus(); self.status_badge.setText("建图启动中...")
        return run_in_background(
            lambda: (self.state.slam_client.start_mapping(tgt, ip, map_name=self.map_name_edit.text().strip()), None),
            on_done=lambda p: self._on_start_done(tgt, ip, (p[0][0], p[0][1], p[1])),
            on_error=lambda err: (self._sync_mapping_buttons(False), self.state.notify(f"启动建图异常: {err.splitlines()[0]}", "warn")),
            busy_widgets=[self.start_b, self.cancel_b, self.save_b], busy_text=f"正在启动机器人 {tgt} 遥控建图...",
            notifier=self.state.notify, button_labels={self.start_b: "启动中..."},
        )

    def _on_start_done(self, tgt: str, ip: str, payload: Tuple[bool, str, Any]) -> None:
        ok, msg, pts = payload; self._clear_input_focus()
        self.status_badge.setText("建图中" if ok else "启动失败"); self.status_badge.set_tone("ok" if ok else "danger")
        self._sync_mapping_buttons(bool(ok))
        if ok:
            self.targetChanged.emit(tgt, ip); self.mappingActiveChanged.emit(True)
            if (gt := getattr(self.state, "global_teleop", None)) is not None:
                gt.set_mapping_target(tgt, ip); gt.notify_mapping_state_changed(True); gt.set_active(True, silent=True)
            if pts is not None and len(pts) > 0: self.slamCloudUpdated.emit(pts, None)
        self.state.notify("已开启遥控建图" if ok else f"启动建图失败: {msg}", "ok" if ok else "warn")

    def _trigger_pad_press(self, tok: str) -> None:
        self._clear_input_focus()
        if (gt := getattr(self.state, "global_teleop", None)) is not None:
            data = self.target_sel.current_data()
            if isinstance(data, tuple) and data[1] and not self.is_mapping_active():
                gt.set_mapping_target(str(data[0]), str(data[1]))
            gt.handle_pad_press(tok, auto_activate=True); return
        if not self.is_mapping_active():
            return self.state.notify("请先点击右上角「启动遥控」或「启动建图」", "warn")
        kc, ch = (0x20, " ") if tok == "Space" else (0, tok)
        self.key_bridge.handle_key_press(kc, ch, is_repeat=False, bypass_focus_check=True)

    def _on_estop_click(self) -> None: self._trigger_pad_press("Space")
    def _on_pad_press(self, tok: str) -> None: self._trigger_pad_press(tok)

    def _on_pad_release(self, tok: str) -> None:
        if (gt := getattr(self.state, "global_teleop", None)) is not None and gt.is_active():
            gt.handle_pad_release(tok); return
        self.key_bridge.handle_key_release(0, tok, is_repeat=False, bypass_focus_check=True)

    def handle_key_press(self, key_code: int, text: str = "", is_repeat: bool = False) -> bool:
        return self.key_bridge.handle_key_press(key_code, text, is_repeat=is_repeat)

    def handle_key_release(self, key_code: int, text: str = "", is_repeat: bool = False) -> bool:
        return self.key_bridge.handle_key_release(key_code, text, is_repeat=is_repeat)

    def release_all_teleop_keys(self, send_stop: bool = True) -> None:
        self.key_bridge.release_all(send_stop=send_stop)

    def update_live_telemetry(self, live: Dict[str, Any]) -> None:
        tid = str(live.get("target_id") or self.state.slam_client.state.target_id or "A").upper()
        p, has_pose = live.get("pose"), live.get("has_pose")
        if isinstance(p, dict) and "x" in p and "y" in p:
            self.state.slam_client.state.pose = (float(p["x"]), float(p["y"]), float(p.get("yaw", 0.0)))
            has_pose = True
        pose = self.state.slam_client.state.pose
        rs = live.get("robot_state") if isinstance(live.get("robot_state"), dict) else {}
        faults = [f for f in (rs.get("active_faults") or []) if isinstance(f, dict)]
        if rs.get("safety_locked"):
            self.status_badge.setText("安全锁定"); self.status_badge.set_tone("danger")
        elif self.is_mapping_active():
            self.status_badge.setText("建图中 (告警)" if faults else "建图中"); self.status_badge.set_tone("warn" if faults else "ok")
        else:
            self.status_badge.setText("未建图"); self.status_badge.set_tone("neutral")
        warn_s = " | 设备告警" if faults else ""
        self.pose_lbl.setText(f"[{tid}] 当前位置: 等待定位...{warn_s}" if has_pose is False else f"[{tid}] 当前位置: ({pose[0]:.2f}m, {pose[1]:.2f}m){warn_s}")

    def _sync_target_if_missing(self) -> None:
        data = self.target_sel.current_data()
        if isinstance(data, tuple) and not self.state.slam_client.state.robot_ip:
            self.state.slam_client.state.robot_ip = str(data[1])
            self.state.slam_client.state.target_id = str(data[0]).upper()

    def _on_cancel(self) -> Optional[TaskHandle]:
        self._clear_input_focus(); self.release_all_teleop_keys(send_stop=False); self._sync_target_if_missing()
        return run_in_background(
            self.state.slam_client.cancel_mapping, on_done=self._on_cancel_done,
            on_error=lambda err: (self._sync_mapping_buttons(self.is_mapping_active()), self.state.notify(f"取消建图失败: {err.splitlines()[0]}", "warn")),
            busy_widgets=[self.cancel_b, self.start_b, self.save_b], busy_text="正在取消建图并退出导航模式...",
            notifier=self.state.notify, button_labels={self.cancel_b: "取消中..."},
        )

    def _cleanup_bus_subs(self) -> None:
        self._pose_sync_timer.stop()
        for sub in getattr(self, "_bus_subs", ()): self.state.bus.unsubscribe(sub.topic, sub.callback)
        self._bus_subs = []

    def _on_stop(self) -> Optional[TaskHandle]: return self._on_cancel()

    def _on_cancel_done(self, payload: Tuple[bool, str]) -> None:
        ok, msg = payload; self._clear_input_focus()
        self.status_badge.setText("已取消·导航退出" if ok else "退出异常"); self.status_badge.set_tone("neutral" if ok else "warn")
        self._sync_mapping_buttons(self.is_mapping_active()); self.mappingActiveChanged.emit(False)
        self.state.notify(msg, "info" if ok else "warn")

    def save_and_register_map(self) -> Optional[TaskHandle]:
        self._clear_input_focus(); self.release_all_teleop_keys(send_stop=False); self._sync_target_if_missing()
        raw_name = self.map_name_edit.text().strip()
        final_name, renamed = resolve_unique_map_name(self.state, raw_name)
        if renamed:
            self.map_name_edit.setText(final_name)
            if raw_name:
                self.state.notify(f"已自动生成防重名地图名称: {final_name}", "info")
        cached_pts = self._raw_cloud_provider() if self._raw_cloud_provider is not None else None
        return run_in_background(
            lambda: persist_slam_pcd_map(self.state, final_name, cached_raw_points=cached_pts),
            on_done=self._on_map_saved, on_error=self._on_save_error,
            busy_widgets=[self.start_b, self.cancel_b, self.save_b], busy_text="正在保存建图并关联机载地图...",
            notifier=self.state.notify, button_labels={self.save_b: "保存中..."},
        )

    def _on_save_error(self, err: str) -> None:
        self._clear_input_focus(); self._sync_mapping_buttons(self.is_mapping_active())
        if not self.is_mapping_active():
            self.status_badge.setText("已退出·保存失败"); self.status_badge.set_tone("warn"); self.mappingActiveChanged.emit(False)
        self.state.notify(f"保存建图失败: {err.splitlines()[0]}", "warn")

    def _on_map_saved(self, payload: Tuple[PcdMapEntity, Any]) -> None:
        saved = payload[0] if isinstance(payload, tuple) else payload
        self.state.switch_active_map(saved.id)
        record_saved_map_cas_async(saved, self.state.slam_client.state.target_id)
        self._clear_input_focus(); self.status_badge.setText("已保存·导航退出"); self.status_badge.set_tone("ok")
        self._sync_mapping_buttons(False); self.mappingActiveChanged.emit(False)
        for ev in (StudioEvent.MAP_LIST_UPDATED, StudioEvent.MAP_LOADED, StudioEvent.TRAJECTORY_LIB_UPDATED, StudioEvent.TIMELINE_UPDATED):
            self.state.bus.publish(ev, saved.id if ev in (StudioEvent.MAP_LIST_UPDATED, StudioEvent.MAP_LOADED) else None)
        self.map_name_edit.setText(suggest_unique_map_name(self.state)); self.state.notify(f"已保存建图「{saved.name}」并自动加载至舞台", "ok")
