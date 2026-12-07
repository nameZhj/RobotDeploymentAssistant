# @file: src/api/task_chain_routes.py
# @brief: Extracted HTTP REST routes for task chain upload, prep, launch, start, pause, resume, barrier, stop, and fast status polling.
# @exports: dispatch_task_chain_route

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

if TYPE_CHECKING:
    from src.api.routes import LowerComputerContext


def _parse_int(val: Any, default: int = 0) -> int:
    return int(val) if val is not None else default


def dispatch_task_chain_route(
    ctx: LowerComputerContext, m: str, path: str, data: Dict[str, Any],
) -> Optional[Tuple[int, Dict[str, Any], str]]:
    """Handle /api/v1/task_chain/* and /api/v1/lrmp/choreography/upload routes; return None if unmatched."""
    if m == "GET" and path == "/api/v1/task_chain/status":
        return 200, {
            "ok": True,
            "state": ctx.task_chain.state.to_dict(),
            "authority": ctx.arbiter.state.value,
            "estop_locked": ctx.arbiter.is_estop_locked,
            "safety_locked": ctx.arbiter.is_safety_locked,
        }, "application/json"

    if m == "POST" and path in ("/api/v1/task_chain/upload", "/api/v1/lrmp/choreography/upload"):
        try:
            return 200, {"ok": True, "message": "任务链已校验并保存", "state": ctx.task_chain.upload_chain(data)}, "application/json"
        except RuntimeError as ex:
            return 409, {"ok": False, "message": str(ex)}, "application/json"
        except Exception as ex:
            return 400, {"ok": False, "message": f"任务链格式错误: {ex}"}, "application/json"

    if m == "POST" and path in ("/api/v1/task_chain/prep", "/api/v1/task_chain/launch", "/api/v1/task_chain/start"):
        if ctx.arbiter.is_estop_locked:
            return 409, {"ok": False, "code": "ESTOP_LOCKED", "message": "急停锁定生效，禁止操作任务链"}, "application/json"
        if ctx.navctl.active_mode == "mapping":
            return 409, {"ok": False, "code": "STATE_CONFLICT", "message": "遥控建图进行中，禁止操作任务链"}, "application/json"
        cp = (data.get("chain") if isinstance(data.get("chain"), dict) else data) if path.endswith("/launch") else None
        raw_nodes = [] if cp is None else [
            *(cp.get("chain_nodes") or cp.get("taskChain") or []),
            *(n for r in (cp.get("robots") or []) if isinstance(r, dict) for n in (r.get("chain_nodes") or r.get("taskChain") or [])),
        ]
        needs_nav = (
            ((not ctx.task_chain._nodes) or ctx.task_chain._chain_needs_navigation())
            if path.endswith("/prep")
            else (
                ctx.task_chain._chain_needs_navigation()
                if cp is None
                else any(str(n.get("node_type") or n.get("type") or "trajectory").lower() == "trajectory" for n in raw_nodes if isinstance(n, dict))
            )
        )
        if getattr(ctx, "needs_relocalization", False) and needs_nav:
            return 409, {"ok": False, "code": "NEEDS_RELOCALIZATION", "message": "地图已切换，请先重定位后再启动导航任务链"}, "application/json"
        run_id, cb_url = str(data.get("run_id", "9001")), str(data.get("callback_url", ""))
        res = (
            ctx.task_chain.prep_chain(run_id, cb_url)
            if path.endswith("/prep")
            else (
                ctx.task_chain.launch_chain(cp, run_id, cb_url, auto_barrier=bool(data.get("auto_barrier", True)))
                if cp is not None
                else ctx.task_chain.start_chain(run_id, cb_url, auto_barrier=bool(data.get("auto_barrier", False)))
            )
        )
        return res["status_code"], res, "application/json"

    if m == "POST" and path == "/api/v1/task_chain/pause":
        res = ctx.task_chain.pause_chain()
        return res["status_code"], res, "application/json"

    if m == "POST" and path == "/api/v1/task_chain/resume":
        res = ctx.task_chain.resume_chain()
        return res["status_code"], res, "application/json"

    if m == "POST" and path == "/api/v1/task_chain/barrier":
        try:
            if data.get("release_ms") is not None:
                rel_ms = _parse_int(data.get("release_ms"), 0)
            elif data.get("exec_at_ms") is not None:
                rel_ms = int(round(float(data["exec_at_ms"]) + float(data.get("clock_offset_ms") or 0.0)))
            else:
                rel_ms = 0
            max_late = _parse_int(data.get("max_late_tolerance_ms"), 0)
        except (ValueError, TypeError):
            return 400, {"ok": False, "message": "release_ms/exec_at_ms/max_late_tolerance_ms 必须为有效数值"}, "application/json"
        res = ctx.task_chain.release_barrier(str(data.get("run_id", "")), str(data.get("barrier_id", "1")), rel_ms, max_late_ms=max_late)
        return res["status_code"], res, "application/json"

    if m == "POST" and path == "/api/v1/task_chain/stop":
        res = ctx.task_chain.stop_and_return_origin(
            data.get("origin_pose"), str(data.get("callback_url", "")), return_to_origin=bool(data.get("return_to_origin", False)),
        )
        return res["status_code"], res, "application/json"

    return None
