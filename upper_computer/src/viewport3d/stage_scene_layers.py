# @file: src/viewport3d/stage_scene_layers.py
# @brief: Static environment layers for StageViewport3D: calibrated PCD loading, spline trajectories, live/choreo robot collection, and nav overlay.
# @exports: load_calibrated_map_cloud, draw_trajectories, draw_trajectory_3d_labels, draw_live_nav_3d, collect_viewport_robots

from __future__ import annotations

import math
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple
import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPainter, QPen

from src.core.settings import get_settings
from src.domain.track_entities import pick_track_color
from src.math.map_stage_transform import resolve_active_map_transform
from src.viewport3d.robot_render_style import draw_ground_positioning_ring, project_to_screen


def load_calibrated_map_cloud(active_map) -> Tuple[Optional[np.ndarray], Optional[np.ndarray]]:
    """Load leveled & calibrated PCD points_xyz and colors_rgb from an active map entity."""
    if active_map is None or not active_map.file_path:
        return None, None
    p = Path(active_map.file_path)
    if not p.exists():
        return None, None
    from src.persistence.pcd_parser import load_pcd
    cloud = load_pcd(p, max_points=60000)
    tf = resolve_active_map_transform(active_map)
    pts = tf.transform_leveled_points_2d(tf.level_tf.transform_points(cloud.points_xyz))
    return pts, cloud.colors_rgb


def _draw_marker_disc_3d(gl, x: float, y: float, z: float, rad: float, rgb: Tuple[float, float, float], alpha: float) -> None:
    gl.glColor4f(rgb[0], rgb[1], rgb[2], alpha)
    gl.glBegin(gl.GL_TRIANGLE_FAN)
    gl.glVertex3f(x, y, z)
    for i in range(17):
        a = 2.0 * math.pi * i / 16.0
        gl.glVertex3f(x + rad * math.cos(a), y + rad * math.sin(a), z)
    gl.glEnd()


def _draw_chevrons_3d(gl, wpts: Sequence[Tuple[float, float]], z: float, size: float, rgb: Tuple[float, float, float], alpha: float) -> None:
    seg_lens = [math.hypot(wpts[i + 1][0] - wpts[i][0], wpts[i + 1][1] - wpts[i][1]) for i in range(len(wpts) - 1)]
    total = sum(seg_lens)
    if total < 0.25:
        return
    step = max(0.85, min(2.2, total / max(1, int(total / 1.4))))
    next_m, acc = step * 0.5, 0.0
    gl.glColor4f(rgb[0], rgb[1], rgb[2], min(1.0, alpha + 0.08))
    gl.glBegin(gl.GL_TRIANGLES)
    for i, sl in enumerate(seg_lens):
        if sl <= 1e-4:
            continue
        ux, uy = (wpts[i + 1][0] - wpts[i][0]) / sl, (wpts[i + 1][1] - wpts[i][1]) / sl
        nx, ny = -uy, ux
        while next_m <= acc + sl and next_m < total - 0.18:
            d = next_m - acc
            cx, cy = wpts[i][0] + ux * d, wpts[i][1] + uy * d
            gl.glVertex3f(cx + ux * size, cy + uy * size, z)
            gl.glVertex3f(cx - ux * size * 0.8 + nx * size * 0.72, cy - uy * size * 0.8 + ny * size * 0.72, z)
            gl.glVertex3f(cx - ux * size * 0.8 - nx * size * 0.72, cy - uy * size * 0.8 - ny * size * 0.72, z)
            next_m += step
        acc += sl
    gl.glEnd()


def draw_trajectories(
    gl, state, hex_to_rgb: Callable[[str], Tuple[float, float, float]],
    highlighted_traj_id: Optional[int] = None, label_store: Optional[List[Tuple]] = None, dpr: float = 1.0,
) -> None:
    """Render visible trajectories on z=0.025..0.04m with direction chevrons, S/E markers, and highlight dimming."""
    from src.ui.choreography.stage_traj_painter import build_trajectory_visual_meta
    meta_map = build_trajectory_visual_meta(state)
    if not meta_map:
        return
    has_hi = highlighted_traj_id is not None and highlighted_traj_id in meta_map
    ordered = sorted(meta_map.values(), key=lambda m: (1 if m["traj_id"] == highlighted_traj_id else 0, m["traj_id"]))
    gl.glDisable(gl.GL_LIGHTING)
    gl.glEnable(gl.GL_BLEND)
    gl.glBlendFunc(gl.GL_SRC_ALPHA, gl.GL_ONE_MINUS_SRC_ALPHA)
    for meta in ordered:
        tid = meta["traj_id"]
        is_hi = has_hi and tid == highlighted_traj_id
        dimmed = has_hi and not is_hi
        alpha = 0.30 if dimmed else (1.0 if is_hi else 0.90)
        r, g, b = hex_to_rgb(meta["color_hex"])
        if is_hi:
            r, g, b = min(1.0, r + 0.16), min(1.0, g + 0.16), min(1.0, b + 0.16)
        z = 0.036 if is_hi else 0.025
        wpts = meta["world_pts"]
        if meta.get("is_single_point"):
            px, py = wpts[0]
            yaw = float(meta.get("yaw", 0.0))
            if is_hi:
                _draw_marker_disc_3d(gl, px, py, z + 0.002, 0.34, (r, g, b), 0.30)
            gl.glColor4f(r, g, b, alpha)
            gl.glLineWidth(3.2 if is_hi else 2.0)
            ring_r = 0.24 if is_hi else 0.17
            gl.glBegin(gl.GL_LINE_LOOP)
            for i in range(24):
                a = 2.0 * math.pi * i / 24.0
                gl.glVertex3f(px + ring_r * math.cos(a), py + ring_r * math.sin(a), z + 0.004)
            gl.glEnd()
            _draw_marker_disc_3d(gl, px, py, z + 0.006, 0.14 if is_hi else 0.10, (r, g, b), alpha)
            hlen = 0.36 if is_hi else 0.24
            gl.glColor4f(r, g, b, alpha)
            gl.glLineWidth(3.0 if is_hi else 2.0)
            gl.glBegin(gl.GL_LINES)
            gl.glVertex3f(px, py, z + 0.008)
            gl.glVertex3f(px + hlen * math.cos(yaw), py + hlen * math.sin(yaw), z + 0.008)
            gl.glEnd()
        else:
            gl.glLineWidth(4.5 if is_hi else 2.4)
            gl.glColor4f(r, g, b, alpha)
            gl.glBegin(gl.GL_LINE_STRIP)
            for wx, wy in wpts:
                gl.glVertex3f(wx, wy, z)
            gl.glEnd()
            _draw_chevrons_3d(gl, wpts, z + 0.004, 0.14 if is_hi else 0.10, (r, g, b), alpha)
            _draw_marker_disc_3d(gl, wpts[0][0], wpts[0][1], z + 0.006, 0.13 if is_hi else 0.095, (0.06, 0.72, 0.51), alpha)
            _draw_marker_disc_3d(gl, wpts[-1][0], wpts[-1][1], z + 0.006, 0.13 if is_hi else 0.095, (0.94, 0.63, 0.16), alpha)
        if is_hi and label_store is not None:
            mx, my = meta["mid"]
            lz = 0.14 if meta.get("is_single_point") else 0.08
            scr = project_to_screen(mx, my, lz, dpr=dpr)
            if scr is not None:
                label_store.append((meta["label"], scr[0], scr[1], (r, g, b), is_hi, dimmed))
    gl.glDisable(gl.GL_BLEND)


def draw_trajectory_3d_labels(painter: QPainter, labels: Sequence[Tuple]) -> None:
    """Render trajectory pill labels onto the already-active QPainter after GL pass."""
    if not labels or not painter.isActive():
        return
    painter.save()
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = QFont("Microsoft YaHei UI", 8, QFont.Weight.Bold)
        painter.setFont(font)
        fm = QFontMetricsF(font)
        for text, sx, sy, rgb, is_hi, dimmed in labels:
            painter.setOpacity(0.35 if dimmed else 1.0)
            tw = fm.horizontalAdvance(text)
            bw, bh = tw + 18.0, 18.0
            rect = QRectF(float(sx) - bw * 0.5, float(sy) - bh * 0.5, bw, bh)
            accent = QColor(int(min(255, rgb[0] * 255)), int(min(255, rgb[1] * 255)), int(min(255, rgb[2] * 255)))
            painter.setPen(QPen(accent.lighter(125) if is_hi else accent, 1.8 if is_hi else 1.2))
            painter.setBrush(QBrush(QColor(11, 15, 24, 224)))
            painter.drawRoundedRect(rect, 9.0, 9.0)
            painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(QBrush(accent))
            painter.drawEllipse(QRectF(rect.left() + 5.5, rect.center().y() - 3.0, 6.0, 6.0))
            painter.setPen(QColor(242, 246, 252))
            painter.drawText(QRectF(rect.left() + 13.0, rect.top(), bw - 15.0, bh), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
    finally:
        painter.restore()


def draw_live_nav_3d(gl, live_pose: Optional[Tuple[float, float, float]], live_path: Sequence[Tuple[float, float]]) -> None:
    """Render live single-robot ROS global path and emerald navigation halo ring."""
    if live_path and len(live_path) >= 2:
        gl.glDisable(gl.GL_LIGHTING)
        gl.glColor3f(0.13, 0.83, 0.93)
        gl.glLineWidth(2.4)
        gl.glBegin(gl.GL_LINE_STRIP)
        for px, py in live_path:
            gl.glVertex3f(px, py, 0.04)
        gl.glEnd()
    if live_pose is not None:
        draw_ground_positioning_ring(gl, live_pose[0], live_pose[1], live_pose[2], 0.42, (0.06, 0.72, 0.51), False)


def collect_viewport_robots(
    state,
    motion_ctrl,
    kinematics,
    hex_to_rgb: Callable[[str], Tuple[float, float, float]],
    now_mono: float,
    colliding_names: Set[str],
    live_only_mode: bool,
):
    """Build FK render entries for either live-only real operation or choreography timeline playback."""
    t = state.playhead_s
    by_tid: Dict[str, object] = {tr.target_id.upper(): tr for tr in state.tracks}
    solved = []
    live_items = sorted(motion_ctrl.live_poses.items())
    d_safe = max(0.3, float(get_settings().stage_defaults.safety_distance_m))
    prox_bad: Set[str] = {
        name
        for i, (t1, (x1, y1, _)) in enumerate(live_items)
        for t2, (x2, y2, _) in live_items[i + 1:]
        if math.hypot(x1 - x2, y1 - y2) < d_safe - 1e-6
        for name in (t1, t2)
    }
    if live_only_mode:
        for idx, (tid, live_p) in enumerate(live_items):
            tr = by_tid.get(tid)
            live_st = motion_ctrl.live_states.get(tid, {})
            rz, joints, rquat, tag = motion_ctrl.resolve_live_motion(tid, now_mono)
            col_hex = getattr(tr, "color_hex", pick_track_color(idx + 1)) if tr else pick_track_color(idx + 1)
            is_fault = bool(live_st.get("fault")) or (tid in prox_bad)
            solved.append((tid, live_p[0], live_p[1], live_p[2], hex_to_rgb(col_hex), is_fault, tag, kinematics.solve_fk(live_p[0], live_p[1], live_p[2], rz, joints, rquat)))
        return solved
    sim_preview = t > 0.01
    for track in state.tracks:
        tid = track.target_id.upper()
        live_p = None if sim_preview else motion_ctrl.live_poses.get(tid)
        live_st = motion_ctrl.live_states.get(tid, {})
        if live_p is not None:
            x, y, yaw = live_p
            rz, joints, rquat, tag = motion_ctrl.resolve_live_motion(tid, now_mono)
            tag = f"{tag}·实机" if tag else "实机"
            is_fault = bool(live_st.get("fault")) or (tid in prox_bad)
        else:
            x, y, yaw = state.evaluate_robot_pose(track, t)
            rz, joints, rquat, tag = motion_ctrl.resolve_timeline_motion(state, track, t)
            is_fault = track.name in colliding_names
        solved.append((track.target_id, x, y, yaw, hex_to_rgb(track.color_hex), is_fault, tag, kinematics.solve_fk(x, y, yaw, rz, joints, rquat)))
    if not sim_preview:
        seen = {tr.target_id.upper() for tr in state.tracks}
        for idx, (tid, live_p) in enumerate(live_items):
            if tid in seen:
                continue
            live_st = motion_ctrl.live_states.get(tid, {})
            rz, joints, rquat, tag = motion_ctrl.resolve_live_motion(tid, now_mono)
            solved.append((tid, live_p[0], live_p[1], live_p[2], hex_to_rgb(pick_track_color(idx + 1)), bool(live_st.get("fault")) or (tid in prox_bad), tag or "实机", kinematics.solve_fk(live_p[0], live_p[1], live_p[2], rz, joints, rquat)))
    return solved
