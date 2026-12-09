# @file: src/task_chain/chain_nav_runner.py
# @brief: TaskChainState model and pause-aware sequential navigation waypoint runner extracted from TaskChainExecutor.
# @exports: TaskChainState, wait_while_paused, navigate_to_pose, execute_nav_node

from __future__ import annotations

from dataclasses import dataclass, field
import math
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

from src.commands.motion_action_helpers import settle_exit_nav_active
from src.commands.motion_command_executor import MotionCommandExecutor
from src.config.agent_logger import log_agent_event
from src.config.ros_env_config import RosEnvConfig
from src.ros_bridge.ros_topic_service_bridge import RosTopicServiceBridge
from src.task_chain.chain_nav_recovery import handle_nav_stall_recovery, try_recover_nav_fault
from src.task_chain.chain_nav_yaw_align import try_align_terminal_yaw, wrap_angle
from src.task_chain.task_chain_state import TaskChainState
from src.task_chain.webhook_dispatcher import WebhookDispatcher


def wait_while_paused(pause_event: threading.Event, stop_event: threading.Event) -> bool:
    """Block in short ticks while paused; returns False if stopped while waiting."""
    while pause_event.is_set() and not stop_event.is_set():
        stop_event.wait(timeout=0.1)
    return not stop_event.is_set()


def _read_nav_telemetry(
    ros_bridge: RosTopicServiceBridge,
    slam_tap: Optional[Any] = None,
) -> Tuple[bool, Optional[Tuple[float, float, float]], Optional[float], Optional[float], Optional[str], int, str]:
    """Read telemetry from live in-memory slam_tap stream first to avoid blocking CLI polling."""
    if slam_tap is not None and slam_tap.is_streaming():
        st = slam_tap.get_live_state()
        p = st.get("pose")
        pose = (float(p["x"]), float(p["y"]), float(p.get("yaw", 0.0))) if isinstance(p, dict) and "x" in p and "y" in p else None
        return (
            bool(st.get("ros_available", True)), pose,
            st.get("localization_confidence"), st.get("localization_delay_ms"),
            st.get("local_nav_status"), len(st.get("global_path") or []), str(st.get("reason") or ""),
        )
    snap = ros_bridge.read_telemetry_snapshot()
    return (snap.ros_available, snap.pose, snap.localization_confidence, snap.localization_delay_ms, snap.local_nav_status, -1, snap.reason)


def _publish_goal_with_retry(
    ros_bridge: RosTopicServiceBridge,
    tx: float,
    ty: float,
    tyaw: float,
    stop_event: threading.Event,
    deadline: float,
    max_attempts: int = 4,
) -> Dict[str, Any]:
    """Retry nav goal publication across brief post-dance localization/planner warm-up windows."""
    pub_res: Dict[str, Any] = {"ok": False, "reason": "发布导航目标点失败"}
    for attempt in range(max(1, int(max_attempts))):
        if stop_event.is_set():
            return {"ok": False, "reason": "任务已中止"}
        pub_res = ros_bridge.publish_nav_goal(tx, ty, tyaw)
        if pub_res.get("ok"):
            return pub_res
        if attempt + 1 >= max_attempts or stop_event.is_set() or (time.monotonic() + 1.5) >= deadline:
            break
        stop_event.wait(timeout=1.5)
    return pub_res


def navigate_to_pose(
    cfg: RosEnvConfig, ros_bridge: RosTopicServiceBridge, motion_exec: MotionCommandExecutor,
    webhook: WebhookDispatcher, callback_url: str, target_id: str,
    state_dict_fn: Callable[[], Dict[str, Any]], is_safety_locked_fn: Callable[[], Tuple[bool, str]],
    stop_event: threading.Event, pause_event: threading.Event,
    idx: int, title: str, tx: float, ty: float, tyaw: float,
    tol: float, is_final: bool, wp_i: int, wp_n: int, deadline: float,
    slam_tap: Optional[Any] = None, on_nav_cleanup: Optional[Callable[[], None]] = None,
) -> Tuple[bool, str]:
    """Navigate robot to (tx, ty, tyaw) with reliable goal delivery, retry on empty path, and pause/resume."""
    udp = motion_exec.motion_udp
    if slam_tap is not None and hasattr(slam_tap, "clear_nav_path"):
        slam_tap.clear_nav_path()
    nav_seq0 = udp.tracker.get_nav_state()[0] if udp is not None else 0
    _, cur_p0, *_ = _read_nav_telemetry(ros_bridge, slam_tap)
    from_s = f"({cur_p0[0]:.2f},{cur_p0[1]:.2f},{cur_p0[2]:.2f})" if cur_p0 is not None else "none"
    pub_res = _publish_goal_with_retry(ros_bridge, tx, ty, tyaw, stop_event, deadline)
    log_agent_event(
        "CHAIN_NAV_GOAL", f"step={idx} wp={wp_i + 1}/{wp_n} from={from_s} target=({tx:.2f},{ty:.2f},{tyaw:.2f})",
        ok=bool(pub_res.get("ok")), topic=pub_res.get("topic", ""), reason=pub_res.get("reason", ""),
    )
    if not pub_res.get("ok"): return False, str(pub_res.get("reason", "发布导航目标点失败"))

    goal_pub_ts = last_progress_ts = time.monotonic()
    retry_count = align_count = terminal_align_count = 0
    best_dist = float("inf")
    anchor_pose, anchor_yaw, xy_arrived_ts, ok_out = None, None, None, False
    fault_retry_count, ever_reached_xy, last_dist = 0, False, None

    def _recover_fault(src: str, rsn: str) -> bool:
        nonlocal fault_retry_count, nav_seq0, goal_pub_ts, last_progress_ts, anchor_pose, anchor_yaw, best_dist, xy_arrived_ts, terminal_align_count
        ok_f, _, uf = try_recover_nav_fault(title, tx, ty, tyaw, src, rsn, last_dist, ever_reached_xy, fault_retry_count, 2, deadline, stop_event, motion_exec, ros_bridge, slam_tap, is_safety_locked_fn, webhook, callback_url, target_id, state_dict_fn, idx)
        if not ok_f: return False
        fault_retry_count, nav_seq0, goal_pub_ts = int(uf["retry"]), int(uf["nav_seq0"]), time.monotonic()
        last_progress_ts, anchor_pose, anchor_yaw, best_dist, xy_arrived_ts, terminal_align_count = goal_pub_ts, None, None, float("inf"), None, 0
        return True
    try:
        while not stop_event.is_set():
            locked, lock_rsn = is_safety_locked_fn()
            if locked:
                ros_bridge.cancel_planning()
                return False, f"安全联锁中断导航: {lock_rsn}"

            if pause_event.is_set():
                pause_t0 = time.monotonic()
                ros_bridge.cancel_planning()
                if slam_tap is not None and hasattr(slam_tap, "clear_nav_path"): slam_tap.clear_nav_path()
                ros_bridge.stop_cmd_vel(); motion_exec.pause_motion_hold()
                if not wait_while_paused(pause_event, stop_event):
                    return False, "任务已中止"
                deadline += time.monotonic() - pause_t0
                ok_g, err_g = motion_exec.ensure_gait_for_nav(stop_event, allow_stand_from_passive=True)
                if not ok_g: return False, f"恢复导航前切换 GAIT 失败: {err_g}"
                if slam_tap is not None and hasattr(slam_tap, "clear_nav_path"): slam_tap.clear_nav_path()
                nav_seq0 = udp.tracker.get_nav_state()[0] if udp is not None else nav_seq0
                pub_res = _publish_goal_with_retry(ros_bridge, tx, ty, tyaw, stop_event, deadline)
                if not pub_res.get("ok"): return False, str(pub_res.get("reason", "恢复导航目标点失败"))
                goal_pub_ts = last_progress_ts = time.monotonic()
                anchor_pose, anchor_yaw, best_dist, retry_count, align_count, terminal_align_count, xy_arrived_ts = None, None, float("inf"), 0, 0, 0, None

            cur_seq, cur_nst, cur_nrsn = udp.tracker.get_nav_state() if udp is not None else (0, "", "")
            since_pub = time.monotonic() - goal_pub_ts
            if cur_seq > nav_seq0:
                if cur_nst == "CANCELLED" and since_pub >= 1.5:
                    ros_bridge.cancel_planning()
                    return False, f"G1 导航已取消: {cur_nrsn or cur_nst}"
                if cur_nst == "FAILED" and cur_nrsn not in ("", "CMD_VEL_TIMEOUT", "TIMEOUT"):
                    if since_pub >= 1.5 and cur_nrsn == "FAULT" and _recover_fault("G1_NAV_STATUS", cur_nrsn): continue
                    if cur_nrsn == "LOC_LOST" or since_pub >= 1.5:
                        ros_bridge.cancel_planning()
                        return False, f"G1 导航失败: {cur_nrsn}"

            ros_ok, pose, conf, delay_ms, local_nav_st, path_len, reason = _read_nav_telemetry(ros_bridge, slam_tap)
            if stop_event.is_set(): return False, "任务已中止"
            if not ros_ok: return False, reason or "ROS 连接中断"
            ros_st = (local_nav_st or "").upper()
            if ros_st in ("FAILED", "ABORTED", "ERROR"):
                if since_pub >= 1.5 and ros_st in ("FAILED", "ABORTED") and _recover_fault("ROS_LOCAL_NAV", local_nav_st): continue
                ros_bridge.cancel_planning()
                return False, f"ROS 导航异常: {local_nav_st}"

            if pose is not None:
                dist = last_dist = math.hypot(pose[0] - tx, pose[1] - ty)
                yaw_delta = 0.0 if anchor_yaw is None else abs((pose[2] - anchor_yaw + math.pi) % (2.0 * math.pi) - math.pi)
                if anchor_pose is None or anchor_yaw is None:
                    anchor_pose, anchor_yaw, best_dist = (pose[0], pose[1]), pose[2], dist
                elif math.hypot(pose[0] - anchor_pose[0], pose[1] - anchor_pose[1]) >= 0.08 or (best_dist - dist) >= 0.08 or yaw_delta >= 0.12:
                    anchor_pose, anchor_yaw, best_dist, last_progress_ts = (pose[0], pose[1]), pose[2], min(best_dist, dist), time.monotonic()
                st_tap = slam_tap.get_live_state() if (slam_tap is not None and slam_tap.is_streaming()) else {}
                cmd_v, cmd_nz = st_tap.get("cmd_vel"), bool(st_tap.get("cmd_vel_nz"))
                v_tag = f"v=({cmd_v[0]:.2f},{cmd_v[1]:.2f},{cmd_v[2]:.2f})" if isinstance(cmd_v, (list, tuple)) and len(cmd_v) >= 3 else "v=无"
                m = motion_exec.get_state()["motion"]
                webhook.emit_async(callback_url, "STEP_PROGRESS", {
                    "step_index": idx, "title": title, "waypoint_index": wp_i + 1, "waypoint_total": wp_n,
                    "target_id": target_id, "state": state_dict_fn(),
                    "pose": {"x": pose[0], "y": pose[1], "yaw": pose[2]},
                    "goal": {"x": round(tx, 3), "y": round(ty, 3)}, "path_len": path_len, "cmd_vel": cmd_v,
                    "localization_confidence": conf, "localization_delay_ms": delay_ms,
                    "remaining_distance_m": round(dist, 3), "local_nav_status": local_nav_st,
                    "motion_state": m.get("state", ""), "nav_input": m.get("nav_input", ""), "nav_status": m.get("nav_status", ""),
                })
                stall_s = time.monotonic() - last_progress_ts
                if dist > tol and not pause_event.is_set() and stall_s >= 2.8:
                    ok_rec, err_rec, upd = handle_nav_stall_recovery(
                        ros_bridge, motion_exec, slam_tap, webhook, callback_url,
                        stop_event, pause_event, state_dict_fn, idx, title, target_id,
                        tx, ty, tyaw, pose, dist, path_len, cmd_v, cmd_nz, v_tag,
                        local_nav_st, m, stall_s, retry_count, align_count, nav_seq0,
                    )
                    if not ok_rec: return False, err_rec
                    if upd.get("reset"):
                        goal_pub_ts = last_progress_ts = time.monotonic()
                        p_u = upd.get("pose", pose)
                        anchor_pose, anchor_yaw = (p_u[0], p_u[1]), p_u[2]
                        nav_seq0, retry_count, align_count = int(upd.get("nav_seq0", nav_seq0)), int(upd.get("retry_count", retry_count)), int(upd.get("align_count", align_count))
                paused_udp = cur_seq > nav_seq0 and cur_nst == "PAUSED" and cur_nrsn not in ("", "CMD_VEL_TIMEOUT", "TIMEOUT")
                nav_ok = True if not is_final else (ros_st in ("", "SUCCEEDED", "REACHED", "ARRIVED", "IDLE") and not paused_udp)
                if dist <= tol:
                    if xy_arrived_ts is None: xy_arrived_ts = time.monotonic(); ever_reached_xy = True
                    yaw_err = abs(wrap_angle(pose[2] - tyaw))
                    yaw_ok = (not is_final) or (yaw_err <= cfg.arrival_yaw_tolerance_rad)
                    if is_final and not yaw_ok and not pause_event.is_set():
                        act, err_ya, upd_ya = try_align_terminal_yaw(
                            ros_bridge, motion_exec, slam_tap, webhook, callback_url,
                            stop_event, pause_event, state_dict_fn, idx, title, target_id,
                            tx, ty, tyaw, tol, cfg.arrival_yaw_tolerance_rad, time.monotonic() - xy_arrived_ts, stall_s, terminal_align_count,
                        )
                        terminal_align_count = int(upd_ya.get("align_count", terminal_align_count))
                        if act in ("abort", "fail"):
                            ros_bridge.cancel_planning(); return False, err_ya
                        if act == "regoal":
                            nav_seq0 = int(upd_ya.get("nav_seq0", nav_seq0)); goal_pub_ts = last_progress_ts = time.monotonic()
                            p_ya = upd_ya.get("pose", pose)
                            anchor_pose, anchor_yaw, best_dist, xy_arrived_ts = (p_ya[0], p_ya[1]), p_ya[2], float("inf"), None
                            continue
                        if act == "retry":
                            last_progress_ts = time.monotonic(); p_ya = upd_ya.get("pose", pose)
                            anchor_pose, anchor_yaw = (p_ya[0], p_ya[1]), p_ya[2]; continue
                        if act == "aligned":
                            yaw_ok, nav_ok = True, True
                    if nav_ok and yaw_ok and not pause_event.is_set():
                        if is_final:
                            if on_nav_cleanup is not None: on_nav_cleanup()
                            ros_bridge.cancel_planning()
                            if udp is not None:
                                ok_exit, err_exit = settle_exit_nav_active(udp, motion_exec._send_udp, motion_exec._robot_id(), timeout_s=3.5, stop_event=stop_event)
                                log_agent_event("CHAIN_NAV_SETTLE", f"step={idx} exit_nav ok={ok_exit}", ok=ok_exit, mode=udp.tracker.mode, nav_input=udp.tracker.nav_input, reason=err_exit)
                                if not ok_exit and (stop_event.is_set() or udp.tracker.is_safety_locked): return False, err_exit
                            else:
                                ros_bridge.stop_cmd_vel()
                        ok_out = True; return True, ""
                elif dist > tol + 0.12:
                    xy_arrived_ts = None

            if time.monotonic() >= deadline:
                return False, f"导航至 '{title}' ({tx:.2f}, {ty:.2f}) 超时"
            stop_event.wait(timeout=cfg.nav_poll_interval_s)
        return False, "任务已中止"
    finally:
        if (not ok_out or is_final) and slam_tap is not None and hasattr(slam_tap, "clear_nav_path"):
            slam_tap.clear_nav_path()


def execute_nav_node(
    cfg: RosEnvConfig, ros_bridge: RosTopicServiceBridge, motion_exec: MotionCommandExecutor,
    webhook: WebhookDispatcher, callback_url: str, target_id: str,
    state_dict_fn: Callable[[], Dict[str, Any]], is_safety_locked_fn: Callable[[], Tuple[bool, str]],
    stop_event: threading.Event, pause_event: threading.Event,
    ensure_loc_fn: Optional[Callable[[], Tuple[bool, str]]],
    idx: int, title: str, node: Dict[str, Any],
    slam_tap: Optional[Any] = None, on_nav_cleanup: Optional[Callable[[], None]] = None, pre_prepared: bool = False,
) -> Tuple[bool, str]:
    """Ensure localization is up first (unless pre_prepared), switch to GAIT, and traverse trajectory waypoints."""
    if not pre_prepared:
        if ensure_loc_fn is not None:
            need_switch = not ros_bridge.is_ros_master_reachable()
            if need_switch:
                webhook.emit_async(callback_url, "STEP_STATUS", {
                    "step_index": idx, "title": title, "target_id": target_id,
                    "phase": "nav_switching", "message": "正在切换至导航模式（定位与规划初始化中）...", "state": state_dict_fn(),
                })
            ok_loc, err_loc = ensure_loc_fn()
            if not ok_loc or stop_event.is_set():
                return False, (err_loc if not ok_loc else "任务已中止")
            if need_switch:
                webhook.emit_async(callback_url, "STEP_STATUS", {
                    "step_index": idx, "title": title, "target_id": target_id,
                    "phase": "nav_ready", "message": "导航模式已就绪，开始前往目标点", "state": state_dict_fn(),
                })
        ok_g, err_g = motion_exec.ensure_gait_for_nav(stop_event, allow_stand_from_passive=True)
        if not ok_g:
            return False, f"导航前切换 GAIT 失败: {err_g}"

    raw_wps = node.get("waypoints") if isinstance(node.get("waypoints"), list) else []
    targets = [
        (float(w["x"]), float(w["y"]), float(w.get("yaw", 0.0)))
        for w in raw_wps if isinstance(w, dict) and "x" in w and "y" in w
    ]
    if not targets or any(k in node for k in ("target_x", "targetX", "target_y", "targetY")):
        tx, ty, tyaw = (
            float(node.get(k1, node.get(k2, 0.0)))
            for k1, k2 in (("target_x", "targetX"), ("target_y", "targetY"), ("target_yaw", "targetYaw"))
        )
        if not targets or math.hypot(targets[-1][0] - tx, targets[-1][1] - ty) > 0.05:
            targets.append((tx, ty, tyaw))
    deadline = time.monotonic() + cfg.nav_goal_timeout_s
    for wi, (wx, wy, wyaw) in enumerate(targets):
        is_final = wi == len(targets) - 1
        tol = cfg.arrival_xy_tolerance_m if is_final else max(0.35, cfg.arrival_xy_tolerance_m * 1.8)
        if not is_final:
            _ok_r, cur_pose, *_ = _read_nav_telemetry(ros_bridge, slam_tap)
            if cur_pose is not None:
                d_cur, nx, ny = math.hypot(cur_pose[0] - wx, cur_pose[1] - wy), targets[wi + 1][0], targets[wi + 1][1]
                behind = ((wx - cur_pose[0]) * (nx - cur_pose[0]) + (wy - cur_pose[1]) * (ny - cur_pose[1])) < 0.0
                if d_cur <= tol or (d_cur <= 1.5 and behind): continue
        ok, err = navigate_to_pose(
            cfg, ros_bridge, motion_exec, webhook, callback_url, target_id,
            state_dict_fn, is_safety_locked_fn, stop_event, pause_event,
            idx, title, wx, wy, wyaw, tol, is_final, wi, len(targets), deadline,
            slam_tap=slam_tap, on_nav_cleanup=on_nav_cleanup,
        )
        if not ok: return False, err
    return True, ""
