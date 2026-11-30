# @file: src/ui/mapping/map_rotation_bar.py
# @brief: Merged single-row stage map calibration toolbar (toggle + click-leave angle input/stepper + reset/save) & SE(2) preview helper.
# @exports: MapRotationBar, MapRotationPreviewHelper

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Tuple
import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QAbstractSpinBox, QDoubleSpinBox, QFrame, QHBoxLayout, QLabel, QWidget

from src.math.map_stage_transform import (
    MapStageTransform,
    build_rotation_calib_matrix,
    compose_rotation_around_pivot,
    compose_translation_delta,
    compute_cloud_xy_center,
    normalize_angle_deg,
    resolve_pcd_floor_leveling,
)
from src.math.point_cloud_leveling import PlaneLevelingTransform, level_point_cloud
from src.persistence.pcd_grid_generator import rasterize_cloud_to_qimage
from src.persistence.pcd_parser import load_pcd
from src.ui.design_system.tokens import C_CONTROL, C_TEXT_1, C_TEXT_2, C_TEXT_3, FONT_MONO, LINE
from src.ui.design_system.u_buttons import UButton


class _ClickLeaveDoubleSpinBox(QDoubleSpinBox):
    """Angle spinbox acquiring focus strictly on mouse click and blurring immediately on leave/Enter/Esc."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setRange(-180.0, 180.0)
        self.setWrapping(True)
        self.setDecimals(1)
        self.setSingleStep(1.0)
        self.setSuffix("°")
        self.setKeyboardTracking(False)
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self.setFixedWidth(92)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        if (le := self.lineEdit()) is not None:
            le.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    def _release_focus(self) -> None:
        if (le := self.lineEdit()) is not None:
            le.clearFocus()
        self.clearFocus()

    def leaveEvent(self, event) -> None:
        self.interpretText()
        self._release_focus()
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            super().keyPressEvent(event)
            self._release_focus()
            return
        if event.key() == Qt.Key.Key_Escape:
            self._release_focus()
            event.accept()
            return
        super().keyPressEvent(event)


class MapRotationBar(QWidget):
    """Unified single-row map visibility + viewport SE(2) calibration toolbar without sliders."""

    angleSetRequested = Signal(float)
    angleDeltaRequested = Signal(float)
    resetRequested = Signal()
    saveRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 4)
        lay.setSpacing(6)

        self.btn_toggle_map = UButton("隐藏地图", variant="default", size="sm", parent=self)
        self.btn_toggle_map.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        sep = QFrame(self)
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setFixedHeight(16)
        sep.setStyleSheet(f"color: {LINE};")

        lbl = QLabel("角度:", self)
        lbl.setStyleSheet(f"color: {C_TEXT_2}; font-size: 11px;")
        self.angle_spin = _ClickLeaveDoubleSpinBox(self)
        self.angle_spin.setStyleSheet(
            f"QDoubleSpinBox {{ background: {C_CONTROL}; color: {C_TEXT_1}; border: 1px solid {LINE}; "
            f"border-radius: 5px; padding: 2px 6px; font-family: {FONT_MONO}; font-size: 11px; min-height: 22px; }}"
        )

        self.minus90_b = UButton("-90°", variant="default", size="sm", parent=self)
        self.plus90_b = UButton("+90°", variant="default", size="sm", parent=self)
        self.reset_b = UButton("重置", variant="ghost", size="sm", parent=self)
        self.save_b = UButton("保存校准", variant="primary", size="sm", icon_name="save", parent=self)
        for b in (self.minus90_b, self.plus90_b, self.reset_b, self.save_b):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.hint_lbl = QLabel("Alt+左键旋转 · Ctrl+左键平移", self)
        self.hint_lbl.setStyleSheet(f"color: {C_TEXT_3}; font-size: 11px;")

        lay.addWidget(self.btn_toggle_map)
        lay.addWidget(sep)
        lay.addWidget(lbl)
        lay.addWidget(self.angle_spin)
        lay.addWidget(self.minus90_b)
        lay.addWidget(self.plus90_b)
        lay.addWidget(self.reset_b)
        lay.addWidget(self.save_b)
        lay.addStretch(1)
        lay.addWidget(self.hint_lbl)

        self.angle_spin.valueChanged.connect(lambda v: self.angleSetRequested.emit(normalize_angle_deg(v)))
        self.minus90_b.clicked.connect(lambda: self.angleDeltaRequested.emit(-90.0))
        self.plus90_b.clicked.connect(lambda: self.angleDeltaRequested.emit(90.0))
        self.reset_b.clicked.connect(self.resetRequested.emit)
        self.save_b.clicked.connect(self.saveRequested.emit)

    def current_angle(self) -> float:
        return normalize_angle_deg(self.angle_spin.value())

    def set_angle(self, angle_deg: float) -> None:
        deg = normalize_angle_deg(angle_deg)
        self.angle_spin.blockSignals(True)
        self.angle_spin.setValue(deg)
        self.angle_spin.blockSignals(False)

    def set_controls_enabled(self, enabled: bool) -> None:
        for w in (self.angle_spin, self.minus90_b, self.plus90_b, self.reset_b, self.save_b):
            w.setEnabled(bool(enabled))


class MapRotationPreviewHelper:
    """Caches leveled PCD cloud & SE(2) calibration for fluid live 2D/3D viewport preview."""

    def __init__(self) -> None:
        self.base_pts: Optional[np.ndarray] = None
        self.preview_pts: Optional[np.ndarray] = None
        self.colors_rgb: Optional[np.ndarray] = None
        self.preview_colors_rgb: Optional[np.ndarray] = None
        self.pivot: Tuple[float, float] = (0.0, 0.0)
        self.current_calib: Optional[Dict[str, Any]] = None
        self.level_tf: PlaneLevelingTransform = PlaneLevelingTransform.identity()
        self.has_unsaved_changes: bool = False

    @property
    def preview_tf(self) -> Optional[MapStageTransform]:
        if not self.has_unsaved_changes or self.current_calib is None:
            return None
        return MapStageTransform.from_calib(self.current_calib, self.level_tf)

    def clear_preview(self) -> None:
        self.current_calib = None
        self.has_unsaved_changes = False

    def current_angle(self) -> float:
        return normalize_angle_deg(float((self.current_calib or {}).get("yaw_deg", 0.0) or 0.0))

    def load_from_cloud(
        self,
        cloud,
        calib_matrix: Optional[Dict[str, Any]] = None,
        level_tf: Optional[PlaneLevelingTransform] = None,
    ) -> None:
        if level_tf is None:
            pts, lvl = level_point_cloud(cloud.points_xyz)
        else:
            lvl = level_tf
            pts = lvl.transform_points(cloud.points_xyz)
        self.level_tf = lvl
        self.base_pts = pts
        cols = getattr(cloud, "colors_rgb", None)
        self.colors_rgb = cols
        if pts is not None and len(pts) > 60000:
            step = max(1, len(pts) // 60000)
            self.preview_pts = np.ascontiguousarray(pts[::step], dtype=np.float32)
            self.preview_colors_rgb = np.ascontiguousarray(cols[::step]) if cols is not None else None
        else:
            self.preview_pts = pts
            self.preview_colors_rgb = cols
        piv = calib_matrix.get("pivot_2") if isinstance(calib_matrix, dict) else None
        self.pivot = (float(piv[0]), float(piv[1])) if isinstance(piv, (list, tuple)) and len(piv) >= 2 else compute_cloud_xy_center(pts)
        self.current_calib = dict(calib_matrix) if isinstance(calib_matrix, dict) and "rot_2x2" in calib_matrix else build_rotation_calib_matrix(0.0, self.pivot)
        self.has_unsaved_changes = False

    def sync_from_active_map(self, active_map, bar: MapRotationBar, mapping_active: bool, cloud=None) -> None:
        fp = getattr(active_map, "file_path", "") if active_map else ""
        lvl = resolve_pcd_floor_leveling(fp) if (fp and Path(fp).exists()) else None
        if cloud is not None:
            self.load_from_cloud(cloud, getattr(active_map, "calib_matrix", None) if active_map else None, level_tf=lvl)
        elif active_map is not None and fp and Path(fp).exists():
            try:
                self.load_from_cloud(load_pcd(Path(fp), max_points=250000), getattr(active_map, "calib_matrix", None), level_tf=lvl)
            except Exception:
                self.base_pts = self.preview_pts = self.colors_rgb = self.preview_colors_rgb = None
                self.current_calib = None
                self.level_tf = PlaneLevelingTransform.identity()
                self.has_unsaved_changes = False
        else:
            self.base_pts = self.preview_pts = self.colors_rgb = self.preview_colors_rgb = None
            self.current_calib = None
            self.level_tf = PlaneLevelingTransform.identity()
            self.has_unsaved_changes = False
        bar.set_angle(self.current_angle())
        bar.set_controls_enabled((not mapping_active) and active_map is not None)

    def apply_rotate_delta(self, delta_deg: float, pivot_xy: Tuple[float, float]) -> Dict[str, Any]:
        self.pivot = (float(pivot_xy[0]), float(pivot_xy[1]))
        self.current_calib = compose_rotation_around_pivot(self.current_calib, delta_deg, self.pivot)
        self.has_unsaved_changes = True
        return self.current_calib

    def apply_set_angle(self, target_deg: float, pivot_xy: Tuple[float, float]) -> Dict[str, Any]:
        delta = normalize_angle_deg(float(target_deg) - self.current_angle())
        return self.apply_rotate_delta(delta, pivot_xy)

    def apply_translate_delta(self, dx: float, dy: float) -> Dict[str, Any]:
        self.current_calib = compose_translation_delta(self.current_calib, dx, dy)
        self.has_unsaved_changes = True
        return self.current_calib

    def reset_calib(self) -> Dict[str, Any]:
        self.current_calib = build_rotation_calib_matrix(0.0, self.pivot)
        self.has_unsaved_changes = True
        return self.current_calib

    def build_preview_points(self, fast: bool = False) -> Optional[np.ndarray]:
        pts = self.preview_pts if (fast and self.preview_pts is not None) else self.base_pts
        if pts is None:
            return None
        tf = MapStageTransform.from_calib(self.current_calib)
        return tf.transform_leveled_points_2d(pts)

    def render_preview(
        self,
        bar: MapRotationBar,
        vp3d,
        map2d,
        stack_idx: int,
        show_existing: bool,
        *,
        fast: bool = False,
        translate_delta: Optional[Tuple[float, float]] = None,
    ) -> None:
        bar.set_angle(self.current_angle())
        if not show_existing:
            return
        if translate_delta is not None and stack_idx == 1:
            map2d.translate_grid_origin(translate_delta[0], translate_delta[1])
            return
        pts = self.build_preview_points(fast=fast)
        if pts is None or len(pts) == 0:
            return
        if stack_idx == 0 or not fast:
            cols = self.preview_colors_rgb if (fast and self.preview_colors_rgb is not None) else self.colors_rgb
            vp3d.set_point_cloud(pts, cols, repaint=(stack_idx == 0))
        if stack_idx == 1 or not fast:
            img, ox, oy, res = rasterize_cloud_to_qimage(pts, resolution=0.05, already_leveled=True)
            map2d.set_occupancy_qimage(img, ox, oy, res)
