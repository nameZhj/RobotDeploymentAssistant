# @file: src/ui/mapping/pcd_map_delete_ops.py
# @brief: Synchronized local/onboard physical PCD map deletion helpers respecting active navigation protection.
# @exports: delete_remote_map_for_entity, finalize_local_map_delete, delete_remote_and_local_map

from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

from src.core.event_bus import StudioEvent
from src.core.paths import get_paths
from src.domain.map_entities import PcdMapEntity
from src.persistence.map_queue_store import delete_queues_for_map
from src.protocol.robot_http_client import RobotHttpResponse


def delete_remote_map_for_entity(state, m: PcdMapEntity, robot_ip: str = "") -> Tuple[bool, str, str]:
    """Request physical deletion of linked onboard .pcd before local deletion (runs in background thread)."""
    cm = m.calib_matrix if isinstance(m.calib_matrix, dict) else {}
    onboard_name = str(cm.get("onboard_map_name") or "").strip()
    onboard_path = str(cm.get("onboard_remote_path") or "").strip()
    stem = Path(m.file_path).stem if m.file_path else ""
    has_onboard_binding = bool(onboard_name or onboard_path)
    is_stage_active = bool(m.id is not None and state.scene.active_map_id == m.id)

    ip = (robot_ip or str(cm.get("onboard_robot_ip") or "")).strip()
    if not ip:
        if is_stage_active:
            return False, f"当前正在使用的地图「{m.name}」无法删除，请先切换至其他地图", "warn"
        if has_onboard_binding:
            return False, "未连接机器人，无法同步删除下位机地图，请连接后重试", "warn"
        return True, "local_only", "info"

    candidates: List[Tuple[str, str]] = []
    for nm, rp in ((onboard_name, onboard_path), (stem, ""), (m.name, "")):
        if (nm or rp) and (nm, rp) not in candidates:
            candidates.append((nm, rp))

    resp = RobotHttpResponse(False, 404, "", {"code": "MAP_NOT_FOUND"}, "机载未找到地图")
    for nm, rp in candidates:
        resp = state.http_rpc.delete_slam_map(ip, map_name=nm, remote_path=rp)
        if not (resp.status_code == 404 and isinstance(resp.data, dict) and resp.data.get("code") == "MAP_NOT_FOUND"):
            break

    if resp.status_code == 409:
        msg = str((resp.data or {}).get("message") or resp.message or f"当前导航正在使用的地图「{m.name}」无法删除")
        return False, msg, "warn"
    if resp.status_code == 0:
        if has_onboard_binding or is_stage_active:
            return False, "无法连接机器人，无法同步删除下位机地图，请检查网络后重试", "warn"
        return True, "local_only", "info"
    if resp.ok:
        return True, "remote_deleted", "ok"
    if resp.status_code == 404:
        if is_stage_active:
            return False, f"当前正在使用的地图「{m.name}」无法删除", "warn"
        return True, "local_only", "info"
    msg = str((resp.data or {}).get("message") or resp.message or f"删除下位机地图失败 (HTTP {resp.status_code})")
    return False, msg, "warn"


def _delete_local_files_and_rows(state, m: PcdMapEntity) -> None:
    if m.id is None:
        return
    unlinked = False
    if m.file_path:
        pcd_path = Path(m.file_path)
        try:
            maps_root = get_paths().maps_dir.resolve()
            pcd_res = pcd_path.resolve()
            in_maps_dir = (pcd_res == maps_root or maps_root in pcd_res.parents)
            shared = any(
                other.id != m.id and other.file_path and Path(other.file_path).resolve() == pcd_res
                for other in state.map_repo.list_maps()
            )
            if in_maps_dir and not shared and pcd_path.is_file():
                pcd_path.unlink()
                unlinked = True
        except OSError:
            pass
    grid_png = Path(m.grid_png_path) if m.grid_png_path else None
    delete_queues_for_map(state.db, m.id)
    state.traj_repo.delete_trajectories_for_map(m.id)
    state.map_repo.delete_map(m.id, record_ignored_path=not unlinked)
    if grid_png and grid_png.exists():
        try:
            grid_png.unlink()
        except OSError:
            pass


def finalize_local_map_delete(state, m: PcdMapEntity) -> None:
    """Physically unlink local PCD/PNG assets, remove DB map + bound trajectories, and refresh views (GUI thread)."""
    _delete_local_files_and_rows(state, m)
    state.reload_all()
    for ev in (StudioEvent.MAP_LIST_UPDATED, StudioEvent.MAP_LOADED, StudioEvent.TRAJECTORY_LIB_UPDATED, StudioEvent.TIMELINE_UPDATED):
        state.bus.publish(ev, None)


def delete_remote_and_local_map(state, m: PcdMapEntity, robot_ip: str = "") -> Tuple[bool, str, str]:
    """Delete linked onboard map first, then physically delete local map files & DB records (GUI caller reloads UI)."""
    ok, detail, tone = delete_remote_map_for_entity(state, m, robot_ip=robot_ip)
    if not ok:
        return False, detail, tone
    _delete_local_files_and_rows(state, m)
    msg = f"已同步永久删除上下位机地图「{m.name}」及其绑定轨迹" if detail == "remote_deleted" else f"已永久删除本地地图「{m.name}」及其绑定轨迹"
    return True, msg, ("ok" if detail == "remote_deleted" else "info")
