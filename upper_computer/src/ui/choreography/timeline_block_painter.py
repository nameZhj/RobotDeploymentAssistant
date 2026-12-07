# @file: src/ui/choreography/timeline_block_painter.py
# @brief: High-contrast QPainter renderers for task-chain flow bar, robot lanes, chained blocks, and drag-reorder cues.
# @exports: RULER_H, LANE_H, compute_chain_block_width, paint_ruler, paint_track_sidebar, paint_lane_blocks, paint_empty_timeline_hint

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF

from src.domain.show_dag import get_block_depends_on, get_block_sync_group, get_block_uid
from src.domain.timeline_entities import TimelineBlockEntity
from src.domain.track_entities import TrackEntity
from src.ui.choreography.timeline_collision_clamp import compute_all_tracks_visual_rects
from src.ui.design_system.tokens import C_ACCENT, C_BASE, C_CARD, C_DANGER, C_PANEL, C_TEXT_1, C_TEXT_2, C_TEXT_3, C_WARN, LINE

RULER_H = 26
LANE_H = 44


def paint_ruler(p: QPainter, x0: int, width: int, pps: float, scroll_x: int, playhead_s: float) -> None:
    """Render clean task-chain flow header with interactive drag-swap affordance."""
    p.fillRect(x0, 0, width, RULER_H, QColor(C_CARD))
    p.setPen(QColor(LINE))
    p.drawLine(x0, RULER_H - 1, x0 + width, RULER_H - 1)
    p.setFont(QFont("Microsoft YaHei UI", 8))
    p.setPen(QColor(C_TEXT_3))
    p.drawText(QRectF(x0 + 10, 0, max(120, width - 20), RULER_H), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "任务链编排 ➔（拖到其他机器人右侧自动接续 · Ctrl+点击多选齐发 · 右键设同步组）")
    ph_x = int(x0 + playhead_s * pps - scroll_x)
    if x0 <= ph_x <= x0 + width:
        p.setPen(QPen(QColor(C_DANGER), 2.0))
        p.drawLine(ph_x, 0, ph_x, RULER_H)


def paint_track_sidebar(p: QPainter, w: int, tracks: List[TrackEntity], y_top: int, selected_track_id: Optional[int]) -> None:
    p.fillRect(0, y_top, w, len(tracks) * LANE_H + 80, QColor(C_PANEL))
    p.setPen(QColor(LINE))
    p.drawLine(w - 1, 0, w - 1, len(tracks) * LANE_H + 80)
    font_b, font_s = QFont("Microsoft YaHei UI", 9, QFont.Weight.Bold), QFont("Consolas", 8)
    for idx, tr in enumerate(tracks):
        ry = y_top + idx * LANE_H
        p.fillRect(0, ry, w - 1, LANE_H - 1, QColor("#181b22" if tr.id == selected_track_id else C_CARD))
        p.setPen(QColor(LINE)); p.drawLine(0, ry + LANE_H - 1, w - 1, ry + LANE_H - 1)
        p.fillRect(4, ry + 7, 4, LANE_H - 14, QColor(tr.color_hex))
        p.setFont(font_b); p.setPen(QColor(C_TEXT_1))
        p.drawText(QRectF(14, ry + 3, w - 58, 17), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, tr.name)
        p.setFont(font_s); p.setPen(QColor(C_ACCENT))
        p.drawText(QRectF(w - 44, ry + 4, 36, 15), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"[{tr.target_id}]")
        p.setPen(QColor(C_TEXT_3))
        flags = f"{'M ' if tr.muted else ''}{'L ' if tr.locked else ''}"
        p.drawText(QRectF(14, ry + 21, w - 20, 15), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{flags}({tr.init_x:.1f},{tr.init_y:.1f}) {tr.robot_ip.split('.')[-1]}")


def paint_empty_timeline_hint(p: QPainter, x0: int, w: int, y_top: int, tracks: List[TrackEntity]) -> None:
    if tracks:
        return
    p.setFont(QFont("Microsoft YaHei UI", 10)); p.setPen(QColor(C_TEXT_3))
    p.drawText(QRectF(x0 + 12, y_top + 18, max(120, w - 24), 48), Qt.AlignmentFlag.AlignCenter, "请点击上方『+ 轨道』添加机器人")


def _block_display_title(blk: TimelineBlockEntity, owner_by_uid: Dict[str, str]) -> str:
    sg = get_block_sync_group(blk)
    deps = [d for d in get_block_depends_on(blk) if d in owner_by_uid]
    parts: List[str] = []
    if sg:
        parts.append(f"⚡{sg}")
    if deps:
        owners = list(dict.fromkeys(owner_by_uid[d] for d in deps))
        parts.append(f"↳{owners[0]}" if len(owners) == 1 else f"↳{len(owners)}机")
    return f"{' '.join(parts)} · {blk.title}" if parts else blk.title


def _paint_dag_overlays(
    p: QPainter, x0: int, w: int, y_top: int, tracks: List[TrackEntity],
    blocks: List[TimelineBlockEntity], uid_rects: Dict[str, Tuple[TimelineBlockEntity, QRectF]],
    selected_ids: Set[int],
) -> None:
    max_y = y_top + max(1, len(tracks)) * LANE_H
    sync_rects: Dict[str, List[QRectF]] = {}
    for blk, rect in uid_rects.values():
        if (sg := get_block_sync_group(blk)):
            sync_rects.setdefault(sg, []).append(rect)

    p.save()
    badge_font = QFont("Consolas", 7, QFont.Weight.Bold)
    for sg, rects in sync_rects.items():
        if len(rects) < 2:
            continue
        rail_x = max(float(x0), sum(r.left() for r in rects) / len(rects))
        if rail_x > x0 + w:
            continue
        top_y, bot_y = min(r.top() for r in rects) - 4, max(r.bottom() for r in rects) + 4
        p.setPen(QPen(QColor(56, 189, 248, 175), 1.6, Qt.PenStyle.DashLine))
        p.drawLine(int(rail_x), int(max(y_top, top_y)), int(rail_x), int(min(max_y, bot_y)))
        for r in rects:
            if abs(r.left() - rail_x) > 2.0:
                p.drawLine(int(rail_x), int(r.center().y()), int(r.left()), int(r.center().y()))
        pill = QRectF(rail_x - 16, y_top + 1, 32, 13)
        p.setBrush(QColor(14, 116, 144, 225)); p.setPen(QPen(QColor("#38bdf8"), 1.0))
        p.drawRoundedRect(pill, 4, 4)
        p.setFont(badge_font); p.setPen(QColor("#e0f2fe"))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, f"⚡{sg}")

    for blk, dst_r in uid_rects.values():
        for dep_uid in get_block_depends_on(blk):
            src_pair = uid_rects.get(dep_uid)
            if src_pair is None or src_pair[0].track_id == blk.track_id:
                continue
            src_blk, src_r = src_pair
            hi = (blk.id in selected_ids) or (src_blk.id in selected_ids)
            p0, p1 = QPointF(src_r.right(), src_r.center().y()), QPointF(dst_r.left(), dst_r.center().y())
            if max(p0.x(), p1.x()) < x0 or min(p0.x(), p1.x()) > x0 + w:
                continue
            ctrl_dx = max(24.0, abs(p1.x() - p0.x()) * 0.45)
            path = QPainterPath(p0)
            path.cubicTo(QPointF(p0.x() + ctrl_dx, p0.y()), QPointF(p1.x() - ctrl_dx, p1.y()), p1)
            col = QColor(C_WARN) if hi else QColor(240, 162, 40, 175)
            p.setBrush(Qt.BrushStyle.NoBrush); p.setPen(QPen(col, 2.1 if hi else 1.4))
            p.drawPath(path)
            p.setBrush(col); p.setPen(Qt.PenStyle.NoPen)
            p.drawPolygon(QPolygonF([p1, QPointF(p1.x() - 6.0, p1.y() - 3.5), QPointF(p1.x() - 6.0, p1.y() + 3.5)]))
    p.restore()


def paint_lane_blocks(
    p: QPainter, x0: int, w: int, y_top: int, tracks: List[TrackEntity], blocks: List[TimelineBlockEntity],
    overlap_ids: Set[int], pps: float, scroll_x: int, selected_block_id: Optional[int], playhead_s: float,
    drag_state: Optional[Dict[str, Any]] = None, selected_block_ids: Optional[Set[int]] = None,
) -> None:
    """Render chained blocks per track, DAG sync columns, cross-track dependency arrows, and floating drag cards."""
    row_map: Dict[int, int] = {tr.id: idx for idx, tr in enumerate(tracks) if tr.id is not None}
    tid_map: Dict[int, str] = {tr.id: (tr.target_id or tr.name).strip().upper() for tr in tracks if tr.id is not None}
    color_map: Dict[int, str] = {tr.id: tr.color_hex for tr in tracks if tr.id is not None}
    owner_by_uid: Dict[str, str] = {get_block_uid(b): tid_map.get(b.track_id, "?") for b in blocks if get_block_uid(b)}
    sel_ids: Set[int] = set(selected_block_ids or ())
    if selected_block_id is not None:
        sel_ids.add(selected_block_id)

    for idx, _tr in enumerate(tracks):
        ry = y_top + idx * LANE_H
        p.fillRect(x0, ry, w, LANE_H - 1, QColor(C_BASE if idx % 2 == 0 else "#0d0f13"))
        p.setPen(QColor(LINE)); p.drawLine(x0, ry + LANE_H - 1, x0 + w, ry + LANE_H - 1)

    blocks_by_track: Dict[int, List[TimelineBlockEntity]] = {}
    for blk in blocks:
        if blk.track_id in row_map:
            blocks_by_track.setdefault(blk.track_id, []).append(blk)

    ds = drag_state or {}
    drag_blk = ds.get("block") if ds.get("kind") == "reorder" else None
    drag_card_info: Optional[tuple[TimelineBlockEntity, QRectF, QColor]] = None
    uid_rects: Dict[str, Tuple[TimelineBlockEntity, QRectF]] = {}
    font_t = QFont("Microsoft YaHei UI", 8, QFont.Weight.DemiBold)
    link_font = QFont("Consolas", 10, QFont.Weight.Bold)

    rects_by_track = compute_all_tracks_visual_rects(blocks, tracks, x0, pps, scroll_x)
    for track_id in blocks_by_track:
        ridx = row_map[track_id]
        sub_y, sub_h = y_top + ridx * LANE_H + 7, LANE_H - 14
        rects = rects_by_track.get(track_id, [])
        prev_right: Optional[float] = None
        for blk, bx0, bx1 in rects:
            if prev_right is not None and bx0 > x0 and prev_right < x0 + w:
                mid_y = sub_y + sub_h * 0.5
                p.setPen(QPen(QColor(C_TEXT_2), 1.5)); p.drawLine(int(prev_right), int(mid_y), int(bx0), int(mid_y))
                p.setFont(link_font); p.drawText(QRectF(prev_right, sub_y, bx0 - prev_right, sub_h), Qt.AlignmentFlag.AlignCenter, "-")
            prev_right = bx1
            rect = QRectF(bx0, sub_y, bx1 - bx0, sub_h)
            if (uid := get_block_uid(blk)):
                uid_rects[uid] = (blk, rect)
            if bx1 < x0 or bx0 > x0 + w:
                continue
            base_col = QColor("#8b5cf6" if blk.block_type == "action" else color_map.get(blk.track_id, C_ACCENT))
            is_ghost = drag_blk is not None and (blk is drag_blk or (drag_blk.id is not None and blk.id == drag_blk.id))
            if is_ghost:
                ghost_fill = QColor(base_col); ghost_fill.setAlpha(42)
                p.setBrush(ghost_fill); p.setPen(QPen(QColor("#ffffff"), 1.6, Qt.PenStyle.DashLine))
                p.drawRoundedRect(rect, 5, 5)
                float_x = max(float(x0), float(ds.get("float_x", bx0)))
                float_ridx = row_map.get(int(ds.get("hover_track_id", track_id)), ridx)
                drag_card_info = (blk, QRectF(float_x, y_top + float_ridx * LANE_H + 5, bx1 - bx0, sub_h + 2), base_col)
                continue
            fill = QColor(base_col); fill.setAlpha(65 if blk.is_ignored else 165); p.setBrush(fill)
            is_sel = blk.id is not None and blk.id in sel_ids
            is_err = (blk.id in overlap_ids) if blk.id is not None else False
            p.setPen(QPen(QColor(C_DANGER if is_err else ("#ffffff" if is_sel else base_col.name())), 2.0 if (is_sel or is_err) else 1.2))
            p.drawRoundedRect(rect, 5, 5)
            p.setFont(font_t); p.setPen(QColor("#ffffff"))
            p.drawText(rect.adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignCenter, _block_display_title(blk, owner_by_uid))

    _paint_dag_overlays(p, x0, w, y_top, tracks, blocks, uid_rects, sel_ids)

    if ds.get("dep_anchor_x") is not None:
        ax = max(float(x0), min(float(x0 + w), float(ds["dep_anchor_x"])))
        p.setPen(QPen(QColor(C_WARN), 1.6, Qt.PenStyle.DashLine))
        p.drawLine(int(ax), int(y_top), int(ax), int(y_top + max(1, len(tracks)) * LANE_H))
        dep_lbl = str(ds.get("dep_anchor_label") or "").strip()
        if dep_lbl:
            badge_r = QRectF(min(ax + 4, x0 + w - 130), y_top + 2, 126, 15)
            p.setBrush(QColor(120, 53, 15, 225)); p.setPen(QPen(QColor(C_WARN), 1.0))
            p.drawRoundedRect(badge_r, 4, 4); p.setFont(QFont("Microsoft YaHei UI", 7, QFont.Weight.Bold)); p.setPen(QColor("#fef3c7"))
            p.drawText(badge_r.adjusted(4, 0, -4, 0), Qt.AlignmentFlag.AlignCenter, f"↳ 接在 {dep_lbl} 后")

    if ds.get("kind") == "external_drop" and int(ds.get("track_id", -1)) in row_map:
        ridx = row_map[int(ds["track_id"])]
        ins_x = max(float(x0), min(float(x0 + w), float(ds.get("insert_x", x0))))
        y0, y1 = y_top + ridx * LANE_H + 3, y_top + (ridx + 1) * LANE_H - 3
        p.setPen(QPen(QColor("#38bdf8"), 3.0)); p.drawLine(int(ins_x), int(y0), int(ins_x), int(y1))
        p.setBrush(QColor("#38bdf8")); p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(ins_x - 4, y0 - 2, 8, 8))

    if drag_card_info is not None:
        blk, f_rect, base_col = drag_card_info
        fill = QColor(base_col); fill.setAlpha(225)
        p.setBrush(fill); p.setPen(QPen(QColor("#ffffff"), 2.2))
        p.drawRoundedRect(f_rect, 5, 5)
        p.setFont(font_t); p.setPen(QColor("#ffffff"))
        p.drawText(f_rect.adjusted(7, 0, -7, 0), Qt.AlignmentFlag.AlignCenter, blk.title)

    ph_x = int(x0 + playhead_s * pps - scroll_x)
    if x0 <= ph_x <= x0 + max(1, w):
        p.setPen(QPen(QColor(C_DANGER), 1.5))
        p.drawLine(ph_x, y_top, ph_x, y_top + len(tracks) * LANE_H + 40)
