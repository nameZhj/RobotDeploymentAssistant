# @file: src/task_chain/chain_barrier_gate.py
# @brief: Pre-barrier hardware/nav readiness helper and monotonic clock-scheduled barrier release wait for multi-robot sync.
# @exports: prepare_node_hardware, wait_barrier_and_release

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

from src.commands.motion_action_helpers import settle_exit_nav_active
from src.commands.motion_command_executor import MotionCommandExecutor
from src.ros_bridge.ros_topic_service_bridge import RosTopicServiceBridge
from src.task_chain.chain_nav_runner import wait_while_paused
from src.task_chain.task_chain_state import TaskChainState
from src.task_chain.webhook_dispatcher import WebhookDispatcher


def prepare_node_hardware(
    node: Dict[str, Any],
    ntype: str,
    ros_bridge: RosTopicServiceBridge,
    motion_exec: MotionCommandExecutor,
    ensure_loc_fn: Optional[Callable[[], Tuple[bool, str]]],
    stop_event: threading.Event,
    webhook: WebhookDispatcher,
    callback_url: str,
    target_id: str,
    state_dict_fn: Callable[[], Dict[str, Any]],
    idx: int,
    title: str,
) -> Tuple[bool, str]:
    """Prepare ROS localization, GAIT posture, or clean nav exit BEFORE entering barrier wait."""
    if ntype == "trajectory":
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
                    "phase": "nav_ready", "message": "导航模式已就绪，等待同步发令", "state": state_dict_fn(),
                })
        ok_g, err_g = motion_exec.ensure_gait_for_nav(stop_event, allow_stand_from_passive=True)
        return (True, "") if ok_g else (False, f"导航前切换 GAIT 失败: {err_g}")

    if ntype == "action" and motion_exec.motion_udp is not None:
        udp = motion_exec.motion_udp
        if udp.tracker.nav_input == "ACTIVE":
            ros_bridge.cancel_planning()
            ros_bridge.stop_cmd_vel()
            ok_exit, err_exit = settle_exit_nav_active(
                udp, motion_exec._send_udp, motion_exec._robot_id(), timeout_s=3.5, stop_event=stop_event,
            )
            if not ok_exit and (stop_event.is_set() or udp.tracker.is_safety_locked):
                return False, err_exit
    return True, ""


def wait_barrier_and_release(
    bid: str,
    barrier_cond: threading.Condition,
    released_barriers: Dict[str, Tuple[int, int]],
    state: TaskChainState,
    stop_event: threading.Event,
    pause_event: threading.Event,
    webhook: WebhookDispatcher,
    callback_url: str,
) -> Tuple[bool, str]:
    """Wait until coordinator releases bid, then hold until clock-synchronized monotonic release deadline."""
    with barrier_cond:
        if bid not in released_barriers:
            state.waiting_barrier_id = bid
            state.status = "WAITING_BARRIER"
            state.barrier_ready_ms = int(time.time() * 1000)
            state.bump()
            snap = state.to_dict()
        else:
            snap = None
    if snap is not None:
        webhook.emit_async(callback_url, "BARRIER_WAITING", {"barrier_id": bid, "state": snap}, urgent=True)

    with barrier_cond:
        while bid not in released_barriers and not stop_event.is_set():
            barrier_cond.wait(timeout=0.15)
        if stop_event.is_set():
            return False, "任务已中止"
        local_release_ms, max_late_ms = released_barriers.get(bid, (0, 0))
        if state.waiting_barrier_id == bid:
            state.waiting_barrier_id = ""
        if not pause_event.is_set():
            state.status = "RUNNING"
        state.bump()

    if local_release_ms > 0:
        delta_ms = float(local_release_ms) - (time.time() * 1000.0)
        if max_late_ms > 0 and (-delta_ms) > float(max_late_ms):
            return False, f"同步屏障 {bid} 放行超窗 ({int(-delta_ms)}ms > {max_late_ms}ms)"
        if delta_ms > 0.0:
            deadline_mono = time.monotonic() + (delta_ms / 1000.0)
            while not stop_event.is_set():
                if pause_event.is_set():
                    if not wait_while_paused(pause_event, stop_event):
                        return False, "任务已中止"
                    return True, ""
                rem = deadline_mono - time.monotonic()
                if rem <= 0.0:
                    break
                if rem > 0.004:
                    stop_event.wait(timeout=min(0.02, rem - 0.002))
                else:
                    time.sleep(0.0005)
    if stop_event.is_set():
        return False, "任务已中止"
    if not wait_while_paused(pause_event, stop_event):
        return False, "任务已中止"
    return True, ""
