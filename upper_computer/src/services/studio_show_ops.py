# @file: src/services/studio_show_ops.py
# @brief: High-level Wi-Fi HTTP show-control ops (one-click launch, pause, resume) with legacy lower-computer fallback.
# @exports: launch_show_chains_http_op, pause_show_chains_http_op, resume_show_chains_http_op

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Dict, List

from src.network.fleet_selection_store import get_fleet_selection_store
from src.protocol.robot_http_client import RobotHttpClient
from src.services.studio_http_ops import _endpoint_for_track, _missing_ip_msg
from src.services.task_chain_normalizer import compile_track_chain_payload

if TYPE_CHECKING:
    from src.services.studio_state_service import StudioStateService


def _resolve_show_tracks(svc: StudioStateService) -> List[Any]:
    """Return unmuted tracks filtered strictly to GlobalFleetSelectionStore.selected_ids when non-empty."""
    active = [tr for tr in svc.tracks if not tr.muted]
    selected = set(get_fleet_selection_store().get_selected_ids())
    if not selected:
        return active
    return [tr for tr in active if tr.target_id.strip().upper() in selected]


def launch_show_chains_http_op(
    svc: StudioStateService,
    plan_id: str = "8001",
    run_id: str = "9001",
) -> List[Dict[str, Any]]:
    """Compile and atomically launch task chains across selected active tracks."""
    actions_by_id = {a.id: a for a in svc.action_repo.list_actions() if a.id is not None}
    targets = _resolve_show_tracks(svc)
    if not targets:
        return []

    def _launch_one(tr) -> Dict[str, Any]:
        ip, port = _endpoint_for_track(svc, tr)
        if not ip:
            return {
                "target_id": tr.target_id, "robot_ip": "", "ok": False,
                "status_code": 0, "message": _missing_ip_msg(tr.target_id),
            }
        payload = compile_track_chain_payload(
            tr, svc.blocks, svc.trajectories, svc.sampled_trajs, actions_by_id,
            scene_id=svc.scene.id or 1, plan_id=plan_id,
            stage_to_ros=lambda x, y, yaw, lz=None, tid=tr.target_id: svc.stage_pose_to_ros(x, y, yaw, target_id=tid, leveled_z=lz),
        )
        cb_url = svc.callback_listener.callback_url_for(ip)
        client = RobotHttpClient(timeout_s=45.0)
        res = client.launch_task_chain(
            ip, tr.target_id, payload, run_id=run_id, callback_url=cb_url, auto_barrier=True, port=port,
        )
        if res.status_code == 404:
            up = client.upload_task_chain(ip, tr.target_id, payload, port=port)
            if not up.ok:
                return {"target_id": tr.target_id, "robot_ip": ip, "ok": False, "status_code": up.status_code, "message": up.message}
            res = client.start_task_chain(ip, run_id, callback_url=cb_url, port=port)
        return {
            "target_id": tr.target_id, "robot_ip": ip, "ok": res.ok,
            "status_code": res.status_code, "message": res.message,
        }

    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
        return list(pool.map(_launch_one, targets))


def pause_show_chains_http_op(svc: StudioStateService) -> List[Dict[str, Any]]:
    """Pause running task chains across selected active tracks in parallel."""
    targets = _resolve_show_tracks(svc)
    if not targets:
        return []
    fast_client = RobotHttpClient(timeout_s=3.0)

    def _pause_one(tr) -> Dict[str, Any]:
        ip, port = _endpoint_for_track(svc, tr)
        if not ip:
            return {"target_id": tr.target_id, "robot_ip": "", "ok": False, "status_code": 0, "message": _missing_ip_msg(tr.target_id)}
        res = fast_client.pause_task_chain(ip, port=port)
        if res.status_code == 404:
            res = fast_client.send_stop(ip, emergency=False, port=port)
        return {"target_id": tr.target_id, "robot_ip": ip, "ok": res.ok, "status_code": res.status_code, "message": res.message}

    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
        return list(pool.map(_pause_one, targets))


def resume_show_chains_http_op(svc: StudioStateService) -> List[Dict[str, Any]]:
    """Resume paused task chains across selected active tracks in parallel."""
    targets = _resolve_show_tracks(svc)
    if not targets:
        return []
    client = RobotHttpClient(timeout_s=15.0)

    def _resume_one(tr) -> Dict[str, Any]:
        ip, port = _endpoint_for_track(svc, tr)
        if not ip:
            return {"target_id": tr.target_id, "robot_ip": "", "ok": False, "status_code": 0, "message": _missing_ip_msg(tr.target_id)}
        res = client.resume_task_chain(ip, port=port)
        return {"target_id": tr.target_id, "robot_ip": ip, "ok": res.ok, "status_code": res.status_code, "message": res.message}

    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
        return list(pool.map(_resume_one, targets))
