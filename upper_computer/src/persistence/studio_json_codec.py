# @file: src/persistence/studio_json_codec.py
# @brief: Compact v2 stage JSON codec with backward-compatible v1 import and fragment unpacking helpers.
# @exports: StudioJsonCodec, unpack_fragment_items, _merge_action_row

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.domain.action_entities import ActionEntity
from src.domain.timeline_entities import TimelineBlockEntity
from src.domain.track_entities import TrackEntity
from src.domain.trajectory_entities import ControlPoint2D, TrajectoryEntity, TrajectoryGroupEntity
from src.network.robot_fleet_registry import get_fleet_registry
from src.persistence.action_repo import ActionRepository
from src.persistence.csv_point_codec import CsvPointCodec
from src.persistence.db_engine import StudioDatabase
from src.persistence.map_fragment_repo import MapFragmentRepository
from src.persistence.scene_task_repo import SceneTaskRepository
from src.persistence.trajectory_repo import TrajectoryRepository


def _cp_to_dict(p: ControlPoint2D) -> Dict[str, float]:
    d = {"x": round(float(p.x), 4), "y": round(float(p.y), 4), "yaw": round(float(p.yaw), 4)}
    if p.leveled_z is not None:
        d["lz"] = round(float(p.leveled_z), 4)
    return d


def _parse_waypoints(raw_wps: Any, pts_csv: str = "") -> List[ControlPoint2D]:
    items = raw_wps if isinstance(raw_wps, list) else []
    if items:
        return [
            ControlPoint2D(
                x=float(p.get("x", 0.0)), y=float(p.get("y", 0.0)), yaw=float(p.get("yaw", 0.0)),
                leveled_z=(float(p["lz"]) if p.get("lz") is not None else None),
            )
            for p in items if isinstance(p, dict) and "x" in p and "y" in p
        ]
    if pts_csv:
        arr = CsvPointCodec.decode_points(pts_csv)
        return [ControlPoint2D(float(r[1]), float(r[2]), float(r[3])) for r in arr]
    return []


def _traj_sig(name: str, cps: Sequence[ControlPoint2D]) -> Tuple[Any, ...]:
    return (name, tuple((round(p.x, 4), round(p.y, 4), round(p.yaw, 4), None if p.leveled_z is None else round(p.leveled_z, 4)) for p in cps))


def _default_group_id(traj_repo: TrajectoryRepository, scene_id: int) -> int:
    groups = traj_repo.list_groups(scene_id)
    if groups and groups[0].id is not None:
        return groups[0].id
    return traj_repo.upsert_group(TrajectoryGroupEntity(scene_id=scene_id, name="默认轨迹分组")).id or 1


def _ensure_action_row(
    action_repo: Any, code: str, title: str = "", duration: float = 10.0,
    no: int = 900001, category: str = "IMPORTED", robot_model: str = "G1",
) -> Optional[ActionEntity]:
    key = code.strip() or title.strip()
    if not key:
        return None
    found = action_repo.find_by_code_or_no(key)
    if found is not None:
        return found
    return action_repo.upsert_action(ActionEntity(
        no=no, name=title.strip() or key, category=category, lrmp_code=key,
        robot_model=robot_model, duration=max(0.5, float(duration or 10.0)), is_builtin=False, sync_status="new",
    ))


def _merge_action_row(action_repo: Any, a_raw: Dict[str, Any]) -> None:
    """Upsert a single legacy imported action row if not already present."""
    no_str = str(a_raw.get("no", ""))
    code = str(a_raw.get("lrmpCode") or a_raw.get("name") or no_str)
    if no_str and action_repo.find_by_code_or_no(no_str) is not None:
        return
    _ensure_action_row(
        action_repo, code, str(a_raw.get("name", code)), float(a_raw.get("time", 10.0)),
        int(no_str) if no_str.isdigit() else 900001, str(a_raw.get("type") or "IMPORTED"), str(a_raw.get("robotModel", "G1")),
    )


def unpack_fragment_items(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Normalize both v2 (robots[].chain_nodes) and legacy v1 (trackState) fragment payloads."""
    if isinstance(payload.get("trackState"), list):
        return [it for it in payload["trackState"] if isinstance(it, dict)]
    items: List[Dict[str, Any]] = []
    for r in payload.get("robots", []):
        if not isinstance(r, dict):
            continue
        t_cur = 0.0
        for nd in r.get("chain_nodes", []):
            if not isinstance(nd, dict):
                continue
            dur = max(0.5, float(nd.get("duration", 5.0)))
            items.append({
                "robotId": r.get("track_no", 1), "targetId": r.get("target_id", ""),
                "type": nd.get("node_type", "trajectory"), "name": nd.get("title", "导入块"),
                "no": nd.get("lrmp_code", ""), "lrmpCode": nd.get("lrmp_code", ""),
                "time": dur, "startTime": round(t_cur, 3), "ignored": bool(nd.get("ignored", False)),
                "waypoints": nd.get("waypoints", []),
            })
            t_cur += dur
    return items


class StudioJsonCodec:
    """Imports and exports compact v2 stage choreography packages (and imports legacy v1 JSON)."""

    def __init__(self, db: StudioDatabase) -> None:
        self.db = db
        self.scene_repo = SceneTaskRepository(db)
        self.traj_repo = TrajectoryRepository(db)
        self.action_repo = ActionRepository(db)
        self.map_repo = MapFragmentRepository(db)

    def _build_chain_node(
        self, blk: TimelineBlockEntity, traj_by_id: Dict[int, TrajectoryEntity],
        action_by_id: Dict[int, ActionEntity], used_traj_ids: set[int],
    ) -> Dict[str, Any]:
        if blk.block_type == "trajectory":
            traj = traj_by_id.get(blk.ref_id)
            if traj is not None and traj.id is not None:
                used_traj_ids.add(traj.id)
            node = {"node_type": "trajectory", "title": blk.title, "duration": round(float(blk.duration), 2), "waypoints": [_cp_to_dict(p) for p in traj.control_points] if traj else []}
        else:
            act = action_by_id.get(blk.ref_id)
            code = (act.lrmp_code if act else "") or str(blk.extra.get("lrmpCode") or blk.code_no or blk.title)
            node = {"node_type": "action", "title": blk.title, "lrmp_code": code.strip(), "duration": round(float(blk.duration), 2)}
        if blk.is_ignored:
            node["ignored"] = True
        return node

    def export_task_to_dict(self, t_start: Optional[float] = None, t_end: Optional[float] = None) -> Dict[str, Any]:
        """Serialize active scene, task, robots, and ordered chain nodes into compact v2 JSON."""
        scene = self.scene_repo.get_active_scene()
        task = self.scene_repo.get_active_task(scene.id or 1)
        tracks = sorted(self.scene_repo.list_tracks(task.id or 1), key=lambda t: (t.track_no, t.id or 0))
        trajs = self.traj_repo.list_trajectories()
        traj_by_id = {tr.id: tr for tr in trajs if tr.id is not None}
        action_by_id = {a.id: a for a in self.action_repo.list_actions() if a.id is not None}
        blocks = self.scene_repo.list_blocks(task.id or 1)

        is_slice = t_start is not None or t_end is not None
        if is_slice:
            lo, hi = float(t_start or 0.0), float(t_end if t_end is not None else 1e9)
            blocks = [b for b in blocks if b.end_time > lo and b.start_time < hi]

        used_traj_ids: set[int] = set()
        robots: List[Dict[str, Any]] = []
        for tr in tracks:
            tr_blks = sorted((b for b in blocks if b.track_id == tr.id), key=lambda b: (round(b.start_time, 4), b.id or 0))
            if is_slice and not tr_blks:
                continue
            r_dict: Dict[str, Any] = {
                "track_no": tr.track_no, "target_id": tr.target_id, "name": tr.name,
                "robot_id": tr.robot_id, "robot_ip": tr.robot_ip,
                "origin_pose": {"x": round(float(tr.init_x), 4), "y": round(float(tr.init_y), 4), "yaw": round(float(tr.init_yaw), 4)},
                "chain_nodes": [self._build_chain_node(b, traj_by_id, action_by_id, used_traj_ids) for b in tr_blks],
            }
            if tr.muted:
                r_dict["muted"] = True
            robots.append(r_dict)

        stage: Dict[str, Any] = {"width": scene.stage_width, "height": scene.stage_height, "safety_margin": scene.safety_margin}
        if scene.active_map_id:
            active_map = self.map_repo.get_map(scene.active_map_id)
            if active_map is not None and active_map.name:
                stage["map_name"] = active_map.name

        out: Dict[str, Any] = {"schema_version": 2, "name": task.name, "stage": stage, "robots": robots}
        if not is_slice:
            unassigned = [
                {"name": t.name, "duration": round(float(t.duration), 2), "waypoints": [_cp_to_dict(p) for p in t.control_points]}
                for t in trajs if t.id not in used_traj_ids
            ]
            if unassigned:
                out["unassigned_trajectories"] = unassigned
        return out

    def import_task_from_dict(self, data: Dict[str, Any], task_name_override: Optional[str] = None) -> int:
        """Import either compact v2 or legacy v1 stage JSON into SQLite as the active task."""
        if int(data.get("schema_version", 1)) >= 2 or "robots" in data:
            return self._import_v2_dict(data, task_name_override)
        return self._import_v1_dict(data, task_name_override)

    def _import_v2_dict(self, data: Dict[str, Any], task_name_override: Optional[str] = None) -> int:
        scene = self.scene_repo.get_active_scene()
        st = data.get("stage") or {}
        if st:
            scene.stage_width = float(st.get("width", scene.stage_width))
            scene.stage_height = float(st.get("height", scene.stage_height))
            scene.safety_margin = float(st.get("margin", st.get("safety_margin", scene.safety_margin)))
            if st.get("map_name"):
                matched = next((m for m in self.map_repo.list_maps() if m.name == st["map_name"]), None)
                if matched and matched.id is not None:
                    scene.active_map_id = matched.id
            self.scene_repo.update_scene(scene)

        from src.domain.scene_entities import TaskEntity
        task = self.scene_repo.create_task(TaskEntity(scene_id=scene.id or 1, name=task_name_override or str(data.get("name", "导入编排任务"))), set_active=True)
        default_gid = _default_group_id(self.traj_repo, scene.id or 1)
        traj_cache: Dict[Tuple[Any, ...], TrajectoryEntity] = {_traj_sig(t.name, t.control_points): t for t in self.traj_repo.list_trajectories()}
        fleet_ip_map = get_fleet_registry().get_ip_map()

        def _get_or_create_traj(title: str, dur: float, cps: List[ControlPoint2D], track_no: int) -> TrajectoryEntity:
            sig = _traj_sig(title, cps)
            if sig not in traj_cache:
                traj_cache[sig] = self.traj_repo.upsert_trajectory(TrajectoryEntity(
                    group_id=default_gid, no=self.traj_repo.next_trajectory_no(track_no),
                    name=title, duration=dur, control_points=cps,
                    end_turn=bool(cps), end_yaw=(cps[-1].yaw if cps else 0.0),
                ))
            return traj_cache[sig]

        for idx, r_raw in enumerate(data.get("robots", []), 1):
            rid = int(r_raw.get("track_no", idx))
            tid = str(r_raw.get("target_id") or "")
            origin = r_raw.get("origin_pose") or {}
            tr = self.scene_repo.upsert_track(TrackEntity(
                task_id=task.id or 1, track_no=rid, name=str(r_raw.get("name") or tid or f"机器人 {rid}"),
                target_id=tid, robot_id=str(r_raw.get("robot_id") or f"Robot_{rid}"),
                robot_ip=str(r_raw.get("robot_ip") or (fleet_ip_map.get(tid.strip().upper(), "") if tid else "")),
                init_x=float(origin.get("x", 0.0)), init_y=float(origin.get("y", 0.0)), init_yaw=float(origin.get("yaw", 0.0)),
                muted=bool(r_raw.get("muted", False)),
            ))
            cursor = 0.0
            for nd in r_raw.get("chain_nodes", []):
                ntype = str(nd.get("node_type") or "trajectory").lower()
                title = str(nd.get("title") or ("导航路线" if ntype == "trajectory" else "舞蹈动作"))
                dur = max(0.5, float(nd.get("duration", 5.0 if ntype == "trajectory" else 14.0)))
                if ntype == "trajectory":
                    cps = _parse_waypoints(nd.get("waypoints") or nd.get("controlPoints"))
                    traj = _get_or_create_traj(title, dur, cps, rid)
                    ref_id, code_no = traj.id or 0, str(traj.no)
                else:
                    code = str(nd.get("lrmp_code") or nd.get("lrmpCode") or title).strip()
                    act = _ensure_action_row(self.action_repo, code, title=title, duration=dur)
                    ref_id, code_no = (act.id or 0 if act else 0), (act.lrmp_code if act else code)
                self.scene_repo.upsert_block(TimelineBlockEntity(
                    task_id=task.id or 1, track_id=tr.id or 1, block_type=("trajectory" if ntype == "trajectory" else "action"),
                    ref_id=ref_id, code_no=code_no, title=title, start_time=round(cursor, 3), duration=dur, is_ignored=bool(nd.get("ignored", False)),
                ))
                cursor += dur

        for u_raw in data.get("unassigned_trajectories", []):
            if isinstance(u_raw, dict):
                _get_or_create_traj(str(u_raw.get("name", "备用轨迹")), max(0.5, float(u_raw.get("duration", 5.0))), _parse_waypoints(u_raw.get("waypoints")), 1)
        return task.id or 1

    def _import_v1_dict(self, data: Dict[str, Any], task_name_override: Optional[str] = None) -> int:
        scene = self.scene_repo.get_active_scene()
        st = data.get("stageConfig") or {}
        if st:
            scene.stage_width, scene.stage_height, scene.safety_margin = float(st.get("width", scene.stage_width)), float(st.get("height", scene.stage_height)), float(st.get("margin", scene.safety_margin))
            self.scene_repo.update_scene(scene)
        from src.domain.scene_entities import TaskEntity
        task = self.scene_repo.create_task(TaskEntity(scene_id=scene.id or 1, name=task_name_override or str(data.get("name", "导入编排任务"))), set_active=True)
        init_by_rid = {int(ip["robotId"]): ip for ip in data.get("initPoints", []) if "robotId" in ip}
        track_by_rid: Dict[int, TrackEntity] = {}
        fleet_ip_map = get_fleet_registry().get_ip_map()
        for tr_raw in data.get("tracks", []):
            rid, tid = int(tr_raw.get("robotId", len(track_by_rid) + 1)), str(tr_raw.get("targetId") or "")
            ip = init_by_rid.get(rid, {})
            track_by_rid[rid] = self.scene_repo.upsert_track(TrackEntity(
                task_id=task.id or 1, track_no=rid, name=str(tr_raw.get("alias") or tr_raw.get("sn") or f"机器人 {rid}"),
                target_id=tid, robot_id=str(tr_raw.get("sn") or f"Robot_{rid}"), robot_ip=str(tr_raw.get("robotIp") or (fleet_ip_map.get(tid.strip().upper(), "") if tid else "")),
                init_x=float(ip.get("x", 0.0)), init_y=float(ip.get("y", 0.0)), init_yaw=float(ip.get("yaw", 0.0)),
            ))
        default_gid = _default_group_id(self.traj_repo, scene.id or 1)
        group_map = {int(g.get("id", 0)): self.traj_repo.upsert_group(TrajectoryGroupEntity(scene_id=scene.id or 1, name=str(g.get("name", "导入分组")), robot_count=int(g.get("robotCount", 1)), bound_track_no=int(g["trackId"]) if g.get("trackId") else None)).id or 1 for g in data.get("trajectoryGroups", [])}
        traj_by_no = {}
        for t_raw in data.get("trajectories", []):
            no_val, pts_csv = int(t_raw.get("no", 100001)), str(t_raw.get("trajectoryPointData", ""))
            traj_by_no[no_val] = self.traj_repo.upsert_trajectory(TrajectoryEntity(
                group_id=group_map.get(int(t_raw.get("groupId", 0)), default_gid), no=no_val, name=str(t_raw.get("name", f"轨迹 {no_val}")),
                duration=float(t_raw.get("time", 5.0)), control_points=_parse_waypoints(t_raw.get("controlPoints"), pts_csv),
                interpolation_mode=str(t_raw.get("interpolationMode", "uniform")), hold_direction=bool(t_raw.get("holdDirection", False)), hold_yaw=float(t_raw.get("holdDirectionYaw", 0.0)),
                end_turn=bool(t_raw.get("endTurn", False)), end_yaw=float(t_raw.get("endTurnYaw", 0.0)), max_acc=float(t_raw.get("maxAcc", 1.5)), run_mode=int(t_raw.get("runMode", 504)), point_data_csv=pts_csv,
            ))
        for a_raw in data.get("actions", []):
            _merge_action_row(self.action_repo, a_raw)
        for item in (data.get("trackState", []) if isinstance(data.get("trackState"), list) else []):
            rid = int(item.get("robotId", 1))
            track = track_by_rid.setdefault(rid, self.scene_repo.upsert_track(TrackEntity(task_id=task.id or 1, track_no=rid)))
            btype, no_val = str(item.get("type", "trajectory")), item.get("no", "")
            if btype == "trajectory":
                traj = traj_by_no.get(int(no_val)) if str(no_val).isdigit() else None
                if traj is None and (item.get("waypoints") or item.get("controlPoints") or item.get("trajectoryPointData")):
                    csv_s = str(item.get("trajectoryPointData", ""))
                    traj = self.traj_repo.upsert_trajectory(TrajectoryEntity(group_id=default_gid, no=int(no_val) if str(no_val).isdigit() else self.traj_repo.next_trajectory_no(rid), name=str(item.get("name", "导入轨迹")), duration=float(item.get("time", 5.0)), control_points=_parse_waypoints(item.get("waypoints") or item.get("controlPoints"), csv_s), point_data_csv=csv_s))
                    traj_by_no[traj.no] = traj
                ref_id = traj.id or 0 if traj else 0
            else:
                act = _ensure_action_row(self.action_repo, str(item.get("lrmpCode") or no_val), str(item.get("name", "")), float(item.get("time", 10.0)))
                ref_id = act.id or 0 if act else 0
            self.scene_repo.upsert_block(TimelineBlockEntity(task_id=task.id or 1, track_id=track.id or 1, block_type=btype, ref_id=ref_id, code_no=str(no_val), title=str(item.get("name", "未命名块")), start_time=float(item.get("startTime", 0.0)), duration=float(item.get("time", 5.0)), is_ignored=bool(item.get("ignored", False))))
        return task.id or 1
