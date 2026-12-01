# @file: src/ui/mapping/nav_relocalize_helper.py
# @brief: Helper utilities for relocalization seed lookup, incremental cloud accumulation, Z colorization, and telemetry formatting.
# @exports: extract_track_fallback_pose, format_motion_state_cn, format_authority_cn, sanitize_user_notice, format_robot_state_tags, evaluate_nav_alert, format_nav_telemetry_line, colorize_point_cloud_z, MappingCloudAccumulator

from __future__ import annotations

import math
import re
import threading
from typing import Any, Dict, Iterable, List, Optional, Tuple
import numpy as np

from src.math.point_cloud_leveling import PlaneLevelingTransform, estimate_floor_leveling

_MOTION_CN = {
    "PASSIVE": "已卸力", "STAND": "站立中", "STANDING": "站立中",
    "GAIT": "步态就绪", "NAV_ACTIVE": "移动中", "DANCE": "动作中",
    "DANCING": "动作中", "ESTOP": "已急停", "FAULT": "异常锁定",
    "MANUAL_OVERRIDE": "手柄接管",
}
_AUTH_CN = {"FREE": "待命", "CHOREO": "演出中", "MANUAL": "遥控中", "FAULT": "安全保护"}
_NET_ERR_RE = re.compile(r"https?://|HTTP 连接失败|Remote end|WinError|Errno|ConnectionRefused|timed out", re.I)
_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")


def format_motion_state_cn(mode: str, active_dance: str = "") -> str:
    """Return user-friendly Chinese motion state label without raw protocol codes."""
    if active_dance:
        return "动作执行中"
    key = str(mode or "").strip().upper()
    return _MOTION_CN.get(key, "在线" if key else "")


def format_authority_cn(auth: str) -> str:
    """Return user-friendly Chinese authority state label."""
    return _AUTH_CN.get(str(auth or "").strip().upper(), "待命")


def sanitize_user_notice(message: str) -> str:
    """Strip IPs, URLs, and low-level protocol jargon from ordinary user toast/status notices."""
    text = str(message or "").strip()
    if not text:
        return ""
    if _NET_ERR_RE.search(text):
        if "保存" in text:
            return "网络连接失败，保存未完成"
        if "加载" in text:
            return "已加载本地地图，连接机器人失败"
        if "重定位" in text:
            return "网络连接失败，无法重定位"
        if "动作" in text:
            return "网络连接失败，无法同步动作"
        return "网络连接失败"
    text = _IPV4_RE.sub("", text)
    for raw, clean in (
        ("navctl restart localization", "重新定位"), ("navctl", "导航模式"),
        ("ROS Master", "导航服务"), ("Wi-Fi HTTP", "网络"), ("Wi-Fi IP", "设备地址"),
        ("Wi-Fi 局域网 IP", "设备地址"), ("LRMP", "控制"), ("(MANUAL)", ""),
    ):
        text = text.replace(raw, clean)
    return re.sub(r"\s{2,}", " ", text).strip(" ·:-")


def extract_track_fallback_pose(tracks: Iterable[Any], robot_ip: str) -> Optional[Dict[str, float]]:
    """Return initial pose dict of the track matching robot_ip for relocalization prior fallback."""
    ip = (robot_ip or "").strip()
    for tr in tracks:
        if (getattr(tr, "robot_ip", "") or "").strip() == ip:
            return {"x": float(tr.init_x), "y": float(tr.init_y), "yaw": float(tr.init_yaw)}
    return None


def format_robot_state_tags(robot_state: Dict[str, Any]) -> str:
    """Format plain Chinese status summary for monitoring & mapping toolbars."""
    if not isinstance(robot_state, dict) or not robot_state:
        return ""
    parts: List[str] = []
    mode_cn = format_motion_state_cn(str(robot_state.get("motion_state") or ""), str(robot_state.get("active_dance") or ""))
    if mode_cn:
        parts.append(f"状态:{mode_cn}")
    nav_st = str(robot_state.get("nav_status") or "").upper()
    if nav_st in ("ACTIVE", "MOVING"):
        parts.append("正在前往目标")
    elif nav_st == "SUCCEEDED":
        parts.append("已到达")
    elif nav_st == "FAILED":
        parts.append("移动受阻")
    reloc = robot_state.get("relocalize_status") if isinstance(robot_state.get("relocalize_status"), dict) else {}
    if reloc.get("status") == "RUNNING":
        parts.append("定位校准中")
    faults = [f for f in (robot_state.get("active_faults") or []) if isinstance(f, dict)]
    if faults:
        parts.append("设备告警")
    return " | ".join(parts)


def evaluate_nav_alert(robot_state: Dict[str, Any]) -> Tuple[str, str, bool, str]:
    """Return (tone, badge_text, clear_goal, alert_message) for live navigation UI guards."""
    if not isinstance(robot_state, dict) or not robot_state:
        return "", "", False, ""
    if robot_state.get("safety_locked"):
        return "danger", "安全锁定", True, "机器人触发安全保护，请先解除异常状态"
    nav_mode = str(robot_state.get("nav_mode") or "").lower()
    nav_st = str(robot_state.get("nav_status") or "")
    nav_rsn = str(robot_state.get("nav_reason") or "")
    if nav_st == "FAILED":
        if nav_rsn == "LOC_LOST":
            if nav_mode == "mapping":
                return "", "", False, ""
            return "danger", "定位丢失", True, "机器人定位丢失，请点击「重定位」恢复定位"
        return "danger", "移动失败", True, "机器人前往目标失败，请检查前方路径"
    reloc = robot_state.get("relocalize_status") if isinstance(robot_state.get("relocalize_status"), dict) else {}
    if reloc.get("status") == "FAILED" and reloc.get("needs_manual"):
        return "warn", "需手动定位", True, "自动定位未完成，请在 2D 地图按住拖拽校准位置与朝向"
    faults = [f for f in (robot_state.get("active_faults") or []) if isinstance(f, dict)]
    if faults:
        return "warn", "设备告警", False, "机器人检测到异常告警，请在运行日志中查看"
    return "", "", False, ""


def format_nav_telemetry_line(
    state: Dict[str, Any], pose_tuple: Optional[Tuple[float, float, float]], rs: Dict[str, Any],
) -> str:
    """Format plain-language telemetry summary label text."""
    conf = state.get("localization_confidence")
    nav_raw = str(state.get("local_nav_status") or "").upper()
    nav_map = {"IDLE": "待命", "MOVING": "移动中", "ACTIVE": "移动中", "SUCCEEDED": "已到达", "FAILED": "未到达"}
    nav_st = nav_map.get(nav_raw, "待命" if not nav_raw else nav_raw)
    pose_s = f"({pose_tuple[0]:.2f}m, {pose_tuple[1]:.2f}m, {math.degrees(pose_tuple[2]):.0f}°)" if pose_tuple else "(--)"
    conf_s = f"{conf:.2f}" if isinstance(conf, (int, float)) else "-"
    rs_s = format_robot_state_tags(rs)
    return f"当前位置:{pose_s} | 定位置信度:{conf_s} | 运行:{nav_st}" + (f" | {rs_s}" if rs_s else "")


def colorize_point_cloud_z(pts_xyz: np.ndarray) -> Optional[np.ndarray]:
    """Generate bright cyan-to-amber float32 RGB array mapped cleanly by Z elevation."""
    if pts_xyz is None or len(pts_xyz) == 0:
        return None
    z = pts_xyz[:, 2].astype(np.float32)
    z_min = float(np.percentile(z, 2))
    z_max = float(np.percentile(z, 98))
    span = max(0.25, z_max - z_min)
    t = np.clip((z - z_min) / span, 0.0, 1.0)
    rgb = np.empty((len(pts_xyz), 3), dtype=np.float32)
    rgb[:, 0] = np.clip(0.15 + 0.85 * t, 0.0, 1.0)
    rgb[:, 1] = np.clip(0.88 - 0.28 * np.abs(t - 0.45), 0.0, 1.0)
    rgb[:, 2] = np.clip(0.98 - 0.78 * t, 0.0, 1.0)
    return rgb


class MappingCloudAccumulator:
    """Thread-safe incremental 3D voxel accumulator with fast 1D key dedup and automatic floor leveling."""

    def __init__(self, voxel_size: float = 0.08, max_points: int = 150000) -> None:
        self._lock = threading.RLock()
        self._init_voxel = max(0.02, float(voxel_size))
        self._voxel = self._init_voxel
        self._max_points = max(1000, int(max_points))
        self._pts = np.empty((0, 3), dtype=np.float32)
        self._level_tf: PlaneLevelingTransform = PlaneLevelingTransform.identity()
        self._level_locked_at: int = 0

    @property
    def point_count(self) -> int:
        with self._lock:
            return len(self._pts)

    @property
    def level_transform(self) -> PlaneLevelingTransform:
        with self._lock:
            return self._level_tf

    def get_raw_points(self) -> np.ndarray:
        """Return a copy of accumulated ROS-frame XYZ points prior to floor leveling."""
        with self._lock:
            return self._pts.copy()

    def clear(self) -> None:
        with self._lock:
            self._voxel = self._init_voxel
            self._pts = np.empty((0, 3), dtype=np.float32)
            self._level_tf = PlaneLevelingTransform.identity()
            self._level_locked_at = 0

    def transform_pose(self, pose: Optional[Dict[str, Any]]) -> Optional[Tuple[float, float, float]]:
        """Transform raw ROS pose dict (x, y, z, yaw, q) into the leveled stage frame."""
        if not isinstance(pose, dict) or "x" not in pose or "y" not in pose:
            return None
        q = pose.get("q") if isinstance(pose.get("q"), (list, tuple)) else None
        with self._lock:
            return self._level_tf.transform_pose(
                float(pose["x"]), float(pose["y"]), float(pose.get("z", 0.0) or 0.0), float(pose.get("yaw", 0.0) or 0.0), q,
            )

    @staticmethod
    def _dedup(pts: np.ndarray, voxel_size: float) -> np.ndarray:
        keys = np.round(pts / float(voxel_size)).astype(np.int64)
        if len(keys) == 0:
            return pts
        lo, hi = int(keys.min()), int(keys.max())
        if lo >= -1_000_000 and hi <= 1_000_000:
            shifted = keys + 1_048_576
            packed = (shifted[:, 0] << 42) | (shifted[:, 1] << 21) | shifted[:, 2]
            _, idx = np.unique(packed, return_index=True)
        else:
            _, idx = np.unique(keys, axis=0, return_index=True)
        idx.sort()
        return pts[idx]

    @staticmethod
    def _clean_points(pts: Optional[np.ndarray]) -> Optional[np.ndarray]:
        if pts is None or len(pts) == 0:
            return None
        raw = np.asarray(pts, dtype=np.float32)
        if raw.ndim != 2 or raw.shape[1] < 3:
            return None
        raw = raw[:, :3]
        valid = np.isfinite(raw).all(axis=1) & (np.abs(raw[:, 0]) <= 80.0) & (np.abs(raw[:, 1]) <= 80.0) & (np.abs(raw[:, 2]) <= 15.0)
        raw = raw[valid]
        return raw if len(raw) > 0 else None

    def _maybe_update_level_tf(self) -> None:
        cnt = len(self._pts)
        for th in (400, 2000, 8000, 25000, 60000):
            if cnt >= th and self._level_locked_at < th:
                self._level_tf = estimate_floor_leveling(self._pts)
                self._level_locked_at = th

    def _cap_points(self, pts: np.ndarray) -> np.ndarray:
        merged = self._dedup(pts, self._voxel) if len(pts) > self._max_points else pts
        while len(merged) > self._max_points and self._voxel < 2.0:
            self._voxel *= 1.3
            merged = self._dedup(merged, self._voxel)
        if len(merged) > self._max_points:
            step = (len(merged) + self._max_points - 1) // self._max_points
            merged = merged[::step][: self._max_points]
        return np.ascontiguousarray(merged, dtype=np.float32)

    def set_points(self, pts: Optional[np.ndarray]) -> np.ndarray:
        arr = self._clean_points(pts)
        with self._lock:
            if arr is None:
                return self._level_tf.transform_points(self._pts)
            self._pts = self._cap_points(arr)
            self._maybe_update_level_tf()
            return self._level_tf.transform_points(self._pts)

    def add_points(self, pts: Optional[np.ndarray]) -> np.ndarray:
        arr = self._clean_points(pts)
        with self._lock:
            if arr is None:
                return self._level_tf.transform_points(self._pts)
            combined = arr if len(self._pts) == 0 else np.vstack((self._pts, arr))
            merged = self._dedup(combined, self._voxel)
            self._pts = self._cap_points(merged)
            self._maybe_update_level_tf()
            return self._level_tf.transform_points(self._pts)
