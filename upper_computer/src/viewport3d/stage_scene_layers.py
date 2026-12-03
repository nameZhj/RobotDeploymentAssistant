# @file: src/viewport3d/stage_scene_layers.py
# @brief: Static environment layers for StageViewport3D: calibrated PCD loading, spline trajectories, live/choreo robot collection, and nav overlay.
# @exports: load_calibrated_map_cloud, draw_trajectories, draw_live_nav_3d, collect_viewport_robots

from __future__ import annotations

import math
from pathlib import Path
from typing import Callable, Dict, Optional, Sequence, Set, Tuple
import numpy as np

from src.core.settings import get_settings
from src.domain.track_entities import pick_track_color
from src.math.map_stage_transform import resolve_active_map_transform
from src.viewport3d.robot_render_style import draw_ground_positioning_ring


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


def draw_trajectories(gl, state, hex_to_rgb: Callable[[str], Tuple[float, float, float]]) -> None:
    """Render visible 2D spline trajectories onto stage ground plane z=0.02m."""
    gl.glDisable(gl.GL_LIGHTING)
    gl.glLineWidth(2.2)
    for tid, pts in state.sampled_trajs.items():
        if len(pts) < 2:
            continue
        traj = state.trajectories.get(tid)
        if traj is not None and not traj.visible_on_map:
            continue
        track_match = next(
            (t for t in state.tracks if any(b.track_id == t.id and b.block_type == "trajectory" and b.ref_id == tid for b in state.blocks)),
            None,
        )
        gl.glColor3f(*hex_to_rgb(track_match.color_hex if track_match else "#60A5FA"))
        gl.glBegin(gl.GL_LINE_STRIP)
        if traj and len(traj.control_points) >= 2:
            for cp in traj.control_points:
                gl.glVertex3f(float(cp.x), float(cp.y), 0.02)
        else:
            for row in pts[::max(1, len(pts) // 80)]:
                gl.glVertex3f(float(row[1]), float(row[2]), 0.02)
            gl.glVertex3f(float(pts[-1, 1]), float(pts[-1, 2]), 0.02)
        gl.glEnd()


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
