# @file: src/math/map_stage_transform.py
# @brief: Single-source-of-truth bidirectional transform between ROS map frame and user-rotated/translated 2D/3D stage frame.
# @exports: MapStageTransform, wrap_angle_rad, normalize_angle_deg, build_rotation_calib_matrix, compose_rotation_around_pivot, compose_translation_delta, compute_cloud_xy_center, resolve_pcd_floor_leveling, resolve_active_map_transform

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple
import numpy as np

from src.math.point_cloud_leveling import PlaneLevelingTransform, estimate_floor_leveling


def wrap_angle_rad(angle: float) -> float:
    """Normalize any angle in radians into [-pi, pi]."""
    return float((float(angle) + math.pi) % (2.0 * math.pi) - math.pi)


def normalize_angle_deg(angle_deg: float) -> float:
    """Normalize degrees into (-180, 180]."""
    val = ((float(angle_deg) + 180.0) % 360.0) - 180.0
    return 180.0 if abs(val + 180.0) < 1e-6 and float(angle_deg) > 0 else round(val, 2)


def compute_cloud_xy_center(pts_xyz: Optional[np.ndarray]) -> Tuple[float, float]:
    """Compute XY bounding-box center for stable in-place map rotation pivoting."""
    if pts_xyz is None or len(pts_xyz) == 0:
        return (0.0, 0.0)
    arr = np.asarray(pts_xyz, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[1] < 2:
        return (0.0, 0.0)
    cx = 0.5 * (float(arr[:, 0].min()) + float(arr[:, 0].max()))
    cy = 0.5 * (float(arr[:, 1].min()) + float(arr[:, 1].max()))
    return (round(cx, 4), round(cy, 4))


def build_rotation_calib_matrix(angle_deg: float, pivot_xy: Tuple[float, float] = (0.0, 0.0)) -> Dict[str, Any]:
    """Build calib_matrix dict rotating leveled map by angle_deg CCW around pivot_xy."""
    deg = normalize_angle_deg(angle_deg)
    cx, cy = float(pivot_xy[0]), float(pivot_xy[1])
    if abs(deg) < 1e-6:
        return {
            "rot_2x2": [[1.0, 0.0], [0.0, 1.0]],
            "trans_2": [0.0, 0.0],
            "yaw_deg": 0.0,
            "pivot_2": [cx, cy],
        }
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    rot = np.array([[c, -s], [s, c]], dtype=np.float64)
    piv = np.array([cx, cy], dtype=np.float64)
    trans = piv - (rot @ piv)
    return {
        "rot_2x2": [[float(rot[0, 0]), float(rot[0, 1])], [float(rot[1, 0]), float(rot[1, 1])]],
        "trans_2": [float(trans[0]), float(trans[1])],
        "yaw_deg": float(deg),
        "pivot_2": [cx, cy],
    }


def _orthonormal_2x2(raw: Any) -> np.ndarray:
    mat = np.asarray(raw, dtype=np.float64).reshape(2, 2)
    u, _, vt = np.linalg.svd(mat)
    rot = u @ vt
    if np.linalg.det(rot) < 0:
        u[:, -1] *= -1.0
        rot = u @ vt
    return rot


@dataclass(frozen=True)
class MapStageTransform:
    """Bidirectional rigid transform combining LiDAR floor leveling and manual 2D map rotation/alignment."""

    level_tf: PlaneLevelingTransform
    rot_2x2: np.ndarray
    trans_2: np.ndarray
    yaw_rad: float
    applied_2d: bool

    @classmethod
    def identity(cls, level_tf: Optional[PlaneLevelingTransform] = None) -> MapStageTransform:
        ltf = level_tf or PlaneLevelingTransform.identity()
        return cls(
            level_tf=ltf,
            rot_2x2=np.eye(2, dtype=np.float64),
            trans_2=np.zeros(2, dtype=np.float64),
            yaw_rad=0.0,
            applied_2d=False,
        )

    @classmethod
    def from_calib(
        cls,
        calib_matrix: Optional[Dict[str, Any]],
        level_tf: Optional[PlaneLevelingTransform] = None,
    ) -> MapStageTransform:
        ltf = level_tf or PlaneLevelingTransform.identity()
        if not isinstance(calib_matrix, dict) or "rot_2x2" not in calib_matrix or "trans_2" not in calib_matrix:
            return cls.identity(ltf)
        try:
            rot = _orthonormal_2x2(calib_matrix["rot_2x2"])
            trans = np.asarray(calib_matrix["trans_2"], dtype=np.float64).reshape(2)
        except Exception:
            return cls.identity(ltf)
        yaw_rad = float(math.atan2(float(rot[1, 0]), float(rot[0, 0])))
        applied = bool(abs(yaw_rad) > 1e-6 or float(np.linalg.norm(trans)) > 1e-6)
        return cls(level_tf=ltf, rot_2x2=rot, trans_2=trans, yaw_rad=yaw_rad, applied_2d=applied)

    def ros_pose_to_stage(
        self,
        x: float,
        y: float,
        z: float = 0.0,
        yaw: float = 0.0,
        quat: Optional[Sequence[float]] = None,
    ) -> Tuple[float, float, float]:
        """Convert real ROS map pose (x, y, z, yaw, quat) -> stage display pose (x, y, yaw)."""
        lx, ly, lyaw = self.level_tf.transform_pose(x, y, z, yaw, quat)
        if not self.applied_2d:
            return (lx, ly, wrap_angle_rad(lyaw))
        xy = (self.rot_2x2 @ np.array([lx, ly], dtype=np.float64)) + self.trans_2
        return (float(xy[0]), float(xy[1]), wrap_angle_rad(lyaw + self.yaw_rad))

    def ros_xy_to_stage(self, x: float, y: float, z: float = 0.0) -> Tuple[float, float]:
        """Convert ROS map point (path/scan point) -> stage 2D point."""
        sx, sy, _ = self.ros_pose_to_stage(x, y, z=z, yaw=0.0)
        return (sx, sy)

    def stage_pose_to_ros(self, x: float, y: float, yaw: float = 0.0, leveled_z: float = 0.0) -> Tuple[float, float, float]:
        """Inverse-convert stage pose (trajectory/goal/initialpose) -> real ROS map pose."""
        if self.applied_2d:
            vec = np.array([float(x), float(y)], dtype=np.float64) - self.trans_2
            lvl = self.rot_2x2.T @ vec
            lx, ly = float(lvl[0]), float(lvl[1])
            lyaw = wrap_angle_rad(float(yaw) - self.yaw_rad)
        else:
            lx, ly, lyaw = float(x), float(y), wrap_angle_rad(float(yaw))
        rx, ry, ryaw = self.level_tf.inverse_transform_pose(lx, ly, lyaw, leveled_z=leveled_z)
        return (rx, ry, wrap_angle_rad(ryaw))

    def transform_leveled_points_2d(self, pts_xyz: Optional[np.ndarray]) -> np.ndarray:
        """Apply calibrated 2D rotation/translation onto already floor-leveled XYZ points."""
        if pts_xyz is None or len(pts_xyz) == 0:
            return np.empty((0, 3), dtype=np.float32)
        out = np.asarray(pts_xyz, dtype=np.float32).copy()
        if not self.applied_2d:
            return np.ascontiguousarray(out, dtype=np.float32)
        out[:, :2] = ((self.rot_2x2 @ out[:, :2].astype(np.float64).T).T + self.trans_2).astype(np.float32)
        return np.ascontiguousarray(out, dtype=np.float32)


def _extract_calib_parts(calib_matrix: Optional[Dict[str, Any]]) -> Tuple[np.ndarray, np.ndarray, Tuple[float, float]]:
    if not isinstance(calib_matrix, dict):
        return np.eye(2, dtype=np.float64), np.zeros(2, dtype=np.float64), (0.0, 0.0)
    try:
        rot = _orthonormal_2x2(calib_matrix["rot_2x2"]) if "rot_2x2" in calib_matrix else np.eye(2, dtype=np.float64)
        trans = np.asarray(calib_matrix.get("trans_2", [0.0, 0.0]), dtype=np.float64).reshape(2)
        raw_p = calib_matrix.get("pivot_2", [0.0, 0.0])
        piv = (float(raw_p[0]), float(raw_p[1])) if isinstance(raw_p, (list, tuple)) and len(raw_p) >= 2 else (0.0, 0.0)
        return rot, trans, piv
    except Exception:
        return np.eye(2, dtype=np.float64), np.zeros(2, dtype=np.float64), (0.0, 0.0)


def _pack_calib_matrix(rot: np.ndarray, trans: np.ndarray, pivot_xy: Tuple[float, float]) -> Dict[str, Any]:
    rot = _orthonormal_2x2(rot)
    deg = normalize_angle_deg(math.degrees(math.atan2(float(rot[1, 0]), float(rot[0, 0]))))
    return {
        "rot_2x2": [[float(rot[0, 0]), float(rot[0, 1])], [float(rot[1, 0]), float(rot[1, 1])]],
        "trans_2": [round(float(trans[0]), 6), round(float(trans[1]), 6)],
        "yaw_deg": float(deg),
        "pivot_2": [round(float(pivot_xy[0]), 5), round(float(pivot_xy[1]), 5)],
    }


def compose_rotation_around_pivot(
    calib_matrix: Optional[Dict[str, Any]],
    delta_deg: float,
    pivot_xy: Tuple[float, float],
) -> Dict[str, Any]:
    """Rotate existing SE(2) map calibration by delta_deg CCW around world-space pivot_xy."""
    rot0, trans0, _ = _extract_calib_parts(calib_matrix)
    cx, cy = float(pivot_xy[0]), float(pivot_xy[1])
    rad = math.radians(float(delta_deg))
    c, s = math.cos(rad), math.sin(rad)
    drot = np.array([[c, -s], [s, c]], dtype=np.float64)
    piv = np.array([cx, cy], dtype=np.float64)
    rot_new = _orthonormal_2x2(drot @ rot0)
    trans_new = (drot @ (trans0 - piv)) + piv
    return _pack_calib_matrix(rot_new, trans_new, (cx, cy))


def compose_translation_delta(calib_matrix: Optional[Dict[str, Any]], dx: float, dy: float) -> Dict[str, Any]:
    """Translate existing SE(2) map calibration in world XY while preserving rotation."""
    rot0, trans0, piv = _extract_calib_parts(calib_matrix)
    trans_new = trans0 + np.array([float(dx), float(dy)], dtype=np.float64)
    return _pack_calib_matrix(rot0, trans_new, piv)


_LEVEL_ESTIMATE_MAX_POINTS = 60000
_PCD_LEVEL_CACHE: Dict[Tuple[str, int, int], PlaneLevelingTransform] = {}


def resolve_pcd_floor_leveling(pcd_path: Any) -> PlaneLevelingTransform:
    """Resolve and cache deterministic floor-plane leveling transform for a PCD file."""
    fp = str(pcd_path or "").strip()
    if not fp:
        return PlaneLevelingTransform.identity()
    p = Path(fp)
    if not p.exists():
        return PlaneLevelingTransform.identity()
    try:
        st = p.stat()
        key = (str(p.resolve()), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return PlaneLevelingTransform.identity()
    if key in _PCD_LEVEL_CACHE:
        return _PCD_LEVEL_CACHE[key]
    try:
        from src.persistence.pcd_parser import load_pcd
        lvl = estimate_floor_leveling(load_pcd(p, max_points=_LEVEL_ESTIMATE_MAX_POINTS).points_xyz)
    except Exception:
        return PlaneLevelingTransform.identity()
    _PCD_LEVEL_CACHE[key] = lvl
    return lvl


def resolve_active_map_transform(active_map: Any, cache: Optional[Dict[str, Any]] = None) -> MapStageTransform:
    """Resolve and cache combined floor-leveling + 2D rotation transform for active_map."""
    if active_map is None:
        return MapStageTransform.identity()
    key = (getattr(active_map, "id", None), str(getattr(active_map, "file_path", "") or ""), json.dumps(getattr(active_map, "calib_matrix", None) or {}, sort_keys=True))
    if cache is not None and cache.get("key") == key and isinstance(cache.get("tf"), MapStageTransform):
        return cache["tf"]
    lvl = resolve_pcd_floor_leveling(getattr(active_map, "file_path", ""))
    tf = MapStageTransform.from_calib(getattr(active_map, "calib_matrix", None), lvl)
    if cache is not None:
        cache["key"], cache["tf"] = key, tf
    return tf
