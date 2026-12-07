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
    cfg: RosEnvConfig,
    ros_bridge: RosTopicServiceBridge,
    motion_exec: MotionCommandExecutor,
    webhook: WebhookDispatcher,
    callback_url: str,
    target_id: str,
    state_dict_fn: Callable[[], Dict[str, Any]],
    is_safety_locked_fn: Callable[[], Tuple[bool, str]],
    stop_event: threading.Event,
    pause_event: threading.Event,
    idx: int,
    title: str,
    tx: float,
    ty: float,
    tyaw: float,
    tol: float,
    is_final: bool,
    wp_i: int,
    wp_n: int,
    deadline: float,
    slam_tap: Optional[Any] = None,
    on_nav_cleanup: Optional[Callable[[], None]] = None,
) -> Tuple[bool, str]:
    """Navigate robot to (tx, ty, tyaw) with reliable goal delivery, retry on empty path, and pause/resume."""
    udp = motion_exec.motion_udp
    if slam_tap is not None and hasattr(slam_tap, "clear_nav_path"):
        slam_tap.clear_nav_path()
    nav_seq0 = udp.tracker.get_nav_state()[0] if udp is not None else 0
    pub_res = _publish_goal_with_retry(ros_bridge, tx, ty, tyaw, stop_event, deadline)
    log_agent_event(
        "CHAIN_NAV_GOAL", f"step={idx} wp={wp_i + 1}/{wp_n} target=({tx:.2f},{ty:.2f},{tyaw:.2f})",
        ok=bool(pub_res.get("ok")), topic=pub_res.get("topic", ""), reason=pub_res.get("reason", ""),
    )
    if not pub_res.get("ok"):
        return False, str(pub_res.get("reason", "发布导航目标点失败"))

    goal_pub_ts = last_progress_ts = time.monotonic()
    retry_count, best_dist = 0, float("inf")
    anchor_pose: Optional[Tuple[float, float]] = None
    xy_arrived_ts: Optional[float] = None

    while not stop_event.is_set():
        locked, lock_rsn = is_safety_locked_fn()
        if locked:
            ros_bridge.cancel_planning()
            return False, f"安全联锁中断导航: {lock_rsn}"

        if pause_event.is_set():
            pause_t0 = time.monotonic()
            ros_bridge.cancel_planning()
            ros_bridge.stop_cmd_vel()
            motion_exec.pause_motion_hold()
            if not wait_while_paused(pause_event, stop_event):
                return False, "任务已中止"
            deadline += time.monotonic() - pause_t0
            ok_g, err_g = motion_exec.ensure_gait_for_nav(stop_event, allow_stand_from_passive=True)
            if not ok_g:
                return False, f"恢复导航前切换 GAIT 失败: {err_g}"
            if slam_tap is not None and hasattr(slam_tap, "clear_nav_path"):
                slam_tap.clear_nav_path()
            nav_seq0 = udp.tracker.get_nav_state()[0] if udp is not None else nav_seq0
            pub_res = _publish_goal_with_retry(ros_bridge, tx, ty, tyaw, stop_event, deadline)
            if not pub_res.get("ok"):
                return False, str(pub_res.get("reason", "恢复导航目标点失败"))
            goal_pub_ts = last_progress_ts = time.monotonic()
            anchor_pose, best_dist, retry_count, xy_arrived_ts = None, float("inf"), 0, None

        cur_seq, cur_nst, cur_nrsn = udp.tracker.get_nav_state() if udp is not None else (0, "", "")
        since_pub = time.monotonic() - goal_pub_ts
        if cur_seq > nav_seq0:
            if cur_nst == "CANCELLED" and since_pub >= 1.5:
                ros_bridge.cancel_planning()
                return False, f"G1 导航已取消: {cur_nrsn or cur_nst}"
            if cur_nst == "FAILED" and cur_nrsn not in ("", "CMD_VEL_TIMEOUT", "TIMEOUT"):
                if cur_nrsn == "LOC_LOST" or since_pub >= 1.5:
                    ros_bridge.cancel_planning()
                    return False, f"G1 导航失败: {cur_nrsn}"

        ros_ok, pose, conf, delay_ms, local_nav_st, path_len, reason = _read_nav_telemetry(ros_bridge, slam_tap)
        if stop_event.is_set():
            return False, "任务已中止"
        if not ros_ok:
            return False, reason or "ROS 连接中断"
        ros_st = (local_nav_st or "").upper()
        if ros_st in ("FAILED", "ABORTED", "ERROR"):
            ros_bridge.cancel_planning()
            return False, f"ROS 导航异常: {local_nav_st}"

        if pose is not None:
            dist = math.hypot(pose[0] - tx, pose[1] - ty)
            if anchor_pose is None:
                anchor_pose, best_dist = (pose[0], pose[1]), dist
            elif math.hypot(pose[0] - anchor_pose[0], pose[1] - anchor_pose[1]) >= 0.08 or (best_dist - dist) >= 0.08:
                anchor_pose, best_dist, last_progress_ts = (pose[0], pose[1]), min(best_dist, dist), time.monotonic()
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
            if dist > tol and not pause_event.is_set() and stall_s >= 5.5:
                if retry_count < 2:
                    retry_count += 1
                    motion_exec.ensure_gait_for_nav(stop_event, allow_stand_from_passive=True)
                    if udp is not None and udp.tracker.mode == "GAIT" and udp.tracker.nav_input == "TIMEOUT":
                        motion_exec._send_udp("GAIT")
                    ros_bridge.cancel_planning()
                    if slam_tap is not None and hasattr(slam_tap, "clear_nav_path"):
                        slam_tap.clear_nav_path()
                    nav_seq0 = udp.tracker.get_nav_state()[0] if udp is not None else nav_seq0
                    r_pub = ros_bridge.publish_nav_goal(tx, ty, tyaw, force_cli=(retry_count >= 2), bypass_web=(retry_count >= 1))
                    if stop_event.is_set():
                        return False, "任务已中止"
                    goal_pub_ts = last_progress_ts = time.monotonic(); anchor_pose = (pose[0], pose[1])
                    log_agent_event("CHAIN_NAV_RETRY", f"step={idx} retry={retry_count} path={path_len} stall={stall_s:.1f}s {v_tag}", ok=bool(r_pub.get("ok")), reason=r_pub.get("reason", ""))
                    webhook.emit_async(callback_url, "STEP_STATUS", {"step_index": idx, "title": title, "target_id": target_id, "phase": "nav_retry", "message": f"未检测到移动(距目标 {dist:.2f}m, 路径={path_len}点, {v_tag}, 状态={m.get('state','')}/{m.get('nav_input','')})，第 {retry_count}/2 次重试下发目标点", "state": state_dict_fn()})
                elif stall_s >= 8.0:
                    ros_bridge.cancel_planning(); ros_bridge.stop_cmd_vel()
                    hint = "全局路径=0点，目标点可能不可达或被障碍物阻挡，请检查目标点/地图/定位" if path_len == 0 else ("ROS已输出速度但运控nav_input=TIMEOUT，请检查机载 nav_gait_bridge/DDS 桥接或重启定位导航" if cmd_nz else "已有路径但/teb_polar_node/cmd_vel无非零速度，请检查 teb_polar 节点、障碍物或定位TF")
                    return False, f"导航至 '{title}' ({tx:.2f},{ty:.2f}) 停滞未移动(距目标 {dist:.2f}m, 路径={path_len}点, {v_tag}, 状态={m.get('state','')}/{m.get('nav_input','')}/{local_nav_st or ''})：{hint}"
            paused_udp = cur_seq > nav_seq0 and cur_nst == "PAUSED" and cur_nrsn not in ("", "CMD_VEL_TIMEOUT", "TIMEOUT")
            nav_ok = True if not is_final else (ros_st in ("", "SUCCEEDED", "REACHED", "ARRIVED", "IDLE") and not paused_udp)
            if dist <= tol:
                if xy_arrived_ts is None:
                    xy_arrived_ts = time.monotonic()
                yaw_err = abs(((pose[2] - tyaw + math.pi) % (2.0 * math.pi)) - math.pi)
                yaw_ok = (not is_final) or (yaw_err <= cfg.arrival_yaw_tolerance_rad) or ((time.monotonic() - xy_arrived_ts) >= 8.0)
                if nav_ok and yaw_ok and not pause_event.is_set():
                    if is_final:
                        if on_nav_cleanup is not None:
                            on_nav_cleanup()
                        ros_bridge.cancel_planning()
                        if udp is not None:
                            ok_exit, err_exit = settle_exit_nav_active(udp, motion_exec._send_udp, motion_exec._robot_id(), timeout_s=3.5, stop_event=stop_event)
                            log_agent_event("CHAIN_NAV_SETTLE", f"step={idx} exit_nav ok={ok_exit}", ok=ok_exit, mode=udp.tracker.mode, nav_input=udp.tracker.nav_input, reason=err_exit)
                            if not ok_exit and (stop_event.is_set() or udp.tracker.is_safety_locked):
                                return False, err_exit
                        else:
                            ros_bridge.stop_cmd_vel()
                    return True, ""
            elif dist > tol + 0.12:
                xy_arrived_ts = None

        if time.monotonic() >= deadline:
            return False, f"导航至 '{title}' ({tx:.2f}, {ty:.2f}) 超时"
        stop_event.wait(timeout=cfg.nav_poll_interval_s)
    return False, "任务已中止"


def execute_nav_node(
    cfg: RosEnvConfig,
    ros_bridge: RosTopicServiceBridge,
    motion_exec: MotionCommandExecutor,
    webhook: WebhookDispatcher,
    callback_url: str,
    target_id: str,
    state_dict_fn: Callable[[], Dict[str, Any]],
    is_safety_locked_fn: Callable[[], Tuple[bool, str]],
    stop_event: threading.Event,
    pause_event: threading.Event,
    ensure_loc_fn: Optional[Callable[[], Tuple[bool, str]]],
    idx: int,
    title: str,
    node: Dict[str, Any],
    slam_tap: Optional[Any] = None,
    on_nav_cleanup: Optional[Callable[[], None]] = None,
    pre_prepared: bool = False,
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
            if cur_pose is not None and math.hypot(cur_pose[0] - wx, cur_pose[1] - wy) <= tol:
                continue
        ok, err = navigate_to_pose(
            cfg, ros_bridge, motion_exec, webhook, callback_url, target_id,
            state_dict_fn, is_safety_locked_fn, stop_event, pause_event,
            idx, title, wx, wy, wyaw, tol, is_final, wi, len(targets), deadline,
            slam_tap=slam_tap, on_nav_cleanup=on_nav_cleanup,
        )
        if not ok:
            return False, err
    return True, ""
