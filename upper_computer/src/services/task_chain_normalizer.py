# @file: src/services/task_chain_normalizer.py
# @brief: Pure task-chain sequence ordering, formatting ("A - B - C"), and lower-computer payload compiler.
# @exports: ordered_track_chain, sequence_track_chain, format_track_chain_summary, active_chain_node_label, compile_track_chain_payload

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import numpy as np

from src.domain.action_entities import ActionEntity
from src.domain.timeline_entities import TimelineBlockEntity
from src.domain.track_entities import TrackEntity
from src.domain.trajectory_entities import TrajectoryEntity


def ordered_track_chain(blocks: Sequence[TimelineBlockEntity], track_id: int) -> List[TimelineBlockEntity]:
    """Return ordered task-chain nodes for a single robot track."""
    items = [b for b in blocks if b.track_id == track_id and not b.is_ignored]
    items.sort(key=lambda b: (round(b.start_time, 4), b.id or 0))
    return items


def sequence_track_chain(blocks: Sequence[TimelineBlockEntity], track_id: int) -> List[TimelineBlockEntity]:
    """Pack active nodes sequentially end-to-end with zero overlaps to form a continuous task chain."""
    ordered = ordered_track_chain(blocks, track_id)
    cursor = 0.0
    for blk in ordered:
        blk.start_time = round(cursor, 2)
        blk.duration = max(0.5, float(blk.duration))
        cursor += blk.duration
    return ordered


def format_track_chain_summary(blocks: Sequence[TimelineBlockEntity], track_id: Optional[int] = None) -> str:
    """Format chain strictly as pure action/nav titles: '导航到点1 - 太极 - 街舞 - 导航到点2'."""
    if track_id is not None:
        nodes = ordered_track_chain(blocks, track_id)
    else:
        nodes = sorted((b for b in blocks if not b.is_ignored), key=lambda b: (b.track_id, b.start_time, b.id or 0))
    return " - ".join(n.title for n in nodes if n.title) if nodes else "空任务链"


def active_chain_node_label(blocks: Sequence[TimelineBlockEntity], cursor: float, is_playing: bool = False) -> str:
    """Return currently active task-chain action name at preview cursor without showing seconds or step index."""
    ordered = [b for b in blocks if not b.is_ignored]
    if not ordered:
        return "空任务链"
    if cursor <= 1e-6 and not is_playing:
        return "原点待命"
    active = [b for b in ordered if b.start_time <= cursor <= b.end_time]
    if active:
        names = []
        for b in active:
            if b.title and b.title not in names:
                names.append(b.title)
        return " | ".join(names[:3])
    return "任务链完成"


def compile_track_chain_payload(
    track: TrackEntity,
    blocks: Sequence[TimelineBlockEntity],
    trajectories: Dict[int, TrajectoryEntity],
    sampled_trajs: Dict[int, np.ndarray],
    actions_by_id: Dict[int, ActionEntity],
    scene_id: int = 1,
    plan_id: str = "8001",
    stage_to_ros: Optional[Callable[..., Tuple[float, float, float]]] = None,
) -> Dict[str, Any]:
    """Compile a robot track's sequential blocks into an arrival-triggered lower-computer task chain JSON."""
    def _to_ros(x: float, y: float, yaw: float, lz: Optional[float] = None) -> Tuple[float, float, float]:
        if stage_to_ros is None:
            return (float(x), float(y), float(yaw))
        try:
            return stage_to_ros(x, y, yaw, lz)
        except TypeError:
            return stage_to_ros(x, y, yaw)

    nodes = ordered_track_chain(blocks, track.id or 0)
    chain_nodes: List[Dict[str, Any]] = []
    cur_pose = (float(track.init_x), float(track.init_y), float(track.init_yaw))

    for blk in nodes:
        if blk.block_type == "trajectory":
            traj = trajectories.get(blk.ref_id)
            arr = sampled_trajs.get(blk.ref_id)
            waypoints: List[Dict[str, float]] = []
            if traj and traj.control_points:
                pts = traj.control_points[1:] if len(traj.control_points) >= 2 else traj.control_points
                last_i = len(pts) - 1
                for i, p in enumerate(pts):
                    pyaw = float(traj.end_yaw if (i == last_i and traj.end_turn) else p.yaw)
                    wx, wy, wyaw = _to_ros(float(p.x), float(p.y), pyaw, p.leveled_z)
                    waypoints.append({"x": round(wx, 4), "y": round(wy, 4), "yaw": round(wyaw, 4)})
                    cur_pose = (float(p.x), float(p.y), pyaw)
            elif arr is not None and len(arr) > 0:
                tx, ty, tyaw = float(arr[-1, 1]), float(arr[-1, 2]), float(arr[-1, 3])
                wx, wy, wyaw = _to_ros(tx, ty, tyaw, None)
                waypoints.append({"x": round(wx, 4), "y": round(wy, 4), "yaw": round(wyaw, 4)})
                cur_pose = (tx, ty, tyaw)
            else:
                wx, wy, wyaw = _to_ros(*cur_pose, None)
                waypoints.append({"x": round(wx, 4), "y": round(wy, 4), "yaw": round(wyaw, 4)})
            chain_nodes.append({"node_type": "trajectory", "title": blk.title, "waypoints": waypoints})
        else:
            act = actions_by_id.get(blk.ref_id)
            lrmp_code = (act.lrmp_code if act else "") or str(blk.extra.get("lrmpCode") or blk.code_no or blk.title)
            chain_nodes.append({
                "node_type": "action",
                "title": blk.title,
                "lrmp_code": lrmp_code.strip().upper(),
                "duration": round(float(blk.duration), 2),
            })

    ox, oy, oyaw = _to_ros(float(track.init_x), float(track.init_y), float(track.init_yaw), None)
    return {
        "plan_id": plan_id,
        "target_id": track.target_id,
        "origin_pose": {
            "x": round(ox, 4),
            "y": round(oy, 4),
            "yaw": round(oyaw, 4),
        },
        "chain_nodes": chain_nodes,
    }
