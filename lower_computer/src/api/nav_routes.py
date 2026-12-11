# @file: src/api/nav_routes.py
# @brief: Navigation control, posture-guarded navctl/goal dispatch, initialpose, cancel, diagnostics, and TEB params routes.
# @exports: dispatch_nav_route

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

from src.config.agent_logger import log_agent_event
from src.ros_bridge.map_registry import ensure_loc_map_present
from src.ros_bridge.ros_inproc_helper import reset_inproc_publishers

if TYPE_CHECKING:
    from src.api.routes import LowerComputerContext

_NAVCTL_START_ACTIONS = frozenset({"start mapping", "restart mapping", "start localization", "restart localization"})


def _handle_navctl(ctx: LowerComputerContext, data: Dict[str, Any]) -> Tuple[int, Dict[str, Any], str]:
    action = str(data.get("action", "status"))
    low = " ".join(action.strip().lower().split())
    prepare_posture = bool(data.get("prepare_posture", True))
    is_start_op = low in _NAVCTL_START_ACTIONS
    trace: Optional[Dict[str, Any]] = None
    if is_start_op and ctx.arbiter.is_estop_locked:
        return 409, {"ok": False, "code": "ESTOP_LOCKED", "message": "急停锁定生效，禁止启动导航或建图"}, "application/json"
    if low == "restart localization" and ctx.task_chain.state.status in ("PREPARING", "READY", "RUNNING", "PAUSED", "WAITING_BARRIER"):
        return 409, {"ok": False, "code": "STATE_CONFLICT", "message": "任务链正在执行中，禁止重启定位"}, "application/json"

    if is_start_op and prepare_posture:
        err_resp, trace = ctx.mapping_mgr.prepare_posture_for_nav(low)
        if err_resp is not None:
            return err_resp[0], err_resp[1], "application/json"

    if low in ("start mapping", "restart mapping"):
        ctx.safety.set_nav_mode("mapping")
    elif low in ("start localization", "restart localization", "finish-mapping"):
        if low == "restart localization":
            ctx.slam_tap.stop(clear_pose=True)
        ensure_loc_map_present(ctx)

    exec_timeout = 45.0 if is_start_op else (300.0 if "finish" in low else 20.0)
    res = ctx.navctl.execute(action, timeout_s=exec_timeout)
    reset_inproc_publishers()
    out = res.to_dict()
    http_code = 200 if res.ok else (503 if not res.available else 400)
    if res.ok and low == "restart localization":
        try:
            wait_timeout_s = max(1.0, min(25.0, float(data.get("wait_timeout_s", 12.0) or 12.0)))
        except (ValueError, TypeError):
            wait_timeout_s = 12.0
        deadline = time.monotonic() + wait_timeout_s
        ros_ready = ctx.ros_bridge.is_ros_master_reachable()
        while not ros_ready and time.monotonic() < deadline:
            time.sleep(0.25)
            ros_ready = ctx.ros_bridge.is_ros_master_reachable()
        if ros_ready:
            ctx.safety.set_nav_mode("localization")
            ctx.discovery.discover_topics(force=True)
            ctx.slam_tap.start(mapping_mode=False)
            out["ros_available"] = True
            out["streaming_active"] = ctx.slam_tap.is_streaming()
            out["message"] = "重启定位启动成功（定位服务已就绪）"
        else:
            alive, _cur_mode = ctx.mapping_mgr._probe_navctl_state()
            if alive is False:
                out["ok"] = False
                out["ros_available"] = False
                out["message"] = "重启定位命令已执行，但定位服务未存活（启动失败）"
                http_code = 503
            else:
                ctx.safety.set_nav_mode("localization")
                ctx.slam_tap.start(mapping_mode=False)
                out["ros_available"] = False
                out["booting"] = True
                out["streaming_active"] = ctx.slam_tap.is_streaming()
                out["message"] = "重启定位启动成功（定位节点初始化中，请稍候位姿同步）"
    elif res.ok:
        if "stop" in low:
            ctx.safety.set_nav_mode("stopped")
            ctx.slam_tap.stop()
        elif "finish" in low:
            ctx.safety.set_nav_mode("")
            ctx.slam_tap.stop()
        elif "start" in low or "restart" in low:
            is_mapping = "mapping" in low
            ctx.safety.set_nav_mode("mapping" if is_mapping else "localization")
            ctx.discovery.discover_topics(force=True)
            ctx.slam_tap.start(mapping_mode=is_mapping)
    elif low in ("start mapping", "restart mapping") and not ctx.navctl.active_mode:
        ctx.safety.set_nav_mode("")

    if not out.get("message"):
        out["message"] = res.reason or (f"navctl {low} 执行成功" if out.get("ok") else f"navctl {low} 失败")
    if trace is not None:
        out["posture_trace"] = trace

    if out.get("ok") and is_start_op:
        post = ctx.mapping_mgr.inspect_post_nav_state(low)
        if post is not None:
            out["post_state"] = post

    ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
    return http_code, out, "application/json"


def dispatch_nav_route(
    ctx: LowerComputerContext, method: str, path: str, data: Dict[str, Any],
) -> Optional[Tuple[int, Dict[str, Any], str]]:
    """Handle /api/v1/navigation/*, /api/v1/mapping/*, and /api/v1/slam/scan HTTP endpoints."""
    m = method.upper()

    if m == "POST" and path == "/api/v1/mapping/start":
        code, body = ctx.mapping_mgr.start_mapping(data)
        return code, body, "application/json"

    if m == "POST" and path == "/api/v1/mapping/cancel":
        code, body = ctx.mapping_mgr.cancel_mapping(data)
        return code, body, "application/json"

    if m == "POST" and path == "/api/v1/mapping/save":
        code, body = ctx.mapping_mgr.save_mapping(data)
        return code, body, "application/json"

    if m == "POST" and path == "/api/v1/navigation/navctl":
        return _handle_navctl(ctx, data)

    if m == "POST" and path == "/api/v1/navigation/ensure_localization":
        if ctx.arbiter.is_estop_locked:
            return 409, {"ok": False, "code": "ESTOP_LOCKED", "message": "急停锁定生效，禁止启动定位"}, "application/json"
        prepare_posture = bool(data.get("prepare_posture", False))
        allow_interrupt_mapping = bool(data.get("allow_interrupt_mapping", False))
        wait_for_planner = bool(data.get("wait_for_planner", True))
        try:
            wait_timeout_s = max(0.5, min(25.0, float(data.get("wait_timeout_s", 12.0))))
        except (ValueError, TypeError):
            return 400, {"ok": False, "message": "wait_timeout_s 必须为数值"}, "application/json"
        was_running = ctx.ros_bridge.is_ros_master_reachable() and ctx.navctl.active_mode != "mapping"
        ok_loc, err_loc = ctx.mapping_mgr.ensure_localization_ready(
            wait_timeout_s=wait_timeout_s,
            prepare_posture=prepare_posture,
            allow_interrupt_mapping=allow_interrupt_mapping,
            wait_for_planner=wait_for_planner,
        )
        is_lock_err = prepare_posture and (
            "安全" in err_loc or "姿态" in err_loc or "锁定" in err_loc or ctx.arbiter.is_safety_locked
        )
        code = 200 if ok_loc else (409 if is_lock_err else 503)
        return code, {
            "ok": ok_loc,
            "ros_available": ok_loc,
            "already_running": bool(ok_loc and was_running),
            "streaming_active": ctx.slam_tap.is_streaming(),
            "message": "定位服务已就绪" if ok_loc else err_loc,
            "reason": "" if ok_loc else err_loc,
        }, "application/json"

    if m == "POST" and path == "/api/v1/navigation/goal":
        if ctx.arbiter.is_estop_locked:
            return 409, {"ok": False, "code": "ESTOP_LOCKED", "message": "急停锁定生效，禁止下发导航目标"}, "application/json"
        if getattr(ctx, "needs_relocalization", False):
            return 409, {"ok": False, "code": "NEEDS_RELOCALIZATION", "message": "地图已切换，请先完成重定位后再下发导航目标"}, "application/json"
        if "x" not in data or "y" not in data:
            return 400, {"ok": False, "message": "缺少目标点坐标 x, y"}, "application/json"
        try:
            gx, gy, gyaw = float(data["x"]), float(data["y"]), float(data.get("yaw", 0.0))
        except (ValueError, TypeError):
            return 400, {"ok": False, "message": "目标点坐标 x/y/yaw 必须为数值"}, "application/json"
        if not ctx.ros_bridge.is_ros_master_reachable():
            ok_loc, err_loc = ctx.mapping_mgr.ensure_localization_ready()
            if not ok_loc:
                return 503, {"ok": False, "ros_available": False, "reason": err_loc, "message": err_loc}, "application/json"
        if ctx.arbiter.is_safety_locked and ctx.motion_exec.refresh_safety_lock():
            return 409, {"ok": False, "ros_available": True, "reason": ctx.arbiter.safety_lock_reason, "message": ctx.arbiter.safety_lock_reason}, "application/json"
        if ctx.arbiter.state.value == "CHOREO":
            msg = "CHOREO 任务链执行中，禁止直接下发地图导航目标"
            return 409, {"ok": False, "ros_available": True, "reason": msg, "message": msg}, "application/json"
        trace: Optional[Dict[str, Any]] = None
        if ctx.motion_udp is not None:
            ok_g, err_g, trace = ctx.motion_exec.ensure_gait_for_nav_detailed(allow_stand_from_passive=True)
            ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
            if not ok_g:
                code = 503 if ("超时" in err_g or "未回复" in err_g or "socket" in err_g.lower()) else 409
                return code, {"ok": False, "ros_available": True, "reason": err_g, "message": err_g, "posture_trace": trace}, "application/json"
        ctx.watchdog.disarm()
        ctx.slam_tap.clear_nav_path()
        res = ctx.ros_bridge.publish_nav_goal(gx, gy, gyaw)
        if trace is not None:
            res["posture_trace"] = trace
        log_agent_event("NAV_GOAL", f"({gx:.2f},{gy:.2f})", ok=bool(res.get("ok")), reason=res.get("reason", ""))
        return (202 if res["ok"] else 503), res, "application/json"

    if m == "POST" and path == "/api/v1/navigation/initialpose":
        if ctx.arbiter.is_estop_locked:
            return 409, {"ok": False, "code": "ESTOP_LOCKED", "message": "急停锁定生效，禁止设置初始位姿"}, "application/json"
        if ctx.navctl.active_mode == "mapping":
            return 409, {"ok": False, "code": "MAPPING_ACTIVE", "message": "建图进行中，禁止设置初始位姿"}, "application/json"
        if "x" not in data or "y" not in data:
            return 400, {"ok": False, "message": "缺少初始定位坐标 x, y"}, "application/json"
        try:
            ix, iy, iyaw = float(data["x"]), float(data["y"]), float(data.get("yaw", 0.0))
        except (ValueError, TypeError):
            return 400, {"ok": False, "message": "初始定位坐标 x/y/yaw 必须为数值"}, "application/json"
        res = ctx.ros_bridge.publish_initial_pose(ix, iy, iyaw)
        if res.get("ok"):
            ctx.needs_relocalization = False
            ctx.mapping_mgr._last_ros_pose = (ix, iy, iyaw)
            ctx.slam_tap.set_needs_relocalization(False)
            ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
            ctx.slam_tap.push_external_frame(
                pose={"x": ix, "y": iy, "yaw": iyaw},
                confidence=None,
                ros_available=ctx.ros_bridge.is_ros_master_reachable(),
                tap_mode="initialpose_converged",
                reason="RELOCALIZATION_CONVERGED",
            )
            res["needs_relocalization"] = False
        return (200 if res["ok"] else 503), res, "application/json"

    if m == "POST" and path == "/api/v1/navigation/cancel":
        res = ctx.ros_bridge.cancel_planning()
        ctx.slam_tap.clear_nav_path()
        res["cmd_vel_stop"] = ctx.ros_bridge.stop_cmd_vel()
        if ctx.motion_udp is not None:
            res["udp_stop"] = ctx.motion_exec.execute("STOP").to_dict()
        return (200 if res["ok"] else 503), res, "application/json"

    if m == "GET" and path == "/api/v1/navigation/diagnostics":
        if not ctx.ros_bridge.is_ros_master_reachable():
            return 503, {"ok": False, "ros_available": False, "reason": "ROS Master 不可达"}, "application/json"
        diag = ctx.ros_bridge.diagnostics
        return 200, {"ok": True, "versions": diag.query_versions(), "graph": diag.inspect_graph(), "global_path": diag.read_global_path()}, "application/json"

    if path == "/api/v1/navigation/teb_params":
        if not ctx.ros_bridge.is_ros_master_reachable():
            return 503, {"ok": False, "ros_available": False, "reason": "ROS Master 不可达"}, "application/json"
        res = ctx.ros_bridge.diagnostics.get_teb_parameters() if m == "GET" else ctx.ros_bridge.diagnostics.set_teb_parameters(data.get("params") or {})
        return (200 if res["ok"] else 400), res, "application/json"

    if m == "GET" and path == "/api/v1/slam/scan":
        if not ctx.ros_bridge.is_ros_master_reachable():
            return 503, {"ok": False, "ros_available": False, "reason": "ROS Master 不可达"}, "application/json"
        res = ctx.ros_bridge.diagnostics.read_cad_scan_summary()
        return (200 if res["ok"] else 503), res, "application/json"

    return None
