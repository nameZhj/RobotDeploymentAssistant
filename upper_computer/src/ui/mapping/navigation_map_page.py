# @file: src/ui/mapping/navigation_map_page.py
# @brief: 3-column Teleop SLAM Mapping & Map Calibration workspace with unified toolbar & viewport gesture calibration.
# @exports: NavigationMapPage

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QHBoxLayout, QSplitter, QStackedWidget, QWidget

from src.core.event_bus import StudioEvent
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import TaskHandle, run_in_background
from src.ui.choreography.stage_canvas_2d import StageCanvas2D
from src.ui.design_system.u_buttons import UIconButton, USegmented
from src.ui.design_system.u_panels import UPanel
from src.ui.mapping.map_fleet_ops_panel import MapFleetOpsPanel
from src.ui.mapping.map_rotation_bar import MapRotationBar, MapRotationPreviewHelper
from src.ui.mapping.nav_live_poller import NavLiveStreamWorker
from src.ui.mapping.nav_relocalize_helper import MappingCloudAccumulator
from src.ui.mapping.pcd_map_library_dock import PcdMapLibraryDock
from src.ui.mapping.pcd_remote_sync import save_map_rotation_calibration
from src.ui.mapping.receipt_console_widget import ReceiptConsoleWidget
from src.ui.mapping.teleop_dock_helper import AsyncCloudFrameBuilder, MappingKeyEventFilter
from src.ui.mapping.teleop_mapping_dock import TeleopMappingDock
from src.viewport3d.stage_viewport_3d import StageViewport3D


class NavigationMapPage(QWidget):
    """3-column PCD map library, live teleop SLAM preview (2D/3D user-controlled), and G1 teleop dock."""

    def __init__(self, state: StudioStateService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state, self._mapping_cloud_acc = state, MappingCloudAccumulator()
        self._rot_helper = MapRotationPreviewHelper()
        self._mapping_raw_pose: Optional[Dict[str, Any]] = None
        self._last_mapping_cloud_seq: int = 0
        self._show_existing_map: bool = True
        self._cloud_builder = AsyncCloudFrameBuilder(self._mapping_cloud_acc, parent=self)
        self._cloud_builder.frameReady.connect(self._on_cloud_frame_ready)
        self.live_worker = NavLiveStreamWorker(state.http_rpc, self)
        self.live_worker.liveStateReceived.connect(self._on_live_state)
        self.live_worker.liveCloudReceived.connect(self._on_live_cloud)
        self.live_worker.streamStatusChanged.connect(self._on_stream_status)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6); lay.setSpacing(6)
        self.lib_dock = PcdMapLibraryDock(state, self)
        self.center_panel = UPanel(title="遥控建图与地图预览", header_widgets=[], parent=self)
        self.mode_switch = USegmented(["3D 视图", "2D 地图"], default="2D 地图", parent=self.center_panel)
        self.reset_b = UIconButton("home", tooltip="重置地图视角", size=24, parent=self.center_panel)
        hdr = self.center_panel.header_bar.layout()
        hdr.addWidget(self.reset_b); hdr.addWidget(self.mode_switch)
        self.center_panel.set_help_text("遥控建图与地图管理；在 2D 地图按住 Alt+左键绕视口中心旋转，Ctrl+左键平移校准。", title="遥控建图")

        bw = self.center_panel.body_widget
        self.rotation_bar = MapRotationBar(bw); self.btn_toggle_map = self.rotation_bar.btn_toggle_map
        self.center_panel.body_layout.addWidget(self.rotation_bar)
        self.map_fleet_ops = MapFleetOpsPanel(state, self.lib_dock, bw); self.center_panel.body_layout.addWidget(self.map_fleet_ops)

        self.stack = QStackedWidget(bw)
        self.vp3d = StageViewport3D(state, self.stack); self.vp3d.live_only_mode, self.vp3d.show_trajectories = True, False
        self.map2d = StageCanvas2D(state, self.stack); self.map2d.live_only_mode, self.map2d.show_trajectories, self.map2d.map_calib_interactive = True, False, True
        self.stack.addWidget(self.vp3d); self.stack.addWidget(self.map2d); self.stack.setCurrentIndex(1)
        self.center_panel.body_layout.addWidget(self.stack, 1)

        right_split = QSplitter(Qt.Orientation.Vertical, self)
        right_split.setFixedWidth(340); right_split.setChildrenCollapsible(False)
        self.teleop_dock = TeleopMappingDock(state, right_split); self.teleop_dock.set_raw_cloud_provider(self._mapping_cloud_acc.get_raw_points)
        self.receipt_console = ReceiptConsoleWidget(right_split)
        right_split.addWidget(self.teleop_dock); right_split.addWidget(self.receipt_console); right_split.setStretchFactor(0, 0); right_split.setStretchFactor(1, 1); right_split.setSizes([self.teleop_dock.sizeHint().height(), 480])
        lay.addWidget(self.lib_dock); lay.addWidget(self.center_panel, 1); lay.addWidget(right_split)

        self.mode_switch.currentChanged.connect(self._on_view_mode_changed)
        self.reset_b.clicked.connect(lambda: self.vp3d.reset_view("iso") if self.stack.currentIndex() == 0 else self.map2d.reset_view())
        self.btn_toggle_map.clicked.connect(self._toggle_existing_map)
        self.rotation_bar.angleSetRequested.connect(self._on_calib_set_angle)
        self.rotation_bar.angleDeltaRequested.connect(lambda d: self._on_calib_rotate_delta(d, self._pivot_for_control()))
        self.rotation_bar.resetRequested.connect(self._on_calib_reset); self.rotation_bar.saveRequested.connect(self._on_calib_save)
        self.map2d.mapRotateDeltaRequested.connect(lambda d, cx, cy: self._on_calib_rotate_delta(d, (cx, cy)))
        self.map2d.mapTranslateDeltaRequested.connect(self._on_calib_translate_delta)
        self.lib_dock.cloudLoaded.connect(lambda _m, cloud: self._on_lib_cloud_loaded(cloud))
        self.teleop_dock.slamCloudUpdated.connect(lambda pts, _rgb: self._on_live_cloud(pts, 0))
        self.teleop_dock.mappingActiveChanged.connect(self._on_mapping_active_changed)
        self.teleop_dock.targetChanged.connect(self._on_target_switched)
        self._key_filter = MappingKeyEventFilter(self, self.teleop_dock, self)
        self._pose_timer = QTimer(self); self._pose_timer.setSingleShot(True); self._pose_timer.setInterval(100)
        self._pose_timer.timeout.connect(self._sync_live_pose_views)
        self._bus_subs = [
            state.bus.subscribe(StudioEvent.TRACKS_UPDATED, lambda _p: self.sync_active_robot_stream()),
            state.bus.subscribe(StudioEvent.LIVE_POSE_UPDATED, lambda _p: self._pose_timer.start() if (self.isVisible() and not self._pose_timer.isActive()) else None),
            state.bus.subscribe(StudioEvent.MAP_LOADED, lambda _p: None if self.teleop_dock.is_mapping_active() else self._on_external_map_loaded()),
        ]
        self.destroyed.connect(self._cleanup_page); self._sync_rotation_bar_from_active_map()

    def _on_external_map_loaded(self) -> None:
        self._show_existing_map = True; self.btn_toggle_map.setText("隐藏地图")
        self._rot_helper.clear_preview(); self._sync_rotation_bar_from_active_map(); self._apply_existing_map_visibility()

    def _on_view_mode_changed(self, mode_text: str) -> None:
        self.stack.setCurrentIndex(0 if "3D" in mode_text else 1)
        if not self.teleop_dock.is_mapping_active() and self._rot_helper.has_unsaved_changes and self._show_existing_map:
            self._render_calib_preview(fast=False)

    def _active_target_and_ip(self) -> Tuple[str, str]:
        data = self.teleop_dock.target_sel.current_data()
        if isinstance(data, tuple) and len(data) >= 2 and data[1]:
            return str(data[0] or "A").upper(), str(data[1]).strip()
        tr = next((t for t in self.state.tracks if t.robot_ip), None)
        return (tr.target_id.upper(), tr.robot_ip.strip()) if tr else ("A", "")

    def _active_robot_ip(self) -> str:
        return self._active_target_and_ip()[1]

    def _on_target_switched(self, tid: str, ip: str) -> None:
        clean = ip.strip(); self.lib_dock.active_robot_ip = clean
        if (gt := getattr(self.state, "global_teleop", None)) is not None: gt.set_mapping_target(tid, clean)
        if self.teleop_dock.is_mapping_active():
            self.live_worker.start_stream(clean) if clean else self.live_worker.stop_stream()
        else:
            self.live_worker.stop_stream(); self._sync_live_pose_views(); self._ensure_live_loc_bg(clean)

    def _ensure_live_loc_bg(self, ip: str) -> None:
        if ip and self.isVisible() and not self.teleop_dock.is_mapping_active():
            run_in_background(lambda: self.state.http_rpc.ensure_localization(ip, prepare_posture=False, allow_interrupt_mapping=False, wait_timeout_s=4.0, wait_for_planner=False))

    def sync_active_robot_stream(self) -> None:
        tid, ip = self._active_target_and_ip(); self.lib_dock.active_robot_ip = ip
        if (gt := getattr(self.state, "global_teleop", None)) is not None and ip: gt.set_mapping_target(tid, ip)
        self.live_worker.start_stream(ip) if (self.teleop_dock.is_mapping_active() and ip) else self.live_worker.stop_stream()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if getattr(self.state, "global_teleop", None) is None and (app := QApplication.instance()) is not None: app.installEventFilter(self._key_filter)
        self.teleop_dock.sync_default_online_target()
        self._sync_live_pose_views(); self.sync_active_robot_stream()
        tid, ip = self._active_target_and_ip()
        if self.state.live_poses.get_stage_pose(tid) is None: self._ensure_live_loc_bg(ip)

    def hideEvent(self, event) -> None:
        super().hideEvent(event); self._pose_timer.stop()
        gt = getattr(self.state, "global_teleop", None)
        if gt is None:
            self.teleop_dock.release_all_teleop_keys(send_stop=True)
            if (app := QApplication.instance()) is not None: app.removeEventFilter(self._key_filter)
        if not self.teleop_dock.is_mapping_active(): self.live_worker.stop_stream()

    def _cleanup_page(self, _=None) -> None:
        self._pose_timer.stop()
        for sub in getattr(self, "_bus_subs", ()): self.state.bus.unsubscribe(sub.topic, sub.callback)
        self._bus_subs = []
        if (app := QApplication.instance()) is not None: app.removeEventFilter(self._key_filter)
        self._cloud_builder.stop(); self.live_worker.stop_stream()

    def _on_lib_cloud_loaded(self, cloud) -> None:
        self._show_existing_map = True; self.btn_toggle_map.setText("隐藏地图"); self._rot_helper.clear_preview()
        self._sync_rotation_bar_from_active_map(cloud=cloud)
        if not self.teleop_dock.is_mapping_active(): self._apply_existing_map_visibility()

    def _sync_rotation_bar_from_active_map(self, cloud=None) -> None:
        self._rot_helper.sync_from_active_map(self.state.active_map, self.rotation_bar, self.teleop_dock.is_mapping_active(), cloud=cloud)
        self._sync_live_pose_views()

    def _ensure_calib_ready(self) -> bool:
        if self.teleop_dock.is_mapping_active() or self.state.active_map is None: return False
        if self._rot_helper.base_pts is None: self._sync_rotation_bar_from_active_map()
        return self._rot_helper.base_pts is not None

    def _pivot_for_control(self) -> Tuple[float, float]:
        if self.stack.currentIndex() == 1 and self.map2d.width() > 20 and self.map2d.height() > 20:
            return self.map2d.viewport_center_world()
        return self._rot_helper.pivot

    def _render_calib_preview(self, *, fast: bool = False, translate_delta: Optional[Tuple[float, float]] = None) -> None:
        self._rot_helper.render_preview(
            self.rotation_bar, self.vp3d, self.map2d, self.stack.currentIndex(), self._show_existing_map,
            fast=fast, translate_delta=translate_delta,
        )
        self._sync_live_pose_views()

    def _on_calib_rotate_delta(self, delta_deg: float, pivot_xy: Tuple[float, float]) -> None:
        if self._ensure_calib_ready(): self._rot_helper.apply_rotate_delta(delta_deg, pivot_xy); self._render_calib_preview(fast=True)
    def _on_calib_set_angle(self, target_deg: float) -> None:
        if self._ensure_calib_ready(): self._rot_helper.apply_set_angle(target_deg, self._pivot_for_control()); self._render_calib_preview(fast=False)
    def _on_calib_translate_delta(self, dx: float, dy: float) -> None:
        if self._ensure_calib_ready(): self._rot_helper.apply_translate_delta(dx, dy); self._render_calib_preview(fast=True, translate_delta=(dx, dy))
    def _on_calib_reset(self) -> None:
        if self._ensure_calib_ready(): self._rot_helper.reset_calib(); self._render_calib_preview(fast=False)

    def _on_calib_save(self) -> Optional[TaskHandle]:
        am = self.state.active_map
        if self.teleop_dock.is_mapping_active() or am is None or am.id is None:
            if am is None: self.state.notify("请先加载场地地图", "warn")
            return None
        calib, angle, map_id, piv = dict(self._rot_helper.current_calib or {}), self._rot_helper.current_angle(), int(am.id), self._rot_helper.pivot
        return run_in_background(
            lambda: save_map_rotation_calibration(self.state, map_id, angle, piv, calib_matrix=calib or None),
            on_done=lambda saved: (
                self._rot_helper.clear_preview(), self.state.reload_all(),
                self.state.bus.publish(StudioEvent.MAP_LIST_UPDATED, saved.id), self.state.bus.publish(StudioEvent.MAP_LOADED, saved.id),
                self._apply_existing_map_visibility(), self._sync_live_pose_views(),
                self.state.notify(f"已保存地图「{saved.name}」舞台校准 ({angle:.1f}°)", "ok"),
            ),
            on_error=lambda _e: self.state.notify("保存地图校准失败", "warn"),
            busy_widgets=[self.rotation_bar.save_b], busy_text=f"正在保存地图校准 ({angle:.1f}°)...",
            notifier=self.state.notify, button_labels={self.rotation_bar.save_b: "保存中..."},
        )

    def _toggle_existing_map(self) -> None:
        self._show_existing_map = not self._show_existing_map
        self.btn_toggle_map.setText("隐藏地图" if self._show_existing_map else "显示地图")
        if not self.teleop_dock.is_mapping_active():
            self._apply_existing_map_visibility()

    def _apply_existing_map_visibility(self) -> None:
        self.map2d._live_nav.live_cloud_xy = []; self.map2d._live_nav.scan_xy = []
        if not self._show_existing_map:
            self.vp3d.set_point_cloud(None, None, repaint=True); self.map2d.set_occupancy_qimage(None, 0.0, 0.0, 0.05)
        elif self._rot_helper.has_unsaved_changes:
            self._render_calib_preview(fast=False)
        else:
            self.map2d._synced_map_key = None; self.map2d._sync_active_map(); self.map2d.repaint()
            self.vp3d._synced_map_key = None; self.vp3d.sync_active_map_cloud(); self.vp3d.update()

    def _on_mapping_active_changed(self, active: bool) -> None:
        self._mapping_raw_pose = None; self._last_mapping_cloud_seq = 0
        self._cloud_builder.reset(); self._mapping_cloud_acc.clear(); self._rot_helper.clear_preview()
        self.map2d._live_nav.live_cloud_xy = []; self.map2d._live_nav.scan_xy = []
        self.rotation_bar.set_controls_enabled((not active) and self.state.active_map is not None)
        self.map_fleet_ops.set_mapping_active(bool(active)); self.btn_toggle_map.setEnabled(not active)
        if (gt := getattr(self.state, "global_teleop", None)) is not None: gt.notify_mapping_state_changed(bool(active))
        self.map2d.suppress_active_map_sync = bool(active); self.vp3d.suppress_active_map_sync = bool(active)
        if active:
            self.vp3d.set_point_cloud(None, None, repaint=True); self.map2d.set_occupancy_qimage(None, 0.0, 0.0, 0.05)
            self.live_worker.set_cloud_enabled(True); self.stack.currentWidget().setFocus(); self.sync_active_robot_stream()
        else:
            self.live_worker.set_cloud_enabled(False); self.live_worker.stop_stream(); self.teleop_dock.release_all_teleop_keys(send_stop=False)
            self._show_existing_map = True; self.btn_toggle_map.setText("隐藏地图")
            self._apply_existing_map_visibility(); self._sync_live_pose_views()

    def _on_stream_status(self, ok: bool, _msg: str) -> None:
        tid, ip = self._active_target_and_ip()
        if ip:
            has_pose = bool(ok and (self._mapping_raw_pose is not None or self.state.live_poses.get_stage_pose(tid) is not None))
            self.state.bus.publish(StudioEvent.GLOBAL_STATUS_UPDATED, {"ip": ip, "online": bool(ok), "has_pose": has_pose, "locating": bool(ok and not has_pose)})

    def _sync_live_pose_views(self) -> None:
        if self.teleop_dock.is_mapping_active(): return
        if not self.isVisible(): return
        tid, _ = self._active_target_and_ip()
        poses = self.state.live_poses.sync_stage_views(self.map2d, self.vp3d, tf=self._rot_helper.preview_tf, include_targets=({tid} if tid else None))
        rec, stage_p = self.state.live_poses.get_record(tid), poses.get(tid) or self.state.live_poses.get_stage_pose(tid, tf=self._rot_helper.preview_tf)
        self.state.slam_client.state.pose = stage_p if stage_p is not None else (0.0, 0.0, 0.0)
        self.teleop_dock.update_live_telemetry({"robot_state": (rec.robot_state if rec else {}), "has_pose": stage_p is not None, "target_id": tid})

    def _apply_mapping_pose(self, raw_pose: Optional[Dict[str, Any]], rs: Optional[Dict[str, Any]] = None) -> Optional[Tuple[float, float, float]]:
        if not isinstance(raw_pose, dict) or "x" not in raw_pose or "y" not in raw_pose:
            return None
        pose_tuple = self._mapping_cloud_acc.transform_pose(raw_pose)
        tid, _ = self._active_target_and_ip()
        self.state.slam_client.state.pose = pose_tuple
        self.map2d._live_nav.pose = None; self.map2d._live_nav.global_path = []; self.vp3d._live_pose = None; self.vp3d._live_path = []
        self.map2d.set_live_robot_poses({tid: pose_tuple})
        rs_dict = rs or {}
        self.vp3d.set_live_robot_states({tid: {"pose": pose_tuple, "motion_state": str(rs_dict.get("motion_state") or ""), "active_dance": str(rs_dict.get("active_dance") or ""), "fault": bool(rs_dict.get("safety_locked"))}})
        return pose_tuple

    def _on_live_state(self, state: Dict[str, Any]) -> None:
        p = state.get("pose")
        rs = state.get("robot_state") if isinstance(state.get("robot_state"), dict) else {}
        if self.teleop_dock.is_mapping_active():
            if isinstance(p, dict):
                self._mapping_raw_pose = p
            pose_tuple = self._apply_mapping_pose(p if isinstance(p, dict) else self._mapping_raw_pose, rs)
            if (ip := self._active_robot_ip()):
                self.state.bus.publish(StudioEvent.GLOBAL_STATUS_UPDATED, {
                    "ip": ip, "online": True, "ros_available": bool(state.get("ros_available", False)),
                    "has_pose": pose_tuple is not None, "locating": pose_tuple is None, "robot_state": rs,
                })
        else:
            tid, ip = self._active_target_and_ip()
            self.state.live_poses.update_from_sse(tid, ip, state); self._sync_live_pose_views()
        self.map2d._live_nav.scan_xy = []
        if self.isVisible(): (self.map2d if self.stack.currentIndex() == 1 else self.vp3d).update()
        self.teleop_dock.update_live_telemetry(state)

    def _on_live_cloud(self, pts, seq: int) -> None:
        if not self.teleop_dock.is_mapping_active(): return
        if seq > 0 and self._last_mapping_cloud_seq > 0 and seq <= self._last_mapping_cloud_seq:
            self._cloud_builder.reset(); self._mapping_cloud_acc.clear()
        if seq > 0: self._last_mapping_cloud_seq = seq
        self._cloud_builder.submit(pts, replace=(seq > 0))

    def _on_cloud_frame_ready(self, merged, rgb, img, ox: float, oy: float, res: float) -> None:
        if not self.teleop_dock.is_mapping_active(): return
        self.vp3d.set_point_cloud(merged, rgb, repaint=(self.stack.currentIndex() == 0))
        if img is not None: self.map2d.set_occupancy_qimage(img, ox, oy, res)
        if self._mapping_raw_pose is not None: self._apply_mapping_pose(self._mapping_raw_pose)
        pose = self.state.slam_client.state.pose
        self.teleop_dock.pose_lbl.setText(f"当前位置: ({pose[0]:.2f}m, {pose[1]:.2f}m)")
