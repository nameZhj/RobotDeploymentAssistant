# @file: src/protocol/robot_http_client.py
# @brief: Standard Wi-Fi HTTP client covering all lower-computer endpoints (actions, task chain, motion, ROS relocalize, system).
# @exports: RobotHttpResponse, RobotHttpClient

from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib import request as urlrequest

from src.core.diag_logger import log_diag_event
from src.core.settings import get_settings
from src.network.robot_fleet_registry import get_fleet_registry
from src.protocol.http_keepalive_pool import pooled_http_request
from src.protocol.robot_http_system_mixin import RobotHttpResponse, RobotHttpSystemMixin


_ENSURE_LOC_LOCK = threading.Lock()
_ENSURE_LOC_LAST: Dict[Tuple[str, int], float] = {}
_ENSURE_LOC_INFLIGHT: set = set()


class RobotHttpClient(RobotHttpSystemMixin):
    """Performs all non-provisioning robot communications over wireless Wi-Fi HTTP."""

    def __init__(self, timeout_s: Optional[float] = None) -> None:
        self._timeout_override = timeout_s
        self._opener = urlrequest.build_opener(urlrequest.ProxyHandler({}))

    def _endpoint(self, robot_ip: str, port: Optional[int] = None) -> Tuple[str, int]:
        use_port = port or get_fleet_registry().resolve_port_for_ip(robot_ip) or get_settings().virtual_interfaces.http_default_port
        return robot_ip.strip(), int(use_port)

    def _base(self, robot_ip: str, port: Optional[int] = None) -> str:
        host, use_port = self._endpoint(robot_ip, port)
        return f"http://{host}:{use_port}"

    def _timeout(self) -> float:
        return self._timeout_override if self._timeout_override is not None else float(get_settings().virtual_interfaces.http_upload_timeout_s)

    def _request_json(
        self, method: str, robot_ip: str, path: str, payload: Optional[Dict[str, Any]] = None,
        port: Optional[int] = None, extra_headers: Optional[Dict[str, str]] = None,
        timeout_override: Optional[float] = None,
    ) -> RobotHttpResponse:
        host, use_port = self._endpoint(robot_ip, port)
        url = f"http://{host}:{use_port}{path}"
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json", **(extra_headers or {})}
        try:
            status, _hdrs, body = pooled_http_request(
                method, host, use_port, path, body=raw, headers=headers,
                timeout_s=float(timeout_override or self._timeout()),
            )
            try: parsed = json.loads(body.decode("utf-8")) if body else {}
            except Exception: parsed = {"raw": body.decode("utf-8", errors="ignore")}
            if 200 <= status < 300:
                return RobotHttpResponse(True, status, url, parsed, str(parsed.get("message") or f"HTTP {status}"))
            msg = str(parsed.get("message") or parsed.get("reason") or f"HTTP {status}")
            if path.startswith("/api/v1/control/") or path.startswith("/api/v1/navigation/"):
                log_diag_event("HTTP_ERR", f"{method.upper()} {path} -> HTTP {status}: {msg}", ok=False, ip=robot_ip)
            return RobotHttpResponse(False, status, url, parsed, msg)
        except Exception as ex:
            if path.startswith("/api/v1/control/") or path.startswith("/api/v1/navigation/"):
                log_diag_event("HTTP_ERR", f"{method.upper()} {path} -> {ex}", ok=False, ip=robot_ip)
            return RobotHttpResponse(False, 0, url, {}, f"HTTP 连接失败 ({url}): {ex}")

    def health(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/health", port=port)

    def fetch_status(self, robot_ip: str, query: str = "ALL", port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, f"/api/v1/status?query={query}", port=port)

    def fetch_actions(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/actions/list", port=port)

    def register_dance_alias(self, robot_ip: str, alias: str, select_key: str, action_key: str, comment: str = "", port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/actions/register", payload={"alias": alias, "select_key": select_key, "action_key": action_key, "comment": comment}, port=port)

    def upload_task_chain(self, robot_ip: str, target_id: str, payload: Dict[str, Any], port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/task_chain/upload", payload=payload, port=port, extra_headers={"X-LRMP-Target": target_id})

    def prep_task_chain(self, robot_ip: str, run_id: str, callback_url: str = "", port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/task_chain/prep", payload={"run_id": run_id, "callback_url": callback_url}, port=port)

    def start_task_chain(self, robot_ip: str, run_id: str, callback_url: str = "", port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/task_chain/start", payload={"run_id": run_id, "callback_url": callback_url}, port=port)

    def launch_task_chain(self, robot_ip: str, target_id: str, payload: Dict[str, Any], run_id: str, callback_url: str = "", auto_barrier: bool = True, port: Optional[int] = None) -> RobotHttpResponse:
        body = {**payload, "run_id": run_id, "callback_url": callback_url, "auto_barrier": bool(auto_barrier)}
        return self._request_json("POST", robot_ip, "/api/v1/task_chain/launch", payload=body, port=port, extra_headers={"X-LRMP-Target": target_id}, timeout_override=max(self._timeout(), 30.0))

    def pause_task_chain(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/task_chain/pause", payload={}, port=port)

    def resume_task_chain(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/task_chain/resume", payload={}, port=port, timeout_override=max(self._timeout(), 15.0))

    def barrier_task_chain(
        self, robot_ip: str, run_id: str, barrier_id: str = "1", release_ms: int = 0,
        max_late_tolerance_ms: int = 0, port: Optional[int] = None,
    ) -> RobotHttpResponse:
        body: Dict[str, Any] = {"run_id": run_id, "barrier_id": barrier_id, "release_ms": int(release_ms)}
        if max_late_tolerance_ms > 0:
            body["max_late_tolerance_ms"] = int(max_late_tolerance_ms)
        return self._request_json("POST", robot_ip, "/api/v1/task_chain/barrier", payload=body, port=port, timeout_override=2.5)

    def get_task_chain_status(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/task_chain/status", port=port, timeout_override=1.5)

    def stop_and_return_origin(self, robot_ip: str, origin_pose: Optional[Dict[str, float]] = None, callback_url: str = "", port: Optional[int] = None, return_to_origin: bool = False) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/task_chain/stop", payload={"return_to_origin": bool(return_to_origin), "origin_pose": origin_pose or {}, "callback_url": callback_url}, port=port)

    def register_callback_url(self, robot_ip: str, callback_url: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/control/callback", payload={"callback_url": callback_url}, port=port)

    def send_command(
        self, robot_ip: str, target_id: str, command: str, params: Optional[List[str]] = None,
        port: Optional[int] = None, exit_nav: bool = False, timeout_override: Optional[float] = None,
        teleop_meta: Optional[Dict[str, Any]] = None,
    ) -> RobotHttpResponse:
        body: Dict[str, Any] = {"target_id": target_id, "command": command, "params": params or [], **({"exit_nav": True} if exit_nav else {}), **(teleop_meta or {})}
        if timeout_override is None:
            head = (command or "").strip().upper().split(",", 1)[0]
            min_t = 25.0 if (exit_nav and head in ("STAND", "GAIT")) else (15.0 if head == "DANCE" else (12.0 if head in ("STAND", "GAIT", "PASSIVE") else 0.0))
            timeout_override = max(self._timeout(), min_t) if min_t else None
        return self._request_json("POST", robot_ip, "/api/v1/control/command", payload=body, port=port, timeout_override=timeout_override)

    def get_control_state(self, robot_ip: str, sync: bool = False, port: Optional[int] = None) -> RobotHttpResponse:
        path = "/api/v1/control/state?sync=1" if sync else "/api/v1/control/state"
        return self._request_json("GET", robot_ip, path, port=port)

    def probe_motion(self, robot_ip: str, target_id: str = "", port: Optional[int] = None) -> RobotHttpResponse:
        qs = f"?target_id={target_id}" if target_id else ""
        return self._request_json("GET", robot_ip, f"/api/v1/control/probe{qs}", port=port)

    def send_posture(self, robot_ip: str, posture: str, wait_ready: bool = False, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/control/posture", payload={"posture": posture, "wait_ready": bool(wait_ready)}, port=port, timeout_override=max(self._timeout(), 12.0))

    def ensure_gait(self, robot_ip: str, allow_stand_from_passive: bool = True, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/control/ensure_gait", payload={"allow_stand_from_passive": bool(allow_stand_from_passive)}, port=port, timeout_override=max(self._timeout(), 20.0))

    def send_velocity(self, robot_ip: str, payload: Dict[str, Any], port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/control/velocity", payload=payload, port=port)

    def send_dance(self, robot_ip: str, alias: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/control/dance", payload={"alias": alias}, port=port, timeout_override=max(self._timeout(), 15.0))

    def send_stop(
        self, robot_ip: str, emergency: bool = False, port: Optional[int] = None, timeout_override: Optional[float] = None,
        teleop_meta: Optional[Dict[str, Any]] = None, latch_estop: bool = False,
    ) -> RobotHttpResponse:
        body: Dict[str, Any] = {"emergency": emergency, **({"latch_estop": True} if latch_estop else {}), **(teleop_meta or {})}
        return self._request_json("POST", robot_ip, "/api/v1/control/stop", payload=body, port=port, timeout_override=timeout_override)

    def navctl(
        self, robot_ip: str, action: str, prepare_posture: bool = True, port: Optional[int] = None,
    ) -> RobotHttpResponse:
        low_act = (action or "").lower()
        min_t = 360.0 if "finish" in low_act else (65.0 if "restart" in low_act else 35.0)
        return self._request_json(
            "POST", robot_ip, "/api/v1/navigation/navctl",
            payload={"action": action, "prepare_posture": bool(prepare_posture)},
            port=port,
            timeout_override=max(self._timeout(), min_t),
        )

    def send_nav_goal(self, robot_ip: str, x: float, y: float, yaw: float = 0.0, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json(
            "POST", robot_ip, "/api/v1/navigation/goal",
            payload={"x": x, "y": y, "yaw": yaw, "frame_id": "map"}, port=port, timeout_override=max(self._timeout(), 20.0),
        )

    def set_initial_pose(self, robot_ip: str, x: float, y: float, yaw: float = 0.0, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/navigation/initialpose", payload={"x": x, "y": y, "yaw": yaw, "frame_id": "map"}, port=port)

    def relocalize(
        self, robot_ip: str, mode: str = "auto", x: Optional[float] = None, y: Optional[float] = None, yaw: float = 0.0,
        fallback_pose: Optional[Dict[str, float]] = None, min_confidence: float = 0.65,
        timeout_s: float = 6.0, allow_restart: bool = True, port: Optional[int] = None,
    ) -> RobotHttpResponse:
        payload: Dict[str, Any] = {
            "mode": mode, "min_confidence": float(min_confidence),
            "timeout_s": float(timeout_s), "allow_restart": bool(allow_restart),
        }
        if x is not None and y is not None:
            payload.update({"x": float(x), "y": float(y), "yaw": float(yaw)})
        if fallback_pose is not None:
            payload["fallback_pose"] = fallback_pose
        return self._request_json(
            "POST", robot_ip, "/api/v1/navigation/relocalize",
            payload=payload, port=port, timeout_override=max(self._timeout(), float(timeout_s) + 8.0),
        )

    def cancel_navigation(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/navigation/cancel", payload={}, port=port)

    def start_mapping_session(self, robot_ip: str, map_name: str = "", prepare_posture: bool = True, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/mapping/start", payload={"map_name": map_name, "prepare_posture": bool(prepare_posture)}, port=port, timeout_override=max(self._timeout(), 35.0))

    def cancel_mapping_session(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/mapping/cancel", payload={}, port=port, timeout_override=max(self._timeout(), 15.0))

    def save_mapping_session(self, robot_ip: str, map_name: str = "", port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/mapping/save", payload={"map_name": map_name}, port=port, timeout_override=max(self._timeout(), 360.0))

    def fetch_ros_diagnostics(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/navigation/diagnostics", port=port)

    def get_teb_params(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/navigation/teb_params", port=port)

    def set_teb_params(self, robot_ip: str, params: Dict[str, Any], port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/navigation/teb_params", payload={"params": params}, port=port)

    def fetch_cad_scan(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/slam/scan", port=port)

    def fetch_nav_discovery(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/navigation/discovery", port=port)

    def fetch_slam_live_state(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/slam/live_state", port=port)

    def slam_stream_url(self, robot_ip: str, port: Optional[int] = None) -> str:
        return f"{self._base(robot_ip, port)}/api/v1/slam/stream"

    def ensure_localization(
        self, robot_ip: str, prepare_posture: bool = False, allow_interrupt_mapping: bool = False,
        wait_timeout_s: float = 12.0, port: Optional[int] = None, wait_for_planner: bool = True,
    ) -> RobotHttpResponse:
        key = self._endpoint(robot_ip, port)
        dedupe = (not prepare_posture) and (not allow_interrupt_mapping) and (not wait_for_planner)
        if dedupe:
            now = time.monotonic()
            with _ENSURE_LOC_LOCK:
                if key in _ENSURE_LOC_INFLIGHT or (now - _ENSURE_LOC_LAST.get(key, 0.0)) < 15.0:
                    return RobotHttpResponse(True, 200, self._base(robot_ip, port), {"ok": True, "deduped": True}, "已合并定位预热请求")
                _ENSURE_LOC_INFLIGHT.add(key); _ENSURE_LOC_LAST[key] = now
        try:
            return self._request_json(
                "POST", robot_ip, "/api/v1/navigation/ensure_localization",
                payload={"prepare_posture": bool(prepare_posture), "allow_interrupt_mapping": bool(allow_interrupt_mapping), "wait_timeout_s": float(wait_timeout_s), "wait_for_planner": bool(wait_for_planner)},
                port=port, timeout_override=max(self._timeout(), float(wait_timeout_s) + 18.0),
            )
        finally:
            if dedupe:
                with _ENSURE_LOC_LOCK: _ENSURE_LOC_INFLIGHT.discard(key)

    def list_remote_maps(self, robot_ip: str, port: Optional[int] = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/slam/maps", port=port)

    def fetch_slam_live_cloud(
        self, robot_ip: str, since_seq: int = 0, max_points: int = 120000, port: Optional[int] = None,
    ) -> RobotHttpResponse:
        url = f"{self._base(robot_ip, port)}/api/v1/slam/live_cloud?since_seq={since_seq}&max_points={max_points}"
        try:
            with self._opener.open(urlrequest.Request(url, method="GET"), timeout=self._timeout()) as resp:
                raw = resp.read()
                seq = int(resp.headers.get("X-Cloud-Seq", str(since_seq)) or 0)
                cnt = int(resp.headers.get("X-Cloud-Count", str(len(raw) // 12)) or 0)
                return RobotHttpResponse(int(resp.status) == 200, int(resp.status), url, {"cloud_seq": seq, "point_count": cnt}, "OK" if resp.status == 200 else "UNCHANGED", raw)
        except Exception as ex:
            return RobotHttpResponse(False, 0, url, {}, f"点云拉取失败: {ex}")
