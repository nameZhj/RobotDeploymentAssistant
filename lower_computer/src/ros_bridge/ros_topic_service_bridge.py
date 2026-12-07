# @file: src/ros_bridge/ros_topic_service_bridge.py
# @brief: Authentic ROS 1.17.4 topic/TF/service bridge without synthetic or demo telemetry.
# @exports: RosTelemetrySnapshot, RosTopicServiceBridge

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import shutil
import socket
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlparse

from src.config.ros_env_config import ROS_SERVICES, ROS_TOPICS, RosEnvConfig
from src.config.shell_utils import run_shell_command
from src.ros_bridge.ros_inproc_helper import (
    call_service_inproc, inproc_available, post_nav_web_api,
    publish_pose_stamped_inproc, publish_pose_with_cov_inproc, publish_twist_inproc,
)
from src.ros_bridge.ros_nav_diagnostics import RosNavDiagnostics
from src.ros_bridge.ros_runtime_discovery import RosRuntimeDiscovery


@dataclass
class RosTelemetrySnapshot:
    """Real snapshot read from ROS topics and TF; fields remain None when ROS is unavailable."""

    ros_available: bool
    master_reachable: bool
    pose: Optional[Tuple[float, float, float]] = None
    localization_confidence: Optional[float] = None
    localization_delay_ms: Optional[float] = None
    local_nav_status: Optional[str] = None
    cmd_vel: Optional[Tuple[float, float, float]] = None
    reason: str = ""
    pose_z: float = 0.0
    pose_quat: Optional[Tuple[float, float, float, float]] = None

    def pose_dict(self) -> Optional[Dict[str, Any]]:
        if not self.pose:
            return None
        d: Dict[str, Any] = {"x": self.pose[0], "y": self.pose[1], "z": self.pose_z, "yaw": self.pose[2]}
        if self.pose_quat is not None:
            d["q"] = [self.pose_quat[0], self.pose_quat[1], self.pose_quat[2], self.pose_quat[3]]
        return d

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ros_available": self.ros_available, "master_reachable": self.master_reachable,
            "pose": self.pose_dict(), "localization_confidence": self.localization_confidence,
            "localization_delay_ms": self.localization_delay_ms, "local_nav_status": self.local_nav_status,
            "cmd_vel": {"vx": self.cmd_vel[0], "vy": self.cmd_vel[1], "vyaw": self.cmd_vel[2]} if self.cmd_vel else None,
            "reason": self.reason,
        }


ShellRunner = Callable[[str, float], Tuple[int, str, str]]


def _default_shell_runner(cmd: str, timeout_s: float) -> Tuple[int, str, str]:
    return run_shell_command(cmd, timeout_s)


def _yaw_to_quat_zw(yaw: float) -> Tuple[float, float]:
    return math.sin(yaw * 0.5), math.cos(yaw * 0.5)


class RosTopicServiceBridge:
    """Interfaces with real ROS 1.17.4 topics, TF, and TEB services per 下位机ros信息."""

    def __init__(
        self,
        cfg: Optional[RosEnvConfig] = None,
        shell_runner: Optional[ShellRunner] = None,
        master_checker: Optional[Callable[[], bool]] = None,
        use_navctl_shell: bool = False,
    ) -> None:
        self.cfg = cfg or RosEnvConfig()
        self._shell = shell_runner or _default_shell_runner
        self._use_navctl_shell = bool(use_navctl_shell)
        self._master_check_fn = master_checker
        self.discovery = RosRuntimeDiscovery(self.cfg, self._shell, use_navctl_shell=use_navctl_shell)
        self.diagnostics = RosNavDiagnostics(
            self.cfg, self._shell, use_navctl_shell=use_navctl_shell, discovery=self.discovery
        )
        self._vel_lock = threading.Lock()
        self._vel_stop = threading.Event()
        self._vel_thread: Optional[threading.Thread] = None

    def _use_inproc_ros(self) -> bool:
        return (
            self._shell is _default_shell_runner
            and not self._use_navctl_shell
            and self.discovery._resolve_shell_mode() == "direct"
            and inproc_available()
        )

    def is_ros_master_reachable(self) -> bool:
        if self._master_check_fn is not None:
            return bool(self._master_check_fn())
        uri = os.environ.get("ROS_MASTER_URI", self.cfg.ros_master_uri)
        parsed = urlparse(uri)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 11311
        try:
            with socket.create_connection((host, port), timeout=0.4):
                return True
        except OSError:
            return False

    def has_rostopic_cli(self) -> bool:
        return shutil.which("rostopic") is not None

    def _check_ready(self) -> Optional[str]:
        if not self.is_ros_master_reachable():
            return f"ROS Master ({self.cfg.ros_master_uri}) 不可达"
        if self._shell is _default_shell_runner:
            mode = self.discovery._resolve_shell_mode()
            if mode == "navctl_shell" and not Path(self.cfg.navctl_bin).exists():
                return f"未找到 {self.cfg.navctl_bin}，无法进入 ROS 容器环境"
            if mode == "direct" and not self.has_rostopic_cli():
                return "未检测到 rostopic/rosservice CLI 工具（需在 ROS 1.17.4 或 navctl/docker 环境中运行）"
        return None

    def read_telemetry_snapshot(self) -> RosTelemetrySnapshot:
        err = self._check_ready()
        if err:
            return RosTelemetrySnapshot(ros_available=False, master_reachable=False, reason=err)

        ep = self.discovery.discover_topics()
        topics = ep.all_topics or {}
        prefer_tf = ("/tf" in topics) or ("/tf_static" in topics)
        pose_full = self.diagnostics.read_tf_map_to_base_link_full() if prefer_tf else None
        if pose_full is None and (not topics or ep.odom_topic in topics):
            pose_full = self._echo_odometry_pose_full(ep.odom_topic)
        if pose_full is None and not prefer_tf:
            pose_full = self.diagnostics.read_tf_map_to_base_link_full()
        pose, pose_z, pose_q = ((pose_full[0], pose_full[1], pose_full[2]), pose_full[3], pose_full[4]) if pose_full is not None else (None, 0.0, None)
        conf = self._echo_float_topic(ep.confidence_topic) if (not topics or ep.confidence_topic in topics) else None
        delay = self._echo_float_topic(ep.delay_topic) if (not topics or ep.delay_topic in topics) else None
        nav_st = self._echo_string_topic(ep.nav_status_topic) if (not topics or ep.nav_status_topic in topics) else None
        cmd_v = self.diagnostics.read_cmd_vel() if (not topics or ep.cmd_vel_topic in topics) else None
        return RosTelemetrySnapshot(
            ros_available=True, master_reachable=True, pose=pose, localization_confidence=conf,
            localization_delay_ms=delay, local_nav_status=nav_st, cmd_vel=cmd_v,
            reason="" if pose is not None else f"已连接 ROS Master，等待 {ep.odom_topic} 或 TF map->base_link 发布",
            pose_z=pose_z, pose_quat=pose_q,
        )

    def _echo_odometry_pose_full(self, topic: str = "") -> Optional[Tuple[float, float, float, float, Optional[Tuple[float, float, float, float]]]]:
        use_topic = topic or self.discovery.current.odom_topic
        rc, out, _ = self.diagnostics.run_ros_cmd(f"rostopic echo -n 1 {use_topic}", 2.5)
        if rc != 0 or not out:
            return None
        mx = re.search(r"position:\s*\n\s*x:\s*([-0-9.eE+]+)\s*\n\s*y:\s*([-0-9.eE+]+)(?:\s*\n\s*z:\s*([-0-9.eE+]+))?", out)
        mq = re.search(r"orientation:\s*\n\s*x:\s*([-0-9.eE+]+)\s*\n\s*y:\s*([-0-9.eE+]+)\s*\n\s*z:\s*([-0-9.eE+]+)\s*\n\s*w:\s*([-0-9.eE+]+)", out)
        if not mx:
            return None
        x, y, z = float(mx.group(1)), float(mx.group(2)), float(mx.group(3) or 0.0)
        yaw, quat = 0.0, None
        if mq:
            qx, qy, qz, qw = float(mq.group(1)), float(mq.group(2)), float(mq.group(3)), float(mq.group(4))
            yaw = math.atan2(2.0 * (qw * qz + qx * qy), 1.0 - 2.0 * (qy * qy + qz * qz))
            quat = (qx, qy, qz, qw)
        return (x, y, yaw, z, quat)

    def _echo_odometry_pose(self, topic: str = "") -> Optional[Tuple[float, float, float]]:
        full = self._echo_odometry_pose_full(topic)
        return (full[0], full[1], full[2]) if full is not None else None

    def _echo_float_topic(self, topic: str) -> Optional[float]:
        rc, out, _ = self.diagnostics.run_ros_cmd(f"rostopic echo -n 1 {topic}", 2.0)
        if rc != 0:
            return None
        m = re.search(r"data:\s*([-0-9.eE+]+)", out)
        return float(m.group(1)) if m else None

    def _echo_string_topic(self, topic: str) -> Optional[str]:
        rc, out, _ = self.diagnostics.run_ros_cmd(f"rostopic echo -n 1 {topic}", 2.0)
        if rc != 0:
            return None
        m = re.search(r"data:\s*['\"]?([^\r\n'\"]+)['\"]?", out)
        return m.group(1).strip() if m else None

    def publish_nav_goal(self, x: float, y: float, yaw: float, frame_id: str = "map", force_cli: bool = False, bypass_web: bool = False) -> Dict[str, Any]:
        err = self._check_ready()
        if err:
            return {"ok": False, "ros_available": False, "reason": err}
        topic = self.discovery.discover_topics().goal_topic
        if not force_cli and self._use_inproc_ros():
            if not bypass_web:
                ok_w, _, _ = post_nav_web_api("/goal", {"x": round(float(x), 3), "y": round(float(y), 3), "yaw": round(float(yaw), 4)})
                if ok_w:
                    return {"ok": True, "ros_available": True, "topic": "nav_web:8095/goal", "goal": {"x": x, "y": y, "yaw": yaw, "frame_id": frame_id}, "stdout": "", "reason": ""}
            ok, _ = publish_pose_stamped_inproc(topic, x, y, yaw, frame_id)
            if ok:
                return {"ok": True, "ros_available": True, "topic": topic, "goal": {"x": x, "y": y, "yaw": yaw, "frame_id": frame_id}, "stdout": "", "reason": ""}
        qz, qw = _yaw_to_quat_zw(yaw)
        yaml_msg = f"{{header: {{frame_id: '{frame_id}'}}, pose: {{position: {{x: {x:.4f}, y: {y:.4f}, z: 0.0}}, orientation: {{x: 0.0, y: 0.0, z: {qz:.6f}, w: {qw:.6f}}}}}}}"
        rc, out, err_s = self.diagnostics.run_ros_cmd(f"rostopic pub -1 {topic} {ROS_TOPICS['move_base_goal']['type']} \"{yaml_msg}\"", 5.0)
        return {"ok": rc == 0, "ros_available": True, "topic": topic, "goal": {"x": x, "y": y, "yaw": yaw, "frame_id": frame_id}, "stdout": out, "reason": "" if rc == 0 else (err_s or f"rostopic pub 退出码 {rc}")}

    def publish_initial_pose(
        self, x: float, y: float, yaw: float, frame_id: str = "map", xy_var: float = 0.25, yaw_var: float = 0.25, force_cli: bool = False,
    ) -> Dict[str, Any]:
        err = self._check_ready()
        if err:
            return {"ok": False, "ros_available": False, "reason": err}
        topic = self.discovery.discover_topics().initialpose_topic
        if not force_cli and self._use_inproc_ros():
            ok_w, _, _ = post_nav_web_api("/initialpose", {"x": round(float(x), 3), "y": round(float(y), 3), "yaw": round(float(yaw), 4)})
            if ok_w:
                return {"ok": True, "ros_available": True, "topic": "nav_web:8095/initialpose", "stdout": "", "reason": ""}
            ok, _ = publish_pose_with_cov_inproc(topic, x, y, yaw, frame_id, xy_var, yaw_var)
            if ok:
                return {"ok": True, "ros_available": True, "topic": topic, "stdout": "", "reason": ""}
        qz, qw = _yaw_to_quat_zw(yaw)
        cov = [0.0] * 36
        cov[0], cov[7], cov[14], cov[21], cov[28], cov[35] = float(xy_var), float(xy_var), 0.05, 0.01, 0.01, float(yaw_var)
        cov_s = "[" + ", ".join(f"{v:.4g}" for v in cov) + "]"
        yaml_msg = f"{{header: {{frame_id: '{frame_id}'}}, pose: {{pose: {{position: {{x: {x:.4f}, y: {y:.4f}, z: 0.0}}, orientation: {{x: 0.0, y: 0.0, z: {qz:.6f}, w: {qw:.6f}}}}}, covariance: {cov_s}}}}}"
        rc, out, err_s = self.diagnostics.run_ros_cmd(f"rostopic pub -1 {topic} {ROS_TOPICS['initialpose']['type']} \"{yaml_msg}\"", 5.0)
        return {"ok": rc == 0, "ros_available": True, "topic": topic, "stdout": out, "reason": "" if rc == 0 else (err_s or f"rostopic pub 退出码 {rc}")}

    def _publish_cmd_vel_once(self, vx: float, vy: float, vyaw: float) -> Tuple[bool, str, str]:
        if self._use_inproc_ros():
            topic = self.discovery.current.cmd_vel_topic
            ok, err_s = publish_twist_inproc(topic, vx, vy, vyaw)
            return ok, topic, err_s
        topic = self.discovery.discover_topics().cmd_vel_topic
        yaml_msg = f"{{linear: {{x: {vx:.4f}, y: {vy:.4f}, z: 0.0}}, angular: {{x: 0.0, y: 0.0, z: {vyaw:.4f}}}}}"
        cmd = f"rostopic pub -1 {topic} {ROS_TOPICS['cmd_vel']['type']} \"{yaml_msg}\""
        rc, out, err_s = self.diagnostics.run_ros_cmd(cmd, 3.0)
        return rc == 0, topic, ("" if rc == 0 else (err_s or out or f"rostopic pub cmd_vel 退出码 {rc}"))

    def stop_cmd_vel(self) -> Dict[str, Any]:
        with self._vel_lock:
            self._vel_stop.set()
            prev = self._vel_thread
            self._vel_thread = None
        if prev is not None and prev.is_alive() and prev is not threading.current_thread():
            prev.join(timeout=0.5)
        err = self._check_ready()
        if err:
            return {"ok": False, "ros_available": False, "reason": err}
        ok, topic, reason = self._publish_cmd_vel_once(0.0, 0.0, 0.0)
        return {"ok": ok, "ros_available": True, "topic": topic, "cmd_vel": {"vx": 0.0, "vy": 0.0, "vyaw": 0.0}, "reason": reason}

    def publish_cmd_vel(self, vx: float, vy: float, vyaw: float, duration_s: float = 0.0) -> Dict[str, Any]:
        err = self._check_ready()
        if err:
            return {"ok": False, "ros_available": False, "reason": err}
        with self._vel_lock:
            self._vel_stop.set()
            prev = self._vel_thread
            self._vel_thread = None
        if prev is not None and prev.is_alive() and prev is not threading.current_thread():
            prev.join(timeout=0.5)

        ok, topic, reason = self._publish_cmd_vel_once(vx, vy, vyaw)
        dur = max(0.0, min(10.0, float(duration_s)))
        if ok and dur > 0.12 and (abs(vx) > 1e-4 or abs(vy) > 1e-4 or abs(vyaw) > 1e-4):
            stop_ev = threading.Event()
            with self._vel_lock:
                self._vel_stop = stop_ev
                def _hold_loop() -> None:
                    deadline = time.monotonic() + dur
                    while not stop_ev.wait(0.1) and time.monotonic() < deadline:
                        self._publish_cmd_vel_once(vx, vy, vyaw)
                    if not stop_ev.is_set():
                        self._publish_cmd_vel_once(0.0, 0.0, 0.0)
                t = threading.Thread(target=_hold_loop, daemon=True, name="RosVelHold")
                self._vel_thread = t
                t.start()
        return {
            "ok": ok,
            "ros_available": True,
            "topic": topic,
            "cmd_vel": {"vx": vx, "vy": vy, "vyaw": vyaw, "duration": dur},
            "reason": reason,
        }

    def cancel_planning(self) -> Dict[str, Any]:
        err = self._check_ready()
        if err:
            return {"ok": False, "ros_available": False, "reason": err}
        srv = ROS_SERVICES["cancel_planning"]
        if self._use_inproc_ros():
            ok_w, _, _ = post_nav_web_api("/cancel", {}, timeout_s=0.35)
            ok, out, err_s = call_service_inproc(srv, 0.4)
            return {"ok": ok or ok_w, "ros_available": True, "service": srv, "stdout": out, "reason": "" if (ok or ok_w) else err_s}
        rc, out, err_s = self.diagnostics.run_ros_cmd(f"rosservice call {srv}", 4.0)
        return {"ok": rc == 0, "ros_available": True, "service": srv, "stdout": out, "reason": "" if rc == 0 else (err_s or f"rosservice call 退出码 {rc}")}
