# @file: src/commands/scheduled_action.py
# @brief: Two-phase PREPARE/COMMIT scheduled dance coordinator with non-blocking exec_at_ms trigger and deadline guard.
# @exports: ScheduledActionCoordinator

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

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

    @staticmethod
    def _reject_if_blocked(ctx: LowerComputerContext) -> Optional[Tuple[int, Dict[str, Any]]]:
        if ctx.navctl.active_mode == "mapping":
            return 409, {"ok": False, "code": "PREPARED_FAIL", "message": "遥控建图进行中，禁止执行群舞动作"}
        if ctx.arbiter.is_estop_locked:
            return 409, {"ok": False, "code": "PREPARED_FAIL", "message": "急停锁定生效 (ESTOP_LOCKED)"}
        if ctx.arbiter.is_safety_locked:
            return 409, {"ok": False, "code": "PREPARED_FAIL", "message": f"安全联锁生效: {ctx.arbiter.safety_lock_reason}"}
        if ctx.arbiter.state.value == "CHOREO" or ctx.task_chain.state.status in ("PREPARING", "READY", "RUNNING", "PAUSED", "WAITING_BARRIER"):
            return 409, {"ok": False, "code": "PREPARED_FAIL", "message": "任务链编排控制权生效中，禁止插入同步群舞"}
        if bool((ctx.motion_exec.get_state().get("motion") or {}).get("active_dance")):
            return 409, {"ok": False, "code": "PREPARED_FAIL", "message": "机器人正在执行舞蹈动作"}
        return None

    @staticmethod
    def _resolve_alias(ctx: LowerComputerContext, raw_alias: str) -> Optional[str]:
        reg = ctx.config_reader.read_dance_registry()
        amap = reg.get("alias_map") or {}
        if not amap:
            return None
        clean = str(raw_alias or "").strip()
        if clean in amap:
            return clean
        up = clean.upper()
        for k in amap:
            if str(k).upper() == up:
                return str(k)
        return None

    def prepare(
        self, ctx: LowerComputerContext, batch_id: str, alias: str, expected_version: str = "",
    ) -> Tuple[int, Dict[str, Any]]:
        blocked = self._reject_if_blocked(ctx)
        if blocked is not None:
            return blocked
        bid = str(batch_id or "").strip() or f"batch_{int(time.time() * 1000)}"
        canonical = self._resolve_alias(ctx, alias)
        if not canonical:
            return 404, {"ok": False, "code": "PREPARED_FAIL", "batch_id": bid, "message": f"机载未找到动作 {alias}"}
        now = time.time()
        with self._lock:
            stale = [k for k, v in self._prepared.items() if (now - float(v.get("prepared_ts", 0.0))) > 30.0]
            for k in stale:
                self._prepared.pop(k, None)
            self._prepared[bid] = {"alias": canonical, "prepared_ts": now, "expected_version": expected_version}
        return 200, {
            "ok": True, "code": "PREPARED_OK", "batch_id": bid,
            "alias": canonical, "robot_ts_ms": int(now * 1000), "message": f"动作 {canonical} 已就绪",
        }

    def commit(
        self, ctx: LowerComputerContext, batch_id: str, alias: str,
        local_target_ms: int, max_late_tolerance_ms: int = 80,
    ) -> Tuple[int, Dict[str, Any]]:
        blocked = self._reject_if_blocked(ctx)
        if blocked is not None:
            return blocked
        bid = str(batch_id or "").strip()
        with self._lock:
            prep = self._prepared.pop(bid, None) if bid else None
        use_alias = str((prep or {}).get("alias") or "") or (self._resolve_alias(ctx, alias) or "")
        if not use_alias:
            return 404, {"ok": False, "code": "PREPARED_FAIL", "batch_id": bid, "message": f"未找到可提交的动作 {alias}"}

        now_ms = int(time.time() * 1000)
        target_ms = int(local_target_ms or now_ms)
        late_ms = now_ms - target_ms
        tol_ms = max(20, int(max_late_tolerance_ms or 80))
        if late_ms > tol_ms:
            log_agent_event("DEADLINE_MISSED", f"batch={bid} alias={use_alias} late={late_ms}ms", ok=False)
            return 409, {
                "ok": False, "code": "DEADLINE_MISSED", "batch_id": bid, "alias": use_alias,
                "late_ms": late_ms, "message": f"超过起跳窗口 {late_ms}ms，已放弃执行防止错拍",
            }

        cancel_ev = threading.Event()
        bid = bid or f"commit_{int(time.time() * 1000)}_{id(cancel_ev)}"
        with self._lock:
            old_ev = self._pending_events.pop(bid, None)
            if old_ev is not None:
                old_ev.set()
            self._pending_events[bid] = cancel_ev

        def _wait_and_fire() -> None:
            try:
                target_s = target_ms / 1000.0
                while True:
                    rem = target_s - time.time()
                    if rem <= 0.005:
                        break
                    if cancel_ev.wait(timeout=rem - 0.004):
                        log_agent_event("SCHEDULED_ACTION_ABORTED", f"batch={bid} cancelled before fire", ok=True)
                        return
                while time.time() < target_s:
                    if cancel_ev.is_set():
                        return
                    time.sleep(0.001)
                if cancel_ev.is_set() or self._reject_if_blocked(ctx) is not None:
                    log_agent_event("SCHEDULED_ACTION_ABORTED", f"batch={bid} blocked at fire", ok=False)
                    return
                res = ctx.motion_exec.execute_dance(use_alias)
                ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
                with self._lock:
                    self._last_results[bid] = {"ok": res.ok, "alias": use_alias, "message": res.message, "fired_ms": int(time.time() * 1000)}
                    if len(self._last_results) > 128:
                        oldest = next(iter(self._last_results))
                        self._last_results.pop(oldest, None)
                log_agent_event("SCHEDULED_ACTION_FIRED", f"batch={bid} {use_alias}: {res.message}", ok=res.ok)
            finally:
                with self._lock:
                    if self._pending_events.get(bid) is cancel_ev:
                        self._pending_events.pop(bid, None)

        threading.Thread(target=_wait_and_fire, daemon=True, name=f"SchedAct_{bid[:8]}").start()
        return 200, {
            "ok": True, "code": "SCHEDULED_COMMITTED", "batch_id": bid, "alias": use_alias,
            "local_target_ms": target_ms, "wait_ms": max(0, target_ms - now_ms),
            "message": f"已锁定同步动作 {use_alias}",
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
            cnt = len(self._prepared) + len(self._pending_events)
            self._prepared.clear()
            evs = list(self._pending_events.values())
            self._pending_events.clear()
        for ev in evs:
            ev.set()
        if cnt:
            log_agent_event("SCHEDULED_ACTION_ABORT_ALL", f"aborted {cnt} pending entries ({reason})", ok=True)
        return cnt
