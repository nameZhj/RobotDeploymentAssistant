# @file: src/ui/choreography/stage_traj_painter.py
# @brief: Enhanced 2D trajectory painter (direction chevrons, S/E markers, Robot·Step pills, highlight glow) and screen hit-testing.
# @exports: build_trajectory_visual_meta, paint_trajectories_enhanced, hit_test_trajectory

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen, QPolygonF

from src.services.studio_state_service import StudioStateService
from src.ui.design_system.tokens import C_OK, C_WARN


def _w2s(wx: float, wy: float, origin: QPointF, ppm: float) -> QPointF:
    return QPointF(origin.x() + wx * ppm, origin.y() - wy * ppm)


def _polyline_midpoint(pts: List[Tuple[float, float]]) -> Tuple[float, float, float, float]:
    """Return (mx, my, tx, ty) at half arc length of a 2D polyline."""
    if len(pts) < 2:
        p = pts[0] if pts else (0.0, 0.0)
        return (p[0], p[1], 1.0, 0.0)
    seg_lens = [math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1)]
    total = sum(seg_lens)
    if total <= 1e-6:
        return (pts[0][0], pts[0][1], 1.0, 0.0)
    half, acc = total * 0.5, 0.0
    for i, slen in enumerate(seg_lens):
        if acc + slen >= half and slen > 1e-6:
            r = (half - acc) / slen
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            dx, dy = (x1 - x0) / slen, (y1 - y0) / slen
            return (x0 + dx * (slen * r), y0 + dy * (slen * r), dx, dy)
        acc += slen
    x0, y0 = pts[-2]
    x1, y1 = pts[-1]
    d = max(1e-6, math.hypot(x1 - x0, y1 - y0))
    return (x1, y1, (x1 - x0) / d, (y1 - y0) / d)


def build_trajectory_visual_meta(state: StudioStateService) -> Dict[int, Dict[str, Any]]:
    """Collect ordered Robot·Step tags, colors, polylines, and midpoint tangents for visible trajectories."""
    track_by_id = {t.id: t for t in state.tracks if t.id is not None}
    nav_blks = sorted(
        (b for b in state.blocks if b.block_type == "trajectory" and not b.is_ignored and b.track_id in track_by_id),
        key=lambda b: (track_by_id[b.track_id].track_no, round(b.start_time, 4), b.id or 0),
    )
    step_counter: Dict[int, int] = {}
    refs_by_traj: Dict[int, List[Tuple[str, str]]] = {}
    for blk in nav_blks:
        tr = track_by_id[blk.track_id]
        step_counter[tr.id] = step_counter.get(tr.id, 0) + 1
        tag = f"{(tr.target_id or tr.name).strip().upper()}·{step_counter[tr.id]}"
        refs_by_traj.setdefault(blk.ref_id, []).append((tag, tr.color_hex))

    meta: Dict[int, Dict[str, Any]] = {}
    for tid, pts in state.sampled_trajs.items():
        if len(pts) < 1:
            continue
        traj = state.trajectories.get(tid)
        if traj is not None and not traj.visible_on_map:
            continue
        if traj is not None and not traj.control_points and not traj.point_data_csv:
            continue
        refs = refs_by_traj.get(tid, [])
        col_hex = refs[0][1] if refs else "#60a5fa"
        if traj and traj.interpolation_mode == "linear" and len(traj.control_points) >= 1:
            wpts = [(float(cp.x), float(cp.y)) for cp in traj.control_points]
        else:
            step = max(1, len(pts) // 80)
            wpts = [(float(r[1]), float(r[2])) for r in pts[::step]]
            last = (float(pts[-1, 1]), float(pts[-1, 2]))
            if not wpts or wpts[-1] != last:
                wpts.append(last)
        if not wpts:
            continue
        total_len = sum(math.hypot(wpts[i + 1][0] - wpts[i][0], wpts[i + 1][1] - wpts[i][1]) for i in range(len(wpts) - 1))
        is_single_point = (len(wpts) == 1) or (total_len <= 1e-4)
        point_yaw = float(traj.control_points[-1].yaw) if (traj and traj.control_points) else (float(pts[-1, 3]) if pts.shape[1] >= 4 else 0.0)
        tags = ",".join(t for t, _ in refs[:2]) + ("…" if len(refs) > 2 else "")
        tname = traj.name if traj else f"#{tid}"
        label = f"{tags} {tname}" if tags else (f"#{traj.no} {tname}" if traj else tname)
        mx, my, tx, ty = (wpts[0][0], wpts[0][1], 1.0, 0.0) if is_single_point else _polyline_midpoint(wpts)
        meta[tid] = {
            "traj_id": tid,
            "traj": traj,
            "color_hex": col_hex,
            "label": label,
            "world_pts": wpts,
            "mid": (mx, my),
            "tan": (tx, ty),
            "is_single_point": is_single_point,
            "yaw": point_yaw,
        }
    return meta


def _draw_chevron(p: QPainter, tip: QPointF, ux: float, uy: float, rad: float, fill: QColor) -> None:
    nx, ny = -uy, ux
    poly = QPolygonF([
        QPointF(tip.x() + ux * rad * 0.9, tip.y() + uy * rad * 0.9),
        QPointF(tip.x() - ux * rad * 0.8 + nx * rad * 0.68, tip.y() - uy * rad * 0.8 + ny * rad * 0.68),
        QPointF(tip.x() - ux * rad * 0.8 - nx * rad * 0.68, tip.y() - uy * rad * 0.8 - ny * rad * 0.68),
    ])
    p.setBrush(fill)
    p.setPen(QPen(QColor(9, 11, 15, 210), 1.0))
    p.drawPolygon(poly)


def _draw_end_badge(p: QPainter, pt: QPointF, ch: str, fill_hex: str, rad: float) -> None:
    p.setBrush(QColor(fill_hex))
    p.setPen(QPen(QColor("#0b0c0f"), 1.3))
    p.drawEllipse(pt, rad, rad)
    p.setPen(QColor("#090b0f"))
    p.drawText(QRectF(pt.x() - rad, pt.y() - rad, rad * 2.0, rad * 2.0), Qt.AlignmentFlag.AlignCenter, ch)


def _draw_single_point_2d(p: QPainter, pt: QPointF, yaw: float, col: QColor, is_hi: bool, end_font: QFont) -> None:
    ux, uy = math.cos(yaw), -math.sin(yaw)
    if is_hi:
        glow = QColor(col); glow.setAlpha(72)
        p.setPen(Qt.PenStyle.NoPen); p.setBrush(glow)
        p.drawEllipse(pt, 18.0, 18.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 145), 4.5))
        p.drawEllipse(pt, 13.0, 13.0)
        p.setPen(QPen(col.lighter(135), 2.2))
        p.drawEllipse(pt, 10.0, 10.0)
        tip = QPointF(pt.x() + ux * 22.0, pt.y() + uy * 22.0)
        p.setPen(QPen(col.lighter(135), 2.6)); p.drawLine(pt, tip)
        _draw_chevron(p, tip, ux, uy, 5.8, col.lighter(135))
        p.setFont(end_font)
        _draw_end_badge(p, pt, "P", col.lighter(130).name(), 7.8)
    else:
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(9, 11, 15, 165), 3.6)); p.drawEllipse(pt, 8.5, 8.5)
        p.setPen(QPen(col, 1.8)); p.drawEllipse(pt, 8.5, 8.5)
        tip = QPointF(pt.x() + ux * 16.0, pt.y() + uy * 16.0)
        p.setPen(QPen(col, 1.8)); p.drawLine(pt, tip)
        _draw_chevron(p, tip, ux, uy, 4.4, col)
        p.setFont(end_font)
        _draw_end_badge(p, pt, "P", col.name(), 5.8)


def paint_trajectories_enhanced(
    p: QPainter,
    state: StudioStateService,
    origin: QPointF,
    ppm: float,
    show_all: bool,
    highlighted_traj_id: Optional[int] = None,
    highlighted_track_id: Optional[int] = None,
) -> None:
    """Paint visible 2D trajectories with direction chevrons, S/E badges, Robot·Step pills, and selection glow."""
    if not show_all:
        return
    meta_map = build_trajectory_visual_meta(state)
    if not meta_map:
        return
    has_hi = highlighted_traj_id is not None and highlighted_traj_id in meta_map
    ordered = sorted(meta_map.values(), key=lambda m: (1 if m["traj_id"] == highlighted_traj_id else 0, m["traj_id"]))

    badge_font = QFont("Microsoft YaHei UI", 8, QFont.Weight.Bold)
    end_font = QFont("Consolas", 7, QFont.Weight.Bold)
    fm = QFontMetricsF(badge_font)

    for meta in ordered:
        tid = meta["traj_id"]
        is_hi = has_hi and tid == highlighted_traj_id
        dimmed = has_hi and not is_hi
        col = QColor(meta["color_hex"])
        spts = [_w2s(wx, wy, origin, ppm) for wx, wy in meta["world_pts"]]
        poly = QPolygonF(spts)

        p.save()
        p.setOpacity(0.32 if dimmed else 1.0)
        p.setBrush(Qt.BrushStyle.NoBrush)

        if meta.get("is_single_point"):
            _draw_single_point_2d(p, spts[0], float(meta.get("yaw", 0.0)), col, is_hi, end_font)
        else:
            if is_hi:
                glow = QColor(col)
                glow.setAlpha(95)
                p.setPen(QPen(glow, 9.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.drawPolyline(poly)
                p.setPen(QPen(col.lighter(128), 3.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.drawPolyline(poly)
            else:
                p.setPen(QPen(QColor(9, 11, 15, 165), 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.drawPolyline(poly)
                p.setPen(QPen(col, 2.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.drawPolyline(poly)

            # Direction chevrons along polyline (~every 72px, or midpoint when >=26px)
            seg_px = [math.hypot(spts[i + 1].x() - spts[i].x(), spts[i + 1].y() - spts[i].y()) for i in range(len(spts) - 1)]
            tot_px = sum(seg_px)
            chev_rad = 6.8 if is_hi else 5.0
            chev_fill = col.lighter(135) if is_hi else col
            if tot_px >= 26.0:
                step_d = max(56.0, min(88.0, tot_px / max(1, int(tot_px / 72.0))))
                next_mark, acc = step_d * 0.5, 0.0
                for i, sl in enumerate(seg_px):
                    if sl <= 1e-3:
                        continue
                    ux = (spts[i + 1].x() - spts[i].x()) / sl
                    uy = (spts[i + 1].y() - spts[i].y()) / sl
                    while next_mark <= acc + sl and next_mark < tot_px - 10.0:
                        d = next_mark - acc
                        _draw_chevron(p, QPointF(spts[i].x() + ux * d, spts[i].y() + uy * d), ux, uy, chev_rad, chev_fill)
                        next_mark += step_d
                    acc += sl

            # Start / End markers & optional highlighted waypoints
            p.setFont(end_font)
            er = 7.5 if is_hi else 5.5
            _draw_end_badge(p, spts[0], "S", C_OK, er)
            _draw_end_badge(p, spts[-1], "E", C_WARN, er)
            traj = meta["traj"]
            if is_hi and traj is not None and len(traj.control_points) > 2:
                for idx, cp in enumerate(traj.control_points[1:-1], 2):
                    wpt = _w2s(cp.x, cp.y, origin, ppm)
                    _draw_end_badge(p, wpt, str(idx), col.lighter(120).name(), 6.0)

        # Midpoint pill label offset perpendicular to path tangent (shown only when selected)
        if is_hi:
            mx, my = meta["mid"]
            tx, ty = meta["tan"]
            mscr = _w2s(mx, my, origin, ppm)
            sx_t, sy_t = tx, -ty
            nx, ny = -sy_t, sx_t
            if ny > 0:
                nx, ny = -nx, -ny
            off = 26.0 if meta.get("is_single_point") else 15.0
            cx, cy = mscr.x() + nx * off, mscr.y() + ny * off
            lbl = str(meta["label"])
            tw = fm.horizontalAdvance(lbl)
            bw, bh = tw + 20.0, 18.0
            pill = QRectF(cx - bw * 0.5, cy - bh * 0.5, bw, bh)
            p.setFont(badge_font)
            p.setBrush(QColor(11, 15, 24, 228))
            p.setPen(QPen(col.lighter(135), 1.8))
            p.drawRoundedRect(pill, 9.0, 9.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col.lighter(130))
            p.drawEllipse(QRectF(pill.left() + 6.0, pill.center().y() - 3.0, 6.0, 6.0))
            p.setPen(QColor("#f3f6fc"))
            p.drawText(QRectF(pill.left() + 14.0, pill.top(), bw - 16.0, bh), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, lbl)
        p.restore()


def _pt_seg_dist(px: float, py: float, x0: float, y0: float, x1: float, y1: float) -> float:
    dx, dy = x1 - x0, y1 - y0
    len2 = dx * dx + dy * dy
    if len2 <= 1e-6:
        return math.hypot(px - x0, py - y0)
    t = max(0.0, min(1.0, ((px - x0) * dx + (py - y0) * dy) / len2))
    return math.hypot(px - (x0 + t * dx), py - (y0 + t * dy))


def hit_test_trajectory(
    pos: QPointF, state: StudioStateService, origin: QPointF, ppm: float, show_all: bool, tol_px: float = 10.0,
) -> Optional[int]:
    """Return closest visible trajectory ID within tol_px of screen pos, else None."""
    if not show_all:
        return None
    meta_map = build_trajectory_visual_meta(state)
    best_tid: Optional[int] = None
    best_dist = float("inf")
    px, py = float(pos.x()), float(pos.y())
    for tid, meta in meta_map.items():
        spts = [_w2s(wx, wy, origin, ppm) for wx, wy in meta["world_pts"]]
        if meta.get("is_single_point") or len(spts) == 1:
            d = math.hypot(px - spts[0].x(), py - spts[0].y())
            if d <= max(float(tol_px), 14.0) and d < best_dist:
                best_dist, best_tid = d, tid
            continue
        for i in range(len(spts) - 1):
            d = _pt_seg_dist(px, py, spts[i].x(), spts[i].y(), spts[i + 1].x(), spts[i + 1].y())
            if d <= float(tol_px) and d < best_dist:
                best_dist, best_tid = d, tid
    return best_tid
