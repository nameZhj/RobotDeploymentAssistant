# @file: src/services/studio_http_ops.py
# @brief: Wi-Fi HTTP operations for action sync, fleet health, task-chain upload/prep/start, barrier, stop-to-origin, and commands (all blocking; run via BackgroundTaskRunner).
# @exports: sync_actions_from_http_op, fleet_health_op, dispatch_command_http_op, dispatch_targets_http_op, compile_and_upload_chains_http_op, start_task_chains_http_op, barrier_task_chains_http_op, stop_all_robots_to_origin_http_op

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Tuple

from src.core.event_bus import StudioEvent
from src.core.paths import get_paths
from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.robot_discovery import auto_rebind_stale_robots
from src.network.robot_fleet_registry import get_fleet_registry
from src.protocol.robot_http_client import RobotHttpClient, RobotHttpResponse
from src.services.common_action_pool import get_common_action_pool
from src.services.task_chain_normalizer import compile_track_chain_payload

if TYPE_CHECKING:
    from src.services.studio_state_service import StudioStateService


def _is_canonical_db(svc: StudioStateService) -> bool:
    try:
        return svc.db.db_path.resolve() == get_paths().db_path.resolve()
    except OSError:
        return False


def _endpoint_for_track(svc: StudioStateService, tr: Any) -> Tuple[str, int]:
    if tr is None:
        return "", get_fleet_registry().default_port
    tid = (tr.target_id or "").strip().upper()
    reg = get_fleet_registry()
    if _is_canonical_db(svc):
        reg_robots = {r["id"]: r.get("ip", "") for r in reg.get_robots()}
        effective_ip = reg_robots[tid] if tid in reg_robots else (tr.robot_ip or "").strip()
        return reg.resolve_endpoint(tid, effective_ip, allow_active_fallback=False)
    ip = (tr.robot_ip or "").strip()
    return ip, (reg.resolve_port_for_ip(ip) or reg.default_port)


def _robot_endpoint_of(svc: StudioStateService, target_id: str) -> Tuple[str, int]:
    norm = target_id.strip().upper()
    tr = next((t for t in svc.tracks if t.target_id.upper() == norm), None)
    return _endpoint_for_track(svc, tr)


def _missing_ip_msg(target_id: str) -> str:
    return f"机器人 [{(target_id or '').strip().upper()}] 未配置 Wi-Fi 局域网 IP"


def _maybe_auto_rebind(svc: StudioStateService, missing_ids: Optional[List[str]] = None) -> Dict[str, Dict[str, Any]]:
    if not _is_canonical_db(svc):
        return {}
    rebound = auto_rebind_stale_robots(get_fleet_registry(), missing_ids=missing_ids or None)
    if rebound:
        for tr in svc.tracks:
            tid = (tr.target_id or "").strip().upper()
            if tid in rebound:
                tr.robot_ip = rebound[tid]["ip"]
        svc.bus.publish(StudioEvent.TRACKS_UPDATED, None)
        summary = ", ".join(f"{k}->{v['ip']}" for k, v in sorted(rebound.items()))
        svc.notify(f"已自动重新绑定下位机最新 Wi-Fi IP: {summary}", "ok")
    return rebound


def sync_actions_from_http_op(svc: StudioStateService) -> Tuple[bool, int, str]:
    """Fetch onboard action registry across active fleet targets and build common intersection pool."""
    if not svc.tracks:
        msg = "请先添加至少一台机器人轨道并配置其无线 Wi-Fi IP"
        svc.notify(msg, "warn"); return False, 0, msg

    sel_ids = set(get_fleet_selection_store().get_selected_ids()) if _is_canonical_db(svc) else set()
    active_tracks = [tr for tr in svc.tracks if (not sel_ids or tr.target_id.upper() in sel_ids)] or list(svc.tracks)
    online_ids, pool_engine, stale_ids = set(), get_common_action_pool(), []

    def _fetch_one(tr: Any) -> Tuple[str, Optional[RobotHttpResponse]]:
        ip, port = _endpoint_for_track(svc, tr)
        return (tr.target_id.upper(), svc.http_rpc.fetch_actions(ip, port=port) if ip else None)

    with ThreadPoolExecutor(max_workers=min(8, max(1, len(active_tracks)))) as pool:
        fetched = list(pool.map(_fetch_one, active_tracks))
    for tid, resp in fetched:
        if resp is not None and resp.ok and resp.data.get("groups"):
            online_ids.add(tid); pool_engine.update_robot_actions(tid, list(resp.data.get("groups") or []))
        elif resp is None or resp.status_code == 0:
            stale_ids.append(tid)

    if stale_ids and _maybe_auto_rebind(svc, stale_ids):
        for tr in active_tracks:
            tid = tr.target_id.upper()
            if tid in online_ids: continue
            ip, port = _endpoint_for_track(svc, tr)
            if not ip: continue
            resp = svc.http_rpc.fetch_actions(ip, port=port)
            if resp.ok and resp.data.get("groups"):
                online_ids.add(tid); pool_engine.update_robot_actions(tid, list(resp.data.get("groups") or []))

    target_ids = [tr.target_id.upper() for tr in active_tracks]
    pool_res = pool_engine.compute_common_pool(target_ids, online_ids=online_ids, trigger_reason="studio_sync_http")
    groups = pool_res["groups"]
    if not groups:
        svc.action_repo.clear_serial_actions(); svc.bus.publish(StudioEvent.ACTION_LIB_UPDATED, None)
        msg = pool_res.get("message") or "未能获取到机器人动作列表，请检查网络连接"
        svc.notify(msg, "warn"); return False, 0, msg

    cnt = svc.action_repo.replace_serial_actions(groups)
    svc.bus.publish(StudioEvent.ACTION_LIB_UPDATED, None)
    notes = []
    if pool_res["offline_cached_robots"]:
        notes.append(f"含离线缓存: {','.join(pool_res['offline_cached_robots'])}")
    if pool_res["compatibility_warnings_count"]:
        notes.append(f"{pool_res['compatibility_warnings_count']} 项跨机时长差异告警")
    extra = f"（{'；'.join(notes)}）" if notes else ""
    msg = f"已同步{'公有' if len(target_ids) > 1 else ''}动作 {cnt} 项{extra}"
    svc.notify(msg, "warn" if notes else "ok")
    return True, cnt, msg


def fleet_health_op(svc: StudioStateService, timeout_s: float = 1.2) -> Dict[str, RobotHttpResponse]:
    """Probe GET /api/v1/health on every configured track in parallel; keyed by upper-cased target_id."""
    fast_client = RobotHttpClient(timeout_s=timeout_s)
    targets = [tr for tr in svc.tracks if _endpoint_for_track(svc, tr)[0]]

    def _probe(tr):
        ip, port = _endpoint_for_track(svc, tr)
        return tr.target_id.upper(), fast_client.health(ip, port=port)

    results: Dict[str, RobotHttpResponse] = {}
    if not targets:
        return results
    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
        for tid, resp in pool.map(_probe, targets):
            results[tid] = resp

    stale_ids = [tid for tid, resp in results.items() if resp.status_code == 0]
    if stale_ids:
        rebound = _maybe_auto_rebind(svc, stale_ids)
        if rebound:
            retry_tracks = [tr for tr in svc.tracks if tr.target_id.upper() in rebound and _endpoint_for_track(svc, tr)[0]]
            if retry_tracks:
                with ThreadPoolExecutor(max_workers=min(8, len(retry_tracks))) as pool:
                    for tid, resp in pool.map(_probe, retry_tracks):
                        results[tid] = resp
    return results


def dispatch_command_http_op(
    svc: StudioStateService,
    target_id: str,
    command: str,
    params: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Send a single LRMP/control command to target robot over Wi-Fi HTTP."""
    norm = target_id.strip().upper()
    tr = next((t for t in svc.tracks if t.target_id.upper() == norm), None)
    if tr is None:
        return {"ok": False, "message": f"未找到目标机器人 [{norm}]"}
    ip, port = _endpoint_for_track(svc, tr)
    if not ip:
        return {"ok": False, "status_code": 0, "endpoint": "", "message": _missing_ip_msg(norm), "data": {}}
    resp = svc.http_rpc.send_command(ip, norm, command, params or [], port=port)
    return {
        "ok": resp.ok, "status_code": resp.status_code, "endpoint": resp.endpoint,
        "message": resp.message, "data": resp.data,
    }


def compile_and_upload_chains_http_op(
    svc: StudioStateService,
    plan_id: str = "8001",
    run_id: str = "9001",
    prep: bool = True,
) -> List[Dict[str, Any]]:
    """Upload sequential task chains and optionally PREP each active track via Wi-Fi HTTP."""
    actions_by_id = {a.id: a for a in svc.action_repo.list_actions() if a.id is not None}
    store = get_fleet_selection_store()
    sel = set(store.get_selected_ids()) if store.get_robots() else None
    results: List[Dict[str, Any]] = []
    for tr in svc.tracks:
        if tr.muted or (sel is not None and tr.target_id.strip().upper() not in sel):
            continue
        ip, port = _endpoint_for_track(svc, tr)
        if not ip:
            results.append({
                "target_id": tr.target_id, "robot_ip": "", "upload_ok": False,
                "prep_ok": False, "status_code": 0, "message": _missing_ip_msg(tr.target_id),
            })
            continue
        payload = compile_track_chain_payload(
            tr, svc.blocks, svc.trajectories, svc.sampled_trajs, actions_by_id,
            scene_id=svc.scene.id or 1, plan_id=plan_id,
            stage_to_ros=lambda x, y, yaw, lz=None, tid=tr.target_id: svc.stage_pose_to_ros(x, y, yaw, target_id=tid, leveled_z=lz),
        )
        up = svc.http_rpc.upload_task_chain(ip, tr.target_id, payload, port=port)
        item: Dict[str, Any] = {
            "target_id": tr.target_id, "robot_ip": ip, "upload_ok": up.ok,
            "prep_ok": False, "status_code": up.status_code, "message": up.message,
        }
        if up.ok and prep:
            cb_url = svc.callback_listener.callback_url_for(ip)
            pr = svc.http_rpc.prep_task_chain(ip, run_id, callback_url=cb_url, port=port)
            item["prep_ok"], item["status_code"], item["message"] = pr.ok, pr.status_code, pr.message
        results.append(item)
    return results


def start_task_chains_http_op(svc: StudioStateService, run_id: str = "9001") -> List[Dict[str, Any]]:
    """Start uploaded task chains on all active tracks over Wi-Fi HTTP with live callback URL."""
    results: List[Dict[str, Any]] = []
    for tr in svc.tracks:
        if tr.muted:
            continue
        ip, port = _endpoint_for_track(svc, tr)
        if not ip:
            results.append({"target_id": tr.target_id, "robot_ip": "", "ok": False, "status_code": 0, "message": _missing_ip_msg(tr.target_id)})
            continue
        cb_url = svc.callback_listener.callback_url_for(ip)
        res = svc.http_rpc.start_task_chain(ip, run_id, callback_url=cb_url, port=port)
        results.append({"target_id": tr.target_id, "robot_ip": ip, "ok": res.ok, "status_code": res.status_code, "message": res.message})
    return results


def barrier_task_chains_http_op(svc: StudioStateService, run_id: str, barrier_id: str = "1") -> List[Dict[str, Any]]:
    """Release the named barrier on every unmuted track in parallel over Wi-Fi HTTP."""
    fast_client = RobotHttpClient(timeout_s=2.5)
    targets = [tr for tr in svc.tracks if not tr.muted]

    def _release(tr):
        ip, port = _endpoint_for_track(svc, tr)
        if not ip:
            return {"target_id": tr.target_id, "robot_ip": "", "ok": False, "message": _missing_ip_msg(tr.target_id)}
        res = fast_client.barrier_task_chain(ip, run_id, barrier_id=barrier_id, port=port)
        return {"target_id": tr.target_id, "robot_ip": ip, "ok": res.ok, "message": res.message}

    if not targets:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
        return list(pool.map(_release, targets))


def dispatch_targets_http_op(
    svc: StudioStateService, commands: List[Tuple[str, str, List[str]]]
) -> List[Dict[str, Any]]:
    """Send one LRMP command per target (e.g. EMERGENCY) in parallel; order inside the list is preserved."""
    fast_client = RobotHttpClient(timeout_s=2.5)

    def _send(item):
        target_id, cmd, params = item
        norm = target_id.strip().upper()
        ip, port = _robot_endpoint_of(svc, target_id)
        if not ip:
            return {"target_id": target_id, "robot_ip": "", "ok": False, "status_code": 0, "message": _missing_ip_msg(norm), "data": {}}
        resp = fast_client.send_command(ip, norm, cmd, params or [], port=port)
        return {
            "target_id": target_id, "robot_ip": ip, "ok": resp.ok,
            "status_code": resp.status_code, "message": resp.message, "data": resp.data,
        }

    if not commands:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(commands))) as pool:
        return list(pool.map(_send, commands))


def stop_all_robots_to_origin_http_op(
    svc: StudioStateService, return_to_origin: bool = False, target_ids: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    """Send HTTP stop to robot tracks in parallel (filtered by target_ids if given)."""
    want = {str(x).strip().upper() for x in target_ids if str(x).strip()} if target_ids is not None else None
    targets = [tr for tr in svc.tracks if want is None or tr.target_id.strip().upper() in want]
    if not targets:
        return []
    fast_client = RobotHttpClient(timeout_s=1.5)

    def _stop_one(tr) -> Dict[str, Any]:
        ip, port = _endpoint_for_track(svc, tr)
        if not ip:
            return {"target_id": tr.target_id, "robot_ip": "", "ok": False, "status_code": 0, "message": _missing_ip_msg(tr.target_id)}
        origin = None
        if return_to_origin:
            rx, ry, ryaw = svc.stage_pose_to_ros(float(tr.init_x), float(tr.init_y), float(tr.init_yaw), target_id=tr.target_id)
            origin = {"x": round(rx, 4), "y": round(ry, 4), "yaw": round(ryaw, 4)}
        cb_url = svc.callback_listener.callback_url_for(ip)
        res = fast_client.stop_and_return_origin(ip, origin, callback_url=cb_url, port=port, return_to_origin=return_to_origin)
        return {"target_id": tr.target_id, "robot_ip": ip, "ok": res.ok, "status_code": res.status_code, "message": res.message}

    with ThreadPoolExecutor(max_workers=min(8, max(1, len(targets)))) as pool:
        return list(pool.map(_stop_one, targets))
