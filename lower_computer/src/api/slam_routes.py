# @file: src/api/slam_routes.py
# @brief: Dynamic ROS discovery, live SLAM telemetry, binary Float32 cloud, relocalization, and PCD map routes.
# @exports: dispatch_slam_route, ensure_live_tap_async

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import shutil
import threading
import time
from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

from src.ros_bridge.map_registry import activate_onboard_map, delete_onboard_map, enrich_maps_payload, get_active_map_meta
from src.ros_bridge.pcd_preview_sampler import sample_pcd_preview

if TYPE_CHECKING:
    from src.api.routes import LowerComputerContext

_CLI_SYNC_LOCK = threading.Lock()
_LAST_CLI_SYNC_TS: Dict[int, float] = {}
_TAP_ENSURE_LOCK = threading.Lock()
_LAST_TAP_ENSURE_TS: Dict[int, float] = {}


def ensure_live_tap_async(ctx: LowerComputerContext) -> None:
    """Start live rospy tap in a background thread once per cooldown when ROS is reachable."""
    if ctx.navctl.is_busy or (ctx.slam_tap.is_streaming() and not ctx.slam_tap.is_stale()):
        return
    now = time.monotonic()
    ctx_key = id(ctx)
    with _TAP_ENSURE_LOCK:
        if (now - _LAST_TAP_ENSURE_TS.get(ctx_key, 0.0)) < 4.0:
            return
        _LAST_TAP_ENSURE_TS[ctx_key] = now

    def _starter() -> None:
        if ctx.navctl.is_busy or (ctx.slam_tap.is_streaming() and not ctx.slam_tap.is_stale()):
            return
        if ctx.ros_bridge.is_ros_master_reachable():
            ctx.slam_tap.start(mapping_mode=(ctx.navctl.active_mode == "mapping"))

    threading.Thread(target=_starter, daemon=True, name="SlamTapAutoStart").start()


def _sync_tap_from_cli_if_idle(ctx: LowerComputerContext) -> None:
    if ctx.navctl.is_busy:
        return
    st = ctx.slam_tap.get_live_state()
    if (ctx.slam_tap.is_streaming() and not (ctx.slam_tap.is_stale(stale_after_s=6.0) and st.get("pose") is None)) or (st.get("state_seq", 0) > 0 and st.get("tap_mode") == "external"):
        return
    now = time.monotonic()
    ctx_key = id(ctx)
    if st.get("state_seq", 0) > 0 and (now - _LAST_CLI_SYNC_TS.get(ctx_key, 0.0)) < 3.0:
        return
    if not _CLI_SYNC_LOCK.acquire(blocking=False):
        return
    try:
        _LAST_CLI_SYNC_TS[ctx_key] = time.monotonic()
        if not ctx.ros_bridge.is_ros_master_reachable():
            if st.get("ros_available") is not False:
                ctx.slam_tap.push_external_frame(
                    ros_available=False, tap_mode="offline", reason=f"ROS Master ({ctx.cfg.ros_master_uri}) 不可达"
                )
            return
        snap = ctx.ros_bridge.read_telemetry_snapshot()
        if not snap.ros_available:
            ctx.slam_tap.push_external_frame(ros_available=False, tap_mode="offline", reason=snap.reason)
            return
        ep = ctx.discovery.current
        topics = ep.all_topics or {}
        diag = ctx.ros_bridge.diagnostics
        gpath = [[p["x"], p["y"]] for p in diag.read_global_path()[:120]] if (not topics or ep.global_path_topic in topics) else []
        scan_res = diag.read_cad_scan_summary(snap.pose) if (not topics or ep.scan_topic in topics) else {}
        scan_xy = scan_res.get("points_xy", []) if scan_res.get("ok") else []
        ctx.slam_tap.push_external_frame(
            pose=snap.pose_dict(), confidence=snap.localization_confidence, delay_ms=snap.localization_delay_ms,
            nav_status=snap.local_nav_status, global_path=gpath, scan_xy=scan_xy,
            ros_available=True, tap_mode="cli_sync", reason=snap.reason,
        )
    finally:
        _LAST_CLI_SYNC_TS[ctx_key] = time.monotonic()
        _CLI_SYNC_LOCK.release()


def _cleanup_tmp(path_str: Optional[str]) -> None:
    if path_str:
        try:
            Path(path_str).unlink(missing_ok=True)
        except OSError:
            pass


def _handle_pcd_upload(
    ctx: LowerComputerContext, query: Dict[str, list[str]], data: Dict[str, Any]
) -> Tuple[int, Dict[str, Any], str]:
    tmp_upload = data.get("_uploaded_tmp_path")
    raw_bytes = data.get("_raw_bytes")
    if tmp_upload is None and raw_bytes is None and isinstance(data.get("pcd_base64"), str):
        try:
            raw_bytes = base64.b64decode(data["pcd_base64"])
        except Exception as ex:
            return 400, {"ok": False, "message": f"pcd_base64 解码失败: {ex}"}, "application/json"
    if tmp_upload is not None:
        head_bytes = bytes(data.get("_uploaded_head") or b"")
        size_bytes = int(data.get("_uploaded_size") or 0)
        digest = str(data.get("_uploaded_sha256") or "")
        if size_bytes <= 0 or not Path(str(tmp_upload)).is_file():
            _cleanup_tmp(str(tmp_upload))
            return 400, {"ok": False, "message": "未收到有效的 .pcd 二进制内容"}, "application/json"
    else:
        if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
            return 400, {"ok": False, "message": "未收到有效的 .pcd 二进制内容"}, "application/json"
        head_bytes = bytes(raw_bytes[:1024])
        size_bytes = len(raw_bytes)
        digest = hashlib.sha256(raw_bytes).hexdigest()

    head_txt = head_bytes.decode("ascii", errors="ignore").upper()
    if "POINTS" not in head_txt and "FIELDS" not in head_txt and "VERSION" not in head_txt:
        _cleanup_tmp(str(tmp_upload) if tmp_upload else None)
        return 400, {"ok": False, "message": "文件头不符合 PCD 格式（缺少 VERSION/FIELDS/POINTS 字段）"}, "application/json"

    raw_name = str(data.get("filename") or query.get("filename", ["uploaded_map.pcd"])[0] or "uploaded_map.pcd")
    safe_name = Path(raw_name).name
    if not safe_name.lower().endswith(".pcd"):
        safe_name += ".pcd"
    restart_flag = str(data.get("restart_localization", query.get("restart_localization", ["0"])[0])).lower() in ("1", "true", "yes")
    activate_flag = str(data.get("activate", query.get("activate", ["0"])[0])).lower() in ("1", "true", "yes")
    discovered = ctx.discovery.discover_pcd_maps()
    search_dirs = discovered.get("search_dirs") or []
    target_dir = Path(search_dirs[0]) if search_dirs else ctx.cfg.maps_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / safe_name
    if tmp_upload is not None:
        src_tmp = Path(str(tmp_upload))
        try:
            src_tmp.replace(target_path)
        except OSError:
            shutil.move(str(src_tmp), str(target_path))
    else:
        tmp_path = target_dir / f".{safe_name}.uploading"
        tmp_path.write_bytes(bytes(raw_bytes))
        tmp_path.replace(target_path)

    ctx.cas_maps.invalidate_map(Path(safe_name).stem)
    navctl_res = None
    restarted = False
    active_meta = None
    if activate_flag or restart_flag:
        act_code, act_res = activate_onboard_map(ctx, remote_path=str(target_path), restart_localization=restart_flag)
        if act_code >= 400 or not act_res.get("ok"):
            return act_code, {**act_res, "saved_path": str(target_path), "filename": safe_name}, "application/json"
        navctl_res = act_res.get("navctl_result")
        restarted = bool(act_res.get("restarted"))
        active_meta = act_res.get("active_map")
    return 200, {
        "ok": True, "saved_path": str(target_path), "filename": safe_name,
        "size_bytes": size_bytes, "sha256": digest,
        "active_map": active_meta or get_active_map_meta(ctx),
        "message": f"PCD 地图已写入机载目录: {target_path}" + ("（已触发重启定位）" if restarted else ""),
        "restarted": restarted,
        "navctl_result": navctl_res,
    }, "application/json"


def _handle_relocalize(ctx: LowerComputerContext, data: Dict[str, Any]) -> Tuple[int, Dict[str, Any], str]:
    if ctx.arbiter.is_estop_locked:
        return 409, {"ok": False, "code": "ESTOP_LOCKED", "message": "急停锁定生效，禁止重定位"}, "application/json"
    if ctx.navctl.active_mode == "mapping":
        return 409, {"ok": False, "code": "MAPPING_ACTIVE", "message": "建图进行中，禁止执行重定位"}, "application/json"
    mode = str(data.get("mode", "auto") or "auto").strip().lower()
    pose: Optional[Tuple[float, float, float]] = None
    if "x" in data and "y" in data and data["x"] is not None and data["y"] is not None:
        try:
            pose = (float(data["x"]), float(data["y"]), float(data.get("yaw", 0.0)))
        except (ValueError, TypeError):
            return 400, {"ok": False, "message": "重定位坐标 x/y/yaw 必须为数值"}, "application/json"
    fb = data.get("fallback_pose")
    fb_pose: Optional[Tuple[float, float, float]] = None
    if isinstance(fb, dict) and "x" in fb and "y" in fb:
        try:
            fb_pose = (float(fb["x"]), float(fb["y"]), float(fb.get("yaw", 0.0)))
        except (ValueError, TypeError):
            fb_pose = None
    try:
        min_conf = float(data.get("min_confidence", 0.65))
        timeout_s = float(data.get("timeout_s", 6.0))
    except (ValueError, TypeError):
        return 400, {"ok": False, "message": "min_confidence/timeout_s 必须为数值"}, "application/json"
    allow_restart = bool(data.get("allow_restart", True))
    if allow_restart and not ctx.ros_bridge.is_ros_master_reachable() and ctx.navctl.is_available():
        ctx.mapping_mgr.ensure_localization_ready(wait_timeout_s=1.5, prepare_posture=False)
    res = ctx.safety.trigger_relocalize(
        mode=mode, pose=pose, fallback_pose=fb_pose, min_confidence=min_conf,
        timeout_s=timeout_s, allow_restart=allow_restart, emit_webhook=True,
    )
    if isinstance(res, dict) and res.get("ok"):
        ctx.needs_relocalization = False
        if pose is not None:
            ctx.mapping_mgr._last_ros_pose = pose
        ctx.slam_tap.set_needs_relocalization(False)
        ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
        if pose is not None and not isinstance(ctx.slam_tap.get_live_state().get("pose"), dict):
            ctx.slam_tap.push_external_frame(
                pose={"x": pose[0], "y": pose[1], "yaw": pose[2]},
                confidence=res.get("confidence"),
                ros_available=ctx.ros_bridge.is_ros_master_reachable(),
                tap_mode="relocalized",
                reason="RELOCALIZATION_CONVERGED",
            )
        res["needs_relocalization"] = False
    return int(res.get("status_code", 200)), res, "application/json"


def dispatch_slam_route(
    ctx: LowerComputerContext, method: str, path: str, query: Dict[str, list[str]], data: Dict[str, Any],
) -> Optional[Tuple[int, Dict[str, Any] | bytes, str]]:
    """Handle /api/v1/navigation/* (discovery, relocalize) and /api/v1/slam/* routes."""
    m = method.upper()
    if m == "POST" and path == "/api/v1/navigation/relocalize":
        return _handle_relocalize(ctx, data)
    if m == "POST" and path == "/api/v1/slam/map/upload":
        return _handle_pcd_upload(ctx, query, data)
    if m == "POST" and path == "/api/v1/slam/map/activate":
        restart_opt = data.get("restart_localization")
        code, res = activate_onboard_map(
            ctx,
            map_name=str(data.get("map_name") or ""),
            remote_path=str(data.get("path") or ""),
            restart_localization=(bool(restart_opt) if restart_opt is not None else None),
        )
        return code, res, "application/json"
    if m in ("POST", "DELETE") and path in ("/api/v1/slam/map/delete", "/api/v1/slam/map"):
        q_name = (query.get("map_name") or [""])[0]
        q_path = (query.get("path") or [""])[0]
        code, res = delete_onboard_map(
            ctx,
            map_name=str(data.get("map_name") or q_name or ""),
            remote_path=str(data.get("path") or q_path or ""),
        )
        return code, res, "application/json"
    if m == "GET" and path == "/api/v1/navigation/discovery":
        ep = ctx.discovery.discover_topics(force=True)
        maps_info = enrich_maps_payload(ctx, ctx.discovery.discover_pcd_maps())
        return 200, {
            "ok": True, "ros_master_reachable": ctx.ros_bridge.is_ros_master_reachable(),
            "streaming_active": ctx.slam_tap.is_streaming(), "endpoints": ep.to_dict(), "maps": maps_info,
        }, "application/json"
    if m == "GET" and path == "/api/v1/slam/live_state":
        _sync_tap_from_cli_if_idle(ctx)
        st = ctx.slam_tap.get_live_state()
        return 200, {"ok": bool(st.get("ros_available", False)), **st}, "application/json"
    if m == "GET" and path == "/api/v1/slam/live_cloud":
        try:
            since_seq = int(query.get("since_seq", ["0"])[0] or "0")
            max_pts = int(query.get("max_points", ["120000"])[0] or "120000")
        except (ValueError, TypeError):
            return 400, {"ok": False, "message": "since_seq/max_points 必须为整数"}, "application/json"
        _seq, cnt, raw = ctx.slam_tap.get_live_cloud_bytes(since_seq=since_seq, max_points=max_pts)
        return (200, raw, "application/octet-stream") if (cnt > 0 and raw) else (204, b"", "application/octet-stream")
    if m == "GET" and path == "/api/v1/slam/maps":
        return 200, enrich_maps_payload(ctx, ctx.discovery.discover_pcd_maps()), "application/json"
    if m == "GET" and path == "/api/v1/slam/map.pcd":
        req_path = query.get("path", [""])[0]
        req_p = Path(req_path) if req_path else None
        disc = ctx.discovery.discover_pcd_maps()
        allowed_roots = [ctx.cfg.maps_dir.resolve(), *(Path(d).resolve() for d in (disc.get("search_dirs") or []))]
        target = None
        if req_p is not None:
            rr = req_p.resolve()
            in_roots = any(rt == rr.parent or rt in rr.parents for rt in allowed_roots)
            if ".." in req_p.parts or req_p.suffix.lower() != ".pcd" or not in_roots:
                return 403, {"ok": False, "message": "非法地图路径，仅允许白名单目录内的 .pcd 文件"}, "application/json"
            if not req_p.is_file():
                return 404, {"ok": False, "message": f"未找到指定地图文件: {req_p.name}"}, "application/json"
            target = req_p
        else:
            discovered = disc.get("maps") or []
            cand = Path(discovered[0]["path"]) if discovered else None
            target = cand if (cand is not None and cand.is_file()) else None
        if target is None or not target.is_file():
            return 404, {"ok": False, "message": f"未在动态搜索目录 ({', '.join(ctx.discovery.current.map_search_dirs) or ctx.cfg.maps_dir}) 找到真实 .pcd 文件"}, "application/json"
        try:
            max_pts = max(0, int(query.get("max_points", ["0"])[0] or "0"))
        except (ValueError, TypeError):
            max_pts = 0
        if max_pts > 0:
            preview = sample_pcd_preview(target, max_points=max_pts)
            if preview is not None:
                return 200, preview, "application/octet-stream"
        return 200, target, "application/octet-stream"
    return None
