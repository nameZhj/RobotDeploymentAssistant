# @file: src/api/cas_map_routes.py
# @brief: CAS map inventory, probe, chunked upload, Peer seeding, atomic switch, and relocalization HTTP endpoints.
# @exports: dispatch_cas_map_route

from __future__ import annotations

import base64
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

from src.api.health_builder import resolve_operational_state, resolve_robot_uuid
from src.config.agent_logger import log_agent_event
from src.ros_bridge.cas_map_engine import sanitize_map_id
from src.ros_bridge.map_registry import activate_onboard_map, get_active_map_meta

if TYPE_CHECKING:
    from src.api.routes import LowerComputerContext


class _SlicePayload:
    """HTTP 206 byte-range payload compatible with LowerComputerHttpServer._send."""

    def __init__(self, body: bytes, headers: Dict[str, str]) -> None:
        self.body = body
        self.headers = headers


def _extract_map_id_from_bundle_path(path: str) -> Optional[str]:
    prefix, suffix = "/api/v1/maps/", "/bundle"
    if path.startswith(prefix) and path.endswith(suffix):
        mid = path[len(prefix): -len(suffix)]
        if mid and "/" not in mid:
            return mid
    return None


def _serve_bundle(bundle_path: Path, range_hdr: str, chash: str) -> Tuple[int, Any, str]:
    total = bundle_path.stat().st_size
    if range_hdr and range_hdr.lower().startswith("bytes="):
        spec = range_hdr.split("=", 1)[1].strip().split(",", 1)[0]
        parts = spec.split("-", 1)
        try:
            start = int(parts[0]) if parts[0].strip() else 0
            end = int(parts[1]) if len(parts) > 1 and parts[1].strip() else (total - 1)
        except ValueError:
            return 400, {"ok": False, "code": "INVALID_RANGE", "message": f"非法的 Range 请求头: {range_hdr}"}, "application/json"
        if start < 0 or start >= total or end < start:
            return 416, {"ok": False, "code": "RANGE_NOT_SATISFIABLE", "total": total}, "application/json"
        end = min(end, total - 1)
        with bundle_path.open("rb") as fp:
            fp.seek(start)
            chunk = fp.read(end - start + 1)
        return 206, _SlicePayload(
            chunk,
            {"Content-Range": f"bytes {start}-{end}/{total}", "Accept-Ranges": "bytes", "X-Content-Hash": chash},
        ), "application/octet-stream"
    return 200, bundle_path, "application/octet-stream"


def _handle_switch(ctx: LowerComputerContext, data: Dict[str, Any]) -> Tuple[int, Dict[str, Any], str]:
    raw_id = str(data.get("map_id") or data.get("map_name") or "").strip()
    try:
        cid = sanitize_map_id(raw_id)
    except ValueError as ex:
        return 400, {"ok": False, "code": "INVALID_MAP_ID", "message": str(ex)}, "application/json"
    exp_hash = str(data.get("expected_content_hash") or "").strip()
    req_id = str(data.get("request_id") or "").strip()

    mon = ctx.motion_exec.get_state().get("motion") or {}
    op_state = resolve_operational_state(ctx, mon)
    if op_state in ("ESTOP_LOCKED", "MAPPING", "DANCING", "TASK_CHAIN"):
        return 409, {"ok": False, "code": "STATE_CONFLICT", "operational_state": op_state, "message": f"当前状态 [{op_state}] 禁止切换地图"}, "application/json"

    disc_maps = (ctx.discovery.discover_pcd_maps() or {}).get("maps") or []
    probe_res = ctx.cas_maps.probe(cid, expected_content_hash=exp_hash, discovered_maps=disc_maps)
    if probe_res["status"] in ("MISSING", "CORRUPTED") or (exp_hash and probe_res["status"] != "MATCHED_EXACT"):
        return 409, {
            "ok": False, "code": "MAP_MISSING_OR_MISMATCH", "probe": probe_res,
            "message": f"地图 [{cid}] 缺失或哈希不一致 ({probe_res['status']})",
        }, "application/json"

    ctx.task_chain.abort_running_chain(reason="MAP_SWITCH")
    ctx.ros_bridge.cancel_planning()
    ctx.ros_bridge.stop_cmd_vel()
    if ctx.motion_udp is not None:
        ctx.motion_exec.execute_stop(emergency=False)

    restart_opt = data.get("restart_localization")
    code, act_res = activate_onboard_map(
        ctx, map_name=cid, restart_localization=(bool(restart_opt) if restart_opt is not None else None),
    )
    if code != 200 or not act_res.get("ok"):
        return code, {**act_res, "code": "MAP_SWITCH_FAILED", "request_id": req_id}, "application/json"

    ctx.needs_relocalization = True
    ctx.active_map_id = cid
    ctx.active_map_hash = str(probe_res.get("local_hash") or "")
    ctx.active_map_logical_hash = str(probe_res.get("logical_hash") or "")
    ctx.mapping_mgr._last_ros_pose = None
    ctx.slam_tap.set_needs_relocalization(True, clear_pose=True)
    ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
    log_agent_event("MAP_SWITCHED", f"switched to {cid} (needs relocalization)", map_id=cid, hash=ctx.active_map_hash)
    return 200, {
        "ok": True,
        "code": "MAP_SWITCHED_NEEDS_RELOCALIZATION",
        "request_id": req_id,
        "map_id": cid,
        "active_map_id": cid,
        "active_map_hash": ctx.active_map_hash,
        "active_map_logical_hash": ctx.active_map_logical_hash,
        "needs_relocalization": True,
        "active_map": act_res.get("active_map") or get_active_map_meta(ctx),
        "message": f"已原子切换至地图 [{cid}]，等待重定位收敛",
    }, "application/json"


def _handle_set_initial_pose(ctx: LowerComputerContext, data: Dict[str, Any]) -> Tuple[int, Dict[str, Any], str]:
    if ctx.arbiter.is_estop_locked:
        return 409, {"ok": False, "code": "ESTOP_LOCKED", "message": "急停锁定生效，禁止下发重定位位姿"}, "application/json"
    if ctx.navctl.active_mode == "mapping":
        return 409, {"ok": False, "code": "STATE_CONFLICT", "message": "遥控建图进行中，禁止设置重定位初始位姿"}, "application/json"
    req_id = str(data.get("request_id") or "").strip()
    raw_id = str(data.get("map_id") or "").strip()
    exp_hash = str(data.get("expected_content_hash") or "").strip().lower()
    if raw_id and ctx.active_map_id and raw_id.lower() != ctx.active_map_id.lower():
        return 409, {"ok": False, "code": "MAP_MISMATCH", "message": f"当前活跃地图为 {ctx.active_map_id}，与请求 {raw_id} 不符"}, "application/json"
    known_hashes = {
        h.lower() for h in (getattr(ctx, "active_map_hash", ""), getattr(ctx, "active_map_logical_hash", "")) if h
    }
    if exp_hash and known_hashes and exp_hash not in known_hashes:
        cid_probe = raw_id or ctx.active_map_id
        cas_ok = bool(cid_probe and ctx.cas_maps.probe(cid_probe, expected_content_hash=exp_hash).get("status") == "MATCHED_EXACT")
        if not cas_ok:
            return 409, {"ok": False, "code": "MAP_HASH_MISMATCH", "message": "地图哈希不匹配，禁止重定位"}, "application/json"

    pose_obj = data.get("pose") if isinstance(data.get("pose"), dict) else data
    try:
        px = float(pose_obj["x"])
        py = float(pose_obj["y"])
        pyaw = float(pose_obj.get("yaw", 0.0))
    except (KeyError, ValueError, TypeError):
        return 400, {"ok": False, "code": "INVALID_POSE", "message": "pose 必须包含数值字段 x, y"}, "application/json"

    if not ctx.ros_bridge.is_ros_master_reachable() and ctx.navctl.is_available():
        ctx.mapping_mgr.ensure_localization_ready(wait_timeout_s=8.0, prepare_posture=False)
    if ctx.ros_bridge.is_ros_master_reachable():
        pub_res = ctx.ros_bridge.publish_initial_pose(px, py, pyaw)
        if not pub_res.get("ok"):
            return 503, {**pub_res, "code": "RELOCALIZATION_FAILED", "request_id": req_id}, "application/json"
    elif not bool(data.get("allow_offline_accept", False)):
        return 503, {"ok": False, "code": "ROS_UNAVAILABLE", "message": "ROS Master 不可达，无法下发重定位"}, "application/json"

    ctx.needs_relocalization = False
    ctx.mapping_mgr._last_ros_pose = (px, py, pyaw)
    ctx.slam_tap.set_needs_relocalization(False)
    ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
    ctx.slam_tap.push_external_frame(
        pose={"x": px, "y": py, "yaw": pyaw},
        confidence=None,
        ros_available=ctx.ros_bridge.is_ros_master_reachable(),
        tap_mode="initialpose_converged",
        reason="RELOCALIZATION_CONVERGED",
    )
    log_agent_event("RELOCALIZATION_CONVERGED", f"pose=({px:.2f},{py:.2f},{pyaw:.2f})", map_id=ctx.active_map_id)
    return 200, {
        "ok": True,
        "code": "RELOCALIZATION_CONVERGED",
        "request_id": req_id,
        "map_id": ctx.active_map_id or raw_id,
        "needs_relocalization": False,
        "pose": {"x": px, "y": py, "yaw": pyaw},
        "message": f"重定位已收敛 ({px:.2f}, {py:.2f}, {pyaw:.2f})",
    }, "application/json"


def dispatch_cas_map_route(
    ctx: LowerComputerContext, method: str, path: str, query: Dict[str, list[str]], data: Dict[str, Any],
) -> Optional[Tuple[int, Any, str]]:
    """Dispatch /api/v1/maps/* and /api/v1/localization/set_initial_pose routes."""
    m = method.upper()
    if m == "GET" and path == "/api/v1/maps/inventory":
        disc_maps = (ctx.discovery.discover_pcd_maps() or {}).get("maps") or []
        inv = ctx.cas_maps.list_inventory(discovered_maps=disc_maps)
        return 200, {
            "ok": True, "robot_uuid": resolve_robot_uuid(ctx),
            "supported_compressions": ctx.cas_maps.supported_compressions(),
            "active_map": get_active_map_meta(ctx), "active_map_id": ctx.active_map_id,
            "active_map_hash": ctx.active_map_hash, "needs_relocalization": bool(ctx.needs_relocalization),
            "maps": inv,
        }, "application/json"

    if m == "POST" and path == "/api/v1/maps/probe":
        try:
            cid = str(data.get("map_id") or data.get("map_name") or "").strip()
            exp = str(data.get("expected_content_hash") or "").strip()
            disc_maps = (ctx.discovery.discover_pcd_maps() or {}).get("maps") or []
            res = ctx.cas_maps.probe(cid, expected_content_hash=exp, discovered_maps=disc_maps)
            res["supported_compressions"] = ctx.cas_maps.supported_compressions()
            return 200, res, "application/json"
        except ValueError as ex:
            return 400, {"ok": False, "code": "INVALID_MAP_ID", "message": str(ex)}, "application/json"

    if m == "POST" and path == "/api/v1/maps/upload_chunk":
        tid = str(data.get("transfer_id") or (query.get("transfer_id") or [""])[0]).strip()
        try:
            off = int(data.get("offset") if "offset" in data else (query.get("offset") or ["0"])[0])
            raw = data.get("_raw_bytes")
            chunk = bytes(raw) if isinstance(raw, (bytes, bytearray)) else base64.b64decode(str(data.get("chunk_base64") or ""))
            return 200, ctx.cas_maps.write_chunk(tid, off, chunk), "application/json"
        except Exception as ex:
            return 400, {"ok": False, "code": "CHUNK_ERROR", "message": f"分块写入失败: {ex}"}, "application/json"

    if m == "POST" and path == "/api/v1/maps/commit":
        try:
            code, res = ctx.cas_maps.commit_transfer(
                str(data.get("transfer_id") or ""), str(data.get("map_id") or ""),
                str(data.get("expected_content_hash") or ""),
                display_name=str(data.get("display_name") or ""),
                origin_robot_uuid=str(data.get("origin_robot_uuid") or ""),
            )
            return code, res, "application/json"
        except ValueError as ex:
            return 400, {"ok": False, "code": "INVALID_MAP_ID", "message": str(ex)}, "application/json"

    bundle_id = _extract_map_id_from_bundle_path(path)
    if m == "GET" and bundle_id is not None:
        try:
            exp = str((query.get("hash") or [""])[0] or "").strip()
            bp = ctx.cas_maps.get_bundle_path(bundle_id, expected_hash=exp)
        except ValueError as ex:
            return 400, {"ok": False, "code": "INVALID_MAP_ID", "message": str(ex)}, "application/json"
        if bp is None:
            return 404, {"ok": False, "code": "BUNDLE_NOT_FOUND", "message": f"未找到匹配归档 {bundle_id}"}, "application/json"
        return _serve_bundle(bp, str(data.get("_range_header") or ""), exp)

    if m == "POST" and path == "/api/v1/maps/switch":
        return _handle_switch(ctx, data)

    if m == "POST" and path == "/api/v1/localization/set_initial_pose":
        return _handle_set_initial_pose(ctx, data)

    return None
