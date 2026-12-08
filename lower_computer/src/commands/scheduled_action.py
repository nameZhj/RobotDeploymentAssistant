# @file: src/commands/scheduled_action.py
# @brief: Two-phase PREPARE/COMMIT scheduled dance coordinator with non-blocking exec_at_ms trigger and deadline guard.
# @exports: ScheduledActionCoordinator

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from src.config.agent_logger import log_agent_event

if TYPE_CHECKING:
    from src.api.routes import LowerComputerContext


class ScheduledActionCoordinator:
    """Coordinates PREPARE/COMMIT two-phase multi-robot dance launches synchronized by host exec_at_ms."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._prepared: Dict[str, Dict[str, Any]] = {}
        self._pending_events: Dict[str, threading.Event] = {}
        self._last_results: Dict[str, Dict[str, Any]] = {}
        self._abort_epoch: int = 0

    @staticmethod
    def _reject_if_blocked(ctx: LowerComputerContext, check_dance: bool = True) -> Optional[Tuple[int, Dict[str, Any]]]:
        if ctx.navctl.active_mode == "mapping":
            return 409, {"ok": False, "code": "PREPARED_FAIL", "message": "遥控建图进行中，禁止执行群舞动作"}
        if ctx.arbiter.is_estop_locked:
            return 409, {"ok": False, "code": "PREPARED_FAIL", "message": "急停锁定生效 (ESTOP_LOCKED)"}
        if ctx.arbiter.is_safety_locked:
            return 409, {"ok": False, "code": "PREPARED_FAIL", "message": f"安全联锁生效: {ctx.arbiter.safety_lock_reason}"}
        if ctx.arbiter.state.value == "CHOREO" or ctx.task_chain.state.status in ("PREPARING", "READY", "RUNNING", "PAUSED", "WAITING_BARRIER"):
            return 409, {"ok": False, "code": "PREPARED_FAIL", "message": "任务链编排控制权生效中，禁止插入同步群舞"}
        if check_dance and bool((ctx.motion_exec.get_state().get("motion") or {}).get("active_dance")):
            return 409, {"ok": False, "code": "PREPARED_FAIL", "message": "机器人正在执行舞蹈动作"}
        return None

    @staticmethod
    def _resolve_alias(ctx: LowerComputerContext, raw_alias: str) -> Tuple[Optional[str], List[str]]:
        reg = ctx.config_reader.read_dance_registry()
        amap = reg.get("alias_map") or {}
        if not amap:
            return None, []
        clean = str(raw_alias or "").strip()
        entry = amap.get(clean)
        if entry is None:
            up = clean.upper()
            for k, v in amap.items():
                if str(k).upper() == up:
                    clean, entry = str(k), v
                    break
            else:
                return None, []
        if isinstance(entry, dict):
            return str(entry.get("alias") or clean), [str(x) for x in (entry.get("keys") or [])]
        return clean, []

    def prepare(
        self, ctx: LowerComputerContext, batch_id: str, alias: str, expected_version: str = "",
    ) -> Tuple[int, Dict[str, Any]]:
        blocked = self._reject_if_blocked(ctx, check_dance=False)
        if blocked is not None:
            return blocked
        bid = str(batch_id or "").strip() or f"batch_{int(time.time() * 1000)}"
        canonical, mapped_keys = self._resolve_alias(ctx, alias)
        if not canonical:
            return 404, {"ok": False, "code": "PREPARED_FAIL", "batch_id": bid, "message": f"机载未找到动作 {alias}"}

        self.abort_all("NEW_PREPARE")
        with self._lock:
            prep_epoch = self._abort_epoch

        ctx.stop_navigation_for_dance("sync_prepare")
        ok_p, msg_p, prep_trace = ctx.motion_exec.prepare_sync_dance(canonical)
        ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
        if not ok_p:
            log_agent_event("SCHEDULED_PREPARE_FAIL", f"batch={bid} alias={canonical}: {msg_p}", ok=False)
            return 409, {"ok": False, "code": "PREPARED_FAIL", "batch_id": bid, "alias": canonical, "message": msg_p, "prep_trace": prep_trace}

        blocked_after = self._reject_if_blocked(ctx, check_dance=True)
        now = time.time()
        with self._lock:
            if self._abort_epoch != prep_epoch or blocked_after is not None:
                return 409, {"ok": False, "code": "PREPARED_ABORTED", "batch_id": bid, "alias": canonical, "message": "预备过程中被急停或新指令中止"}
            stale = [k for k, v in self._prepared.items() if (now - float(v.get("prepared_ts", 0.0))) > 45.0]
            for k in stale:
                self._prepared.pop(k, None)
            self._prepared[bid] = {
                "alias": canonical, "mapped_keys": mapped_keys, "prepared_ts": now,
                "expected_version": expected_version, "pre_prepared": True,
                "ready_mode": str(prep_trace.get("final_mode") or ""),
            }
        return 200, {
            "ok": True, "code": "PREPARED_OK", "batch_id": bid,
            "alias": canonical, "robot_ts_ms": int(time.time_ns() // 1_000_000),
            "ready_mode": str(prep_trace.get("final_mode") or ""), "prep_steps": prep_trace.get("steps", []),
            "message": f"动作 {canonical} 已就绪",
        }

    def commit(
        self, ctx: LowerComputerContext, batch_id: str, alias: str,
        local_target_ms: int, max_late_tolerance_ms: int = 80,
    ) -> Tuple[int, Dict[str, Any]]:
        blocked = self._reject_if_blocked(ctx, check_dance=True)
        if blocked is not None:
            return blocked
        bid = str(batch_id or "").strip()
        with self._lock:
            prep = self._prepared.pop(bid, None) if bid else None
        if prep is not None and prep.get("alias"):
            use_alias, mapped_keys, pre_prepared = str(prep["alias"]), list(prep.get("mapped_keys") or []), bool(prep.get("pre_prepared", False))
        else:
            res_alias, mapped_keys = self._resolve_alias(ctx, alias)
            use_alias, pre_prepared = (res_alias or ""), False
        if not use_alias:
            return 404, {"ok": False, "code": "PREPARED_FAIL", "batch_id": bid, "message": f"未找到可提交的动作 {alias}"}

        now_ms = time.time_ns() / 1_000_000.0
        target_ms = int(local_target_ms or round(now_ms))
        late_ms = int(round(now_ms - target_ms))
        tol_ms = max(20, int(max_late_tolerance_ms or 80))
        if late_ms > tol_ms:
            log_agent_event("DEADLINE_MISSED", f"batch={bid} alias={use_alias} late={late_ms}ms", ok=False)
            return 409, {
                "ok": False, "code": "DEADLINE_MISSED", "batch_id": bid, "alias": use_alias,
                "late_ms": late_ms, "message": f"超过起跳窗口 {late_ms}ms，已放弃执行防止错拍",
            }

        mono_target = time.monotonic() + (target_ms - now_ms) / 1000.0
        cancel_ev = threading.Event()
        bid = bid or f"commit_{int(now_ms)}_{id(cancel_ev)}"
        with self._lock:
            old_ev = self._pending_events.pop(bid, None)
            if old_ev is not None:
                old_ev.set()
            self._pending_events[bid] = cancel_ev

        def _wait_and_fire() -> None:
            try:
                while True:
                    rem = mono_target - time.monotonic()
                    if rem <= 0.006:
                        break
                    if cancel_ev.wait(timeout=rem - 0.005):
                        log_agent_event("SCHEDULED_ACTION_ABORTED", f"batch={bid} cancelled before fire", ok=True)
                        return
                while time.monotonic() < mono_target:
                    if cancel_ev.is_set():
                        return
                    time.sleep(0.0005)
                if cancel_ev.is_set() or self._reject_if_blocked(ctx, check_dance=True) is not None:
                    log_agent_event("SCHEDULED_ACTION_ABORTED", f"batch={bid} blocked at fire", ok=False)
                    return
                drift_ms = round((time.monotonic() - mono_target) * 1000.0, 2)
                if pre_prepared:
                    res = ctx.motion_exec.fire_prepared_dance(use_alias, mapped_keys)
                else:
                    res = ctx.motion_exec.execute_dance(use_alias)
                ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
                with self._lock:
                    self._last_results[bid] = {"ok": res.ok, "alias": use_alias, "message": res.message, "fired_ms": int(time.time_ns() // 1_000_000), "drift_ms": drift_ms}
                    if len(self._last_results) > 128:
                        self._last_results.pop(next(iter(self._last_results)), None)
                log_agent_event("SCHEDULED_ACTION_FIRED", f"batch={bid} {use_alias}: {res.message}", ok=res.ok, drift_ms=drift_ms)
            finally:
                with self._lock:
                    if self._pending_events.get(bid) is cancel_ev:
                        self._pending_events.pop(bid, None)

        threading.Thread(target=_wait_and_fire, daemon=True, name=f"SchedAct_{bid[:8]}").start()
        return 200, {
            "ok": True, "code": "SCHEDULED_COMMITTED", "batch_id": bid, "alias": use_alias,
            "local_target_ms": target_ms, "wait_ms": max(0, int(round(target_ms - now_ms))),
            "pre_prepared": pre_prepared, "message": f"已锁定同步动作 {use_alias}",
        }

    def abort(self, batch_id: str = "", reason: str = "USER_ABORT") -> Dict[str, Any]:
        bid = str(batch_id or "").strip()
        if not bid:
            cnt = self.abort_all(reason=reason)
            return {"ok": True, "aborted_count": cnt, "reason": reason}
        with self._lock:
            had_prep = self._prepared.pop(bid, None) is not None
            ev = self._pending_events.pop(bid, None)
        if ev is not None:
            ev.set()
        return {"ok": True, "batch_id": bid, "aborted": bool(had_prep or ev is not None), "reason": reason}

    def abort_all(self, reason: str = "STOP") -> int:
        with self._lock:
            self._abort_epoch += 1
            cnt = len(self._prepared) + len(self._pending_events)
            self._prepared.clear()
            evs = list(self._pending_events.values())
            self._pending_events.clear()
        for ev in evs:
            ev.set()
        if cnt:
            log_agent_event("SCHEDULED_ACTION_ABORT_ALL", f"aborted {cnt} pending entries ({reason})", ok=True)
        return cnt
