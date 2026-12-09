# @file: src/task_chain/chain_nav_recovery.py
# @brief: In-place rotation deadzone detection, closed-loop UDP yaw alignment, and stall recovery for chain navigation.
# @exports: is_rotation_deadzone_stall, align_heading_to_goal_udp, handle_nav_stall_recovery, try_recover_nav_fault

from __future__ import annotations

import math
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

from src.commands.motion_command_executor import MotionCommandExecutor
from src.config.agent_logger import log_agent_event
from src.ros_bridge.ros_topic_service_bridge import RosTopicServiceBridge
from src.task_chain.webhook_dispatcher import WebhookDispatcher


def _wrap_angle(rad: float) -> float:
    """Wrap angle in radians into [-pi, pi)."""
    return (rad + math.pi) % (2.0 * math.pi) - math.pi


def is_rotation_deadzone_stall(cmd_v: Any, nav_input: str) -> bool:
    """Detect TEB emitting small in-place vyaw while g1_ctrl_vsis remains outside NAV_ACTIVE."""
    if not isinstance(cmd_v, (list, tuple)) or len(cmd_v) < 3:
        return False
    vx, vy, vyaw = abs(float(cmd_v[0])), abs(float(cmd_v[1])), abs(float(cmd_v[2]))
    return vx < 0.06 and vy < 0.06 and 0.02 <= vyaw < 0.45 and str(nav_input or "").upper() != "ACTIVE"


def align_heading_to_goal_udp(
    ros_bridge: RosTopicServiceBridge,
    motion_exec: MotionCommandExecutor,
    slam_tap: Any,
    stop_event: threading.Event,
    pause_event: threading.Event,
    tx: float,
    ty: float,
    cmd_vyaw: float = 0.0,
) -> Tuple[bool, float, str]:
    """Rotate robot via closed-loop UDP pulses toward (tx, ty) to escape TEB yaw deadzone."""
    if slam_tap is None or not slam_tap.is_streaming():
        return False, 0.0, "slam_tap未运行"
    ros_bridge.cancel_planning()
    ok_g, err_g = motion_exec.ensure_gait_for_nav(stop_event, allow_stand_from_passive=True)
    if not ok_g:
        return False, 0.0, err_g or "ensure_gait_for_nav失败"
    p0 = slam_tap.get_live_state().get("pose")
    if not isinstance(p0, (list, tuple)) or len(p0) < 3:
        return False, 0.0, "定位位姿缺失"
    yaw0, t0, max_moved, nudged = float(p0[2]), time.monotonic(), 0.0, False
    auth = motion_exec.arbiter.state.value
    while (time.monotonic() - t0) < 3.2:
        if stop_event.is_set():
            return False, max_moved, "任务已中止"
        if pause_event.is_set():
            return False, max_moved, "任务已暂停"
        pose = slam_tap.get_live_state().get("pose")
        if not isinstance(pose, (list, tuple)) or len(pose) < 3:
            stop_event.wait(0.08)
            continue
        px, py, yaw = float(pose[0]), float(pose[1]), float(pose[2])
        max_moved = max(max_moved, abs(_wrap_angle(yaw - yaw0)))
        yaw_err = _wrap_angle(math.atan2(ty - py, tx - px) - yaw)
        if abs(yaw_err) <= 0.22:
            break
        if (time.monotonic() - t0) >= 1.6 and max_moved < 0.04:
            return False, max_moved, f"UDP自旋1.6s航向无变化({max_moved:.2f}rad)"
        if abs(yaw_err) < 0.25 and not nudged and abs(cmd_vyaw) >= 0.02:
            turn_cmd, dur_s, nudged = ("TURN_LEFT" if cmd_vyaw > 0 else "TURN_RIGHT"), "0.55", True
        else:
            turn_cmd, dur_s = ("TURN_LEFT" if yaw_err > 0 else "TURN_RIGHT"), "0.45"
        res = motion_exec._execute_velocity_cmd(turn_cmd, [dur_s], auth, arm_watchdog=False)
        if not res.ok:
            return False, max_moved, res.message or "UDP转向执行失败"
        stop_event.wait(0.35)
    stop_event.wait(0.20)
    if stop_event.is_set():
        return False, max_moved, "任务已中止"
    p1 = slam_tap.get_live_state().get("pose")
    if isinstance(p1, (list, tuple)) and len(p1) >= 3:
        max_moved = max(max_moved, abs(_wrap_angle(float(p1[2]) - yaw0)))
    if hasattr(slam_tap, "clear_nav_path"):
        slam_tap.clear_nav_path()
    ok_g2, err_g2 = motion_exec.ensure_gait_for_nav(stop_event, allow_stand_from_passive=True)
    if not ok_g2:
        return False, max_moved, err_g2 or "旋转后恢复GAIT失败"
    return True, max_moved, ""


def handle_nav_stall_recovery(
    ros_bridge: RosTopicServiceBridge,
    motion_exec: MotionCommandExecutor,
    slam_tap: Any,
    webhook: WebhookDispatcher,
    callback_url: Optional[str],
    stop_event: threading.Event,
    pause_event: threading.Event,
    state_dict_fn: Callable[[], Dict[str, Any]],
    idx: int,
    title: str,
    target_id: str,
    tx: float,
    ty: float,
    tyaw: float,
    pose: Tuple[float, float, float],
    dist: float,
    path_len: int,
    cmd_v: Any,
    cmd_nz: bool,
    v_tag: str,
    local_nav_st: str,
    m: Dict[str, Any],
    stall_s: float,
    retry_count: int,
    align_count: int,
    nav_seq0: int,
) -> Tuple[bool, str, Dict[str, Any]]:
    """Handle yaw-deadzone UDP alignment, TEB goal retry, or terminal stall failure."""
    nav_in = str(m.get("nav_input", ""))
    udp = getattr(motion_exec, "motion_udp", None)
    if align_count < 2 and is_rotation_deadzone_stall(cmd_v, nav_in) and stall_s >= 2.8:
        align_count += 1
        vyaw = float(cmd_v[2]) if isinstance(cmd_v, (list, tuple)) and len(cmd_v) >= 3 else 0.0
        ok_a, moved, err_a = align_heading_to_goal_udp(ros_bridge, motion_exec, slam_tap, stop_event, pause_event, tx, ty, vyaw)
        if stop_event.is_set():
            return False, "任务已中止", {}
        p_now = slam_tap.get_live_state().get("pose") if (slam_tap is not None and slam_tap.is_streaming()) else None
        p_out = (float(p_now[0]), float(p_now[1]), float(p_now[2])) if isinstance(p_now, (list, tuple)) and len(p_now) >= 3 else pose
        nav_seq0 = udp.tracker.get_nav_state()[0] if udp is not None else nav_seq0
        r_pub = ros_bridge.publish_nav_goal(tx, ty, tyaw, force_cli=False, bypass_web=True)
        if stop_event.is_set():
            return False, "任务已中止", {}
        log_agent_event("CHAIN_NAV_ALIGN", f"step={idx} align={align_count} moved={moved:.2f}rad ok={ok_a} {v_tag}", ok=bool(r_pub.get("ok")), reason=err_a or r_pub.get("reason", ""))
        webhook.emit_async(callback_url, "STEP_STATUS", {"step_index": idx, "title": title, "target_id": target_id, "phase": "nav_align", "message": f"检测到原地转向死区({v_tag}/{nav_in})，第 {align_count}/2 次UDP闭环转向对齐(偏转 {moved:.2f}rad)并重发目标", "state": state_dict_fn()})
        return True, "", {"reset": True, "align_count": align_count, "nav_seq0": nav_seq0, "pose": p_out}
    if stall_s >= 5.5 and retry_count < 2:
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
            return False, "任务已中止", {}
        log_agent_event("CHAIN_NAV_RETRY", f"step={idx} retry={retry_count} path={path_len} stall={stall_s:.1f}s {v_tag}", ok=bool(r_pub.get("ok")), reason=r_pub.get("reason", ""))
        webhook.emit_async(callback_url, "STEP_STATUS", {"step_index": idx, "title": title, "target_id": target_id, "phase": "nav_retry", "message": f"未检测到移动(距目标 {dist:.2f}m, 路径={path_len}点, {v_tag}, 状态={m.get('state','')}/{nav_in})，第 {retry_count}/2 次重试下发目标点", "state": state_dict_fn()})
        return True, "", {"reset": True, "retry_count": retry_count, "nav_seq0": nav_seq0, "pose": pose}
    if stall_s >= 8.0:
        ros_bridge.cancel_planning(); ros_bridge.stop_cmd_vel()
        if path_len == 0:
            hint = "全局路径=0点，目标点可能不可达或被障碍物阻挡，请检查目标点/地图/定位"
        elif cmd_nz:
            hint = "ROS已输出速度但运控nav_input=TIMEOUT(含原地转向死区未脱困)，请检查机载 nav_gait_bridge/DDS 桥接或重启定位导航" if is_rotation_deadzone_stall(cmd_v, nav_in) else "ROS已输出速度但运控nav_input=TIMEOUT，请检查机载 nav_gait_bridge/DDS 桥接或重启定位导航"
        else:
            hint = "已有路径但/teb_polar_node/cmd_vel无非零速度，请检查 teb_polar 节点、障碍物或定位TF"
        return False, f"导航至 '{title}' ({tx:.2f},{ty:.2f}) 停滞未移动(距目标 {dist:.2f}m, 路径={path_len}点, {v_tag}, 状态={m.get('state','')}/{nav_in}/{local_nav_st or ''})：{hint}", {}
    return True, "", {}


def try_recover_nav_fault(
    title: str, tx: float, ty: float, tyaw: float,
    source: str, fault_reason: str, dist_val: Optional[float], ever_reached_xy: bool,
    fault_retry_count: int, max_retries: int, deadline: float,
    stop_event: threading.Event, motion_exec: MotionCommandExecutor,
    ros_bridge: RosTopicServiceBridge, slam_tap: Any,
    is_safety_locked_fn: Callable[[], Tuple[bool, str]],
    webhook: WebhookDispatcher, callback_url: Optional[str],
    target_id: str, state_dict_fn: Callable[[], Dict[str, Any]], idx: int,
) -> Tuple[bool, str, Dict[str, Any]]:
    """无安全锁且运控仍健康的导航 FAILED/FAULT 自动取消重发闭环恢复。"""
    rsn_up = (fault_reason or "").strip().upper()
    if fault_retry_count >= max_retries or (deadline - time.monotonic()) <= 1.5:
        return False, "retries_exhausted", {}
    if rsn_up == "LOC_LOST":
        return False, "loc_lost", {}
    locked, lock_rsn = is_safety_locked_fn()
    if locked:
        return False, f"safety_locked:{lock_rsn}", {}
    st = motion_exec.get_state() or {}
    m = st.get("motion") if isinstance(st.get("motion"), dict) else {}
    if bool(m.get("safety_locked")):
        return False, "motion_safety_locked", {}
    if list(m.get("active_faults") or []):
        return False, "active_faults_present", {}
    mode_up = str(m.get("state") or "").upper()
    if mode_up in ("ESTOP", "FAULT", "PASSIVE", "MANUAL_OVERRIDE"):
        return False, f"unhealthy_mode:{mode_up}", {}

    next_retry = fault_retry_count + 1
    ros_bridge.cancel_planning()
    if slam_tap is not None and hasattr(slam_tap, "clear_nav_path"):
        slam_tap.clear_nav_path()
    ros_bridge.stop_cmd_vel()
    if stop_event.wait(0.25):
        return False, "stopped", {}

    ok_g, err_g = motion_exec.ensure_gait_for_nav(stop_event, allow_stand_from_passive=False)
    if not ok_g:
        return False, f"ensure_gait_failed:{err_g}", {}

    udp = getattr(motion_exec, "motion_udp", None)
    nav_seq0 = udp.tracker.get_nav_state()[0] if udp is not None else 0
    pub_res = ros_bridge.publish_nav_goal(
        tx, ty, tyaw, force_cli=(next_retry >= 2), bypass_web=(next_retry >= 2),
    )
    if not pub_res.get("ok"):
        return False, str(pub_res.get("reason") or "republish_failed"), {}

    dist_txt = f"{dist_val:.2f}m" if dist_val is not None else "unknown"
    log_agent_event(
        "CHAIN_NAV_FAULT_RETRY",
        f"step={idx} retry={next_retry}/{max_retries} src={source} reason={fault_reason} dist={dist_txt} xy_reached={ever_reached_xy} mode={mode_up}",
        ok=True, target_id=target_id, source=source, reason=fault_reason,
    )
    webhook.emit_async(callback_url, "STEP_STATUS", {
        "step_index": idx, "title": title, "target_id": target_id,
        "phase": "nav_retry", "state": state_dict_fn(),
        "message": f"导航 '{title}' 触发{source}({fault_reason}, 距目标{dist_txt}), 运控{mode_up}正常，自动第{next_retry}/{max_retries}次重发目标",
    })
    return True, "", {"retry": next_retry, "nav_seq0": nav_seq0}
