# @file: src/ui/choreography/preview_map_panel.py
# @brief: PreviewMap container pairing stacked 3D/2D viewports, optional live localization overlay, draw bar, and scrubber.
# @exports: PreviewMapPanel

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from src.core.event_bus import StudioEvent
from src.domain.trajectory_entities import ControlPoint2D
from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.robot_fleet_registry import get_fleet_registry
from src.services.playback_coordinator import PlaybackCoordinator
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import run_in_background
from src.ui.choreography.playback_progress_bar import PlaybackProgressBar
from src.ui.choreography.stage_canvas_2d import StageCanvas2D
from src.ui.choreography.stage_draw_overlay import StageDrawToolbar
from src.ui.design_system.u_buttons import UButton, UIconButton, USegmented
from src.ui.design_system.u_dialog import UFloatBar
from src.ui.design_system.u_panels import UPanel
from src.viewport3d.stage_viewport_3d import StageViewport3D


class PreviewMapPanel(UPanel):
    """Upper-left choreography viewport host featuring live 3D G1 preview, inline 2D draw canvas, and optional real pose overlay."""

    _fleetChangedSignal = Signal()

    def __init__(self, state: StudioStateService, playback: PlaybackCoordinator, parent=None) -> None:
        super().__init__(title="舞台预览", header_widgets=[], parent=parent)
        self.state = state
        self.playback = playback

        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(0)

        self.stage_pill = UButton(
            self._stage_label(), variant="ghost", size="xs", icon_name="sliders",
            tooltip="点击修改舞台区尺寸 (Length × Width)", parent=self,
        )
        self.live_loc_toggle = UButton(
            "显示定位", variant="primary", size="xs",
            tooltip="在舞蹈编排舞台叠加显示机器人实际定位位置与朝向", parent=self,
        )
        self.live_loc_toggle.setCheckable(True)
        self.live_loc_toggle.setChecked(True)
        self.live_loc_toggle.toggled.connect(self._on_toggle_live_loc)

        self.traj_toggle = UButton("预览轨迹", variant="default", size="xs", tooltip="显示 / 隐藏 2D 样条轨迹", parent=self)
        self.traj_toggle.setCheckable(True)
        self.traj_toggle.setChecked(True)
        self.traj_toggle.toggled.connect(self._on_toggle_traj)

        self.reset_cam_btn = UIconButton("home", tooltip="重置视角", size=24, parent=self)
        self.reset_cam_btn.clicked.connect(self._reset_camera)

        self.mode_switch = USegmented(["3D", "2D"], default="2D", parent=self)
        self.mode_switch.currentChanged.connect(self._on_mode_changed)

        hdr_lay = self.header_bar.layout()
        for w in (self.stage_pill, self.live_loc_toggle, self.traj_toggle, self.reset_cam_btn, self.mode_switch):
            hdr_lay.addWidget(w)
        self.set_help_text("左键点选或绘制路径，右键打开快捷菜单，滚轮缩放视角，Ctrl+Z 撤销；可开启「显示定位」核对实机位置。", title="舞台操作")

        holder = QWidget(self.body_widget)
        v_lay = QVBoxLayout(holder)
        v_lay.setContentsMargins(0, 0, 0, 6)
        v_lay.setSpacing(4)

        self.draw_toolbar = StageDrawToolbar(holder)
        v_lay.addWidget(self.draw_toolbar)

        self.stack = QStackedWidget(holder)
        self.canvas_2d = StageCanvas2D(state, self.stack)
        self.viewport_3d = StageViewport3D(state, self.stack)
        self.stack.addWidget(self.canvas_2d)   # idx 0 -> 2D
        self.stack.addWidget(self.viewport_3d) # idx 1 -> 3D
        self.stack.setCurrentIndex(0)
        v_lay.addWidget(self.stack, 1)

        float_wrap = UFloatBar(holder)
        float_wrap.setFixedHeight(44)
        self.progress_bar = PlaybackProgressBar(state, playback, float_wrap)
        float_wrap.bar_layout.addWidget(self.progress_bar, 1)
        v_lay.addWidget(float_wrap)

        self.body_layout.addWidget(holder, 1)

        self.draw_toolbar.modeChanged.connect(self._on_draw_mode)
        self.draw_toolbar.clearSketchClicked.connect(self.canvas_2d.clear_sketches)
        self.draw_toolbar.clearDraftClicked.connect(self._on_clear_draft)
        self.draw_toolbar.saveDraftClicked.connect(lambda: self._open_save_drawn(self.canvas_2d.draft_points))
        self.canvas_2d.hoverCoordChanged.connect(self.draw_toolbar.update_coord)
        self.canvas_2d.draftPointsChanged.connect(self.draw_toolbar.update_draft_status)
        self.canvas_2d.trajectoryFinishRequested.connect(self._open_save_drawn)
        self.canvas_2d.exitDrawModeRequested.connect(self.draw_toolbar.reset_to_view)
        self._last_ensure_mono: Dict[str, float] = {}
        self._pose_timer = QTimer(self); self._pose_timer.setSingleShot(True); self._pose_timer.setInterval(100)
        self._pose_timer.timeout.connect(self._sync_live_pose_views)
        self._bus_subs = [
            state.bus.subscribe(StudioEvent.SCENE_CHANGED, lambda _s: self.stage_pill.setText(self._stage_label())),
            state.bus.subscribe(StudioEvent.TRACKS_UPDATED, lambda _p: self.resume_live_localization_if_enabled()),
            state.bus.subscribe(StudioEvent.LIVE_POSE_UPDATED, lambda _p: self._schedule_pose_sync()),
            state.bus.subscribe(StudioEvent.MAP_LOADED, lambda _p: self._schedule_pose_sync(immediate=True)),
        ]
        self._fleetChangedSignal.connect(self.resume_live_localization_if_enabled, Qt.ConnectionType.QueuedConnection)
        self._fleet_cb = lambda _s: self._emit_fleet_changed()
        get_fleet_selection_store().subscribe(self._fleet_cb)
        self.destroyed.connect(self._cleanup_subs)
        self._sync_live_pose_views()

    def _cleanup_subs(self) -> None:
        self._pose_timer.stop()
        get_fleet_selection_store().unsubscribe(self._fleet_cb)
        for sub in getattr(self, "_bus_subs", ()):
            self.state.bus.unsubscribe(sub.topic, sub.callback)
        self._bus_subs = []

    def _schedule_pose_sync(self, immediate: bool = False) -> None:
        if not self.isVisible():
            return
        if immediate:
            self._pose_timer.stop(); self._sync_live_pose_views()
        elif not self._pose_timer.isActive():
            self._pose_timer.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._schedule_pose_sync(immediate=True)

    def hideEvent(self, event) -> None:
        self._pose_timer.stop()
        super().hideEvent(event)

    def _emit_fleet_changed(self) -> None:
        try:
            self._fleetChangedSignal.emit()
        except RuntimeError:
            pass

    @property
    def stageSizeClicked(self):
        return self.stage_pill.clicked

    def _ensure_all_loc_bg(self) -> None:
        if not self.isVisible():
            return
        live = self.state.live_poses.get_all_stage_poses(selected_only=False)
        robots = get_fleet_registry().get_robots()
        sel_ids = set(get_fleet_selection_store().get_selected_ids()) if robots else None
        candidates: Dict[str, str] = {}
        for r in robots:
            tid, ip = str(r.get("id") or "").strip().upper(), str(r.get("ip") or "").strip()
            if tid and ip and (sel_ids is None or tid in sel_ids):
                candidates[tid] = ip
        for tr in self.state.tracks:
            tid, ip = str(getattr(tr, "target_id", "") or "").strip().upper(), str(getattr(tr, "robot_ip", "") or "").strip()
            if tid and ip and tid not in candidates and (sel_ids is None or tid in sel_ids):
                candidates[tid] = ip
        now = time.monotonic()
        missing_ips = sorted({ip for tid, ip in candidates.items() if tid not in live})
        for ip in missing_ips:
            if (now - self._last_ensure_mono.get(ip, 0.0)) < 20.0:
                continue
            self._last_ensure_mono[ip] = now
            run_in_background(
                lambda r_ip=ip: self.state.http_rpc.ensure_localization(r_ip, prepare_posture=False, allow_interrupt_mapping=False, wait_timeout_s=4.0, wait_for_planner=False),
                busy_text=None,
            )

    def _sync_live_pose_views(self) -> None:
        if not self.isVisible():
            return
        if self.live_loc_toggle.isChecked():
            self.state.live_poses.sync_stage_views(self.canvas_2d, self.viewport_3d)
        else:
            self.canvas_2d.set_live_robot_poses({})
            self.viewport_3d.set_live_robot_states({})
            self.canvas_2d.set_live_nav_overlay(pose=None)
            self.viewport_3d.set_live_nav_pose(None)

    def _on_toggle_live_loc(self, checked: bool) -> None:
        self.live_loc_toggle.set_variant("primary" if checked else "default")
        if not checked:
            self.stop_live_localization(clear_overlay=True)
            return
        self._sync_live_pose_views()
        self._ensure_all_loc_bg()

    def stop_live_localization(self, clear_overlay: bool = True) -> None:
        if clear_overlay:
            self.canvas_2d.set_live_robot_poses({})
            self.viewport_3d.set_live_robot_states({})
            self.canvas_2d.set_live_nav_overlay(pose=None)
            self.viewport_3d.set_live_nav_pose(None)

    def resume_live_localization_if_enabled(self) -> None:
        if not self.live_loc_toggle.isChecked():
            return
        self._sync_live_pose_views()
        self._ensure_all_loc_bg()

    def _on_draw_mode(self, mode: str) -> None:
        if mode != "view" and self.stack.currentIndex() != 0:
            self.mode_switch.set_current("2D")
        self.canvas_2d.set_draw_mode(mode)

    def _on_clear_draft(self) -> None:
        self.canvas_2d.clear_draft()
        self.draw_toolbar.reset_to_view()

    def _open_save_drawn(self, points: List[ControlPoint2D]) -> None:
        if len(points) < 2:
            self.state.notify("请先在画布至少点击 2 个轨迹控制点", "warn")
            self.draw_toolbar.reset_to_view()
            return
        from src.ui.modals.trajectory_editor_modal import TrajectoryEditorModal
        dlg = TrajectoryEditorModal(self.state, traj=None, initial_points=points, parent=self)
        if dlg.exec():
            self.canvas_2d.clear_draft()
        self.draw_toolbar.reset_to_view()

    def _stage_label(self) -> str:
        sc = self.state.scene
        return f"舞台 {sc.stage_width:.0f}×{sc.stage_height:.0f}m"

    def _on_toggle_traj(self, checked: bool) -> None:
        self.canvas_2d.show_trajectories = checked
        self.viewport_3d.show_trajectories = checked
        self.canvas_2d.update()
        self.viewport_3d.update()

    def _reset_camera(self) -> None:
        if self.stack.currentIndex() == 0:
            self.canvas_2d.reset_view()
        else:
            self.viewport_3d.reset_view("iso")

    def _on_mode_changed(self, mode: str) -> None:
        self.stack.setCurrentIndex(1 if mode == "3D" else 0)
        self.draw_toolbar.setVisible(mode == "2D")

    def set_highlighted_trajectory(self, traj_id: Optional[int], track_id: Optional[int] = None) -> None:
        """Highlight the selected trajectory across both 2D canvas and 3D stage viewport."""
        self.canvas_2d.highlighted_traj_id = traj_id
        self.canvas_2d.highlighted_track_id = track_id
        self.viewport_3d.highlighted_traj_id = traj_id
        self.canvas_2d.update()
        self.viewport_3d.update()
