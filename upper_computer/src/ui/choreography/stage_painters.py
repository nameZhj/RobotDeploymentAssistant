# @file: src/ui/choreography/stage_painters.py
# @brief: Modular QPainter render helpers for 2D stage grid, occupancy PNGs, splines, draft drawing, sketches, and robots.
# @exports: G1_ROBOT_WIDTH_M, G1_ROBOT_RADIUS_M, robot_marker_radius_px, world_to_screen, screen_to_world, paint_grid_and_stage, paint_occupancy_map, paint_trajectories, paint_robots_and_collisions, paint_draft_trajectory, paint_sketches, paint_empty_stage_hint

from __future__ import annotations

import math
from typing import Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPolygonF

from src.domain.track_entities import pick_track_color
from src.domain.trajectory_entities import ControlPoint2D
from src.services.studio_state_service import StudioStateService
from src.ui.design_system.tokens import C_ACCENT, C_CANVAS, C_DANGER, C_OK, C_TEXT_2, C_TEXT_3, C_WARN

G1_ROBOT_WIDTH_M: float = 0.45  # Unitree G1 official width: 450 mm (1320 x 450 x 200 mm)
G1_ROBOT_RADIUS_M: float = G1_ROBOT_WIDTH_M * 0.5


def robot_marker_radius_px(ppm: float) -> float:
    """Return pixel radius corresponding to Unitree G1's 0.45 m real width at current map scale."""
    return max(1.5, G1_ROBOT_RADIUS_M * max(0.0, float(ppm)))


def world_to_screen(wx: float, wy: float, origin_px: QPointF, ppm: float) -> QPointF:
    """Transform Z-up metric world (x, y) to Qt Y-down pixel coordinates."""
    return QPointF(origin_px.x() + wx * ppm, origin_px.y() - wy * ppm)


def screen_to_world(sx: float, sy: float, origin_px: QPointF, ppm: float) -> tuple[float, float]:
    """Transform Qt pixel coordinates back to metric stage (x, y)."""
    safe_ppm = max(4.0, ppm)
    return ((sx - origin_px.x()) / safe_ppm, (origin_px.y() - sy) / safe_ppm)


def paint_grid_and_stage(
    p: QPainter, w: int, h: int, origin: QPointF, ppm: float, stage_len: float, stage_wid: float
) -> None:
    p.fillRect(0, 0, w, h, QColor(C_CANVAS))
    # Metric grid lines
    min_wx, max_wy = screen_to_world(0, 0, origin, ppm)
    max_wx, min_wy = screen_to_world(w, h, origin, ppm)
    step = 1.0 if ppm >= 22 else (2.0 if ppm >= 10 else 5.0)

    minor_pen = QPen(QColor("#14171d"), 1.0)
    major_pen = QPen(QColor("#1d232c"), 1.2)
    ix0, ix1 = int(math.floor(min_wx / step)), int(math.ceil(max_wx / step))
    iy0, iy1 = int(math.floor(min_wy / step)), int(math.ceil(max_wy / step))

    for ix in range(ix0, ix1 + 1):
        wx = ix * step
        pt = world_to_screen(wx, 0.0, origin, ppm)
        p.setPen(major_pen if ix % 5 == 0 else minor_pen)
        p.drawLine(int(pt.x()), 0, int(pt.x()), h)
    for iy in range(iy0, iy1 + 1):
        wy = iy * step
        pt = world_to_screen(0.0, wy, origin, ppm)
        p.setPen(major_pen if iy % 5 == 0 else minor_pen)
        p.drawLine(0, int(pt.y()), w, int(pt.y()))

    # Origin axes
    p.setPen(QPen(QColor("#ef4444"), 1.4))
    p.drawLine(int(origin.x()), int(origin.y()), int(origin.x() + 0.8 * ppm), int(origin.y()))
    p.setPen(QPen(QColor("#22c55e"), 1.4))
    p.drawLine(int(origin.x()), int(origin.y()), int(origin.x()), int(origin.y() - 0.8 * ppm))

    # Stage boundary rectangle
    tl = world_to_screen(-stage_len * 0.5, stage_wid * 0.5, origin, ppm)
    br = world_to_screen(stage_len * 0.5, -stage_wid * 0.5, origin, ppm)
    p.setPen(QPen(QColor(C_ACCENT), 1.6, Qt.PenStyle.DashLine))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRect(QRectF(tl, br))


def paint_occupancy_map(
    p: QPainter,
    grid_img: Optional[QImage],
    ox: float,
    oy: float,
    res: float,
    origin: QPointF,
    ppm: float,
) -> None:
    if grid_img is None or grid_img.isNull():
        return
    wm = grid_img.width() * res
    hm = grid_img.height() * res
    tl = world_to_screen(ox, oy + hm, origin, ppm)
    br = world_to_screen(ox + wm, oy, origin, ppm)
    p.setOpacity(0.92)
    p.drawImage(QRectF(tl, br), grid_img)
    p.setOpacity(1.0)


def paint_trajectories(p: QPainter, state: StudioStateService, origin: QPointF, ppm: float, show_all: bool) -> None:
    if not show_all:
        return
    track_colors: Dict[int, str] = {}
    for blk in state.blocks:
        if blk.block_type == "trajectory":
            tr = next((t for t in state.tracks if t.id == blk.track_id), None)
            if tr:
                track_colors[blk.ref_id] = tr.color_hex

    for tid, pts in state.sampled_trajs.items():
        if len(pts) < 2:
            continue
        traj = state.trajectories.get(tid)
        if traj is not None and not traj.visible_on_map:
            continue
        col = QColor(track_colors.get(tid, "") or "#60a5fa")
        p.setPen(QPen(col, 2.0))
        if traj and len(traj.control_points) >= 2:
            poly = QPolygonF([world_to_screen(cp.x, cp.y, origin, ppm) for cp in traj.control_points])
        else:
            step = max(1, len(pts) // 80)
            poly = QPolygonF([world_to_screen(float(r[1]), float(r[2]), origin, ppm) for r in pts[::step]])
            poly.append(world_to_screen(float(pts[-1, 1]), float(pts[-1, 2]), origin, ppm))
        p.drawPolyline(poly)


def _draw_robot_marker(
    p: QPainter, origin: QPointF, ppm: float, safety_dist: float,
    x: float, y: float, yaw: float, color_hex: str, label: str, *,
    is_err: bool = False, is_sel: bool = False, is_live_overlay: bool = False, dimmed: bool = False,
) -> None:
    sc = world_to_screen(x, y, origin, ppm)
    rad_px = robot_marker_radius_px(ppm)
    safety_px = max(rad_px + 1.5, (safety_dist * 0.5) * ppm)
    ring_gap = max(2.0, min(5.0, rad_px * 0.32))
    p.save()
    if dimmed:
        p.setOpacity(0.45)

    halo_col = QColor(C_DANGER if is_err else color_hex)
    halo_col.setAlpha(45 if is_err else 22)
    p.setBrush(halo_col)
    p.setPen(QPen(QColor(C_DANGER if is_err else "#303640"), 1.0, Qt.PenStyle.DotLine))
    p.drawEllipse(sc, safety_px, safety_px)

    if is_sel:
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#fbbf24"), 2.2))
        p.drawEllipse(sc, rad_px + ring_gap + 1.5, rad_px + ring_gap + 1.5)
    if is_live_overlay:
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#10b981"), 2.2))
        p.drawEllipse(sc, rad_px + ring_gap, rad_px + ring_gap)

    p.setBrush(QColor(C_DANGER if is_err else color_hex))
    p.setPen(QPen(QColor("#ffffff"), max(1.0, min(1.6, rad_px * 0.16))))
    p.drawEllipse(sc, rad_px, rad_px)
    head_len = rad_px + max(3.0, 0.18 * ppm)
    hx = sc.x() + head_len * math.cos(yaw)
    hy = sc.y() - head_len * math.sin(yaw)
    p.drawLine(sc, QPointF(hx, hy))

    p.setPen(QColor("#6ee7b7" if is_live_overlay else "#eef0f4"))
    p.drawText(QRectF(sc.x() - 28, sc.y() + rad_px + 2, 56, 15), Qt.AlignmentFlag.AlignCenter, label)
    p.restore()


def paint_robots_and_collisions(
    p: QPainter,
    state: StudioStateService,
    origin: QPointF,
    ppm: float,
    safety_dist: float,
    highlight_track_id: Optional[int] = None,
    live_poses: Optional[Dict[str, Tuple[float, float, float]]] = None,
    live_only_mode: bool = False,
) -> None:
    t = state.playhead_s
    active_colls = [] if live_only_mode else [c for c in state.collisions if c.start_time <= t <= c.end_time]
    colliding: Set[str] = {c.track_a for c in active_colls} | {c.track_b for c in active_colls}

    font = QFont("Microsoft YaHei UI", 9)
    font.setBold(True)
    p.setFont(font)

    by_tid = {tr.target_id.upper(): tr for tr in state.tracks}
    live_map = {str(k).upper(): v for k, v in (live_poses or {}).items()}
    poses: Dict[str, tuple[float, float, float]] = {}

    live_items = sorted(live_map.items())
    prox_bad: Set[str] = {
        name for i, (t1, (x1, y1, _)) in enumerate(live_items) for t2, (x2, y2, _) in live_items[i + 1:]
        if math.hypot(x1 - x2, y1 - y2) < safety_dist - 1e-6 for name in (t1, t2)
    }
    if live_only_mode:
        p.setPen(QPen(QColor(C_DANGER), 2.0, Qt.PenStyle.DashLine))
        for i, (_t1, (x1, y1, _)) in enumerate(live_items):
            for _t2, (x2, y2, _) in live_items[i + 1:]:
                if math.hypot(x1 - x2, y1 - y2) < safety_dist - 1e-6:
                    p.drawLine(world_to_screen(float(x1), float(y1), origin, ppm), world_to_screen(float(x2), float(y2), origin, ppm))
        for idx, (tid, (lx, ly, lyaw)) in enumerate(live_items):
            tr = by_tid.get(tid)
            col_hex = tr.color_hex if tr else pick_track_color(idx + 1)
            rec = state.live_poses.get_record(tid)
            _draw_robot_marker(p, origin, ppm, safety_dist, float(lx), float(ly), float(lyaw), col_hex, tid, is_err=((tid in prox_bad) or bool(rec and rec.fault)))
    else:
        for track in state.tracks:
            x, y, yaw = state.evaluate_robot_pose(track, t); poses[track.name] = (x, y, yaw)
            _draw_robot_marker(p, origin, ppm, safety_dist, x, y, yaw, track.color_hex, track.target_id, is_err=(track.name in colliding), is_sel=(highlight_track_id is not None and track.id == highlight_track_id), dimmed=bool(live_map))
        for idx, (tid, (lx, ly, lyaw)) in enumerate(live_items):
            tr, rec = by_tid.get(tid), state.live_poses.get_record(tid)
            col_hex = tr.color_hex if tr else pick_track_color(idx + 1)
            _draw_robot_marker(p, origin, ppm, safety_dist, float(lx), float(ly), float(lyaw), col_hex, f"{tid}·实机", is_err=((tid in prox_bad) or bool(rec and rec.fault)), is_live_overlay=True)

    p.setPen(QPen(QColor(C_DANGER), 2.0, Qt.PenStyle.DashLine))
    for c in active_colls:
        pa, pb = poses.get(c.track_a), poses.get(c.track_b)
        if pa and pb:
            p.drawLine(world_to_screen(pa[0], pa[1], origin, ppm), world_to_screen(pb[0], pb[1], origin, ppm))

    p.setPen(QColor(C_TEXT_3))
    if live_only_mode:
        if live_map:
            p.drawText(12, 22, f"实机实时位置 | {len(live_map)} 台在线")
    else:
        from src.services.task_chain_normalizer import active_chain_node_label
        p.drawText(12, 22, f"{active_chain_node_label(state.blocks, t)} | {len(state.tracks)} 轨 · {len(live_map)} 实机")


def paint_sketches(
    p: QPainter,
    origin: QPointF,
    ppm: float,
    strokes: List[List[Tuple[float, float]]],
    active_stroke: List[Tuple[float, float]],
) -> None:
    """Render freehand reference sketch strokes on 2D stage."""
    pen = QPen(QColor("#a78bfa"), 2.0, Qt.PenStyle.DashDotLine)
    p.setPen(pen)
    for stroke in list(strokes) + ([active_stroke] if len(active_stroke) >= 2 else []):
        if len(stroke) < 2:
            continue
        poly = QPolygonF([world_to_screen(x, y, origin, ppm) for x, y in stroke])
        p.drawPolyline(poly)


def paint_draft_trajectory(
    p: QPainter,
    origin: QPointF,
    ppm: float,
    control_points: List[ControlPoint2D],
    sampled_pts: object,
    hover_world: Optional[Tuple[float, float]] = None,
) -> None:
    """Render active inline trajectory drawing spline, rubber-band leg, and numbered waypoints."""
    if len(control_points) >= 2:
        p.setPen(QPen(QColor("#f43f5e"), 2.6))
        p.drawPolyline(QPolygonF([world_to_screen(cp.x, cp.y, origin, ppm) for cp in control_points]))
    elif sampled_pts is not None and len(sampled_pts) >= 2:
        p.setPen(QPen(QColor("#f43f5e"), 2.6))
        step = max(1, len(sampled_pts) // 100)
        poly = QPolygonF([world_to_screen(float(r[1]), float(r[2]), origin, ppm) for r in sampled_pts[::step]])
        poly.append(world_to_screen(float(sampled_pts[-1, 1]), float(sampled_pts[-1, 2]), origin, ppm))
        p.drawPolyline(poly)

    if control_points and hover_world is not None:
        last = control_points[-1]
        p.setPen(QPen(QColor(C_WARN), 1.4, Qt.PenStyle.DashLine))
        p.drawLine(world_to_screen(last.x, last.y, origin, ppm), world_to_screen(hover_world[0], hover_world[1], origin, ppm))

    font = QFont("Consolas", 8, QFont.Weight.Bold)
    p.setFont(font)
    for idx, cp in enumerate(control_points):
        sc = world_to_screen(cp.x, cp.y, origin, ppm)
        fill = QColor(C_OK if idx == 0 else C_WARN)
        p.setBrush(fill)
        p.setPen(QPen(QColor("#111317"), 1.6))
        p.drawEllipse(sc, 7.5, 7.5)
        p.setPen(QColor("#090b0f"))
        p.drawText(QRectF(sc.x() - 7, sc.y() - 7, 14, 14), Qt.AlignmentFlag.AlignCenter, str(idx + 1))


def paint_empty_stage_hint(p: QPainter, w: int, h: int, track_count: int) -> None:
    if track_count > 0:
        return
    p.setFont(QFont("Microsoft YaHei UI", 10))
    p.setPen(QColor(C_TEXT_2))
    p.drawText(
        QRectF(20, h - 42, max(120, w - 40), 28),
        Qt.AlignmentFlag.AlignCenter,
        "暂无机器人轨道，请先添加",
    )
