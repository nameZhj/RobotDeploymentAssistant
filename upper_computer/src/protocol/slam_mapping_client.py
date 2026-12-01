# @file: src/protocol/slam_mapping_client.py
# @brief: Thin upper-computer teleop SLAM client delegating lifecycle to lower computer and sharing homepage teleop commands.
# @exports: MappingSessionState, SlamMappingClient

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
import numpy as np

from src.core.diag_logger import log_diag_event
from src.core.paths import get_paths
from src.protocol.authority_state_machine import AuthorityStateMachine
from src.protocol.lrmp_codec import LrmpCodec
from src.protocol.robot_http_client import RobotHttpClient
from src.protocol.teleop_control import map_velocity_to_g1_command, parse_teleop_command


def _write_xyz_binary_pcd(out_path: Path, pts_xyz: np.ndarray) -> int:
    """Atomically write finite float32 XYZ points as a standard binary PCD v0.7 file."""
    arr = np.asarray(pts_xyz, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[1] < 3:
        return 0
    arr = arr[:, :3]
    arr = np.ascontiguousarray(arr[np.isfinite(arr).all(axis=1)], dtype="<f4")
    cnt = int(len(arr))
    if cnt <= 0:
        return 0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# .PCD v0.7 - Point Cloud Data file format\n"
        "VERSION 0.7\nFIELDS x y z\nSIZE 4 4 4\nTYPE F F F\nCOUNT 1 1 1\n"
        f"WIDTH {cnt}\nHEIGHT 1\nVIEWPOINT 0 0 0 1 0 0 0\nPOINTS {cnt}\nDATA binary\n"
    ).encode("ascii")
    tmp = out_path.with_name(f".{out_path.name}.tmp")
    with tmp.open("wb") as fp:
        fp.write(header)
        fp.write(arr.tobytes())
    tmp.replace(out_path)
    return cnt


@dataclass
class MappingSessionState:
    """Live state of an interactive real-robot teleop SLAM mapping session."""

    active: bool = False
    target_id: str = "A"
    robot_ip: str = ""
    mode: str = "HTTP_SSE"
    pose: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    point_count: int = 0
    cloud_seq: int = 0
    last_frame_sent: str = ""
    discovered_topics: Dict[str, Any] = field(default_factory=dict)
    last_save_meta: Dict[str, Any] = field(default_factory=dict)


class SlamMappingClient:
    """Thin SLAM teleop client: delegates posture/nav lifecycle to lower computer and reuses homepage commands."""

    def __init__(
        self,
        arbiter: Optional[AuthorityStateMachine] = None,
        frame_sender: Optional[Callable[[bytes], bool]] = None,
        http_client: Optional[RobotHttpClient] = None,
    ) -> None:
        self.arbiter = arbiter or AuthorityStateMachine()
        self._frame_sender = frame_sender
        self._http = http_client or RobotHttpClient(timeout_s=2.5)
        self.state = MappingSessionState()

    def start_mapping(self, target_id: str, robot_ip: str, map_name: str = "") -> Tuple[bool, str]:
        """Acquire MANUAL authority and ask lower computer to prepare posture and start mapping."""
        ip = (robot_ip or "").strip()
        if not ip:
            return False, "尚未配置机器人 Wi-Fi 局域网 IP，无法启动真实建图"
        res = self.arbiter.acquire_manual(target_id)
        if not res.allowed:
            return False, res.reason

        resp = self._http.start_mapping_session(ip, map_name=map_name, prepare_posture=True)
        if resp.status_code == 404:
            resp = self._http.navctl(ip, "restart mapping", prepare_posture=True)
        if not resp.ok:
            self.arbiter.apply_command(target_id, "RELEASE")
            log_diag_event("MAPPING_START", f"mapping/start failed: {resp.message}", ok=False, target=target_id, ip=ip, status=resp.status_code)
            return False, f"启动建图失败 ({resp.message})"

        post = resp.data.get("post_state") if isinstance(resp.data, dict) else {}
        if isinstance(post, dict):
            post_mode = str(post.get("mode") or post.get("state") or "").upper()
            if post_mode in ("PASSIVE", "ESTOP", "FAULT") or bool(post.get("safety_locked", False)):
                self.arbiter.apply_command(target_id, "RELEASE")
                log_diag_event("MAPPING_POST_DROP", f"robot entered {post_mode} after mapping start", ok=False, target=target_id, ip=ip, post=post)
                return False, f"建图启动后机器人进入异常/卸力态 ({post_mode})，请检查下位机诊断日志"

        disc = self._http.fetch_nav_discovery(ip)
        snap = self._http.fetch_slam_live_state(ip)
        p = snap.data.get("pose") if snap.ok else None
        pose = (float(p["x"]), float(p["y"]), float(p["yaw"])) if isinstance(p, dict) else (0.0, 0.0, 0.0)
        self.state = MappingSessionState(
            active=True,
            target_id=target_id.upper(),
            robot_ip=ip,
            mode="HTTP_SSE",
            pose=pose,
            point_count=int(snap.data.get("point_count", 0)) if snap.ok else 0,
            cloud_seq=int(snap.data.get("cloud_seq", 0)) if snap.ok else 0,
            last_frame_sent=f"{target_id.upper()}|GAIT",
            discovered_topics=dict(disc.data.get("endpoints") or {}) if disc.ok else {},
        )
        log_diag_event("MAPPING_START", "teleop mapping started cleanly", ok=True, target=target_id, ip=ip)
        return True, f"已进入真实 ROS 遥控建图 ({self.state.target_id} @ {ip})"

    def send_teleop_command(self, command_str: str) -> Tuple[bool, str]:
        """Send a homepage-style command string (e.g. 'FORWARD,2', 'TURN_LEFT,1', 'STAND', 'GAIT', 'PASSIVE')."""
        if not self.state.active:
            return False, "请先点击「启动建图」"
        cmd, params = parse_teleop_command(command_str)
        if cmd == "STOP":
            return self.send_teleop_stop(emergency=False)
        check = self.arbiter.apply_command(self.state.target_id, "MOVE" if params else cmd)
        if not check.allowed:
            self.arbiter.release_all([self.state.target_id])
            self.arbiter.apply_command(self.state.target_id, "MOVE" if params else cmd)

        resp = self._http.send_command(self.state.robot_ip, self.state.target_id, cmd, params, timeout_override=1.8)
        if not resp.ok:
            return False, f"遥控指令 {command_str} 下发失败: {resp.message}"
        raw = f"{self.state.target_id}|{','.join([cmd, *params])}"
        if self._frame_sender is not None:
            self._frame_sender((raw + "\n").encode("utf-8"))
        self.state.last_frame_sent = raw
        return True, raw

    def send_teleop_stop(self, emergency: bool = False) -> Tuple[bool, str]:
        """Mirror Web Console STOP behavior: soft /stop on key release; Spacebar sends STOP then STAND."""
        if not self.state.active:
            return False, "请先点击「启动建图」"
        stop_res = self._http.send_stop(self.state.robot_ip, emergency=emergency, timeout_override=2.0)
        if not emergency:
            self.state.last_frame_sent = f"{self.state.target_id}|STOP"
            return bool(stop_res.ok), stop_res.message or ("STOP 已下发" if stop_res.ok else "STOP 失败")
        if not stop_res.ok and stop_res.status_code == 0:
            return False, f"急停 STOP 失败: {stop_res.message}"
        stand_res = self._http.send_command(self.state.robot_ip, self.state.target_id, "STAND", [], timeout_override=2.0)
        self.state.last_frame_sent = f"{self.state.target_id}|STOP->STAND"
        ok = bool(stop_res.ok and stand_res.ok)
        return ok, stand_res.message or stop_res.message or ("急停 STOP->STAND 已下发" if ok else "急停失败")

    def send_teleop_move(self, vx: float, vy: float, vyaw: float, duration_s: float = 0.6) -> Tuple[bool, str]:
        """Map button velocity vector to canonical G1 homepage movement command."""
        _ = duration_s
        cmd_str = map_velocity_to_g1_command(vx, vy, vyaw)
        ok, msg = self.send_teleop_command(cmd_str)
        if ok:
            return True, msg
        if self._frame_sender is not None and not self.state.robot_ip:
            frame = LrmpCodec.encode_move(
                self.state.target_id, max(-1.0, min(1.0, vx)), max(-1.0, min(1.0, vy)), max(-1.0, min(1.0, vyaw)), 0.6
            )
            self._frame_sender(frame)
        return False, msg

    def fetch_live_cloud(self, since_seq: int = 0) -> Tuple[Optional[np.ndarray], int]:
        """Fetch latest real Float32 XYZ point cloud from lower computer when updated."""
        if not self.state.robot_ip:
            return None, since_seq
        resp = self._http.fetch_slam_live_cloud(self.state.robot_ip, since_seq=since_seq)
        if resp.status_code == 200 and resp.raw_bytes and len(resp.raw_bytes) >= 12:
            usable = len(resp.raw_bytes) - (len(resp.raw_bytes) % 12)
            pts = np.frombuffer(resp.raw_bytes[:usable], dtype=np.float32).reshape(-1, 3).copy()
            seq = int(resp.data.get("cloud_seq", since_seq + 1))
            self.state.cloud_seq = seq
            self.state.point_count = len(pts)
            return pts, seq
        return None, since_seq

    def save_live_map(
        self,
        map_name: str = "",
        finish_mapping: bool = True,
        remote_path: str = "",
        max_preview_points: int = 180000,
        local_raw_points: Optional[np.ndarray] = None,
    ) -> Path:
        """Finalize mapping on lower computer and save local cached cloud directly (0 Wi-Fi download) or fallback preview."""
        if not self.state.robot_ip:
            raise RuntimeError("未配置机器人 Wi-Fi IP，无法保存并关联机载地图")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        clean_name = (map_name or f"slam_{self.state.target_id}_{stamp}").replace(".pcd", "")
        saved_remote = remote_path
        save_pts, save_sz, save_sha = 0, 0, ""
        if finish_mapping and not remote_path:
            save_res = self._http.save_mapping_session(self.state.robot_ip, map_name=clean_name)
            if save_res.status_code == 404:
                fin = self._http.navctl(self.state.robot_ip, "finish-mapping")
                if not fin.ok:
                    raise RuntimeError(f"结束建图并落盘地图失败: {fin.message}")
                self._http.navctl(self.state.robot_ip, "stop", prepare_posture=False)
            elif not save_res.ok:
                raise RuntimeError(f"保存建图并退出导航失败: {save_res.message}")
            else:
                saved_remote = str(save_res.data.get("saved_path") or "")
                remote_name = str(save_res.data.get("map_name") or "").strip()
                save_pts = int(save_res.data.get("onboard_point_count") or 0)
                save_sz = int(save_res.data.get("onboard_size_bytes") or 0)
                save_sha = str(save_res.data.get("onboard_sha256") or "").strip()
                if remote_name:
                    clean_name = remote_name.replace(".pcd", "")
            self.arbiter.apply_command(self.state.target_id, "RELEASE")
            self.state.active = False

        out_path = get_paths().maps_dir / f"{clean_name}.pcd"
        written = _write_xyz_binary_pcd(out_path, local_raw_points) if (not remote_path and local_raw_points is not None) else 0
        if written >= 100:
            self.state.last_save_meta = {
                "map_name": clean_name,
                "saved_path": saved_remote,
                "onboard_sha256": save_sha,
                "robot_ip": self.state.robot_ip,
                "original_point_count": int(save_pts or written),
                "original_size_bytes": int(save_sz or out_path.stat().st_size),
                "is_preview": True,
                "source": "local_live_cache",
            }
            self.arbiter.apply_command(self.state.target_id, "RELEASE")
            self.state.active = False
            log_diag_event("MAPPING_SAVE", f"saved {out_path.name} from local live cache ({written} pts, 0B transfer)", ok=True, ip=self.state.robot_ip)
            return out_path

        dl = self._http.download_slam_pcd(
            self.state.robot_ip, out_path, remote_path=saved_remote, max_points=max_preview_points,
        )
        if not dl.ok:
            raise RuntimeError(f"获取机载预览地图失败: {dl.message}")
        self.state.last_save_meta = {
            "map_name": clean_name,
            "saved_path": saved_remote,
            "onboard_sha256": save_sha,
            "robot_ip": self.state.robot_ip,
            "original_point_count": int(dl.data.get("original_point_count") or save_pts or 0),
            "original_size_bytes": int(dl.data.get("original_size_bytes") or save_sz or 0),
            "is_preview": bool(dl.data.get("is_preview", False)),
            "source": "robot_preview_fallback",
        }
        self.arbiter.apply_command(self.state.target_id, "RELEASE")
        self.state.active = False
        log_diag_event("MAPPING_SAVE", f"saved {out_path.name} (preview_fallback={self.state.last_save_meta['is_preview']}) and exited nav", ok=True, ip=self.state.robot_ip)
        return out_path

    def cancel_mapping(self) -> Tuple[bool, str]:
        """Cancel active mapping without saving and exit navigation mode."""
        if not self.state.robot_ip:
            self.state.active = False
            return True, "当前无进行中的建图会话"
        res = self._http.cancel_mapping_session(self.state.robot_ip)
        if res.status_code == 404:
            self._http.send_stop(self.state.robot_ip, emergency=False)
            res = self._http.navctl(self.state.robot_ip, "stop", prepare_posture=False)
        self.arbiter.apply_command(self.state.target_id, "RELEASE")
        self.state.active = False
        log_diag_event("MAPPING_CANCEL", res.message or "mapping cancelled", ok=bool(res.ok), ip=self.state.robot_ip)
        return bool(res.ok), res.message or ("已取消建图并退出导航模式" if res.ok else "取消建图失败")

    def stop_mapping(self) -> Tuple[bool, str]:
        """Backward-compatible alias delegating to cancel_mapping."""
        return self.cancel_mapping()
