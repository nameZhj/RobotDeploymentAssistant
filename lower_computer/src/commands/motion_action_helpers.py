# @file: src/commands/motion_action_helpers.py
# @brief: Pure velocity normalization and reserved dance/action dispatch helpers for MotionCommandExecutor.
# @exports: parse_velocity_args, settle_exit_nav_active, prepare_dance_posture, fire_prepared_dance_slot, dispatch_reserved_slot

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.config.agent_logger import log_agent_event


def parse_velocity_args(cmd: str, args: List[str], lim: Dict[str, float]) -> Tuple[float, float, float, float, str]:
    """Parse velocity or directional MOVE arguments into (vx, vy, vyaw, duration, udp_line)."""
    if cmd == "MOVE":
        if len(args) < 4:
            raise ValueError("MOVE 需要 4 个参数: forward,left,turn,t")
        rx, ry, rz = (max(-1.0, min(1.0, float(args[i]))) for i in range(3))
        dur = max(0.1, min(10.0, float(args[3])))
        return rx * lim["forward_axis"], ry * lim["lateral_axis"], rz * lim["turn_axis"], dur, f"MOVE,{rx:.3f},{ry:.3f},{rz:.3f},{dur:.2f}"
    dur = max(0.1, min(10.0, 5.0 if (args and args[0].upper() == "HOLD") else (float(args[0]) if args else 1.0)))
    mapping = {
        "FORWARD": (lim["forward_axis"], 0.0, 0.0), "BACK": (-lim["forward_axis"], 0.0, 0.0),
        "BACKWARD": (-lim["forward_axis"], 0.0, 0.0), "MOVE_LEFT": (0.0, lim["lateral_axis"], 0.0),
        "MOVE_RIGHT": (0.0, -lim["lateral_axis"], 0.0), "TURN_LEFT": (0.0, 0.0, lim["turn_axis"]),
        "TURN_RIGHT": (0.0, 0.0, -lim["turn_axis"]),
    }
    vx, vy, vyaw = mapping[cmd]
    return vx, vy, vyaw, dur, f"{'BACKWARD' if cmd == 'BACK' else cmd},{dur:.2f}"


def _is_dance_ready_from_nav(tracker: Any) -> bool:
    mode = str(getattr(tracker, "mode", "") or "").upper()
    has_in = bool(getattr(tracker, "has_nav_input", False))
    nav_in = str(getattr(tracker, "nav_input", "") or "").upper()
    return mode in ("GAIT", "STAND") and (not has_in or nav_in != "ACTIVE")


def _is_wrong_mode(udp_res: Any) -> bool:
    text = f"{getattr(udp_res, 'error_code', '') or ''} {getattr(udp_res, 'message', '') or ''}".upper()
    return "WRONG_MODE" in text


def _wait_mode_with_poll(
    motion_udp: Any, robot_id: str, predicate: Callable[[Any], bool],
    timeout_s: float, stop_event: Optional[threading.Event],
) -> Tuple[bool, str]:
    deadline = time.monotonic() + max(0.2, float(timeout_s))
    last_err = ""
    while True:
        if stop_event is not None and stop_event.is_set():
            return False, "任务已中止"
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            return False, last_err or "等待 G1 状态收敛超时"
        ok, err = motion_udp.wait_for_state(predicate, min(0.6, rem), stop_event)
        if ok:
            return True, ""
        last_err = err
        tr = getattr(motion_udp, "tracker", None)
        if (stop_event is not None and stop_event.is_set()) or (tr is not None and tr.is_safety_locked):
            return False, err
        if time.monotonic() >= deadline:
            return False, err
        motion_udp.send_command(robot_id, "QUERY_STATE", wait_ack=False)


def _aborted_or_locked(stop_event: Optional[threading.Event], tracker: Any) -> bool:
    return (stop_event is not None and stop_event.is_set()) or bool(tracker is not None and tracker.is_safety_locked)


def settle_exit_nav_active(
    motion_udp: Any,
    send_udp: Callable[[str], Any],
    robot_id: str,
    timeout_s: float = 3.5,
    stop_event: Optional[threading.Event] = None,
) -> Tuple[bool, str]:
    """Send UDP STOP and wait for G1 to leave NAV_ACTIVE/ACTIVE into GAIT or STAND without injecting /cmd_vel."""
    if motion_udp is None:
        return True, ""
    tr = getattr(motion_udp, "tracker", None)
    m_cur = str(getattr(tr, "mode", "") or "").upper()
    n_cur = str(getattr(tr, "nav_input", "") or "").upper()
    if (m_cur in ("", "NAV_ACTIVE") or n_cur == "ACTIVE") and hasattr(motion_udp, "sync_state"):
        motion_udp.sync_state(robot_id, timeout_s=0.35)
        m_cur = str(getattr(tr, "mode", "") or "").upper()
        n_cur = str(getattr(tr, "nav_input", "") or "").upper()
    if m_cur == "NAV_ACTIVE" or n_cur == "ACTIVE":
        send_udp("STOP")
        if hasattr(motion_udp, "wait_for_state"):
            return _wait_mode_with_poll(motion_udp, robot_id, _is_dance_ready_from_nav, timeout_s, stop_event)
    return True, ""


def _prepare_and_send_dance(
    canonical: str, motion_udp: Any, ros_bridge: Any, send_udp: Callable[[str], Any],
    stop_nav_hook: Optional[Callable[[], Dict[str, Any]]], robot_id: str, stop_event: Optional[threading.Event],
) -> Tuple[Any, Dict[str, Any], str]:
    prep: Dict[str, Any] = {"steps": []}
    tr = getattr(motion_udp, "tracker", None)
    if stop_nav_hook is None:
        ros_bridge.cancel_planning()
        had_active = str(getattr(tr, "mode", "") or "").upper() in ("", "NAV_ACTIVE") or str(getattr(tr, "nav_input", "") or "").upper() == "ACTIVE"
        ok_w, err_w = settle_exit_nav_active(motion_udp, send_udp, robot_id, timeout_s=3.5, stop_event=stop_event)
        if had_active or not ok_w:
            prep["steps"].append("STOP_FOR_NAV_EXIT")
            prep["exit_nav_wait_ok"] = ok_w
        if not ok_w and _aborted_or_locked(stop_event, tr):
            return None, prep, err_w

    udp_res = send_udp(f"DANCE,{canonical}")
    if not udp_res.ok and _is_wrong_mode(udp_res) and not _aborted_or_locked(stop_event, tr):
        if hasattr(motion_udp, "sync_state"):
            motion_udp.sync_state(robot_id, timeout_s=0.4)
        was_nav_active = str(getattr(tr, "mode", "") or "").upper() == "NAV_ACTIVE" or str(getattr(tr, "nav_input", "") or "").upper() == "ACTIVE"
        if was_nav_active:
            ok_w, err_w = settle_exit_nav_active(motion_udp, send_udp, robot_id, timeout_s=3.0, stop_event=stop_event)
            if not ok_w and _aborted_or_locked(stop_event, tr):
                return None, prep, err_w
            prep["steps"].append("WAIT_NAV_EXIT_RETRY")
            prep["retry_exit_nav_wait_ok"] = ok_w
            udp_res = send_udp(f"DANCE,{canonical}")
        if not udp_res.ok and _is_wrong_mode(udp_res) and not _aborted_or_locked(stop_event, tr):
            if str(getattr(tr, "mode", "") or "").upper() != "STAND":
                prep["steps"].append("STAND_RETRY")
                res_st = send_udp("STAND")
                if res_st.ok and hasattr(motion_udp, "wait_for_state"):
                    ok_s, err_s = _wait_mode_with_poll(motion_udp, robot_id, lambda t: str(getattr(t, "mode", "") or "").upper() == "STAND", 4.0, stop_event)
                    prep["stand_wait_ok"] = ok_s
                    if not ok_s and _aborted_or_locked(stop_event, tr):
                        return None, prep, err_s
                udp_res = send_udp(f"DANCE,{canonical}")
    if prep["steps"]:
        log_agent_event("DANCE_MODE_PREP", f"{canonical}: ok={udp_res.ok}", ok=udp_res.ok, steps=",".join(prep["steps"]))
    return udp_res, prep, ""


def prepare_dance_posture(
    motion_udp: Any,
    send_udp: Callable[..., Any],
    robot_id: str,
    stop_event: Optional[threading.Event] = None,
    transition_timeout_s: float = 6.0,
) -> Tuple[bool, str, Dict[str, Any]]:
    """Pre-converge G1 to ready posture (STOP active dance/nav, settle STANDING, STAND if needed) during PREPARE."""
    trace: Dict[str, Any] = {"steps": [], "initial_mode": "", "final_mode": ""}
    if motion_udp is None:
        trace["steps"].append("UDP_DISABLED")
        return True, "UDP未启用", trace
    motion_udp.sync_state(robot_id, timeout_s=0.4)
    tr = motion_udp.tracker
    if _aborted_or_locked(stop_event, tr):
        return False, tr.safety_lock_reason() or "任务已中止", trace
    mode = (tr.mode or "").upper()
    nav_in = (tr.nav_input or "").upper()
    active_dance = (tr.active_dance or "").strip()
    trace["initial_mode"] = mode

    if mode in ("DANCE", "DANCING", "NAV_ACTIVE") or bool(active_dance) or nav_in == "ACTIVE":
        trace["steps"].append("STOP_ACTIVE_MODE")
        send_udp("STOP", ack_timeout_s=0.35)
        ok_w, err_w = _wait_mode_with_poll(
            motion_udp, robot_id,
            lambda t: _is_dance_ready_from_nav(t) and not (t.active_dance or "").strip(),
            min(4.5, float(transition_timeout_s)), stop_event,
        )
        if not ok_w:
            return False, err_w or "退出当前动作/导航状态超时", trace
        mode = (tr.mode or "").upper()

    if mode == "STANDING":
        trace["steps"].append("WAIT_STANDING")
        _wait_mode_with_poll(motion_udp, robot_id, _is_dance_ready_from_nav, min(1.5, float(transition_timeout_s)), stop_event)
        mode = (tr.mode or "").upper()

    if mode not in ("STAND", "GAIT"):
        if mode == "STANDING":
            trace["steps"].append("RESET_PASSIVE")
            res_p = send_udp("PASSIVE")
            if res_p is not None and res_p.ok:
                _wait_mode_with_poll(motion_udp, robot_id, lambda t: (t.mode or "").upper() == "PASSIVE", min(3.0, float(transition_timeout_s)), stop_event)
        trace["steps"].append("SEND_STAND")
        res_st = send_udp("STAND")
        if res_st is None or not res_st.ok:
            motion_udp.sync_state(robot_id, timeout_s=0.35)
            if not _is_dance_ready_from_nav(tr):
                return False, f"齐步预备站立失败: {res_st.message if res_st else 'STAND失败'}", trace
        else:
            ok_s, err_s = _wait_mode_with_poll(motion_udp, robot_id, _is_dance_ready_from_nav, min(5.0, float(transition_timeout_s)), stop_event)
            if not ok_s:
                return False, err_s or "齐步预备等待站立就绪超时", trace

    if _aborted_or_locked(stop_event, tr):
        return False, tr.safety_lock_reason() or "任务已中止", trace
    trace["final_mode"] = (tr.mode or "").upper()
    return True, f"已就绪 ({trace['final_mode'] or 'READY'})", trace


def fire_prepared_dance_slot(
    canonical: str,
    mapped_keys: List[str],
    auth: str,
    active_motion: Dict[str, Any],
    dds_hook: Optional[Callable[[str, List[str], Dict[str, Any]], Dict[str, Any]]],
    motion_udp: Any,
    send_udp: Callable[..., Any],
    fail_mode: Callable[[Any], str],
    result_cls: Any,
) -> Any:
    """Zero-overhead fast path firing DANCE,<canonical> at target_ms with zero disk/ROS/navctl blocking."""
    if dds_hook is not None:
        active_motion["active_dance"] = canonical
        return result_cls(True, "DANCE", [canonical], "REAL", auth, f"已同步触发舞蹈 {canonical}", dict(dds_hook("DANCE", [canonical], {"alias": canonical}) or {}))
    if motion_udp is not None:
        udp_res = send_udp(f"DANCE,{canonical}")
        if udp_res.ok:
            active_motion["state"] = "DANCE"
            active_motion["active_dance"] = canonical
        return result_cls(
            udp_res.ok, "DANCE", [canonical], "REAL" if udp_res.ok else fail_mode(udp_res), auth,
            f"已同步触发舞蹈 {canonical}" if udp_res.ok else udp_res.message,
            {"alias": canonical, "mapped_keys": mapped_keys, "udp": udp_res.to_dict(), "fast_path": True},
        )
    active_motion["active_dance"] = canonical
    return result_cls(True, "DANCE", [canonical], "RESERVED_SLOT", auth, f"舞蹈 [{canonical}] 已同步进入执行槽位", {"alias": canonical, "mapped_keys": mapped_keys, "slot_status": "RESERVED", "fast_path": True})


def dispatch_reserved_slot(
    cmd: str, args: List[str], auth: str, reg: Dict[str, Any], active_motion: Dict[str, Any],
    dds_hook: Optional[Callable[[str, List[str], Dict[str, Any]], Dict[str, Any]]],
    motion_udp: Any, ros_bridge: Any, send_udp: Callable[[str], Any], fail_mode: Callable[[Any], str],
    result_cls: Any, stop_nav_hook: Optional[Callable[[], Dict[str, Any]]] = None,
    robot_id: str = "A", stop_event: Optional[threading.Event] = None,
) -> Any:
    """Resolve dance alias, automatically stop active navigation or wait out NAV_ACTIVE before dance, and dispatch."""
    if cmd == "DANCE":
        if not args:
            return result_cls(False, cmd, args, "REJECTED", auth, "DANCE 指令缺少动作别名参数")
        req_alias = args[0].strip()
        alias_map = reg["alias_map"]
        entry = alias_map.get(req_alias) or {k.upper(): v for k, v in alias_map.items()}.get(req_alias.upper())
        canonical = entry["alias"] if entry else req_alias.upper()
        if reg["available"] and entry is None:
            return result_cls(False, cmd, args, "REJECTED", auth, f"动作 '{req_alias}' 未在机载 dance_map 中注册")

        nav_cleanup: Dict[str, Any] = {}
        if stop_nav_hook is not None:
            try:
                nav_cleanup = dict(stop_nav_hook() or {})
            except Exception as ex:
                nav_cleanup = {"ok": False, "error": str(ex)}

        if dds_hook is not None:
            active_motion["active_dance"] = canonical
            res_dds = dict(dds_hook(cmd, [canonical, *args[1:]], entry or {"alias": canonical}) or {})
            if nav_cleanup:
                res_dds["nav_cleanup"] = nav_cleanup
            return result_cls(True, cmd, [canonical], "REAL", auth, f"已通过 DDS 钩子执行舞蹈 {canonical}", res_dds)
        if motion_udp is not None:
            udp_res, mode_prep, abort_err = _prepare_and_send_dance(canonical, motion_udp, ros_bridge, send_udp, stop_nav_hook, robot_id, stop_event)
            if udp_res is None:
                return result_cls(False, cmd, [canonical], "REJECTED", auth, abort_err or "任务已中止", {"alias": canonical, "mode_prep": mode_prep})
            mode = "REAL" if udp_res.ok else fail_mode(udp_res)
            if udp_res.ok:
                active_motion["state"] = "DANCE"
                active_motion["active_dance"] = canonical
            details: Dict[str, Any] = {"alias": canonical, "mapped_keys": entry["keys"] if entry else [], "udp": udp_res.to_dict()}
            if nav_cleanup:
                details["nav_cleanup"] = nav_cleanup
            if mode_prep.get("steps"):
                details["mode_prep"] = mode_prep
            return result_cls(udp_res.ok, cmd, [canonical], mode, auth, f"已通过 UDP 下发舞蹈 {canonical}" if udp_res.ok else udp_res.message, details)
        active_motion["active_dance"] = canonical
        details = {"alias": canonical, "mapped_keys": entry["keys"] if entry else [], "slot_status": "RESERVED"}
        if nav_cleanup:
            details["nav_cleanup"] = nav_cleanup
        return result_cls(True, cmd, [canonical], "RESERVED_SLOT", auth, f"舞蹈 [{canonical}] 已通过白名单校验（等待运控挂载）", details)
    if dds_hook is not None:
        return result_cls(True, cmd, args, "REAL", auth, f"已通过 DDS 钩子执行 {cmd}", dds_hook(cmd, args, {}))
    return result_cls(True, cmd, args, "RESERVED_SLOT", auth, f"高级指令 {cmd} 已进入预留执行槽位", {"params": args, "slot_status": "RESERVED"})
