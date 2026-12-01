# @file: src/persistence/pcd_grid_generator.py
# @brief: Projects 3D PCD clouds into dense height-filtered 2D occupancy grid QImages and PNGs for StageCanvas2D overlay.
# @exports: GridMapResult, rasterize_cloud_to_qimage, generate_occupancy_grid_png, is_world_point_blocked

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Optional, Tuple
import numpy as np
from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QImage

from src.math.point_cloud_leveling import PlaneLevelingTransform, level_point_cloud
from src.persistence.pcd_parser import PcdPointCloud


@dataclass(frozen=True)
class GridMapResult:
    """Generated 2D occupancy image metadata compatible with WorldCanvas overlays."""

    png_path: str
    origin_x: float
    origin_y: float
    resolution: float
    width_px: int
    height_px: int


def _max_filter_3x3(arr: np.ndarray) -> np.ndarray:
    """Fast pure-NumPy 3x3 morphological dilation (neighborhood maximum) without extra dependencies."""
    h, w = arr.shape
    pad = np.pad(arr, ((1, 1), (1, 1)), mode="constant", constant_values=0)
    out = pad[1 : h + 1, 1 : w + 1].copy()
    for dy in (-1, 0, 1):
        y0 = 1 + dy
        for dx in (-1, 0, 1):
            if dy == 0 and dx == 0:
                continue
            x0 = 1 + dx
            np.maximum(out, pad[y0 : y0 + h, x0 : x0 + w], out=out)
    return out


def rasterize_cloud_to_qimage(
    points_xyz: np.ndarray,
    resolution: float = 0.05,
    z_min: float = 0.22,
    z_max: float = 1.60,
    max_dim_px: int = 2048,
    calib_matrix: dict | None = None,
    already_leveled: bool = False,
    level_tf: Optional[PlaneLevelingTransform] = None,
) -> Tuple[QImage, float, float, float]:
    """Rasterize 3D cloud into verticality-filtered 2D occupancy QImage (RGBA, origin_x, origin_y, eff_res)."""
    if points_xyz is None or len(points_xyz) == 0:
        img = QImage(64, 64, QImage.Format.Format_RGBA8888)
        img.fill(0)
        return img, -1.6, -1.6, float(resolution)

    if not already_leveled:
        pts = level_tf.transform_points(points_xyz) if level_tf is not None else level_point_cloud(points_xyz)[0]
    else:
        pts = np.asarray(points_xyz, dtype=np.float32).copy()

    if len(pts) > 0 and isinstance(calib_matrix, dict) and "rot_2x2" in calib_matrix and "trans_2" in calib_matrix:
        rot = np.asarray(calib_matrix["rot_2x2"], dtype=np.float64).reshape(2, 2)
        trans = np.asarray(calib_matrix["trans_2"], dtype=np.float64).reshape(2)
        xy = (rot @ pts[:, :2].astype(np.float64).T).T + trans
        pts[:, :2] = xy.astype(np.float32)

    if len(pts) == 0:
        img = QImage(64, 64, QImage.Format.Format_RGBA8888)
        img.fill(0)
        return img, -1.6, -1.6, float(resolution)

    floor_band = pts[(pts[:, 2] >= -0.25) & (pts[:, 2] <= 0.25)]
    floor_pts = floor_band if len(floor_band) > 0 else (pts[pts[:, 2] <= z_max] if np.any(pts[:, 2] <= z_max) else pts)
    obs_mask = (pts[:, 2] >= z_min) & (pts[:, 2] <= z_max)
    obs = pts[obs_mask] if obs_mask.any() else floor_pts

    pad_m = 0.35
    min_x = float(pts[:, 0].min()) - pad_m
    min_y = float(pts[:, 1].min()) - pad_m
    max_x = float(pts[:, 0].max()) + pad_m
    max_y = float(pts[:, 1].max()) + pad_m
    span_x = max(1.0, max_x - min_x)
    span_y = max(1.0, max_y - min_y)

    eff_res = max(float(resolution), span_x / max_dim_px, span_y / max_dim_px)
    w = max(8, min(max_dim_px, int(np.ceil(span_x / eff_res)) + 1))
    h = max(8, min(max_dim_px, int(np.ceil(span_y / eff_res)) + 1))

    rgba = np.zeros((h, w, 4), dtype=np.uint8)

    # Walkable floor footprint with 3x3 gap closure
    fx = np.clip(((floor_pts[:, 0] - min_x) / eff_res).astype(np.int32), 0, w - 1)
    fy = np.clip(h - 1 - ((floor_pts[:, 1] - min_y) / eff_res).astype(np.int32), 0, h - 1)
    floor_mask = np.zeros((h, w), dtype=np.uint8)
    floor_mask[fy, fx] = 1
    floor_dilated = _max_filter_3x3(floor_mask)
    rgba[floor_dilated > 0] = (32, 46, 62, 145)

    # Vectorized per-cell verticality & density filter (eliminates single-hit flat floor/ceiling rings)
    ox = np.clip(((obs[:, 0] - min_x) / eff_res).astype(np.int32), 0, w - 1)
    oy = np.clip(h - 1 - ((obs[:, 1] - min_y) / eff_res).astype(np.int32), 0, h - 1)
    oz = obs[:, 2].astype(np.float32)
    obs_hits = np.zeros((h, w), dtype=np.int32)
    z_lo = np.full((h, w), np.inf, dtype=np.float32)
    z_hi = np.full((h, w), -np.inf, dtype=np.float32)
    np.add.at(obs_hits, (oy, ox), 1)
    np.minimum.at(z_lo, (oy, ox), oz)
    np.maximum.at(z_hi, (oy, ox), oz)
    z_span = np.where(obs_hits > 0, z_hi - z_lo, 0.0)

    if len(obs) >= 1200:
        strong_obs = (z_span >= 0.16) | ((obs_hits >= 3) & (z_span >= 0.08))
        min_cells = max(12, int(0.03 * int((obs_hits > 0).sum())))
        if int(strong_obs.sum()) < min_cells:
            strong_obs = obs_hits >= 2
    else:
        strong_obs = obs_hits > 0

    dilated_strong = _max_filter_3x3(strong_obs.astype(np.uint8))
    rgba[(dilated_strong > 0) & (~strong_obs)] = (42, 168, 162, 165)
    rgba[strong_obs & (obs_hits < 4)] = (94, 234, 212, 235)
    rgba[strong_obs & ((obs_hits >= 4) | (z_span >= 0.35))] = (196, 255, 246, 255)

    img = QImage(rgba.data, w, h, w * 4, QImage.Format.Format_RGBA8888).copy()
    return img, min_x, min_y, eff_res


def generate_occupancy_grid_png(
    cloud: PcdPointCloud,
    out_png: Path,
    resolution: float = 0.05,
    z_min: float = 0.22,
    z_max: float = 1.60,
    max_dim_px: int = 2048,
    calib_matrix: dict | None = None,
    level_tf: Optional[PlaneLevelingTransform] = None,
) -> GridMapResult:
    """Project obstacle slice [z_min, z_max] into a dense RGBA PNG grid (leveling floor + optional SVD R/t)."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    img, min_x, min_y, eff_res = rasterize_cloud_to_qimage(
        cloud.points_xyz,
        resolution=resolution,
        z_min=z_min,
        z_max=z_max,
        max_dim_px=max_dim_px,
        calib_matrix=calib_matrix,
        already_leveled=False,
        level_tf=level_tf,
    )
    ba = QByteArray()
    buf = QBuffer(ba)
    saved_ok = buf.open(QIODevice.OpenModeFlag.WriteOnly) and img.save(buf, "PNG")
    buf.close()
    if saved_ok and ba.size() > 0:
        out_png.write_bytes(bytes(ba))
    elif not img.save(str(out_png), "PNG") or not out_png.exists() or out_png.stat().st_size == 0:
        raise RuntimeError(f"栅格地图 PNG 保存失败: {out_png}")
    return GridMapResult(
        png_path=str(out_png),
        origin_x=min_x,
        origin_y=min_y,
        resolution=eff_res,
        width_px=img.width(),
        height_px=img.height(),
    )


def is_world_point_blocked(
    grid_img: Optional[QImage],
    origin_x: float,
    origin_y: float,
    resolution: float,
    wx: float,
    wy: float,
    clearance_m: float = 0.1,
) -> bool:
    """Return True if world point (wx, wy) hits or falls within clearance_m (< 0.1m) of any obstacle pixel."""
    res = float(resolution or 0.0)
    if grid_img is None or grid_img.isNull() or res <= 0.0:
        return False
    img = grid_img if grid_img.format() == QImage.Format.Format_RGBA8888 else grid_img.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = img.width(), img.height()
    if w <= 0 or h <= 0:
        return False
    clear = max(0.0, float(clearance_m))
    if wx < origin_x - clear or wx > origin_x + w * res + clear or wy < origin_y - clear or wy > origin_y + h * res + clear:
        return False

    stride = img.bytesPerLine()
    raw = np.frombuffer(img.constBits(), dtype=np.uint8, count=h * stride).reshape(h, stride)
    alpha = raw[:, : w * 4].reshape(h, w, 4)[:, :, 3]

    px_c = (wx - origin_x) / res
    py_c = (h - 1.0) - (wy - origin_y) / res
    r_px = int(math.ceil(clear / res)) + 1
    x0, x1 = max(0, int(math.floor(px_c)) - r_px), min(w, int(math.ceil(px_c)) + r_px + 1)
    y0, y1 = max(0, int(math.floor(py_c)) - r_px), min(h, int(math.ceil(py_c)) + r_px + 1)
    if x0 >= x1 or y0 >= y1:
        return False

    thresh = 235 if bool(np.any(alpha >= 235)) else 180
    obs_ys, obs_xs = np.nonzero(alpha[y0:y1, x0:x1] >= thresh)
    if len(obs_xs) == 0:
        return False

    gx = obs_xs.astype(np.float64) + x0
    gy = obs_ys.astype(np.float64) + y0
    x_lo = origin_x + gx * res
    x_hi = x_lo + res
    y_lo = origin_y + (h - 1.0 - gy) * res
    y_hi = y_lo + res
    dx = np.maximum(0.0, np.maximum(x_lo - wx, wx - x_hi))
    dy = np.maximum(0.0, np.maximum(y_lo - wy, wy - y_hi))
    min_dist = float(np.sqrt(dx * dx + dy * dy).min())
    return min_dist < (clear - 1e-9)
