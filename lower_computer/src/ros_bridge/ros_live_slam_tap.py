# @file: src/ros_bridge/ros_live_slam_tap.py
# @brief: ROS-rate-driven live odometry/path/scan/PointCloud2 tap with SSE backpressure and compact Float32 binary cache.
# @exports: RosLiveSlamTap

from __future__ import annotations

import base64
import json
import math
import os
import shlex
import signal
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from src.config.agent_logger import log_agent_event
from src.ros_bridge.ros_runtime_discovery import RosRuntimeDiscovery
from src.ros_bridge.ros_slam_tap_worker import ROSPY_WORKER_CODE


_TERMINAL_NAV_STATUSES = frozenset({"IDLE", "SUCCEEDED", "REACHED", "ARRIVED", "CANCELLED", "CANCELED", "FAILED", "ABORTED", "ERROR"})


class RosLiveSlamTap:
    """Streams live ROS pose/path/scan at actual ROS publish rate and serves compact Float32 cloud buffers."""

    def __init__(self, discovery: RosRuntimeDiscovery) -> None:
        self.discovery = discovery
        self._cond = threading.Condition()
        self._state_seq: int = 0
        self._cloud_seq: int = 0
        self._path_seq: int = 0
        self._cleared_path_seq: int = 0
        self._point_count: int = 0
        self._cloud_bytes: bytes = b""
        self._needs_relocalization: bool = False
        self._latest_state: Dict[str, Any] = {
            "ros_available": False, "state_seq": 0, "cloud_seq": 0, "point_count": 0,
            "pose": None, "localization_confidence": None, "localization_delay_ms": None,
            "local_nav_status": None, "global_path": [], "scan_xy": [], "cmd_vel": None, "cmd_vel_nz": False, "tap_mode": "idle",
            "needs_relocalization": False, "topics": {}, "robot_state": {}, "reason": "尚未启动实时 ROS 监听",
        }
        self._last_good_pose: Optional[Dict[str, float]] = None
        self._confidence_seen: bool = False
        self._proc: Optional[subprocess.Popen[str]] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._stop_req, self._proc_lock = threading.Event(), threading.Lock()
        self._mapping_mode, self._started_mono, self._last_rx_mono, self._last_pose_mono = False, 0.0, 0.0, 0.0

    @property
    def mapping_mode(self) -> bool:
        return self._mapping_mode

    def is_stale(self, stale_after_s: float = 10.0) -> bool:
        if not self.is_streaming() or self._started_mono <= 0.0:
            return False
        ref = max(self._last_rx_mono, self._started_mono)
        return (time.monotonic() - ref) >= float(stale_after_s)

    def start(self, mapping_mode: bool = False) -> bool:
        """Start native onboard rospy subscriber worker in resolved ROS shell."""
        with self._proc_lock:
            self._stop_proc_locked()
            ep = self.discovery.discover_topics(force=False)
            cfg = json.dumps({
                "odom": ep.odom_topic, "cloud": ep.cloud_topic, "scan": ep.scan_topic,
                "path": ep.global_path_topic, "status": ep.nav_status_topic, "cmd_vel": ep.cmd_vel_topic,
                "conf": ep.confidence_topic, "delay": ep.delay_topic,
                "mapping_mode": bool(mapping_mode),
            })
            cmd = self.discovery.wrap_ros_cmd(f"python3 -c {shlex.quote(ROSPY_WORKER_CODE)} {shlex.quote(cfg)}")
            if "rospy" not in cmd:
                return False
            import shutil
            from pathlib import Path
            has_env = shutil.which("rostopic") is not None or Path(self.discovery.cfg.navctl_bin).exists()
            if not has_env and self.discovery.current.shell_mode != "docker_exec":
                with self._cond:
                    self._latest_state["tap_mode"] = "cli_sync"
                    self._latest_state["topics"] = ep.to_dict()
                return False
            try:
                stop_ev = threading.Event()
                self._stop_req = stop_ev
                self._mapping_mode = bool(mapping_mode)
                self._started_mono = time.monotonic()
                self._last_rx_mono = 0.0
                self._last_pose_mono = 0.0
                popen_kw: Dict[str, Any] = {"shell": True, "stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL, "text": True, "bufsize": 1}
                if os.name == "posix":
                    popen_kw["start_new_session"] = True
                proc = subprocess.Popen(cmd, **popen_kw)
                self._proc = proc
                with self._cond:
                    self._cloud_seq = self._path_seq = self._cleared_path_seq = self._point_count = 0
                    self._cloud_bytes = b""
                    self._state_seq += 1
                    self._latest_state.update({
                        "state_seq": self._state_seq, "cloud_seq": 0, "point_count": 0,
                        "pose": None, "global_path": [], "scan_xy": [], "mapping_mode": bool(mapping_mode),
                    })
                    self._cond.notify_all()
                self._reader_thread = threading.Thread(target=self._read_loop, args=(proc, stop_ev), daemon=True, name="RosSlamTapReader")
                self._reader_thread.start()
                with self._cond:
                    self._latest_state.update({"tap_mode": "rospy_stream", "topics": ep.to_dict(), "reason": ""})
                return True
            except Exception as ex:
                self._started_mono = 0.0
                log_agent_event("SLAM_TAP", f"rospy tap start failed: {ex}", ok=False)
                with self._cond:
                    self._latest_state.update({"tap_mode": "cli_fallback", "reason": f"rospy tap 启动失败，将使用 CLI 查询: {ex}"})
                return False

    def stop(self, clear_pose: bool = False) -> None:
        with self._proc_lock:
            self._stop_proc_locked()
            self._mapping_mode, self._started_mono, self._last_rx_mono, self._last_pose_mono = False, 0.0, 0.0, 0.0
            with self._cond:
                self._cloud_seq = self._path_seq = self._cleared_path_seq = self._point_count = 0
                self._cloud_bytes = b""
                if clear_pose:
                    self._state_seq += 1
                    self._latest_state.update({"state_seq": self._state_seq, "cloud_seq": 0, "point_count": 0, "pose": None, "global_path": [], "scan_xy": []})
                self._cond.notify_all()

    def _stop_proc_locked(self) -> None:
        self._stop_req.set()
        if self._proc is not None:
            for sig_name, fn in (("SIGTERM", self._proc.terminate), ("SIGKILL", self._proc.kill)):
                try:
                    if os.name == "posix":
                        os.killpg(os.getpgid(self._proc.pid), getattr(signal, sig_name))
                    else:
                        fn()
                    self._proc.wait(timeout=0.8)
                    break
                except Exception:
                    try:
                        fn()
                        self._proc.wait(timeout=0.3)
                        break
                    except Exception:
                        pass
            self._proc = None
        with self._cond:
            self._cond.notify_all()

    def is_streaming(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def _read_loop(self, proc: Optional[subprocess.Popen[str]], stop_ev: threading.Event) -> None:
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            if stop_ev.is_set():
                break
            s = line.strip()
            if s.startswith("S:"):
                try:
                    p = json.loads(s[2:])
                    now_m = time.monotonic()
                    self._last_rx_mono = now_m
                    if isinstance(p.get("pose"), dict) and "x" in p["pose"]:
                        self._last_pose_mono = now_m
                    self.push_external_frame(pose=p.get("pose"), confidence=p.get("localization_confidence"), delay_ms=p.get("localization_delay_ms"), nav_status=p.get("local_nav_status"), global_path=p.get("global_path"), path_seq=p.get("path_seq"), scan_xy=p.get("scan_xy"), cmd_vel=p.get("cmd_vel"), cmd_vel_nz=p.get("cmd_vel_nz"), ros_available=True, tap_mode="rospy_stream")
                except Exception:
                    pass
            elif s.startswith("C:"):
                try:
                    _, seq_s, cnt_s, b64 = s.split(":", 3)
                    self._last_rx_mono = time.monotonic()
                    self.push_cloud_bytes(base64.b64decode(b64), int(cnt_s), cloud_seq=int(seq_s))
                except Exception:
                    pass

    def push_external_frame(
        self, pose: Optional[Dict[str, float]] = None, confidence: Optional[float] = None,
        delay_ms: Optional[float] = None, nav_status: Optional[str] = None,
        global_path: Optional[List[List[float]]] = None, scan_xy: Optional[List[List[float]]] = None,
        ros_available: bool = True, tap_mode: str = "cli_sync", reason: str = "",
        cmd_vel: Optional[List[float]] = None, cmd_vel_nz: Optional[bool] = None,
        path_seq: Optional[int] = None,
    ) -> int:
        with self._cond:
            self._state_seq += 1
            if confidence is not None and tap_mode in ("rospy_stream", "cli_sync"): self._confidence_seen = True
            if isinstance(pose, dict) and "x" in pose and "y" in pose:
                if (confidence is not None and float(confidence) >= 0.65) or (not self._confidence_seen and confidence is None):
                    self._last_good_pose = {"x": float(pose["x"]), "y": float(pose["y"]), "yaw": float(pose.get("yaw", 0.0))}
            if path_seq is not None: self._path_seq = max(self._path_seq, int(path_seq))
            nav_up = str(nav_status or "").strip().upper()
            if nav_up in _TERMINAL_NAV_STATUSES:
                self._cleared_path_seq = max(self._cleared_path_seq, self._path_seq)
                eff_path = []
            elif path_seq is not None and int(path_seq) <= self._cleared_path_seq:
                eff_path = []
            else:
                eff_path = global_path if global_path is not None else self._latest_state.get("global_path", [])
            self._latest_state.update({
                "ros_available": ros_available, "state_seq": self._state_seq, "cloud_seq": self._cloud_seq,
                "point_count": self._point_count, "pose": pose, "localization_confidence": confidence,
                "localization_delay_ms": delay_ms, "local_nav_status": nav_status, "needs_relocalization": self._needs_relocalization,
                "global_path": eff_path, "scan_xy": scan_xy if scan_xy is not None else self._latest_state.get("scan_xy", []),
                "tap_mode": tap_mode, "topics": self.discovery.current.to_dict(), "reason": reason,
            })
            if cmd_vel is not None: self._latest_state["cmd_vel"] = cmd_vel
            if cmd_vel_nz is not None: self._latest_state["cmd_vel_nz"] = bool(cmd_vel_nz)
            self._cond.notify_all()
            return self._state_seq

    def set_needs_relocalization(self, flag: bool, clear_pose: bool = False) -> int:
        with self._cond:
            self._needs_relocalization = bool(flag)
            self._state_seq += 1
            self._latest_state["state_seq"] = self._state_seq
            self._latest_state["needs_relocalization"] = self._needs_relocalization
            if clear_pose:
                self._last_good_pose = None
                self._latest_state["pose"] = None
            self._cond.notify_all()
            return self._state_seq

    def set_robot_state(self, robot_state: Dict[str, Any]) -> int:
        clean = dict(robot_state)
        with self._cond:
            if (
                self._latest_state.get("robot_state") == clean
                and self._latest_state.get("needs_relocalization") == self._needs_relocalization
            ):
                return self._state_seq
            self._state_seq += 1
            self._latest_state["state_seq"] = self._state_seq
            self._latest_state["needs_relocalization"] = self._needs_relocalization
            self._latest_state["robot_state"] = clean
            self._cond.notify_all()
            return self._state_seq

    def get_last_good_pose(self) -> Optional[Dict[str, float]]:
        with self._cond:
            return dict(self._last_good_pose) if self._last_good_pose else None

    def has_confidence_telemetry(self) -> bool:
        with self._cond:
            return self._confidence_seen

    def push_cloud_bytes(self, raw_float32_xyz: bytes, point_count: Optional[int] = None, cloud_seq: Optional[int] = None) -> int:
        cnt = point_count if point_count is not None else len(raw_float32_xyz) // 12
        with self._cond:
            self._cloud_seq = cloud_seq if cloud_seq is not None else (self._cloud_seq + 1)
            self._point_count, self._cloud_bytes = cnt, raw_float32_xyz
            self._state_seq += 1
            self._latest_state.update({"state_seq": self._state_seq, "cloud_seq": self._cloud_seq, "point_count": cnt})
            self._cond.notify_all()
            return self._cloud_seq

    def push_points_list(self, xyz_points: List[Tuple[float, float, float]]) -> int:
        if not xyz_points:
            return self._cloud_seq
        return self.push_cloud_bytes(b"".join(struct.pack("<fff", float(x), float(y), float(z)) for x, y, z in xyz_points), len(xyz_points))

    def clear_nav_path(self) -> None:
        """Clear cached global_path and local_nav_status and suppress stale latched paths."""
        with self._cond:
            self._cleared_path_seq = max(self._cleared_path_seq, self._path_seq)
            self._latest_state["global_path"] = []
            self._latest_state["local_nav_status"] = None
            self._latest_state["cmd_vel"] = None
            self._latest_state["cmd_vel_nz"] = False
            self._state_seq += 1
            self._latest_state["state_seq"] = self._state_seq
            self._cond.notify_all()

    def get_live_state(self) -> Dict[str, Any]:
        with self._cond:
            return dict(self._latest_state)

    def wait_for_update(self, last_seq: int, timeout_s: float = 2.0) -> Tuple[int, Dict[str, Any]]:
        with self._cond:
            if self._state_seq <= last_seq:
                self._cond.wait(timeout=timeout_s)
            return self._state_seq, dict(self._latest_state)

    def get_live_cloud_bytes(self, since_seq: int = 0, max_points: int = 120000) -> Tuple[int, int, bytes]:
        with self._cond:
            if self._cloud_seq == 0 or (since_seq > 0 and self._cloud_seq <= since_seq):
                return self._cloud_seq, 0, b""
            raw, cnt = self._cloud_bytes, self._point_count
            if cnt > max_points > 0:
                step = (cnt + max_points - 1) // max_points
                chunks = [raw[i * 12 : (i + 1) * 12] for i in range(0, cnt, step)][:max_points]
                raw = b"".join(chunks)
                cnt = len(chunks)
            return self._cloud_seq, cnt, raw
