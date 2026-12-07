# @file: src/api/sync_routes.py
# @brief: HTTP routes for LAN 4-timestamp clock sync and two-phase scheduled multi-robot action execution.
# @exports: dispatch_sync_route

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

if TYPE_CHECKING:
    from src.api.routes import LowerComputerContext


def dispatch_sync_route(
    ctx: LowerComputerContext, m: str, path: str, data: Dict[str, Any],
) -> Optional[Tuple[int, Dict[str, Any], str]]:
    """Route /api/v1/time/sync and /api/v1/control/action/* endpoints."""
    if path == "/api/v1/time/sync" and m in ("GET", "POST"):
        t2_ms = round(time.time_ns() / 1_000_000.0, 3)
        try:
            t1_ms = float(data.get("t1_ms") or 0)
        except (ValueError, TypeError):
            t1_ms = 0.0
        t3_ms = round(time.time_ns() / 1_000_000.0, 3)
        return 200, {"ok": True, "t1_ms": t1_ms, "t2_ms": t2_ms, "t3_ms": t3_ms, "robot_ts_ms": int(t3_ms)}, "application/json"

    if m == "POST" and path == "/api/v1/control/action/prepare":
        code, payload = ctx.scheduled_actions.prepare(
            ctx,
            batch_id=str(data.get("batch_id") or ""),
            alias=str(data.get("alias") or ""),
            expected_version=str(data.get("expected_version") or ""),
        )
        return code, payload, "application/json"

    if m == "POST" and path == "/api/v1/control/action/commit":
        now_ms = int(time.time() * 1000)
        try:
            if data.get("local_target_ms") is not None:
                local_target_ms = int(data["local_target_ms"])
            elif data.get("exec_at_ms") is not None:
                local_target_ms = int(data["exec_at_ms"]) + int(round(float(data.get("clock_offset_ms") or 0.0)))
            else:
                local_target_ms = now_ms
            tol = int(data.get("max_late_tolerance_ms") or 80)
        except (ValueError, TypeError):
            return 400, {"ok": False, "message": "定时同步字段 local_target_ms/exec_at_ms/clock_offset_ms/max_late_tolerance_ms 必须为有效数值"}, "application/json"
        code, payload = ctx.scheduled_actions.commit(
            ctx,
            batch_id=str(data.get("batch_id") or ""),
            alias=str(data.get("alias") or ""),
            local_target_ms=local_target_ms,
            max_late_tolerance_ms=tol,
        )
        return code, payload, "application/json"

    if m == "POST" and path == "/api/v1/control/action/abort":
        res = ctx.scheduled_actions.abort(str(data.get("batch_id") or ""), reason=str(data.get("reason") or "ABORT"))
        return 200, res, "application/json"

    return None
