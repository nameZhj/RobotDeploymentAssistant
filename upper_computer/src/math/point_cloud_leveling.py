# @file: src/math/point_cloud_leveling.py
# @brief: Automatic RANSAC floor-plane leveling and matching rigid 3D pose transform for tilted LiDAR SLAM clouds.
# @exports: PlaneLevelingTransform, estimate_floor_leveling, level_point_cloud

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Optional, Sequence, Tuple
import numpy as np


@dataclass(frozen=True)
class PlaneLevelingTransform:
    """Rigid rotation + vertical Z-shift aligning tilted LiDAR floor plane with the Z=0 stage plane."""

    rot_3x3: np.ndarray
    z_offset: float
    tilt_deg: float
    applied: bool

    @classmethod
    def identity(cls) -> PlaneLevelingTransform:
        return cls(rot_3x3=np.eye(3, dtype=np.float64), z_offset=0.0, tilt_deg=0.0, applied=False)

    def transform_points(self, pts_xyz: Optional[np.ndarray]) -> np.ndarray:
        if pts_xyz is None or len(pts_xyz) == 0:
            return np.empty((0, 3), dtype=np.float32)
        arr = np.asarray(pts_xyz, dtype=np.float32)
        if not self.applied:
            return np.ascontiguousarray(arr[:, :3], dtype=np.float32)
        rot = np.asarray(self.rot_3x3, dtype=np.float64)
        out = (arr[:, :3].astype(np.float64) @ rot.T).astype(np.float32)
        out[:, 2] += np.float32(self.z_offset)
        return np.ascontiguousarray(out, dtype=np.float32)

    def transform_pose(
        self,
        x: float,
        y: float,
        z: float = 0.0,
        yaw: float = 0.0,
        quat: Optional[Sequence[float]] = None,
    ) -> Tuple[float, float, float]:
        if not self.applied:
            return (float(x), float(y), float(yaw))
        rot = np.asarray(self.rot_3x3, dtype=np.float64)
        p = rot @ np.array([float(x), float(y), float(z)], dtype=np.float64)
        if quat is not None and len(quat) >= 4:
            qx, qy, qz, qw = float(quat[0]), float(quat[1]), float(quat[2]), float(quat[3])
            fwd = np.array(
                [1.0 - 2.0 * (qy * qy + qz * qz), 2.0 * (qx * qy + qz * qw), 2.0 * (qx * qz - qy * qw)],
                dtype=np.float64,
            )
        else:
            cx, sy = math.cos(float(yaw)), math.sin(float(yaw))
            fz = -(rot[2, 0] * cx + rot[2, 1] * sy) / rot[2, 2] if abs(float(rot[2, 2])) > 1e-3 else 0.0
            fwd = np.array([cx, sy, fz], dtype=np.float64)
        fwd_w = rot @ fwd
        yaw_w = math.atan2(float(fwd_w[1]), float(fwd_w[0])) if math.hypot(float(fwd_w[0]), float(fwd_w[1])) > 1e-6 else float(yaw)
        return (float(p[0]), float(p[1]), float(yaw_w))

    def leveled_z_of(self, x: float, y: float, z: float) -> float:
        """Compute height coordinate (before z_offset) of a ROS point along the leveled stage Z axis."""
        if not self.applied:
            return float(z)
        rot = np.asarray(self.rot_3x3, dtype=np.float64)
        return float(rot[2, 0] * float(x) + rot[2, 1] * float(y) + rot[2, 2] * float(z))

    def inverse_transform_pose(self, x: float, y: float, yaw: float = 0.0, leveled_z: float = 0.0) -> Tuple[float, float, float]:
        """Map a pose from leveled stage frame back into the original LiDAR/ROS map frame at constant height."""
        if not self.applied:
            return (float(x), float(y), float(yaw))
        rot_inv = np.asarray(self.rot_3x3, dtype=np.float64).T
        p_ros = rot_inv @ np.array([float(x), float(y), float(leveled_z)], dtype=np.float64)
        fwd_ros = rot_inv @ np.array([math.cos(float(yaw)), math.sin(float(yaw)), 0.0], dtype=np.float64)
        yaw_ros = math.atan2(float(fwd_ros[1]), float(fwd_ros[0])) if math.hypot(float(fwd_ros[0]), float(fwd_ros[1])) > 1e-6 else float(yaw)
        return (float(p_ros[0]), float(p_ros[1]), float(yaw_ros))


def _rodrigues_align_to_z(normal: np.ndarray) -> np.ndarray:
    n = np.asarray(normal, dtype=np.float64)
    n /= max(1e-12, float(np.linalg.norm(n)))
    if n[2] < 0.0:
        n = -n
    z_axis = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    v = np.cross(n, z_axis)
    s2 = float(np.dot(v, v))
    if s2 < 1e-12:
        return np.eye(3, dtype=np.float64)
    c = float(np.dot(n, z_axis))
    vx = np.array([[0.0, -v[2], v[1]], [v[2], 0.0, -v[0]], [-v[1], v[0], 0.0]], dtype=np.float64)
    return np.eye(3, dtype=np.float64) + vx + (vx @ vx) * ((1.0 - c) / s2)


def estimate_floor_leveling(
    pts_xyz: Optional[np.ndarray],
    max_tilt_deg: float = 35.0,
    min_tilt_deg: float = 3.0,
    inlier_thresh: float = 0.08,
    min_points: int = 40,
) -> PlaneLevelingTransform:
    """Estimate dominant tilted ground plane via RANSAC + PCA/SVD refit and level it onto Z=0."""
    if pts_xyz is None or len(pts_xyz) == 0:
        return PlaneLevelingTransform.identity()
    arr = np.asarray(pts_xyz, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[1] < 3:
        return PlaneLevelingTransform.identity()
    arr = arr[:, :3]
    arr = arr[np.isfinite(arr).all(axis=1)]
    if len(arr) < min_points:
        return PlaneLevelingTransform.identity()

    step = max(1, len(arr) // 12000)
    sub = arr[::step]
    rng = np.random.default_rng(42)
    n_sub = len(sub)
    best_score, best_cnt, best_tilt = 0.0, 0, 0.0
    best_normal: Optional[np.ndarray] = None
    best_p0: Optional[np.ndarray] = None

    for _ in range(240):
        idx = rng.choice(n_sub, 3, replace=False)
        p0, p1, p2 = sub[idx]
        n = np.cross(p1 - p0, p2 - p0)
        ln = float(np.linalg.norm(n))
        if ln < 1e-6:
            continue
        n /= ln
        if n[2] < 0.0:
            n = -n
        tilt = math.degrees(math.acos(max(-1.0, min(1.0, float(n[2])))))
        if tilt > max_tilt_deg:
            continue
        proj = sub @ n
        plane_h = float(p0 @ n)
        med_h = float(np.median(proj))
        cnt = int((np.abs(proj - plane_h) <= inlier_thresh).sum())
        score = float(cnt) * (0.65 if plane_h > (med_h + 0.15) else 1.0)
        if score > best_score:
            best_score, best_cnt, best_tilt = score, cnt, tilt
            best_normal, best_p0 = n, p0

    if best_normal is None or best_p0 is None or best_cnt < max(12, int(0.08 * n_sub)):
        return PlaneLevelingTransform.identity()

    inliers = sub[np.abs((sub - best_p0) @ best_normal) <= inlier_thresh]
    if len(inliers) >= 20:
        centered = inliers - inliers.mean(axis=0)
        _, _, vt = np.linalg.svd(centered, full_matrices=False)
        refined_n = vt[-1].astype(np.float64)
        if refined_n[2] < 0.0:
            refined_n = -refined_n
        refined_tilt = math.degrees(math.acos(max(-1.0, min(1.0, float(refined_n[2])))))
        if refined_tilt <= max_tilt_deg:
            best_normal, best_tilt = refined_n, refined_tilt

    use_rot = best_tilt >= min_tilt_deg
    rot = _rodrigues_align_to_z(best_normal) if use_rot else np.eye(3, dtype=np.float64)
    z_rot = (sub @ rot.T)[:, 2]
    p5, p50, p95 = float(np.percentile(z_rot, 5)), float(np.percentile(z_rot, 50)), float(np.percentile(z_rot, 95))
    inlier_z = ((inliers @ rot.T)[:, 2]) if len(inliers) >= 20 else np.empty((0,), dtype=np.float64)
    inlier_med = float(np.median(inlier_z)) if len(inlier_z) >= 20 else p95
    if len(inlier_z) >= 20 and inlier_med <= p50 + 0.08:
        floor_z = inlier_med
    else:
        floor_pts = z_rot[(z_rot >= p5 - 0.08) & (z_rot <= p5 + 0.14)]
        floor_z = float(np.median(floor_pts)) if len(floor_pts) > 0 else p5
    shift_floor = use_rot or (floor_z < -0.25 and (p95 - p5) > 0.6)
    z_offset = -floor_z if shift_floor else 0.0
    applied = bool(use_rot or abs(z_offset) > 1e-4)
    return PlaneLevelingTransform(
        rot_3x3=rot,
        z_offset=float(z_offset),
        tilt_deg=float(best_tilt if use_rot else 0.0),
        applied=applied,
    )


def level_point_cloud(pts_xyz: Optional[np.ndarray]) -> Tuple[np.ndarray, PlaneLevelingTransform]:
    """Level a point cloud onto the Z=0 ground plane and return (leveled_xyz, transform)."""
    tf = estimate_floor_leveling(pts_xyz)
    return tf.transform_points(pts_xyz), tf
