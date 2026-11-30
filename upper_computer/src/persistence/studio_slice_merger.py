# @file: src/persistence/studio_slice_merger.py
# @brief: Merges compact v2 or legacy v1 stage JSON slices into the currently active Choreography task.
# @exports: merge_slice_into_current_task

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict

from src.domain.timeline_entities import TimelineBlockEntity
from src.domain.track_entities import TrackEntity
from src.domain.trajectory_entities import TrajectoryEntity
from src.network.robot_fleet_registry import get_fleet_registry
from src.persistence.studio_json_codec import (
    _default_group_id,
    _ensure_action_row,
    _merge_action_row,
    _parse_waypoints,
    _traj_sig,
)

if TYPE_CHECKING:
    from src.services.studio_state_service import StudioStateService


def merge_slice_into_current_task(state: StudioStateService, data: Dict[str, Any], offset_s: float = 0.0) -> int:
    """Merge tracks, trajectories, actions, and shifted blocks from a v2 or v1 JSON slice into the active task."""
    shift = max(0.0, float(offset_s))
    if int(data.get("schema_version", 1)) >= 2 or "robots" in data:
        return _merge_v2_slice(state, data, shift)
    return _merge_v1_slice(state, data, shift)


def _merge_v2_slice(state: StudioStateService, data: Dict[str, Any], shift: float) -> int:
    scene_id, task_id = state.scene.id or 1, state.task.id or 1
    by_no = {t.track_no: t for t in state.tracks}
    by_tid = {t.target_id.upper(): t for t in state.tracks if t.target_id}
    by_rid = {t.robot_id: t for t in state.tracks}
    default_gid = _default_group_id(state.traj_repo, scene_id)
    traj_cache = {_traj_sig(t.name, t.control_points): t for t in state.trajectories.values()}
    fleet_ip_map = get_fleet_registry().get_ip_map()
    added = 0

    for idx, r_raw in enumerate(data.get("robots", []), 1):
        rid = int(r_raw.get("track_no", idx))
        tid = str(r_raw.get("target_id") or "").strip().upper()
        sn = str(r_raw.get("robot_id") or f"Robot_{rid}")
        tr = by_tid.get(tid) or by_no.get(rid) or by_rid.get(sn)
        if tr is None:
            origin = r_raw.get("origin_pose") or {}
            tr = state.scene_repo.upsert_track(TrackEntity(
                task_id=task_id, track_no=max(by_no.keys(), default=0) + 1,
                name=str(r_raw.get("name") or tid or sn), target_id=tid or f"M{rid}", robot_id=sn,
                robot_ip=str(r_raw.get("robot_ip") or fleet_ip_map.get(tid, "")),
                init_x=float(origin.get("x", 0.0)), init_y=float(origin.get("y", 0.0)), init_yaw=float(origin.get("yaw", 0.0)),
            ))
            by_no[tr.track_no], by_rid[tr.robot_id] = tr, tr
            if tr.target_id:
                by_tid[tr.target_id.upper()] = tr
        cursor = shift
        for nd in r_raw.get("chain_nodes", []):
            ntype = str(nd.get("node_type") or "trajectory").lower()
            title = str(nd.get("title") or "导入块")
            dur = max(0.5, float(nd.get("duration", 5.0 if ntype == "trajectory" else 14.0)))
            if ntype == "trajectory":
                cps = _parse_waypoints(nd.get("waypoints") or nd.get("controlPoints"))
                sig = _traj_sig(title, cps)
                if sig not in traj_cache:
                    traj_cache[sig] = state.traj_repo.upsert_trajectory(TrajectoryEntity(
                        group_id=default_gid, no=state.traj_repo.next_trajectory_no(tr.track_no),
                        name=title, duration=dur, control_points=cps, end_turn=bool(cps), end_yaw=(cps[-1].yaw if cps else 0.0),
                    ))
                traj = traj_cache[sig]
                ref_id, code_no = traj.id or 0, str(traj.no)
            else:
                code = str(nd.get("lrmp_code") or nd.get("lrmpCode") or title).strip()
                act = _ensure_action_row(state.action_repo, code, title=title, duration=dur)
                ref_id, code_no = (act.id or 0 if act else 0), (act.lrmp_code if act else code)
            state.scene_repo.upsert_block(TimelineBlockEntity(
                task_id=task_id, track_id=tr.id or 1, block_type=("trajectory" if ntype == "trajectory" else "action"),
                ref_id=ref_id, code_no=code_no, title=title, start_time=round(cursor, 3), duration=dur, is_ignored=bool(nd.get("ignored", False)),
            ))
            cursor += dur
            added += 1
    return added


def _merge_v1_slice(state: StudioStateService, data: Dict[str, Any], shift: float) -> int:
    scene_id, task_id = state.scene.id or 1, state.task.id or 1
    by_no, by_robot_id = {t.track_no: t for t in state.tracks}, {t.robot_id: t for t in state.tracks}
    init_by_rid = {int(ip["robotId"]): ip for ip in data.get("initPoints", []) if "robotId" in ip}
    track_by_rid: Dict[int, TrackEntity] = {}
    fleet_ip_map = get_fleet_registry().get_ip_map()
    for tr_raw in data.get("tracks", []):
        rid, sn = int(tr_raw.get("robotId", 1)), str(tr_raw.get("sn") or f"Robot_{tr_raw.get('robotId', 1)}")
        existing = by_no.get(rid) or by_robot_id.get(sn)
        if existing is not None:
            track_by_rid[rid] = existing
            continue
        ip, tid = init_by_rid.get(rid, {}), str(tr_raw.get("targetId") or f"M{rid}")
        created = state.scene_repo.upsert_track(TrackEntity(
            task_id=task_id, track_no=max(by_no.keys(), default=0) + 1, name=str(tr_raw.get("alias") or sn),
            target_id=tid, robot_id=sn, robot_ip=str(tr_raw.get("robotIp") or fleet_ip_map.get(tid.upper(), "")),
            init_x=float(ip.get("x", 0.0)), init_y=float(ip.get("y", 0.0)), init_yaw=float(ip.get("yaw", 0.0)),
        ))
        by_no[created.track_no], by_robot_id[created.robot_id], track_by_rid[rid] = created, created, created

    default_gid = _default_group_id(state.traj_repo, scene_id)
    existing_trajs = {t.no: t for t in state.trajectories.values()}
    for t_raw in data.get("trajectories", []):
        no_val = int(t_raw.get("no", 100001))
        if no_val in existing_trajs:
            continue
        pts_csv = str(t_raw.get("trajectoryPointData", ""))
        existing_trajs[no_val] = state.traj_repo.upsert_trajectory(TrajectoryEntity(
            group_id=default_gid, no=no_val, name=str(t_raw.get("name", f"轨迹 {no_val}")),
            duration=float(t_raw.get("time", 5.0)), control_points=_parse_waypoints(t_raw.get("controlPoints"), pts_csv),
            interpolation_mode=str(t_raw.get("interpolationMode", "uniform")), hold_direction=bool(t_raw.get("holdDirection", False)),
            hold_yaw=float(t_raw.get("holdDirectionYaw", 0.0)), end_turn=bool(t_raw.get("endTurn", False)), end_yaw=float(t_raw.get("endTurnYaw", 0.0)),
            max_acc=float(t_raw.get("maxAcc", 1.5)), run_mode=int(t_raw.get("runMode", 504)), point_data_csv=pts_csv,
        ))
    for a_raw in data.get("actions", []):
        _merge_action_row(state.action_repo, a_raw)

    raw_items = [it for it in data.get("trackState", []) if isinstance(it, dict)]
    min_t = min((float(it.get("startTime", 0.0)) for it in raw_items), default=0.0)
    added = 0
    for item in raw_items:
        rid = int(item.get("robotId", 1))
        tr = track_by_rid.get(rid) or by_no.get(rid)
        if tr is None:
            continue
        btype, no_val = str(item.get("type", "trajectory")), item.get("no", "")
        if btype == "trajectory":
            traj = existing_trajs.get(int(no_val)) if str(no_val).isdigit() else None
            ref_id = traj.id or 0 if traj else 0
        else:
            act = state.action_repo.find_by_code_or_no(str(item.get("lrmpCode") or no_val))
            ref_id = act.id or 0 if act else 0
        state.scene_repo.upsert_block(TimelineBlockEntity(
            task_id=task_id, track_id=tr.id or 1, block_type=btype, ref_id=ref_id, code_no=str(no_val),
            title=str(item.get("name", "导入块")), start_time=round(max(0.0, float(item.get("startTime", 0.0)) - min_t + shift), 3),
            duration=max(0.5, float(item.get("time", 5.0))), is_ignored=bool(item.get("ignored", False)),
        ))
        added += 1
    return added
