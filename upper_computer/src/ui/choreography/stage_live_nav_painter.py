# @file: src/ui/choreography/stage_live_nav_painter.py
# @brief: Renders real-time ROS robot pose, global path, /cad_scan contour, goal marker, and pose-drag arrow on 2D map.
# @exports: LiveNavOverlayState, paint_live_nav_overlay

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import List, Optional, Tuple
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF

from src.ui.choreography.stage_painters import robot_marker_radius_px, world_to_screen


@dataclass
class LiveNavOverlayState:
    """Real-time ROS telemetry & interactive goal/initialpose drag state for 2D map."""

    pose: Optional[Tuple[float, float, float]] = None
    global_path: List[Tuple[float, float]] = field(default_factory=list)
    scan_xy: List[Tuple[float, float]] = field(default_factory=list)
    live_cloud_xy: List[Tuple[float, float]] = field(default_factory=list)
    active_goal: Optional[Tuple[float, float, float]] = None
    drag_start: Optional[Tuple[float, float]] = None
    drag_end: Optional[Tuple[float, float]] = None
    drag_kind: str = ""  # "set_initialpose" | "set_nav_goal"
    calib_pivot: Optional[Tuple[float, float]] = None
    calib_drag: str = ""  # "rotate" | "translate" | ""
    pose_label: str = "实时位置"


def _draw_arrow(p: QPainter, x: float, y: float, yaw: float, origin: QPointF, ppm: float, color: str, radius_px: float = 10.0) -> None:
    sc = world_to_screen(x, y, origin, ppm)
    p.setBrush(QColor(color))
    p.setPen(QPen(QColor("#ffffff"), 1.6))
    p.drawEllipse(sc, radius_px, radius_px)
    tip = world_to_screen(x + 0.65 * math.cos(yaw), y + 0.65 * math.sin(yaw), origin, ppm)
    p.setPen(QPen(QColor(color), 2.6))
    p.drawLine(sc, tip)


def _draw_heading_drag_guide(
    p: QPainter, x0: float, y0: float, x1: float, y1: float, kind: str, origin: QPointF, ppm: float,
) -> None:
    drag_len = math.hypot(x1 - x0, y1 - y0)
    yaw = math.atan2(y1 - y0, x1 - x0) if drag_len > 0.05 else 0.0
    col = "#34d399" if kind == "set_initialpose" else "#38bdf8"
    sc0 = world_to_screen(x0, y0, origin, ppm)
    draw_len = max(drag_len, 0.55)
    tip = world_to_screen(x0 + draw_len * math.cos(yaw), y0 + draw_len * math.sin(yaw), origin, ppm)
    p.setBrush(QColor(col))
    p.setPen(QPen(QColor("#ffffff"), 1.6))
    p.drawEllipse(sc0, 7.0, 7.0)
    p.setPen(QPen(QColor(col), 2.6))
    p.drawLine(sc0, tip)
    dx, dy = tip.x() - sc0.x(), tip.y() - sc0.y()
    ln = max(1.0, math.hypot(dx, dy))
    ux, uy = dx / ln, dy / ln
    head = QPolygonF([
        tip,
        QPointF(tip.x() - 10.0 * ux - 5.0 * uy, tip.y() - 10.0 * uy + 5.0 * ux),
        QPointF(tip.x() - 10.0 * ux + 5.0 * uy, tip.y() - 10.0 * uy - 5.0 * ux),
    ])
    p.setPen(Qt.PenStyle.NoPen)
    p.drawPolygon(head)
    hint = "拖动拉出朝向线" if (kind == "set_initialpose" and drag_len < 0.10) else f"{'朝向' if kind == 'set_initialpose' else '目标'} {math.degrees(yaw):.0f}°"
    p.setFont(QFont("Microsoft YaHei UI", 8, QFont.Weight.Bold))
    p.setPen(QColor(col))
    p.drawText(QRectF(sc0.x() - 56, sc0.y() - 28, 112, 16), Qt.AlignmentFlag.AlignCenter, hint)


def paint_live_nav_overlay(p: QPainter, ov: LiveNavOverlayState, origin: QPointF, ppm: float) -> None:
    """Paint real ROS global planner path, scan points, active goal, live pose, and interactive drag arrow."""
    if ov.global_path and len(ov.global_path) >= 2:
        p.setPen(QPen(QColor("#22d3ee"), 2.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        poly = QPolygonF([world_to_screen(pt[0], pt[1], origin, ppm) for pt in ov.global_path])
        p.drawPolyline(poly)

    if ov.live_cloud_xy:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(56, 189, 248, 170))
        for cx, cy in ov.live_cloud_xy[:2500]:
            pt = world_to_screen(cx, cy, origin, ppm)
            p.drawRect(QRectF(pt.x() - 1.0, pt.y() - 1.0, 2.0, 2.0))

    if ov.scan_xy:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#f59e0b"))
        for sx, sy in ov.scan_xy[:240]:
            pt = world_to_screen(sx, sy, origin, ppm)
            p.drawEllipse(pt, 2.2, 2.2)

    if ov.active_goal is not None:
        gx, gy, gyaw = ov.active_goal
        _draw_arrow(p, gx, gy, gyaw, origin, ppm, "#f43f5e", radius_px=7.5)
        sc = world_to_screen(gx, gy, origin, ppm)
        p.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        p.setPen(QColor("#fda4af"))
        p.drawText(QRectF(sc.x() - 28, sc.y() - 24, 56, 14), Qt.AlignmentFlag.AlignCenter, "目标点")

    if ov.pose is not None:
        px, py, pyaw = ov.pose
        rad_px = robot_marker_radius_px(ppm)
        _draw_arrow(p, px, py, pyaw, origin, ppm, "#10b981", radius_px=rad_px)
        sc = world_to_screen(px, py, origin, ppm)
        p.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        p.setPen(QColor("#6ee7b7"))
        p.drawText(QRectF(sc.x() - 32, sc.y() + rad_px + 2, 64, 15), Qt.AlignmentFlag.AlignCenter, ov.pose_label or "实时位置")

    if ov.drag_start is not None and ov.drag_end is not None:
        _draw_heading_drag_guide(p, ov.drag_start[0], ov.drag_start[1], ov.drag_end[0], ov.drag_end[1], ov.drag_kind, origin, ppm)

    if ov.calib_drag == "rotate" and ov.calib_pivot is not None:
        cx, cy = ov.calib_pivot
        sc = world_to_screen(cx, cy, origin, ppm)
        p.setPen(QPen(QColor("#22d3ee"), 1.6, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(sc, 16.0, 16.0)
        p.setPen(QPen(QColor("#22d3ee"), 1.8))
        p.drawLine(QPointF(sc.x() - 10.0, sc.y()), QPointF(sc.x() + 10.0, sc.y()))
        p.drawLine(QPointF(sc.x(), sc.y() - 10.0), QPointF(sc.x(), sc.y() + 10.0))
