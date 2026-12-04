# @file: src/ui/modals/trajectory_draw_canvas.py
# @brief: Interactive 2D spline & freehand sketch canvas inside TrajectoryEditorModal with per-waypoint heading arrows & handles.
# @exports: TrajectoryDrawCanvas

from __future__ import annotations

import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPen, QPolygonF, QWheelEvent
from PySide6.QtWidgets import QWidget

from src.core.event_bus import StudioEvent, Subscription
from src.domain.trajectory_entities import ControlPoint2D, TrajectoryEntity
from src.math.trajectory_sampler import sample_trajectory_50fps
from src.services.studio_state_service import StudioStateService
from src.ui.choreography.stage_painters import (
    paint_grid_and_stage, paint_occupancy_map, robot_marker_radius_px, screen_to_world, world_to_screen,
)
from src.ui.design_system.tokens import C_ACCENT, C_OK, C_WARN

_HEADING_LEN_M = 0.55


def _rdp_simplify(pts: List[Tuple[float, float]], eps: float = 0.22) -> List[Tuple[float, float]]:
    """Reduce freehand stroke samples into smooth sparse spline control points."""
    if len(pts) < 3:
        return pts
    ax, ay = pts[0]; bx, by = pts[-1]; dx, dy = bx - ax, by - ay
    denom = math.hypot(dx, dy); max_d, idx = -1.0, 0
    for i in range(1, len(pts) - 1):
        px, py = pts[i]
        d = math.hypot(px - ax, py - ay) if denom < 1e-6 else abs(dy * px - dx * py + bx * ay - by * ax) / denom
        if d > max_d:
            max_d, idx = d, i
    if max_d > eps:
        return _rdp_simplify(pts[: idx + 1], eps)[:-1] + _rdp_simplify(pts[idx:], eps)
    return [pts[0], pts[-1]]


class TrajectoryDrawCanvas(QWidget):
    """2D stage sketchpad supporting click-point placement, freehand brush, waypoint drag, and per-waypoint heading control."""

    pointsChanged = Signal()
    pointSelected = Signal(int)

    def __init__(self, state: StudioStateService, traj: TrajectoryEntity, parent=None) -> None:
        super().__init__(parent)
        self.state = state
        self.traj = traj
        self.tool_mode: str = "click"  # "click" | "brush" | "move"
        self.ppm: float = 42.0
        self.pan_offset = QPointF(0.0, 0.0)
        self.selected_idx: Optional[int] = len(traj.control_points) - 1 if traj.control_points else None
        self._drag_idx: Optional[int] = None
        self._drag_mode: str = ""  # "pos" | "yaw"
        self._pan_last: Optional[QPointF] = None
        self._stroke_pts: List[Tuple[float, float]] = []
        self._preview_pts = []
        self.live_robot_pose: Optional[Tuple[float, float, float]] = None
        self.live_robot_label: str = ""; self._only_target_id: Optional[str] = None
        self._live_robot_poses: Dict[str, Tuple[float, float, float]] = dict(state.live_poses.get_all_stage_poses())
        self._grid_img: Optional[QImage] = None
        self._sync_active_map()
        self._bus_subs: List[Subscription] = [
            state.bus.subscribe(StudioEvent.LIVE_POSE_UPDATED, lambda _p: self._sync_live_poses()),
            state.bus.subscribe(StudioEvent.MAP_LOADED, lambda _p: (self._sync_active_map(), self._sync_live_poses())),
        ]
        self.destroyed.connect(self.cleanup)
        self.setMinimumSize(420, 340); self.setMouseTracking(True); self.refresh_preview()

    def _sync_active_map(self) -> None:
        m = self.state.active_map
        if m and m.grid_png_path and Path(m.grid_png_path).exists():
            img = QImage.fromData(Path(m.grid_png_path).read_bytes())
            self._grid_img = img if not img.isNull() else QImage(m.grid_png_path)
            self._grid_meta = (m.origin_x, m.origin_y, max(0.005, m.resolution))
        else:
            self._grid_img, self._grid_meta = None, (0.0, 0.0, 0.05)

    def _sync_live_poses(self) -> None:
        self._live_robot_poses = dict(self.state.live_poses.get_all_stage_poses())
        self.update()

    def cleanup(self, _=None) -> None:
        for sub in self._bus_subs:
            self.state.bus.unsubscribe(sub.topic, sub.callback)
        self._bus_subs.clear()

    def set_tool(self, mode: str) -> None: self.tool_mode = mode

    def set_live_robot_pose(self, pose: Optional[Tuple[float, float, float]], label: str = "") -> None:
        self.live_robot_pose, self.live_robot_label = pose, label; self.update()

    def set_teleop_target_filter(self, target_id: Optional[str]) -> None:
        self._only_target_id = str(target_id or "").strip().upper() or None; self.update()

    def append_waypoint(self, x: float, y: float, yaw: float, leveled_z: Optional[float] = None) -> int:
        self.traj.control_points.append(ControlPoint2D(round(float(x), 3), round(float(y), 3), round(float(yaw), 4), None if leveled_z is None else round(float(leveled_z), 4)))
        idx = len(self.traj.control_points) - 1
        self.selected_idx, self.traj.end_yaw, self.traj.end_turn = idx, self.traj.control_points[idx].yaw, True
        self.refresh_preview(); self.pointsChanged.emit(); self.pointSelected.emit(idx)
        return idx

    def clear_points(self) -> None:
        self.traj.control_points.clear(); self.selected_idx = None
        self.refresh_preview(); self.pointsChanged.emit(); self.pointSelected.emit(-1)

    def undo_point(self) -> None:
        if self.traj.control_points:
            self.traj.control_points.pop()
            n = len(self.traj.control_points)
            self.selected_idx = (n - 1) if n > 0 else None
            self.refresh_preview()
            self.pointsChanged.emit()
            self.pointSelected.emit(self.selected_idx if self.selected_idx is not None else -1)

    def select_point(self, idx: int) -> None:
        n = len(self.traj.control_points)
        self.selected_idx = idx if 0 <= idx < n else None
        self.update()
        self.pointSelected.emit(self.selected_idx if self.selected_idx is not None else -1)

    def set_selected_yaw(self, yaw_rad: float) -> None:
        if self.selected_idx is None or not (0 <= self.selected_idx < len(self.traj.control_points)):
            return
        self.traj.control_points[self.selected_idx].yaw = round(float(yaw_rad), 4)
        if self.selected_idx == len(self.traj.control_points) - 1:
            self.traj.end_yaw = self.traj.control_points[-1].yaw
            self.traj.end_turn = True
        self.refresh_preview()
        self.pointsChanged.emit()

    def segment_yaw_for_selected(self) -> Optional[float]:
        pts = self.traj.control_points
        i = self.selected_idx
        if i is None or not (0 <= i < len(pts)) or len(pts) < 2:
            return None
        a, b = (pts[i - 1], pts[i]) if i > 0 else (pts[0], pts[1])
        return math.atan2(b.y - a.y, b.x - a.x)

    def refresh_preview(self) -> None:
        arr, _ = sample_trajectory_50fps(self.traj)
        self._preview_pts = arr
        self.update()

    def _origin_px(self) -> QPointF:
        return QPointF(self.width() * 0.5 + self.pan_offset.x(), self.height() * 0.5 + self.pan_offset.y())

    @staticmethod
    def _arrow_tip_world(cp: ControlPoint2D) -> Tuple[float, float]:
        return (cp.x + _HEADING_LEN_M * math.cos(cp.yaw), cp.y + _HEADING_LEN_M * math.sin(cp.yaw))

    def paintEvent(self, _e) -> None:
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        origin = self._origin_px()
        paint_grid_and_stage(
            p, self.width(), self.height(), origin, self.ppm,
            float(self.state.scene.stage_width or 12.0), float(self.state.scene.stage_height or 8.0),
        )
        ox, oy, res = self._grid_meta
        paint_occupancy_map(p, self._grid_img, ox, oy, res, origin, self.ppm)

        if len(self.traj.control_points) >= 2:
            p.setPen(QPen(QColor(C_ACCENT), 2.4))
            p.drawPolyline(QPolygonF([world_to_screen(cp.x, cp.y, origin, self.ppm) for cp in self.traj.control_points]))
        elif len(self._preview_pts) >= 2:
            p.setPen(QPen(QColor(C_ACCENT), 2.4))
            step = max(1, len(self._preview_pts) // 90)
            poly = QPolygonF([world_to_screen(float(r[1]), float(r[2]), origin, self.ppm) for r in self._preview_pts[::step]])
            poly.append(world_to_screen(float(self._preview_pts[-1, 1]), float(self._preview_pts[-1, 2]), origin, self.ppm))
            p.drawPolyline(poly)

        if len(self._stroke_pts) >= 2:
            p.setPen(QPen(QColor(C_WARN), 1.6, Qt.PenStyle.DashLine))
            p.drawPolyline(QPolygonF([world_to_screen(x, y, origin, self.ppm) for x, y in self._stroke_pts]))

        for idx, cp in enumerate(self.traj.control_points):
            sc = world_to_screen(cp.x, cp.y, origin, self.ppm)
            is_sel = idx == self.selected_idx
            col = QColor(C_OK if idx == 0 else (C_WARN if idx == len(self.traj.control_points) - 1 else "#60a5fa"))
            tip = world_to_screen(*self._arrow_tip_world(cp), origin, self.ppm)
            arrow_col = QColor("#fbbf24" if is_sel else col.name())
            p.setPen(QPen(arrow_col, 2.4 if is_sel else 1.8)); p.drawLine(sc, tip)
            dx, dy = tip.x() - sc.x(), tip.y() - sc.y(); ln = max(1.0, math.hypot(dx, dy)); ux, uy = dx / ln, dy / ln
            head = QPolygonF([tip, QPointF(tip.x() - 7.5 * ux - 3.8 * uy, tip.y() - 7.5 * uy + 3.8 * ux), QPointF(tip.x() - 7.5 * ux + 3.8 * uy, tip.y() - 7.5 * uy - 3.8 * ux)])
            p.setBrush(arrow_col); p.setPen(Qt.PenStyle.NoPen); p.drawPolygon(head)
            if is_sel:
                p.setBrush(Qt.BrushStyle.NoBrush); p.setPen(QPen(QColor("#fbbf24"), 2.0)); p.drawEllipse(sc, 10.0, 10.0)
                p.setBrush(QColor("#fbbf24")); p.setPen(QPen(QColor("#090b0f"), 1.2)); p.drawEllipse(tip, 4.5, 4.5)
            p.setBrush(col); p.setPen(QPen(QColor("#ffffff"), 1.4)); p.drawEllipse(sc, 6.2, 6.2)
            p.setPen(QColor("#eef0f4" if is_sel else "#cbd5e1"))
            p.drawText(int(sc.x() + 10), int(sc.y() - 5), f"P{idx + 1} ({math.degrees(cp.yaw):.0f}°)" if is_sel else f"P{idx + 1}")
        draw_robots: List[Tuple[Tuple[float, float, float], str]] = []
        active_tid = self.live_robot_label.replace("实机", "").strip().upper() if self.live_robot_label else ""
        if self._only_target_id:
            if self.live_robot_pose is not None:
                draw_robots.append((self.live_robot_pose, self.live_robot_label or f"实机 {self._only_target_id}"))
            elif (only_pose := self._live_robot_poses.get(self._only_target_id)) is not None:
                draw_robots.append((only_pose, f"{self._only_target_id}·实机"))
        else:
            for tid, lpose in self._live_robot_poses.items():
                if self.live_robot_pose is not None and (tid.upper() == active_tid or len(self._live_robot_poses) == 1):
                    continue
                draw_robots.append((lpose, f"{tid}·实机"))
            if self.live_robot_pose is not None:
                draw_robots.append((self.live_robot_pose, self.live_robot_label or "实机"))
        rad_px = robot_marker_radius_px(self.ppm)
        ring_r = rad_px + max(2.0, min(5.0, rad_px * 0.32))
        for (rx, ry, ryaw), lbl in draw_robots:
            rsc = world_to_screen(rx, ry, origin, self.ppm)
            rtip = world_to_screen(rx + _HEADING_LEN_M * 1.15 * math.cos(ryaw), ry + _HEADING_LEN_M * 1.15 * math.sin(ryaw), origin, self.ppm)
            p.setBrush(Qt.BrushStyle.NoBrush); p.setPen(QPen(QColor("#10b981"), 2.2)); p.drawEllipse(rsc, ring_r, ring_r); p.drawLine(rsc, rtip)
            p.setBrush(QColor("#10b981")); p.setPen(QPen(QColor("#ffffff"), max(1.0, min(1.5, rad_px * 0.16)))); p.drawEllipse(rsc, rad_px, rad_px)
            p.setPen(QColor("#34d399")); p.drawText(int(rsc.x() + ring_r + 3), int(rsc.y() + ring_r + 3), lbl)

    def mousePressEvent(self, e: QMouseEvent) -> None:
        pos = e.position()
        if e.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            self._pan_last = pos
            return
        origin = self._origin_px()
        wx, wy = screen_to_world(pos.x(), pos.y(), origin, self.ppm)
        pts = self.traj.control_points
        if self.selected_idx is not None and 0 <= self.selected_idx < len(pts):
            tip_sc = world_to_screen(*self._arrow_tip_world(pts[self.selected_idx]), origin, self.ppm)
            if math.hypot(tip_sc.x() - pos.x(), tip_sc.y() - pos.y()) <= 12.0:
                self._drag_idx, self._drag_mode = self.selected_idx, "yaw"
                return
        for idx, cp in enumerate(pts):
            sc = world_to_screen(cp.x, cp.y, origin, self.ppm)
            if math.hypot(sc.x() - pos.x(), sc.y() - pos.y()) <= 11.0:
                self.selected_idx, self._drag_idx, self._drag_mode = idx, idx, "pos"
                self.pointSelected.emit(idx)
                self.update()
                return
        if self.tool_mode == "brush":
            self._stroke_pts = [(round(wx, 3), round(wy, 3))]
        elif self.tool_mode == "click":
            yaw = 0.0
            if pts:
                prev = pts[-1]
                yaw = math.atan2(wy - prev.y, wx - prev.x)
                if len(pts) == 1 and abs(prev.yaw) < 1e-4:
                    prev.yaw = round(yaw, 4)
            pts.append(ControlPoint2D(round(wx, 3), round(wy, 3), round(yaw, 4), self.state.live_poses.get_robot_leveled_z(default=None)))
            self.selected_idx = len(pts) - 1
            self.refresh_preview()
            self.pointsChanged.emit()
            self.pointSelected.emit(self.selected_idx)

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        pos = e.position()
        if self._pan_last is not None:
            self.pan_offset += pos - self._pan_last
            self._pan_last = pos
            self.update()
            return
        wx, wy = screen_to_world(pos.x(), pos.y(), self._origin_px(), self.ppm)
        if self._drag_idx is not None and 0 <= self._drag_idx < len(self.traj.control_points):
            cp = self.traj.control_points[self._drag_idx]
            if self._drag_mode == "yaw":
                cp.yaw = round(math.atan2(wy - cp.y, wx - cp.x), 4)
                if self._drag_idx == len(self.traj.control_points) - 1:
                    self.traj.end_yaw, self.traj.end_turn = cp.yaw, True
                self.refresh_preview(); self.pointsChanged.emit(); self.pointSelected.emit(self._drag_idx)
            else:
                cp.x, cp.y = round(wx, 3), round(wy, 3)
                if cp.leveled_z is None: cp.leveled_z = self.state.live_poses.get_robot_leveled_z(default=None)
                self.refresh_preview(); self.pointsChanged.emit()
        elif self.tool_mode == "brush" and (e.buttons() & Qt.MouseButton.LeftButton):
            self._stroke_pts.append((round(wx, 3), round(wy, 3)))
            self.update()

    def mouseReleaseEvent(self, _e: QMouseEvent) -> None:
        self._drag_idx, self._drag_mode, self._pan_last = None, "", None
        if self.tool_mode == "brush" and len(self._stroke_pts) >= 2:
            simp = _rdp_simplify(self._stroke_pts, eps=0.25)
            self._stroke_pts.clear()
            new_cps: List[ControlPoint2D] = []
            for i, (x, y) in enumerate(simp):
                nx, ny = simp[i + 1] if i + 1 < len(simp) else simp[i]
                px, py = simp[i - 1] if i > 0 else simp[i]
                yaw = math.atan2(ny - y, nx - x) if i + 1 < len(simp) else (math.atan2(y - py, x - px) if i > 0 else 0.0)
                new_cps.append(ControlPoint2D(x, y, round(yaw, 4), self.state.live_poses.get_robot_leveled_z(default=None)))
            self.traj.control_points = new_cps
            self.selected_idx = len(new_cps) - 1 if new_cps else None
            self.refresh_preview()
            self.pointsChanged.emit()
            self.pointSelected.emit(self.selected_idx if self.selected_idx is not None else -1)

    def wheelEvent(self, e: QWheelEvent) -> None:
        factor = 1.12 if e.angleDelta().y() > 0 else 0.89
        self.ppm = max(10.0, min(160.0, self.ppm * factor))
        self.update()
