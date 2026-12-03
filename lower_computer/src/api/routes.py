# @file: src/api/routes.py
# @brief: Standard HTTP REST route dispatcher for lower computer ROS navigation, task chain, motion, safety, and system ops.
# @exports: LowerComputerContext, dispatch_http_request

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from src.api.cas_map_routes import dispatch_cas_map_route
from src.api.health_builder import build_health_payload, resolve_robot_uuid
from src.api.nav_routes import dispatch_nav_route
from src.api.slam_routes import dispatch_slam_route
from src.api.sync_routes import dispatch_sync_route
from src.api.system_routes import dispatch_system_route
from src.api.wifi_routes import dispatch_wifi_route
from src.commands.control_arbiter import ControlArbiter
from src.commands.g1_udp_motion_bridge import G1UdpMotionBridge
from src.commands.host_bridge_client import HostBridgeClient
from src.commands.lora_wifi_agent import LoraWifiAgent
from src.commands.motion_command_executor import MotionCommandExecutor
from src.commands.scheduled_action import ScheduledActionCoordinator
from src.commands.system_ops_service import SystemOpsService
from src.commands.teleop_order_guard import extract_teleop_meta
from src.commands.teleop_watchdog import TeleopDeadmanWatchdog
from src.config.agent_logger import configure_agent_logger, log_agent_event
from src.config.robot_config_reader import RobotConfigReader
from src.config.ros_env_config import ROS_LAUNCH_COMMANDS, ROS_SERVICES, ROS_TOPICS, RosEnvConfig
from src.ros_bridge.cas_map_engine import CasMapEngine
from src.ros_bridge.map_registry import hydrate_active_map_ctx
from src.ros_bridge.mapping_session_manager import MappingSessionManager
from src.ros_bridge.navctl_runner import NavctlRunner
from src.ros_bridge.relocalize_helper import RosRelocalizer
from src.ros_bridge.ros_inproc_helper import reset_inproc_publishers
from src.ros_bridge.ros_live_slam_tap import RosLiveSlamTap
from src.ros_bridge.ros_topic_service_bridge import RosTopicServiceBridge
from src.task_chain.safety_coordinator import SafetyCoordinator
from src.task_chain.task_chain_executor import TaskChainExecutor
from src.task_chain.webhook_dispatcher import WebhookDispatcher


class LowerComputerContext:
    """Dependency bundle wiring config, ROS, SLAM tap, relocalizer, safety coordinator, arbiter, motion, and task chain."""

    def __init__(
        self,
        cfg: Optional[RosEnvConfig] = None,
        navctl: Optional[NavctlRunner] = None,
        ros_bridge: Optional[RosTopicServiceBridge] = None,
        webhook: Optional[WebhookDispatcher] = None,
        motion_udp: Optional[G1UdpMotionBridge] = None,
    ) -> None:
        self.cfg = cfg or RosEnvConfig()
        configure_agent_logger(self.cfg.cache_dir / "lower_computer_agent.log")
        self.config_reader = RobotConfigReader(self.cfg)
        self.navctl = navctl or NavctlRunner(navctl_bin=self.cfg.navctl_bin)
        self.ros_bridge = ros_bridge or RosTopicServiceBridge(self.cfg)
        self.discovery = self.ros_bridge.discovery
        self.slam_tap = RosLiveSlamTap(self.discovery)
        self.arbiter = ControlArbiter()
        self.motion_udp = motion_udp or (
            G1UdpMotionBridge(
                self.cfg.motion_udp_host, self.cfg.motion_udp_port, self.cfg.motion_udp_source_ip,
                self.cfg.motion_udp_source_port, self.cfg.motion_udp_probe_timeout_s,
                self.cfg.motion_udp_ack_timeout_s, self.cfg.motion_udp_dance_grace_s,
                self.cfg.motion_udp_default_dance_timeout_s,
            ) if self.cfg.motion_udp_enabled else None
        )
        self.motion_exec = MotionCommandExecutor(
            self.arbiter, self.config_reader, self.ros_bridge, motion_udp=self.motion_udp,
            transition_timeout_s=self.cfg.motion_udp_transition_timeout_s,
        )
        self.webhook = webhook or WebhookDispatcher()
        self.relocalizer = RosRelocalizer(self.ros_bridge, self.discovery, self.slam_tap, self.navctl)
        self.task_chain = TaskChainExecutor(self.cfg, self.arbiter, self.ros_bridge, self.motion_exec, self.webhook, slam_tap=self.slam_tap)
        self.safety = SafetyCoordinator(
            self.motion_exec, self.arbiter, self.ros_bridge, self.slam_tap,
            self.relocalizer, self.webhook, self.config_reader, self.task_chain,
        )
        self.task_chain.set_safety_coordinator(self.safety)
        if self.motion_udp is not None:
            self.motion_udp.set_event_callback(self.safety.on_udp_event)
        self.motion_exec.set_stop_nav_hook(self.stop_navigation_for_dance); self.slam_tap.set_robot_state(self.safety.build_robot_state())
        self.host_bridge = HostBridgeClient(self.cfg.host_bridge_url) if self.cfg.host_bridge_url else None
        self.system_ops, self.lora_wifi = SystemOpsService(self.cfg, self.config_reader, host_bridge=self.host_bridge), LoraWifiAgent(host_bridge=self.host_bridge)
        self.mapping_mgr = MappingSessionManager(self); self.task_chain.set_ensure_localization_hook(self.mapping_mgr.ensure_localization_ready)
        self.watchdog = TeleopDeadmanWatchdog(on_timeout=self._on_watchdog_timeout, timeout_s=0.80); self.motion_exec.set_watchdog(self.watchdog)
        self.scheduled_actions = ScheduledActionCoordinator()
        self.needs_relocalization = False; self.active_map_id = ""; self.active_map_hash = ""; self.active_map_logical_hash = ""
        self.cas_maps = CasMapEngine(self.cfg.maps_dir, lambda: resolve_robot_uuid(self))
        hydrate_active_map_ctx(self)

    def _on_watchdog_timeout(self) -> None:
        self.motion_exec.execute_stop(emergency=False)
        self.slam_tap.set_robot_state(self.safety.build_robot_state())

    def stop_navigation_for_dance(self, reason: str = "dance") -> Dict[str, Any]:
        """Cancel active ROS planning, zero cmd_vel, stop SLAM tap, and stop navctl if running."""
        self.safety.set_nav_mode("stopped"); self.safety.suppress_nav_noise(15.0)
        ros_cancel = self.ros_bridge.cancel_planning(); cmd_stop = self.ros_bridge.stop_cmd_vel()
        self.mapping_mgr.remember_last_ros_pose(); self.slam_tap.stop(); reset_inproc_publishers()
        nav_stop = self.navctl.stop_if_running(); self.safety.suppress_nav_noise(6.0)
        log_agent_event("DANCE_STOP_NAV", f"auto-stopped navigation for {reason}", ros_cancel_ok=ros_cancel.get("ok"), nav_stop=nav_stop)
        return {"ok": True, "ros_cancel": ros_cancel, "cmd_vel_stop": cmd_stop, "navctl_stop": nav_stop}


def _ctrl_http_code(res: Any) -> int:
    if res.ok:
        return 200
    if res.execution_mode == "UNAVAILABLE":
        return 503
    return 409 if res.execution_mode == "REJECTED" else 400


def dispatch_http_request(
    ctx: LowerComputerContext, method: str, raw_path: str, body: Optional[Dict[str, Any]] = None,
) -> Tuple[int, Dict[str, Any] | bytes, str]:
    """Dispatch HTTP request and return (status_code, json_dict_or_bytes, content_type)."""
    parsed = urlparse(raw_path)
    path, query, data, m = parsed.path.rstrip("/") or "/", parse_qs(parsed.query), (body or {}), method.upper()
    for match in (
        dispatch_system_route(ctx, m, path, query, data), dispatch_slam_route(ctx, m, path, query, data),
        dispatch_cas_map_route(ctx, m, path, query, data), dispatch_nav_route(ctx, m, path, data),
        dispatch_sync_route(ctx, m, path, data), dispatch_wifi_route(ctx, m, path, query, data),
    ):
        if match is not None:
            return match

    if m == "GET" and path == "/api/v1/health":
        return 200, build_health_payload(ctx), "application/json"

    if m == "GET" and path == "/api/v1/status":
        q = (query.get("query", ["ALL"])[0] or "ALL").upper()
        st = ctx.motion_exec.execute("STATUS", [q])
        return 200, {
            "ok": True, "authority": ctx.arbiter.state.value, "task_chain": ctx.task_chain.state.to_dict(),
            "details": st.details, "ros_spec": {"launch": ROS_LAUNCH_COMMANDS, "topics": ROS_TOPICS, "services": ROS_SERVICES},
        }, "application/json"

    if m == "GET" and path == "/api/v1/actions/list":
        reg = ctx.config_reader.read_dance_registry()
        return (200 if reg["available"] else 404), {"ok": reg["available"], **reg}, "application/json"

    if m == "POST" and path in ("/api/v1/task_chain/upload", "/api/v1/lrmp/choreography/upload"):
        try:
            return 200, {"ok": True, "message": "任务链已校验并保存", "state": ctx.task_chain.upload_chain(data)}, "application/json"
        except RuntimeError as ex:
            return 409, {"ok": False, "message": str(ex)}, "application/json"
        except Exception as ex:
            return 400, {"ok": False, "message": f"任务链格式错误: {ex}"}, "application/json"

    if m == "POST" and path in ("/api/v1/task_chain/prep", "/api/v1/task_chain/launch", "/api/v1/task_chain/start"):
        if ctx.arbiter.is_estop_locked: return 409, {"ok": False, "code": "ESTOP_LOCKED", "message": "急停锁定生效，禁止操作任务链"}, "application/json"
        if ctx.navctl.active_mode == "mapping": return 409, {"ok": False, "code": "STATE_CONFLICT", "message": "遥控建图进行中，禁止操作任务链"}, "application/json"
        cp = (data.get("chain") if isinstance(data.get("chain"), dict) else data) if path.endswith("/launch") else None
        raw_nodes = [] if cp is None else [*(cp.get("chain_nodes") or cp.get("taskChain") or []), *(n for r in (cp.get("robots") or []) if isinstance(r, dict) for n in (r.get("chain_nodes") or r.get("taskChain") or []))]
        needs_nav = ((not ctx.task_chain._nodes) or ctx.task_chain._chain_needs_navigation()) if path.endswith("/prep") else (ctx.task_chain._chain_needs_navigation() if cp is None else any(str(n.get("node_type") or n.get("type") or "trajectory").lower() == "trajectory" for n in raw_nodes if isinstance(n, dict)))
        if getattr(ctx, "needs_relocalization", False) and needs_nav: return 409, {"ok": False, "code": "NEEDS_RELOCALIZATION", "message": "地图已切换，请先重定位后再启动导航任务链"}, "application/json"
        run_id, cb_url = str(data.get("run_id", "9001")), str(data.get("callback_url", ""))
        res = ctx.task_chain.prep_chain(run_id, cb_url) if path.endswith("/prep") else (ctx.task_chain.launch_chain(cp, run_id, cb_url, auto_barrier=bool(data.get("auto_barrier", True))) if cp is not None else ctx.task_chain.start_chain(run_id, cb_url))
        return res["status_code"], res, "application/json"
    if m == "POST" and path == "/api/v1/task_chain/pause":
        res = ctx.task_chain.pause_chain(); return res["status_code"], res, "application/json"
    if m == "POST" and path == "/api/v1/task_chain/resume":
        res = ctx.task_chain.resume_chain(); return res["status_code"], res, "application/json"
    if m == "POST" and path == "/api/v1/task_chain/barrier":
        try:
            rel_ms = int(data.get("release_ms", 0))
        except (ValueError, TypeError):
            return 400, {"ok": False, "message": "release_ms 必须为整数"}, "application/json"
        res = ctx.task_chain.release_barrier(str(data.get("run_id", "")), str(data.get("barrier_id", "1")), rel_ms)
        return res["status_code"], res, "application/json"
    if m == "POST" and path == "/api/v1/task_chain/stop":
        res = ctx.task_chain.stop_and_return_origin(data.get("origin_pose"), str(data.get("callback_url", "")), return_to_origin=bool(data.get("return_to_origin", False)))
        return res["status_code"], res, "application/json"

    if m == "POST" and path == "/api/v1/control/callback":
        cb_url = str(data.get("callback_url", "")).strip()
        if not cb_url:
            return 400, {"ok": False, "message": "缺少 callback_url"}, "application/json"
        ctx.safety.set_callback_url(cb_url)
        return 200, {"ok": True, "callback_url": cb_url}, "application/json"

    if m == "GET" and path == "/api/v1/control/state":
        rid = ctx.config_reader.read_robot_id()
        if query.get("sync", ["0"])[0].lower() in ("1", "true", "yes") and ctx.motion_udp is not None:
            ctx.motion_udp.sync_state(rid["robot_id"])
            ctx.safety.on_udp_event("SYNC", {})
        return 200, {
            "ok": True, "robot_id": rid["robot_id"], **ctx.motion_exec.get_state(),
            "relocalize_status": ctx.safety.get_relocalize_status(),
            "motion_udp": ctx.motion_udp.status_summary() if ctx.motion_udp else {"enabled": False, "reachable": False},
            "task_chain": ctx.task_chain.state.to_dict(),
        }, "application/json"

    if path == "/api/v1/control/probe" and m in ("GET", "POST"):
        if ctx.motion_udp is None:
            return 503, {"ok": False, "reachable": False, "message": "本机 UDP 运控桥未启用"}, "application/json"
        tgt = str(data.get("target_id") or query.get("target_id", [""])[0] or ctx.config_reader.read_robot_id()["robot_id"])
        res = ctx.motion_udp.probe(tgt)
        if res["ok"]:
            ctx.safety.on_udp_event("SYNC", {})
        return (200 if res["ok"] else 503), res, "application/json"

    if m == "POST" and path == "/api/v1/control/ensure_gait":
        if ctx.arbiter.is_estop_locked: return 409, {"ok": False, "code": "ESTOP_LOCKED", "message": "急停锁定生效，禁止切换步态", "motion": ctx.motion_exec.get_state()["motion"]}, "application/json"
        if ctx.arbiter.is_safety_locked and ctx.motion_exec.refresh_safety_lock():
            msg = ctx.arbiter.safety_lock_reason
            return 409, {"ok": False, "message": msg, "motion": ctx.motion_exec.get_state()["motion"]}, "application/json"
        allow_passive = bool(data.get("allow_stand_from_passive", True))
        ok_g, msg_g, trace = ctx.motion_exec.ensure_gait_for_nav_detailed(allow_stand_from_passive=allow_passive)
        ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
        code = 200 if ok_g else (503 if ("超时" in msg_g or "未回复" in msg_g or "socket" in msg_g.lower()) else 409)
        log_agent_event("HTTP_ENSURE_GAIT", msg_g, ok=ok_g, code=code, trace=trace)
        return code, {"ok": ok_g, "message": msg_g, "trace": trace, "motion": ctx.motion_exec.get_state()["motion"]}, "application/json"

    if m == "POST" and path == "/api/v1/control/posture":
        posture_str = str(data.get("posture", ""))
        if bool(data.get("exit_nav", False)) and posture_str.strip().upper() in ("STAND", "GAIT") and not ctx.arbiter.is_estop_locked and ctx.navctl.active_mode != "mapping" and not (ctx.arbiter.is_safety_locked and ctx.motion_exec.refresh_safety_lock()):
            ctx.task_chain.abort_running_chain(reason="TELEOP_TAKEOVER"); ctx.stop_navigation_for_dance("teleop")
        res = ctx.motion_exec.execute_posture(posture_str, wait_ready=bool(data.get("wait_ready", False)))
        ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
        log_agent_event("HTTP_POSTURE", f"{res.command}: {res.message}", ok=res.ok, mode=res.execution_mode)
        return _ctrl_http_code(res), res.to_dict(), "application/json"

    if m == "POST" and path == "/api/v1/control/velocity":
        try:
            dur = float(data.get("duration", 1.0))
            vx, vy, vyaw = (float(data[k]) if k in data else None for k in ("vx", "vy", "vyaw"))
        except (ValueError, TypeError):
            return 400, {"ok": False, "message": "速度参数 vx/vy/vyaw/duration 必须为数值"}, "application/json"
        ts, tq = extract_teleop_meta(data)
        res = ctx.motion_exec.execute_velocity(str(data.get("direction", "")), dur, vx, vy, vyaw, teleop_session=ts, teleop_seq=tq)
        ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
        return _ctrl_http_code(res), res.to_dict(), "application/json"

    if m == "POST" and path == "/api/v1/control/dance":
        if ctx.navctl.active_mode == "mapping":
            return 409, {"ok": False, "code": "STATE_CONFLICT", "message": "遥控建图进行中，禁止启动舞蹈动作"}, "application/json"
        alias = str(data.get("alias", "") or data.get("dance", "")).strip()
        res = ctx.motion_exec.execute_dance(alias)
        ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
        log_agent_event("HTTP_DANCE", f"{alias}: {res.message}", ok=res.ok, mode=res.execution_mode)
        return _ctrl_http_code(res), res.to_dict(), "application/json"

    if m == "POST" and path == "/api/v1/control/clear_estop":
        hw_locked = bool(ctx.arbiter.is_safety_locked and ctx.motion_exec.refresh_safety_lock())
        res = ctx.motion_exec.execute("CLEAR_ESTOP")
        ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
        out = {**res.to_dict(), "safety_locked": hw_locked}
        if hw_locked: out["ok"] = False; out["message"] = f"已解除软件急停，但硬件安全联锁仍生效: {ctx.arbiter.safety_lock_reason}"
        return (409 if hw_locked else 200), out, "application/json"

    if m == "POST" and path == "/api/v1/control/stop":
        emergency = bool(data.get("emergency", False)); ts, tq = extract_teleop_meta(data)
        ctx.scheduled_actions.abort_all("EMERGENCY" if emergency else "STOP")
        ctx.task_chain.abort_running_chain(reason="EMERGENCY" if emergency else "STOP")
        res = ctx.motion_exec.execute_stop(emergency=emergency, teleop_session=ts, teleop_seq=tq)
        if bool(data.get("latch_estop", False)):
            ctx.arbiter.set_estop_lock(True, "全局急停锁定")
        ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
        log_agent_event("HTTP_STOP", f"emergency={emergency}: {res.message}", ok=res.ok, mode=res.execution_mode, teleop_seq=tq or None)
        return _ctrl_http_code(res), res.to_dict(), "application/json"

    if m == "POST" and path == "/api/v1/control/command":
        cmd = str(data.get("command", "")).strip()
        if not cmd:
            return 400, {"ok": False, "message": "缺少 command 字段"}, "application/json"
        params = [str(p) for p in (data.get("params") or [])]
        if "," in cmd and not params:
            parts = [p.strip() for p in cmd.split(",") if p.strip()]
            cmd, params = (parts[0] if parts else ""), parts[1:]
        cu = cmd.upper(); nav_stop = None; ts, tq = extract_teleop_meta(data)
        if ctx.navctl.active_mode == "mapping" and cu == "DANCE":
            return 409, {"ok": False, "code": "STATE_CONFLICT", "message": "遥控建图进行中，禁止启动舞蹈动作"}, "application/json"
        if bool(data.get("exit_nav", False)) and cu in ("STAND", "GAIT") and not ctx.arbiter.is_estop_locked and ctx.navctl.active_mode != "mapping" and not (ctx.arbiter.is_safety_locked and ctx.motion_exec.refresh_safety_lock()):
            ctx.task_chain.abort_running_chain(reason="TELEOP_TAKEOVER"); nav_stop = ctx.stop_navigation_for_dance("teleop")
        elif cu in ("STOP", "EMERGENCY"):
            ctx.scheduled_actions.abort_all(cu)
            ctx.task_chain.abort_running_chain(reason=cu)
        elif cu == "BARRIER" and params:
            b_res = ctx.task_chain.release_barrier(params[0], params[1] if len(params) > 1 else "1", int(params[2]) if len(params) > 2 and params[2].isdigit() else 0)
            if not b_res.get("ok"): return int(b_res.get("status_code", 409)), b_res, "application/json"
        res = ctx.motion_exec.execute(cmd, params, teleop_session=ts, teleop_seq=tq)
        ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
        out = res.to_dict()
        out["local_robot_id"] = ctx.config_reader.read_robot_id()["robot_id"]
        if nav_stop is not None:
            out["nav_exited"] = True
            out["nav_stop"] = nav_stop
            if res.ok and nav_stop.get("navctl_stop", {}).get("attempted"):
                out["message"] = f"{out.get('message', '')}（已退出导航进入遥控模式）"
        return _ctrl_http_code(res), out, "application/json"

    return 404, {"ok": False, "message": f"未知接口路径: {m} {path}"}, "application/json"
