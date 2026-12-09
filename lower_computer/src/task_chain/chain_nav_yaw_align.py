# @file: src/task_chain/chain_nav_yaw_align.py
# @brief: Shared pose extraction and closed-loop UDP yaw alignment helpers for mid-route deadzones and terminal heading.
# @exports: wrap_angle, extract_pose_tuple, align_heading_to_yaw_udp, try_align_terminal_yaw

from __future__ import annotations

import math
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

from src.commands.motion_action_helpers import settle_exit_nav_active
from src.commands.motion_command_executor import MotionCommandExecutor
from src.config.agent_logger import log_agent_event
from src.ros_bridge.ros_topic_service_bridge import RosTopicServiceBridge
from src.task_chain.webhook_dispatcher import WebhookDispatcher


def wrap_angle(rad: float) -> float:
    """Wrap angle in radians into [-pi, pi)."""
    return (float(rad) + math.pi) % (2.0 * math.pi) - math.pi


def extract_pose_tuple(raw: Any) -> Optional[Tuple[float, float, float]]:
    """Normalize dict or sequence pose payload into (x, y, yaw) tuple."""
    if isinstance(raw, dict) and "x" in raw and "y" in raw:
        return (float(raw["x"]), float(raw["y"]), float(raw.get("yaw", 0.0)))
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        return (float(raw[0]), float(raw[1]), float(raw[2]))
    return None


def _read_pose_tuple(ros_bridge: RosTopicServiceBridge, slam_tap: Any) -> Optional[Tuple[float, float, float]]:
    if slam_tap is not None and slam_tap.is_streaming():
        p = extract_pose_tuple(slam_tap.get_live_state().get("pose"))
        if p is not None:
            return p
    snap = ros_bridge.read_telemetry_snapshot()
    return extract_pose_tuple(snap.pose)


def _select_pulse(abs_err: float, reversed_sign: bool, use_cmd_nudge: bool, cmd_vyaw: float) -> Tuple[str, float, Optional[str]]:
    if use_cmd_nudge:
        return "0.55", 0.35, ("TURN_LEFT" if cmd_vyaw > 0 else "TURN_RIGHT")
    if reversed_sign:
        return "0.18", 0.24, None
    if abs_err >= 0.80:
        return "0.70", 0.55, None
    if abs_err >= 0.35:
        return "0.45", 0.38, None
    return "0.22", 0.26, None


def align_heading_to_yaw_udp(
    ros_bridge: RosTopicServiceBridge,
    motion_exec: MotionCommandExecutor,
    slam_tap: Any,
    stop_event: threading.Event,
    pause_event: threading.Event,
    target_yaw: Optional[float] = None,
    tx: Optional[float] = None,
    ty: Optional[float] = None,
    cmd_vyaw: float = 0.0,
    tol_rad: float = 0.15,
    max_duration_s: float = 7.5,
) -> Tuple[bool, float, float, str]:
    """Rotate robot via closed-loop UDP pulses toward target_yaw (or (tx, ty) when target_yaw is None)."""
    p0 = _read_pose_tuple(ros_bridge, slam_tap)
    if p0 is None:
        return False, 0.0, math.pi, "定位位姿缺失"
    ros_bridge.cancel_planning()
    ros_bridge.stop_cmd_vel()
    udp = getattr(motion_exec, "motion_udp", None)
    if udp is not None:
        m_cur = str(getattr(udp.tracker, "mode", "") or "").upper()
        n_cur = str(getattr(udp.tracker, "nav_input", "") or "").upper()
        if m_cur == "NAV_ACTIVE" or n_cur == "ACTIVE":
            ok_ex, err_ex = settle_exit_nav_active(udp, motion_exec._send_udp, motion_exec._robot_id(), timeout_s=2.5, stop_event=stop_event)
            if not ok_ex and (stop_event.is_set() or udp.tracker.is_safety_locked):
                return False, 0.0, math.pi, err_ex or "退出 NAV_ACTIVE 失败"
    ok_g, err_g = motion_exec.ensure_gait_for_nav(stop_event, allow_stand_from_passive=True)
    if not ok_g:
        return False, 0.0, math.pi, err_g or "ensure_gait_for_nav失败"

    yaw0, t0, max_moved, nudged, prev_err = p0[2], time.monotonic(), 0.0, False, None
    auth = motion_exec.arbiter.state.value
    while (time.monotonic() - t0) < max(0.8, float(max_duration_s)):
        if stop_event.is_set():
            return False, max_moved, math.pi, "任务已中止"
        if pause_event.is_set():
            return False, max_moved, math.pi, "任务已暂停"
        if udp is not None and udp.tracker.is_safety_locked:
            return False, max_moved, math.pi, f"安全联锁中断转向: {udp.tracker.safety_lock_reason()}"
        pose = _read_pose_tuple(ros_bridge, slam_tap)
        if pose is None:
            stop_event.wait(0.08)
            continue
        px, py, yaw = pose
        max_moved = max(max_moved, abs(wrap_angle(yaw - yaw0)))
        desired = float(target_yaw) if target_yaw is not None else math.atan2(float(ty or 0.0) - py, float(tx or 0.0) - px)
        yaw_err = wrap_angle(desired - yaw)
        abs_err = abs(yaw_err)
        if abs_err <= tol_rad:
            break
        if (time.monotonic() - t0) >= 2.2 and max_moved < 0.04:
            return False, max_moved, abs_err, f"UDP自旋2.2s航向无变化({max_moved:.2f}rad)"
        reversed_sign = prev_err is not None and (prev_err * yaw_err) < 0.0 and abs_err < abs(prev_err)
        use_nudge = target_yaw is None and abs_err < 0.25 and not nudged and abs(cmd_vyaw) >= 0.02
        if use_nudge:
            nudged = True
        dur_s, wait_s, forced_cmd = _select_pulse(abs_err, reversed_sign, use_nudge, cmd_vyaw)
        prev_err = yaw_err
        turn_cmd = forced_cmd or ("TURN_LEFT" if yaw_err > 0.0 else "TURN_RIGHT")
        res = motion_exec._execute_velocity_cmd(turn_cmd, [dur_s], auth, arm_watchdog=False)
        if not res.ok:
            return False, max_moved, abs_err, res.message or "UDP转向执行失败"
        stop_event.wait(wait_s)

    stop_event.wait(0.25)
    if stop_event.is_set():
        return False, max_moved, math.pi, "任务已中止"
    p1 = _read_pose_tuple(ros_bridge, slam_tap)
    final_err = abs(wrap_angle((float(target_yaw) if target_yaw is not None else math.atan2(float(ty or 0.0) - p0[1], float(tx or 0.0) - p0[0])) - p0[2]))
    if p1 is not None:
        max_moved = max(max_moved, abs(wrap_angle(p1[2] - yaw0)))
        desired1 = float(target_yaw) if target_yaw is not None else math.atan2(float(ty or 0.0) - p1[1], float(tx or 0.0) - p1[0])
        final_err = abs(wrap_angle(desired1 - p1[2]))
    if slam_tap is not None and hasattr(slam_tap, "clear_nav_path"):
        slam_tap.clear_nav_path()
    ok_g2, err_g2 = motion_exec.ensure_gait_for_nav(stop_event, allow_stand_from_passive=True)
    if not ok_g2:
        return False, max_moved, final_err, err_g2 or "旋转后恢复GAIT失败"
    if final_err <= tol_rad:
        return True, max_moved, final_err, ""
    return False, max_moved, final_err, f"航向未完全收敛(剩余偏差 {math.degrees(final_err):.1f}°)"


def try_align_terminal_yaw(
    ros_bridge: RosTopicServiceBridge,
    motion_exec: MotionCommandExecutor,
    slam_tap: Any,
    webhook: WebhookDispatcher,
    callback_url: str,
    stop_event: threading.Event,
    pause_event: threading.Event,
    state_dict_fn: Callable[[], Dict[str, Any]],
    idx: int,
    title: str,
    target_id: str,
    tx: float,
    ty: float,
    tyaw: float,
    tol: float,
    tol_yaw: float,
    xy_wait_s: float,
    stall_s: float,
    terminal_align_count: int,
) -> Tuple[str, str, Dict[str, Any]]:
    """Align terminal robot yaw to target tyaw via closed-loop UDP turns once XY goal is reached."""
    m = motion_exec.get_state().get("motion") or {}
    nav_in = str(m.get("nav_input") or "").upper()
    if not ((nav_in != "ACTIVE" and xy_wait_s >= 1.2) or stall_s >= 1.8 or xy_wait_s >= 4.0):
        return "wait", "", {}
    if terminal_align_count >= 2:
        p_cur = _read_pose_tuple(ros_bridge, slam_tap)
        cur_deg = math.degrees(p_cur[2]) if p_cur else 0.0
        err_deg = math.degrees(abs(wrap_angle(tyaw - (p_cur[2] if p_cur else tyaw))))
        return "fail", f"导航至 '{title}' 末端朝向对齐重试已达上限(目标 {math.degrees(tyaw):.1f}°, 实际 {cur_deg:.1f}°, 偏差 {err_deg:.1f}°)", {}

    next_cnt = terminal_align_count + 1
    webhook.emit_async(callback_url, "STEP_STATUS", {
        "step_index": idx, "title": title, "target_id": target_id, "phase": "nav_yaw_align",
        "message": f"已抵达 '{title}' 目标位置，第 {next_cnt}/2 次 UDP 闭环校正末端朝向 (目标 {math.degrees(tyaw):.1f}°)",
        "state": state_dict_fn(),
    })
    ok_ya, moved, _, err_ya = align_heading_to_yaw_udp(
        ros_bridge, motion_exec, slam_tap, stop_event, pause_event,
        target_yaw=tyaw, tol_rad=tol_yaw, max_duration_s=7.5,
    )
    log_agent_event(
        "CHAIN_NAV_YAW_ALIGN", f"step={idx} align={next_cnt} moved={moved:.2f}rad ok={ok_ya} target={math.degrees(tyaw):.1f}deg",
        ok=ok_ya, target_id=target_id, reason=err_ya,
    )
    if stop_event.is_set():
        return "abort", "任务已中止", {}
    if pause_event.is_set():
        return "wait", "", {"align_count": next_cnt}

    post_pose = _read_pose_tuple(ros_bridge, slam_tap)
    if post_pose is None:
        return ("aligned", "", {"align_count": next_cnt}) if ok_ya else ("fail", f"末端朝向对齐失败且定位缺失: {err_ya}", {})
    post_dist = math.hypot(post_pose[0] - tx, post_pose[1] - ty)
    post_err = abs(wrap_angle(tyaw - post_pose[2]))
    udp = getattr(motion_exec, "motion_udp", None)
    if post_dist > tol + 0.15:
        nav_seq0 = udp.tracker.get_nav_state()[0] if udp is not None else 0
        pub = ros_bridge.publish_nav_goal(tx, ty, tyaw)
        if not pub.get("ok"):
            return "fail", str(pub.get("reason") or "校正朝向后重发目标失败"), {}
        return "regoal", "", {"align_count": next_cnt, "nav_seq0": nav_seq0, "pose": post_pose}
    loose_tol = max(tol_yaw + 0.07, 0.22)
    if post_err <= tol_yaw:
        return "aligned", "", {"align_count": next_cnt, "pose": post_pose}
    if next_cnt >= 2 and post_err <= loose_tol:
        log_agent_event("CHAIN_NAV_YAW_SOFT_OK", f"step={idx} resid_deg={math.degrees(post_err):.1f}", ok=True, target_id=target_id)
        return "aligned", "", {"align_count": next_cnt, "pose": post_pose}
    if next_cnt < 2:
        return "retry", "", {"align_count": next_cnt, "pose": post_pose}
    return "fail", f"导航至 '{title}' 末端朝向未对齐(目标 {math.degrees(tyaw):.1f}°, 实际 {math.degrees(post_pose[2]):.1f}°, 偏差 {math.degrees(post_err):.1f}°): {err_ya}", {}
