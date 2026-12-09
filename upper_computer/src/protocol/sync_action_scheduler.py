# @file: src/protocol/sync_action_scheduler.py
# @brief: Two-phase PREPARE-barrier and future-timestamp (exec_at_ms) multi-robot dance synchronizer.
# @exports: SyncActionScheduler, get_sync_action_scheduler

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import uuid

from src.network.clock_sync_service import ClockSyncService, get_clock_sync_service
from src.protocol.receipt_bus import get_receipt_bus
from src.protocol.robot_http_client import RobotHttpClient


class SyncActionScheduler:
    """Orchestrates PREPARE -> future exec_at_ms COMMIT multi-robot dance launches with legacy fallback."""

    def __init__(
        self,
        client: Optional[RobotHttpClient] = None,
        clock_sync: Optional[ClockSyncService] = None,
    ) -> None:
        self._client = client or RobotHttpClient(timeout_s=3.5)
        self._clock_sync = clock_sync or get_clock_sync_service()

    def dispatch_sync_dance(
        self,
        targets: List[Tuple[str, str, int]],
        alias: str,
        client: Optional[RobotHttpClient] = None,
        fallback_fn: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        clean_alias = str(alias or "").strip()
        if len(targets) < 2 and fallback_fn is not None:
            return fallback_fn()
        use_client = client or self._client
        bus = get_receipt_bus()

        sync_map = self._clock_sync.ensure_synced_multi(targets, max_age_s=10.0)
        if any(not s.supported for s in sync_map.values()):
            bus.emit(
                robot_id=",".join(t[0] for t in targets), category="SYNC_DANCE", level="WARN",
                code="SYNC_LEGACY_FALLBACK", message="部分下位机不支持时钟同步，已降级为并发直发动作",
            )
            return fallback_fn() if fallback_fn is not None else {"ok": False, "success": False, "msg": "不支持时钟同步"}
        unsynced = [rid for rid, s in sync_map.items() if s.min_rtt_ms >= 900.0]
        if unsynced:
            msg = f"时钟同步失败 [{','.join(unsynced)}]，已中止齐步群舞"
            bus.emit(robot_id=",".join(unsynced), category="SYNC_DANCE", level="ERROR", code="CLOCK_SYNC_FAILED", message=msg)
            return {"ok": False, "success": False, "all_ok": False, "http_used": True, "code": "CLOCK_SYNC_FAILED", "msg": msg}

        batch_id = f"sync_{uuid.uuid4().hex[:10]}"

        def _prep_one(item: Tuple[str, str, int]) -> Dict[str, Any]:
            rid, ip, port = item
            resp = use_client.prepare_scheduled_action(ip, batch_id, clean_alias, port=port)
            return {
                "target": rid, "robot_ip": ip, "port": port, "ok": resp.ok,
                "status_code": resp.status_code, "msg": resp.message, "data": resp.data,
            }

        with ThreadPoolExecutor(max_workers=min(32, max(1, len(targets)))) as pool:
            prep_results = list(pool.map(_prep_one, targets))

        if any(r.get("status_code") == 404 for r in prep_results) and fallback_fn is not None:
            ok_prep = [r for r in prep_results if r.get("ok")]
            if ok_prep:
                with ThreadPoolExecutor(max_workers=min(32, max(1, len(ok_prep)))) as pool:
                    list(pool.map(lambda r: use_client.abort_scheduled_action(r["robot_ip"], batch_id, "LEGACY_FALLBACK", port=r["port"]), ok_prep))
            bus.emit(
                robot_id=",".join(t[0] for t in targets), category="SYNC_DANCE", level="WARN",
                code="PREPARE_LEGACY_FALLBACK", message="下位机暂未升级两阶段调度接口，已自动降级并发直发",
            )
            return fallback_fn()

        failed_prep = [r for r in prep_results if not r.get("ok")]
        if failed_prep:
            ok_prep = [r for r in prep_results if r.get("ok")]
            if ok_prep:
                with ThreadPoolExecutor(max_workers=min(32, max(1, len(ok_prep)))) as pool:
                    list(pool.map(lambda r: use_client.abort_scheduled_action(r["robot_ip"], batch_id, "PREPARE_FAILED", port=r["port"]), ok_prep))
            fail_msg = "; ".join(f"{r['target']}: {r['msg']}" for r in failed_prep)
            bus.emit(
                robot_id=",".join(r["target"] for r in failed_prep), category="SYNC_DANCE", level="ERROR",
                code="PREPARE_FAILED", message=f"群舞预备失败已全队取消: {fail_msg}",
            )
            return {
                "ok": False, "success": False, "all_ok": False, "http_used": True,
                "code": "PREPARE_FAILED", "batch_id": batch_id, "results": prep_results,
                "msg": f"群舞预备失败已中止齐步起跳: {fail_msg}",
            }

        fresh_sync = self._clock_sync.ensure_synced_multi(targets, force=True)
        if fresh_sync and all(s.supported and s.min_rtt_ms < 900.0 for s in fresh_sync.values()):
            sync_map = fresh_sync

        max_rtt = max((s.min_rtt_ms for s in sync_map.values() if s.min_rtt_ms < 800.0), default=25.0)
        lead_ms = max(600, min(2200, int(round(4.0 * max_rtt + 450.0 + max(0, len(targets) - 6) * 25.0))))
        exec_at_f = time.time_ns() / 1_000_000.0 + lead_ms
        exec_at_ms = int(round(exec_at_f))

        def _commit_one(item: Tuple[str, str, int]) -> Dict[str, Any]:
            rid, ip, port = item
            sample = sync_map.get(rid)
            offset = sample.offset_ms if sample is not None else 0.0
            local_target_ms = int(round(exec_at_f + offset))
            resp = use_client.commit_scheduled_action(
                ip, batch_id, clean_alias, local_target_ms=local_target_ms,
                exec_at_ms=exec_at_ms, max_late_tolerance_ms=120, port=port,
            )
            code = str((resp.data or {}).get("code") or ("SCHEDULED_COMMITTED" if resp.ok else "COMMIT_FAIL"))
            bus.emit(
                robot_id=rid, robot_ip=ip, category="SYNC_DANCE",
                level="SUCCESS" if resp.ok else "ERROR", code=code, message=resp.message,
                details={"batch_id": batch_id, "exec_at_ms": exec_at_ms, "offset_ms": offset},
            )
            return {
                "target": rid, "robot_ip": ip, "port": port, "ok": resp.ok,
                "status_code": resp.status_code, "msg": resp.message, "data": resp.data,
            }

        with ThreadPoolExecutor(max_workers=min(32, max(1, len(targets)))) as pool:
            commit_results = list(pool.map(_commit_one, targets))

        ok_cnt = sum(1 for r in commit_results if r.get("ok"))
        if 0 < ok_cnt < len(commit_results):
            ok_commits = [r for r in commit_results if r.get("ok")]
            with ThreadPoolExecutor(max_workers=min(32, max(1, len(ok_commits)))) as pool:
                list(pool.map(lambda r: use_client.abort_scheduled_action(r["robot_ip"], batch_id, "PARTIAL_COMMIT_ABORT", port=r["port"]), ok_commits))
            fail_msg = "; ".join(f"{r['target']}: {r['msg']}" for r in commit_results if not r.get("ok"))
            msg = f"部分机器人提交失败已全队撤回起跳 ({fail_msg})"
            bus.emit(robot_id=",".join(t[0] for t in targets), category="SYNC_DANCE", level="ERROR", code="COMMIT_PARTIAL_ABORTED", message=msg)
            return {
                "ok": False, "success": False, "all_ok": False, "http_used": True,
                "code": "COMMIT_PARTIAL_ABORTED", "batch_id": batch_id, "results": commit_results, "msg": msg,
            }
        summary = "; ".join(f"{r['target']}@{r['robot_ip']}:{r['msg']}" for r in commit_results)
        return {
            "ok": ok_cnt > 0,
            "success": ok_cnt > 0,
            "all_ok": ok_cnt == len(commit_results),
            "http_used": True,
            "target": ",".join(t[0] for t in targets),
            "command": f"DANCE,{clean_alias}",
            "batch_id": batch_id,
            "exec_at_ms": exec_at_ms,
            "lead_time_ms": lead_ms,
            "sync_mode": "TWO_PHASE_EXEC_AT",
            "ok_count": ok_cnt,
            "total_count": len(commit_results),
            "results": commit_results,
            "msg": summary,
        }


_SCHED_LOCK = threading.Lock()
_SCHED: Optional[SyncActionScheduler] = None


def get_sync_action_scheduler() -> SyncActionScheduler:
    """Return process-wide SyncActionScheduler singleton."""
    global _SCHED
    with _SCHED_LOCK:
        if _SCHED is None:
            _SCHED = SyncActionScheduler()
        return _SCHED
