# @file: src/commands/posture_guard.py
# @brief: Live-synced posture convergence, STANDING->PASSIVE->STAND recovery, GAIT guard, and dance completion wait.
# @exports: wait_posture_settled, recover_stand_from_standing, recover_posture_from_wrong_mode, ensure_gait_for_nav, wait_dance_settled

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional, Tuple

from src.config.agent_logger import log_agent_event


def wait_posture_settled(
    motion_udp: Any, target_posture: str, timeout_s: float, stop_event: Optional[threading.Event] = None,
) -> Tuple[bool, str]:
    """Wait until G1 tracker reaches the requested posture mode."""
    if motion_udp is None or not motion_udp.tracker.has_nav_input:
        return True, ""
    if target_posture == "STAND":
        return motion_udp.wait_for_state(lambda t: t.mode in ("STAND", "GAIT", "NAV_ACTIVE"), timeout_s, stop_event)
    if target_posture == "GAIT":
        return motion_udp.wait_for_state(lambda t: t.is_nav_ready(), timeout_s, stop_event)
    if target_posture == "PASSIVE":
        return motion_udp.wait_for_state(lambda t: t.mode == "PASSIVE", timeout_s, stop_event, abort_on_lock=False)
    return True, ""


def recover_stand_from_standing(
    motion_exec: Any, auth: str, failed_res: Any, stop_event: Optional[threading.Event] = None,
) -> Any:
    """When STAND fails with NOT_READY in unlocked STANDING (HoldPassive), reset via PASSIVE -> STAND."""
    udp = motion_exec.motion_udp
    if udp is None:
        return failed_res
    rid = motion_exec._robot_id()
    udp.sync_state(rid, timeout_s=0.4)
    tr = udp.tracker
    motion_exec.arbiter.set_safety_lock(tr.is_safety_locked, tr.safety_lock_reason())
    if tr.is_safety_locked or tr.mode in ("GAIT", "NAV_ACTIVE", "FAULT", "ESTOP", "MANUAL_OVERRIDE"):
        return failed_res
    res_cls = type(failed_res)
    if tr.mode == "STAND":
        motion_exec._active_motion = {"state": "STAND", "vx": 0.0, "vy": 0.0, "vyaw": 0.0, "active_dance": ""}
        return res_cls(True, "STAND", [], "REAL", auth, "机器人已处于 STAND 站立态", {**motion_exec._active_motion, "recovered": "ALREADY_STAND"})
    if tr.mode != "STANDING":
        return failed_res

    time.sleep(0.25)
    udp.sync_state(rid, timeout_s=0.3)
    if tr.is_safety_locked or tr.mode != "STANDING":
        return failed_res

    log_agent_event("POSTURE_RECOVER", "STANDING rejected STAND with NOT_READY; resetting via PASSIVE -> STAND")
    res_p = motion_exec._send_udp("PASSIVE")
    if res_p is None or not res_p.ok:
        return failed_res
    ok_p, _err_p = wait_posture_settled(udp, "PASSIVE", min(3.0, float(motion_exec._transition_timeout_s)), stop_event)
    if not ok_p:
        return res_cls(False, "STAND", [], "REJECTED", auth, "从 STANDING 复位至 PASSIVE 超时，无法执行 STAND", {"udp": res_p.to_dict()})

    res_s2 = motion_exec._send_udp("STAND")
    if res_s2 is None or not res_s2.ok:
        msg = res_s2.message if res_s2 is not None else "STAND 下发失败"
        mode = motion_exec._udp_fail_mode(res_s2) if res_s2 is not None else "UNAVAILABLE"
        return res_cls(False, "STAND", [], mode, auth, msg, {"udp": res_s2.to_dict()} if res_s2 is not None else {})

    motion_exec._active_motion = {"state": "STAND", "vx": 0.0, "vy": 0.0, "vyaw": 0.0, "active_dance": ""}
    extra = {**motion_exec._active_motion, "udp": res_s2.to_dict(), "recovered_via_passive": True}
    if motion_exec._dds_hook is not None:
        extra["dds"] = motion_exec._dds_hook("STAND", [], {})
    return res_cls(True, "STAND", [], "REAL", auth, "已自动从 STANDING 复位 PASSIVE 并切换至 STAND", extra)


def _wait_leave_busy_mode(
    udp: Any, rid: str, timeout_s: float, stop_event: Optional[threading.Event],
    include_nav: bool = True, poll_s: float = 0.45,
) -> Tuple[bool, str]:
    deadline, last_err = time.monotonic() + max(0.3, float(timeout_s)), ""
    pred = (
        (lambda t: (t.mode or "").upper() not in ("DANCE", "DANCING", "NAV_ACTIVE") and not (t.active_dance or "").strip() and (t.nav_input or "").upper() != "ACTIVE")
        if include_nav else (lambda t: (t.mode or "").upper() not in ("DANCE", "DANCING") and not (t.active_dance or "").strip())
    )
    while True:
        if stop_event is not None and stop_event.is_set():
            return False, "任务已中止"
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            return False, last_err or "等待退出当前动作超时"
        ok, err = udp.wait_for_state(pred, min(poll_s, rem), stop_event)
        if ok:
            return True, ""
        last_err = err
        if udp.tracker.is_safety_locked or (stop_event is not None and stop_event.is_set()) or time.monotonic() >= deadline:
            return False, err
        udp.send_command(rid, "QUERY_STATE", wait_ack=False)


def _ok_posture_res(motion_exec: Any, cmd: str, auth: str, res_cls: Any, msg: str, extra_fields: Dict[str, Any]) -> Any:
    st = {"state": cmd, "vx": 0.0, "vy": 0.0, "vyaw": 0.0, "active_dance": ""}
    motion_exec._set_motion(st)
    extra: Dict[str, Any] = {**st, **extra_fields}
    if motion_exec._dds_hook is not None:
        extra["dds"] = motion_exec._dds_hook(cmd, [], {})
    return res_cls(True, cmd, [], "REAL", auth, msg, extra)


def recover_posture_from_wrong_mode(
    motion_exec: Any, cmd: str, auth: str, failed_res: Any, stop_event: Optional[threading.Event] = None,
) -> Any:
    """When GAIT or STAND fails with WRONG_MODE in DANCING/NAV_ACTIVE, stop first and retry posture."""
    udp = motion_exec.motion_udp
    if cmd not in ("GAIT", "STAND") or udp is None:
        return failed_res
    rid, res_cls = motion_exec._robot_id(), type(failed_res)
    udp.sync_state(rid, timeout_s=0.4)
    tr = udp.tracker
    motion_exec.arbiter.set_safety_lock(tr.is_safety_locked, tr.safety_lock_reason())
    if tr.is_safety_locked:
        return failed_res
    mode, active_dance, nav_in = (tr.mode or "").upper(), (tr.active_dance or "").strip(), (tr.nav_input or "").upper()
    if (cmd == "GAIT" and mode == "GAIT" and (not tr.has_nav_input or nav_in != "ACTIVE")) or (cmd == "STAND" and mode == "STAND"):
        return _ok_posture_res(motion_exec, cmd, auth, res_cls, f"机器人已处于 {cmd} 状态", {"recovered": f"ALREADY_{cmd}"})
    if mode not in ("DANCE", "DANCING", "NAV_ACTIVE") and not active_dance and nav_in != "ACTIVE":
        return failed_res

    log_agent_event("POSTURE_RECOVER", f"{cmd} rejected with WRONG_MODE in {mode}({active_dance}); interrupting via STOP")
    motion_exec._send_udp("STOP", ack_timeout_s=0.35)
    ok_exit, err_exit = _wait_leave_busy_mode(udp, rid, min(4.0, float(motion_exec._transition_timeout_s)), stop_event)
    if tr.is_safety_locked:
        motion_exec.arbiter.set_safety_lock(True, tr.safety_lock_reason())
        return res_cls(False, cmd, [], "REJECTED", auth, tr.safety_lock_reason())
    if not ok_exit:
        return res_cls(False, cmd, [], "REJECTED", auth, f"打断当前动作切换 {cmd} 失败: {err_exit}")
    if (tr.mode or "").upper() == "STANDING":
        udp.wait_for_state(lambda t: (t.mode or "").upper() in ("STAND", "GAIT"), 1.5, stop_event)
    if (tr.mode or "").upper() == cmd and (cmd != "GAIT" or not tr.has_nav_input or (tr.nav_input or "").upper() != "ACTIVE"):
        return _ok_posture_res(motion_exec, cmd, auth, res_cls, f"已中止当前动作并切换至 {cmd}", {"interrupted_via_stop": True})
    res2 = motion_exec._send_udp(cmd)
    if res2 is not None and res2.ok:
        return _ok_posture_res(motion_exec, cmd, auth, res_cls, f"已中断当前动作并切换运动状态至 {cmd}", {"interrupted_via_stop": True, "udp": res2.to_dict()})
    if res2 is None:
        return res_cls(False, cmd, [], "UNAVAILABLE", auth, f"{cmd} 下发失败")
    return res_cls(False, cmd, [], motion_exec._udp_fail_mode(res2), auth, res2.message, {"udp": res2.to_dict()})


def _finish(trace: Dict[str, Any], tr: Any, ok: bool, msg: str) -> Tuple[bool, str, Dict[str, Any]]:
    trace["final_state"] = tr.mode or trace.get("final_state", "")
    trace["nav_input"] = tr.nav_input
    log_agent_event(
        "POSTURE_GUARD", "ready" if ok else (msg or "failed"), ok=ok,
        initial=trace.get("initial_state"), final=trace.get("final_state"),
        nav_input=trace.get("nav_input"), steps=",".join(trace.get("steps") or []),
    )
    return ok, msg, trace


def ensure_gait_for_nav(
    motion_exec: Any, stop_event: Optional[threading.Event] = None,
    allow_stand_from_passive: bool = True, sync_timeout_s: float = 0.6,
) -> Tuple[bool, str, Dict[str, Any]]:
    """Sync live state first and step PASSIVE->STAND->GAIT, STANDING->PASSIVE->STAND->GAIT, STAND->GAIT, or GAIT directly."""
    trace: Dict[str, Any] = {"initial_state": "", "steps": [], "final_state": "", "nav_input": ""}
    if stop_event is not None and stop_event.is_set():
        return False, "任务已中止", trace
    if motion_exec.arbiter.is_estop_locked:
        return False, "急停锁定生效 (ESTOP_LOCKED)，禁止切换步态", trace
    udp = motion_exec.motion_udp
    if udp is None:
        cur = str(motion_exec._active_motion.get("state") or "PASSIVE").upper()
        trace.update({"initial_state": cur, "final_state": cur, "steps": ["UDP_DISABLED_PASS"]})
        return True, "", trace

    rid = motion_exec._robot_id()
    udp.sync_state(rid, timeout_s=sync_timeout_s)
    tr = udp.tracker
    motion_exec.arbiter.set_safety_lock(tr.is_safety_locked, tr.safety_lock_reason())
    if tr.is_safety_locked:
        trace["initial_state"] = tr.mode or ""; return _finish(trace, tr, False, tr.safety_lock_reason())

    cur_mode = (tr.mode or str(motion_exec._active_motion.get("state") or "PASSIVE")).upper()
    cur_dance = tr.active_dance or str(motion_exec._active_motion.get("active_dance") or "")
    trace["initial_state"], trace["nav_input"] = cur_mode, tr.nav_input
    if cur_dance or cur_mode in ("DANCE", "DANCING"):
        is_settling = (not cur_dance) or (getattr(tr, "last_dance_done_ts", 0.0) > 0.0 and (time.monotonic() - float(tr.last_dance_done_ts)) <= 5.0)
        if is_settling:
            trace["steps"].append("WAIT_DANCE_EXIT")
            _wait_leave_busy_mode(udp, rid, min(3.5, float(motion_exec._transition_timeout_s)), stop_event, include_nav=False, poll_s=0.25)
            motion_exec.arbiter.set_safety_lock(tr.is_safety_locked, tr.safety_lock_reason())
            if tr.is_safety_locked: return _finish(trace, tr, False, tr.safety_lock_reason())
            cur_mode, cur_dance, trace["nav_input"] = (tr.mode or cur_mode).upper(), tr.active_dance or "", tr.nav_input
        if cur_dance or cur_mode in ("DANCE", "DANCING"):
            return _finish(trace, tr, False, f"机器人正在执行舞蹈 ({cur_dance or cur_mode})，禁止下发导航或建图")

    if tr.is_nav_ready() or (not tr.mode and str(motion_exec._active_motion.get("state") or "").upper() == "GAIT"):
        trace["steps"].append("ALREADY_GAIT")
        trace["final_state"] = tr.mode or "GAIT"
        return _finish(trace, tr, True, "机器人已处于 GAIT 就绪态")

    auth = motion_exec.arbiter.state.value
    tmo = float(motion_exec._transition_timeout_s)
    if cur_mode == "STANDING":
        trace["steps"].append("WAIT_STANDING")
        udp.wait_for_state(lambda t: t.mode in ("STAND", "GAIT", "NAV_ACTIVE"), min(1.5, tmo), stop_event)
        if tr.is_safety_locked:
            return _finish(trace, tr, False, tr.safety_lock_reason())
        if tr.is_nav_ready():
            trace["steps"].append("SETTLED_GAIT")
            return _finish(trace, tr, True, "机器人已处于 GAIT 就绪态")
        cur_mode = (tr.mode or cur_mode).upper()
        if cur_mode == "STANDING":
            if not allow_stand_from_passive:
                return _finish(trace, tr, False, "机器人停留在 STANDING 未就绪态，需先复位 PASSIVE 再 STAND")
            trace["steps"].append("RESET_PASSIVE")
            res_p = motion_exec._dispatch_posture_or_stop("PASSIVE", [], auth)
            if not res_p.ok: return _finish(trace, tr, False, f"STANDING 复位 PASSIVE 失败: {res_p.message}")
            ok_p, err_p = wait_posture_settled(udp, "PASSIVE", min(3.0, tmo), stop_event)
            if not ok_p: return _finish(trace, tr, False, err_p)
            cur_mode = "PASSIVE"

    if cur_mode not in ("STAND", "GAIT", "NAV_ACTIVE"):
        if not allow_stand_from_passive: return _finish(trace, tr, False, "机器人处于 PASSIVE 卸力态，请先执行站立 (STAND)")
        trace["steps"].append("SEND_STAND")
        res_st = motion_exec._dispatch_posture_or_stop("STAND", [], auth)
        if not res_st.ok:
            udp.sync_state(rid, timeout_s=0.4)
            if tr.mode in ("STAND", "GAIT", "NAV_ACTIVE"): trace["steps"].append("STAND_NOT_READY_RECONCILED")
            else: return _finish(trace, tr, False, f"站立预备 STAND 失败: {res_st.message}")
        else:
            ok_s, err_s = wait_posture_settled(udp, "STAND", tmo, stop_event)
            if not ok_s: return _finish(trace, tr, False, err_s)

    if tr.is_nav_ready():
        trace["steps"].append("ALREADY_GAIT")
        return _finish(trace, tr, True, "机器人已处于 GAIT 就绪态")

    trace["steps"].append("SEND_GAIT")
    res_g = motion_exec._dispatch_posture_or_stop("GAIT", [], auth)
    if not res_g.ok:
        udp.sync_state(rid, timeout_s=0.4)
        if tr.is_nav_ready():
            trace["steps"].append("GAIT_RECONCILED")
            return _finish(trace, tr, True, "已完成 GAIT 就绪准备")
        return _finish(trace, tr, False, f"切换步态 GAIT 失败: {res_g.message}")

    ok_g, err_g = wait_posture_settled(udp, "GAIT", tmo, stop_event)
    return _finish(trace, tr, ok_g, "已完成 GAIT 就绪准备" if ok_g else err_g)


def wait_dance_settled(
    motion_udp: Any, alias: str, fallback_duration_s: float, stop_event: threading.Event, target: str = "A",
) -> Tuple[bool, str]:
    """Await DANCE_DONE or real exit from DANCING without prematurely succeeding at SQLite fallback_duration_s."""
    target_alias = alias.strip().upper()
    t0, fb = time.monotonic(), max(0.0, float(fallback_duration_s))
    soft_limit = (fb + float(motion_udp.dance_grace_s)) if fb > 0.0 else float(motion_udp.default_dance_timeout_s)
    hard_limit = max(float(motion_udp.default_dance_timeout_s), fb + float(motion_udp.dance_grace_s), 180.0)
    deadline, soft_deadline, next_poll_ts = t0 + hard_limit, t0 + soft_limit, t0 + max(3.0, fb)
    saw_dancing, settled_after_done_at = False, None
    pending_done: Optional[Tuple[bool, str]] = None

    while not stop_event.is_set() and not motion_udp._closed:
        need_poll = False
        with motion_udp._dance_cond:
            tr = motion_udp.tracker
            if tr.is_safety_locked:
                return False, f"安全联锁中断舞蹈: {tr.safety_lock_reason()}"
            cur_mode, cur_dance = (tr.mode or "").upper(), (tr.active_dance or "").strip()
            if cur_mode in ("DANCE", "DANCING") or bool(cur_dance):
                saw_dancing = True
            if pending_done is None and motion_udp._dance_result is not None and motion_udp._dance_result[0] in (target_alias, "*"):
                _, res_ok, res_reason = motion_udp._dance_result
                motion_udp._dance_result = None
                if not res_ok:
                    return False, res_reason
                pending_done, settled_after_done_at = (res_ok, res_reason), time.monotonic() + 4.0
                next_poll_ts = min(next_poll_ts, time.monotonic() + 0.25)
            if pending_done is not None and ((cur_mode not in ("DANCE", "DANCING") and not cur_dance) or (settled_after_done_at is not None and time.monotonic() >= settled_after_done_at)):
                return pending_done
            if saw_dancing and cur_mode in ("STAND", "GAIT", "NAV_ACTIVE", "STANDING") and not cur_dance:
                return True, "STATE_EXITED_DANCING"
            now = time.monotonic()
            if now >= soft_deadline and not tr.has_nav_input and not saw_dancing:
                return True, "DURATION_ELAPSED"
            if now >= deadline:
                return (False, f"等待舞蹈 {target_alias} 完成超时") if (cur_mode in ("DANCE", "DANCING") or bool(cur_dance)) else (True, "DURATION_ELAPSED")
            if tr.has_nav_input and now >= next_poll_ts:
                next_poll_ts, need_poll = now + (0.25 if pending_done is not None else 3.0), True
            else:
                motion_udp._dance_cond.wait(timeout=min(0.05, max(0.01, deadline - now)))
        if need_poll:
            motion_udp.send_command(target, "QUERY_STATE", wait_ack=False)
    return False, "任务已中止"
