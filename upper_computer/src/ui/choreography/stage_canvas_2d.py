# @file: src/ui/choreography/stage_canvas_2d.py
# @brief: Interactive 2D metric stage canvas with inline trajectory drawing, sketch brush, robot drag, and PCD map overlay.
# @exports: StageCanvas2D

from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QImage, QKeyEvent, QKeySequence, QMouseEvent, QPainter, QWheelEvent
from PySide6.QtWidgets import QWidget

from src.core.event_bus import StudioEvent
from src.core.settings import get_settings
from src.core.undo_stack import CallableUndoCommand
from src.domain.trajectory_entities import ControlPoint2D, TrajectoryEntity
from src.math.trajectory_sampler import sample_trajectory_50fps
from src.services.studio_state_service import StudioStateService
from src.ui.choreography.stage_live_nav_painter import LiveNavOverlayState, paint_live_nav_overlay
from src.ui.choreography.stage_painters import paint_draft_trajectory, paint_empty_stage_hint, paint_grid_and_stage, paint_occupancy_map, paint_robots_and_collisions, paint_sketches, paint_trajectories, screen_to_world, world_to_screen
from src.ui.choreography.stage_traj_painter import hit_test_trajectory


class StageCanvas2D(QWidget):
    """Z-up metric top-down 2D stage canvas supporting trajectory drawing, sketch brush & robot origin dragging."""

    hoverCoordChanged = Signal(float, float)
    draftPointsChanged = Signal(int)
    trajectoryFinishRequested = Signal(list)  # List[ControlPoint2D]
    exitDrawModeRequested = Signal()
    robotSelected = Signal(int)
    trajectoryClicked = Signal(object)
    initialPoseRequested = Signal(float, float, float)
    navGoalRequested = Signal(float, float, float)
    mapRotateDeltaRequested = Signal(float, float, float)
    mapTranslateDeltaRequested = Signal(float, float)

    def __init__(self, state: StudioStateService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.state = state
        self.ppm: float = 42.0
        self.pan_offset = QPointF(0.0, 0.0)
        self.show_trajectories: bool = True
        self.draw_mode: str = "view"
        self.draft_points: List[ControlPoint2D] = []
        self._draft_samples = None
        self.sketch_strokes: List[List[Tuple[float, float]]] = []
        self._active_stroke: List[Tuple[float, float]] = []
        self._hover_world: Optional[Tuple[float, float]] = None
        self._grid_img: Optional[QImage] = None
        self._grid_meta = (0.0, 0.0, 0.05)
        self._synced_map_key: Optional[tuple] = None
        self._last_mouse: Optional[QPointF] = None; self._drag_draft_idx: Optional[int] = None
        self._drag_robot_idx: Optional[int] = None; self._drag_robot_origin: Optional[Tuple[float, float]] = None
        self._drag_robot_offset: Tuple[float, float] = (0.0, 0.0); self._panning: bool = False; self._pan_press_pos: Optional[QPointF] = None
        self.highlighted_track_id: Optional[int] = None; self.highlighted_traj_id: Optional[int] = None; self.live_only_mode: bool = False; self.map_calib_interactive: bool = False
        self.suppress_active_map_sync: bool = False
        self._calib_drag: str = ""; self._calib_last_w: Optional[Tuple[float, float]] = None
        self._live_robot_poses: Dict[str, Tuple[float, float, float]] = {}; self._live_nav = LiveNavOverlayState()
        self.setMinimumSize(240, 180); self.setMouseTracking(True); self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._bus_subs = [state.bus.subscribe(ev, self._on_bus_update) for ev in (StudioEvent.PLAYHEAD_MOVED, StudioEvent.SCENE_CHANGED, StudioEvent.TIMELINE_UPDATED, StudioEvent.TRACKS_UPDATED, StudioEvent.TRAJECTORY_LIB_UPDATED)]
        self._bus_subs.append(state.bus.subscribe(StudioEvent.MAP_LOADED, self._on_map_loaded))
        self.destroyed.connect(self._unsub_bus)
        self._sync_active_map()

    def _on_bus_update(self, _p=None) -> None:
        if self.isVisible(): self.update()

    def _unsub_bus(self) -> None:
        for sub in getattr(self, "_bus_subs", ()): self.state.bus.unsubscribe(sub.topic, sub.callback)
        self._bus_subs = []

    def set_draw_mode(self, mode: str) -> None:
        valid = ("view", "draw_traj", "sketch", "set_initialpose", "set_nav_goal")
        self.draw_mode = mode if mode in valid else "view"; self._active_stroke.clear(); self._drag_draft_idx = None
        self.setCursor(Qt.CursorShape.CrossCursor if self.draw_mode != "view" else Qt.CursorShape.ArrowCursor); self.update()

    def set_live_nav_overlay(self, pose=None, global_path=None, scan_xy=None, active_goal=None) -> None:
        self._live_nav.pose = pose
        if global_path is not None: self._live_nav.global_path = [(float(pt[0]), float(pt[1])) for pt in global_path if len(pt) >= 2]
        if scan_xy is not None: self._live_nav.scan_xy = [(float(pt[0]), float(pt[1])) for pt in scan_xy if len(pt) >= 2]
        if active_goal is not None: self._live_nav.active_goal = active_goal
        self.update()

    def set_live_robot_poses(self, poses: Dict[str, Tuple[float, float, float]]) -> None:
        self._live_robot_poses = {str(k).upper(): v for k, v in (poses or {}).items()}; self.update()
    def clear_sketches(self) -> None: self.sketch_strokes.clear(); self._active_stroke.clear(); self.update()
    def clear_draft(self) -> None: self.draft_points.clear(); self._draft_samples = None; self.draftPointsChanged.emit(0); self.update()

    def _rebuild_draft_preview(self) -> None:
        self._draft_samples = sample_trajectory_50fps(TrajectoryEntity(control_points=self.draft_points, duration=max(2.0, len(self.draft_points) * 1.5), interpolation_mode="linear"))[0] if len(self.draft_points) >= 2 else None
        self.draftPointsChanged.emit(len(self.draft_points)); self.update()

    def undo_draw_step(self) -> bool:
        if self.draw_mode == "draw_traj" and self.draft_points: self.draft_points.pop(); self._rebuild_draft_preview(); return True
        if self.draw_mode == "sketch" and self.sketch_strokes: self.sketch_strokes.pop(); self.update(); return True
        return False

    def reset_view(self) -> None:
        self.pan_offset = QPointF(0.0, 0.0)
        span = max(float(self.state.scene.stage_width or 12.0), float(self.state.scene.stage_height or 8.0), 4.0)
        self.ppm = max(14.0, min(85.0, min(max(240, self.width()), max(180, self.height())) / (span + 2.5)))
        self.update()

    def set_occupancy_grid(self, png_path: str, ox: float, oy: float, res: float) -> None:
        p = Path(png_path)
        img = (QImage.fromData(p.read_bytes()) if png_path and p.exists() else None)
        if img is not None and img.isNull(): img = QImage(str(p))
        self.set_occupancy_qimage(img if (img is not None and not img.isNull()) else None, ox, oy, res)

    def set_occupancy_qimage(self, img: Optional[QImage], ox: float, oy: float, res: float) -> None:
        self._grid_img = img; self._grid_meta = (ox, oy, max(0.005, res)); self._live_nav.live_cloud_xy = []; self.update()

    def translate_grid_origin(self, dx: float, dy: float) -> None:
        ox, oy, res = self._grid_meta
        self._grid_meta = (ox + float(dx), oy + float(dy), res); self.update()

    def viewport_center_world(self) -> Tuple[float, float]:
        return screen_to_world(self.width() * 0.5, self.height() * 0.5, self._origin_px(), self.ppm)

    @staticmethod
    def _map_key(m) -> Optional[tuple]:
        return (m.id, str(m.grid_png_path or ""), round(float(m.origin_x), 4), round(float(m.origin_y), 4), round(float(m.resolution), 5)) if m else None

    def _sync_active_map(self) -> None:
        m = self.state.active_map
        self._synced_map_key = self._map_key(m)
        self.set_occupancy_grid(m.grid_png_path, m.origin_x, m.origin_y, m.resolution) if (m and m.grid_png_path) else self.set_occupancy_qimage(None, 0.0, 0.0, 0.05)

    def _on_map_loaded(self, _payload) -> None:
        if self.suppress_active_map_sync: return
        self._synced_map_key = None; self._sync_active_map()
        if self.isVisible(): self.repaint()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self.suppress_active_map_sync and self._map_key(self.state.active_map) != self._synced_map_key: self._sync_active_map()

    def _origin_px(self) -> QPointF:
        return QPointF(self.width() * 0.5 + self.pan_offset.x(), self.height() * 0.5 + self.pan_offset.y())

    def _hit_robot_index(self, pos: QPointF, origin: QPointF) -> Optional[int]:
        hit_r = max(18.0, 0.45 * self.ppm)
        for idx, tr in enumerate(self.state.tracks):
            px, py, _ = self.state.evaluate_robot_pose(tr, self.state.playhead_s)
            sc = world_to_screen(px, py, origin, self.ppm)
            if math.hypot(sc.x() - pos.x(), sc.y() - pos.y()) <= hit_r:
                return idx
            if self.state.playhead_s > 1e-6:
                sc0 = world_to_screen(tr.init_x, tr.init_y, origin, self.ppm)
                if math.hypot(sc0.x() - pos.x(), sc0.y() - pos.y()) <= hit_r:
                    return idx
        return None

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        origin = self._origin_px()
        paint_grid_and_stage(p, self.width(), self.height(), origin, self.ppm, float(self.state.scene.stage_width or 12.0), float(self.state.scene.stage_height or 8.0))
        paint_occupancy_map(p, self._grid_img, *self._grid_meta, origin, self.ppm)
        paint_trajectories(p, self.state, origin, self.ppm, self.show_trajectories, self.highlighted_traj_id, self.highlighted_track_id)
        paint_sketches(p, origin, self.ppm, self.sketch_strokes, self._active_stroke)
        paint_robots_and_collisions(p, self.state, origin, self.ppm, get_settings().stage_defaults.safety_distance_m, highlight_track_id=self.highlighted_track_id, live_poses=self._live_robot_poses, live_only_mode=self.live_only_mode)
        paint_draft_trajectory(p, origin, self.ppm, self.draft_points, self._draft_samples, self._hover_world if self.draw_mode == "draw_traj" else None)
        paint_live_nav_overlay(p, self._live_nav, origin, self.ppm)
        if not self.live_only_mode:
            paint_empty_stage_hint(p, self.width(), self.height(), len(self.state.tracks))

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if e.key() == Qt.Key.Key_Escape and self.draw_mode != "view":
            self.set_draw_mode("view")
            self.exitDrawModeRequested.emit()
            return
        if (e.matches(QKeySequence.StandardKey.Undo) or (e.modifiers() & Qt.KeyboardModifier.ControlModifier and e.key() == Qt.Key.Key_Z)) and self.undo_draw_step():
            return
        super().keyPressEvent(e)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        self._last_mouse = pos
        origin = self._origin_px()
        wx, wy = screen_to_world(pos.x(), pos.y(), origin, self.ppm)
        if event.button() == Qt.MouseButton.RightButton and self.draw_mode == "draw_traj":
            if len(self.draft_points) >= 2:
                self.trajectoryFinishRequested.emit(copy.deepcopy(self.draft_points))
            else:
                self.clear_draft(); self.set_draw_mode("view"); self.exitDrawModeRequested.emit()
            return
        mods = event.modifiers()
        if self.map_calib_interactive and self.draw_mode == "view" and event.button() == Qt.MouseButton.LeftButton:
            if mods & Qt.KeyboardModifier.AltModifier:
                cx, cy = self.viewport_center_world()
                self._calib_drag, self._calib_last_w = "rotate", (wx, wy)
                self._live_nav.calib_drag, self._live_nav.calib_pivot = "rotate", (cx, cy)
                self.setCursor(Qt.CursorShape.ClosedHandCursor); self.update(); return
            if mods & Qt.KeyboardModifier.ControlModifier:
                self._calib_drag, self._calib_last_w = "translate", (wx, wy)
                self._live_nav.calib_drag, self._live_nav.calib_pivot = "translate", None
                self.setCursor(Qt.CursorShape.SizeAllCursor); self.update(); return
        if event.button() in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton) or (mods & Qt.KeyboardModifier.AltModifier):
            self._panning = True; return
        if self.draw_mode == "draw_traj":
            for idx, cp in enumerate(self.draft_points):
                sc = world_to_screen(cp.x, cp.y, origin, self.ppm)
                if math.hypot(sc.x() - pos.x(), sc.y() - pos.y()) <= 11.0:
                    self._drag_draft_idx = idx; return
            yaw = math.atan2(wy - self.draft_points[-1].y, wx - self.draft_points[-1].x) if self.draft_points else 0.0
            self.draft_points.append(ControlPoint2D(round(wx, 3), round(wy, 3), round(yaw, 4), self.state.live_poses.get_robot_leveled_z(default=None))); self._rebuild_draft_preview(); return
        if self.draw_mode in ("set_initialpose", "set_nav_goal"):
            self._live_nav.drag_kind = self.draw_mode; self._live_nav.drag_start = self._live_nav.drag_end = (round(wx, 3), round(wy, 3)); self.update(); return
        if self.draw_mode == "sketch":
            self._active_stroke = [(round(wx, 3), round(wy, 3))]; self.update(); return

        hit_idx = None if self.live_only_mode else self._hit_robot_index(pos, origin)
        if hit_idx is not None:
            tr = self.state.tracks[hit_idx]
            if self.state.playhead_s > 1e-6:
                self.state.playhead_s = 0.0; self.state.bus.publish(StudioEvent.PLAYHEAD_MOVED, 0.0)
            self.highlighted_track_id, self._drag_robot_idx, self._drag_robot_origin = tr.id, hit_idx, (tr.init_x, tr.init_y)
            snapped = math.hypot(tr.init_x - wx, tr.init_y - wy) > 0.5
            self._drag_robot_offset = (0.0, 0.0) if snapped else (tr.init_x - wx, tr.init_y - wy)
            self.setCursor(Qt.CursorShape.ClosedHandCursor); self.robotSelected.emit(tr.id or 0)
            self.state.notify(f"选中 [{tr.name}] 初始坐标 ({tr.init_x:.2f}, {tr.init_y:.2f}) — 拖动可调整", "info")
            self.update(); return
        if not self.live_only_mode and self.draw_mode == "view" and event.button() == Qt.MouseButton.LeftButton:
            if (hit_tid := hit_test_trajectory(pos, self.state, origin, self.ppm, self.show_trajectories)) is not None:
                self.highlighted_traj_id = hit_tid; self.trajectoryClicked.emit(hit_tid); self.update(); return
        self._pan_press_pos = pos if event.button() == Qt.MouseButton.LeftButton else None; self._panning = True

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position(); origin = self._origin_px()
        wx, wy = screen_to_world(pos.x(), pos.y(), origin, self.ppm)
        self._hover_world = (round(wx, 2), round(wy, 2)); self.hoverCoordChanged.emit(wx, wy)
        if self._calib_drag == "rotate" and self._calib_last_w is not None:
            cx, cy = self.viewport_center_world(); self._live_nav.calib_pivot = (cx, cy); lx, ly = self._calib_last_w
            if math.hypot(wx - cx, wy - cy) > 0.05 and math.hypot(lx - cx, ly - cy) > 0.05:
                d = math.degrees(math.atan2(wy - cy, wx - cx) - math.atan2(ly - cy, lx - cx))
                self.mapRotateDeltaRequested.emit(float(((d + 180.0) % 360.0) - 180.0), cx, cy)
            self._calib_last_w = (wx, wy); self.update(); return
        if self._calib_drag == "translate" and self._calib_last_w is not None:
            dx, dy = wx - self._calib_last_w[0], wy - self._calib_last_w[1]; self._calib_last_w = (wx, wy)
            self.mapTranslateDeltaRequested.emit(float(dx), float(dy)); return
        if self._panning and self._last_mouse is not None:
            self.pan_offset += pos - self._last_mouse; self._last_mouse = pos; self.update(); return
        if self._drag_draft_idx is not None:
            cp = self.draft_points[self._drag_draft_idx]
            cp.x, cp.y = round(wx, 3), round(wy, 3); cp.leveled_z = cp.leveled_z if cp.leveled_z is not None else self.state.live_poses.get_robot_leveled_z(default=None); self._rebuild_draft_preview(); return
        if self._live_nav.drag_start is not None:
            self._live_nav.drag_end = (round(wx, 3), round(wy, 3)); self.update(); return
        if self.draw_mode == "sketch" and (event.buttons() & Qt.MouseButton.LeftButton):
            if not self._active_stroke or math.hypot(wx - self._active_stroke[-1][0], wy - self._active_stroke[-1][1]) >= 0.06:
                self._active_stroke.append((round(wx, 3), round(wy, 3))); self.update()
            return
        if self._drag_robot_idx is not None and 0 <= self._drag_robot_idx < len(self.state.tracks):
            tr = self.state.tracks[self._drag_robot_idx]; ox, oy = self._drag_robot_offset
            tr.init_x, tr.init_y = self.state.clamp_robot_drag_xy(tr, wx + ox, wy + oy); self.update(); return
        if self.draw_mode == "draw_traj" and self.draft_points:
            self.update()
        elif self.draw_mode == "view":
            self.setCursor(Qt.CursorShape.OpenHandCursor if (not self.live_only_mode and self._hit_robot_index(pos, origin) is not None) else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        was_click = bool(self._pan_press_pos is not None and (event.position() - self._pan_press_pos).manhattanLength() < 4.0)
        self._panning = False; self._pan_press_pos = None; self._drag_draft_idx = None; self._calib_drag = ""; self._calib_last_w = None
        if was_click and not self.live_only_mode and self.draw_mode == "view" and self.highlighted_traj_id is not None:
            self.highlighted_traj_id = None; self.trajectoryClicked.emit(None)
        self._live_nav.calib_drag = ""; self._live_nav.calib_pivot = None
        if self._live_nav.drag_start is not None and self._live_nav.drag_end is not None:
            x0, y0 = self._live_nav.drag_start; x1, y1 = self._live_nav.drag_end
            drag_d = math.hypot(x1 - x0, y1 - y0)
            yaw = round(math.atan2(y1 - y0, x1 - x0), 4) if drag_d > 0.05 else 0.0
            kind = self._live_nav.drag_kind; self._live_nav.drag_start = self._live_nav.drag_end = None
            if kind == "set_initialpose":
                self.state.notify("请按住左键点选机器人位置，并向朝向方向拉出直线", "warn") if drag_d < 0.10 else self.initialPoseRequested.emit(x0, y0, yaw)
            elif kind == "set_nav_goal": self.navGoalRequested.emit(x0, y0, yaw)
        if self._active_stroke and len(self._active_stroke) >= 2: self.sketch_strokes.append(list(self._active_stroke))
        self._active_stroke.clear()
        if self._drag_robot_idx is not None and 0 <= self._drag_robot_idx < len(self.state.tracks):
            tr = self.state.tracks[self._drag_robot_idx]
            old_xy, new_xy = self._drag_robot_origin or (tr.init_x, tr.init_y), (tr.init_x, tr.init_y)
            if old_xy != new_xy and tr.id is not None:
                tid = tr.id
                def _apply(xy: Tuple[float, float]) -> None:
                    cur = next((t for t in self.state.tracks if t.id == tid), None)
                    if cur: cur.init_x, cur.init_y = xy; self.state.scene_repo.upsert_track(cur); self.state.reload_all(); self.state.bus.publish(StudioEvent.TRACKS_UPDATED, tid)
                self.state.undo_stack.push(CallableUndoCommand(f"调整 {tr.name} 初始站位", lambda: _apply(new_xy), lambda: _apply(old_xy)), execute_redo=True)
        self._drag_robot_idx = self._drag_robot_origin = None
        self.setCursor(Qt.CursorShape.CrossCursor if self.draw_mode != "view" else Qt.CursorShape.ArrowCursor); self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:
        pos = event.position()
        wx, wy = screen_to_world(pos.x(), pos.y(), self._origin_px(), self.ppm)
        self.ppm = max(8.0, min(180.0, self.ppm * (1.12 if event.angleDelta().y() > 0 else 0.89)))
        new_sx = self.width() * 0.5 + self.pan_offset.x() + wx * self.ppm
        new_sy = self.height() * 0.5 + self.pan_offset.y() - wy * self.ppm
        self.pan_offset += QPointF(pos.x() - new_sx, pos.y() - new_sy)
        self.update()
