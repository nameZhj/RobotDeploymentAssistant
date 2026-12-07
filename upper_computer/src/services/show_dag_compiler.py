# @file: src/services/show_dag_compiler.py
# @brief: Compiles multi-robot timeline blocks, sync waves, and cross-robot dependencies into barrier-gated lower-computer chains.
# @exports: BarrierGateSpec, CompiledRobotChain, CompiledMultiRobotShow, compile_multi_robot_show

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Set

from src.domain.show_dag import (
    ensure_block_uids,
    get_block_depends_on,
    get_block_sync_group,
    get_block_uid,
    validate_show_dag,
)
from src.services.task_chain_normalizer import compile_track_chain_payload, ordered_track_chain

if TYPE_CHECKING:
    from src.services.studio_state_service import StudioStateService


@dataclass
class BarrierGateSpec:
    """Coordinator barrier specification controlling a sync wave or cross-robot dependency handoff."""

    barrier_id: str
    mode: str  # "sync_wave" | "handoff"
    participants: Set[str] = field(default_factory=set)
    required_completed_nodes: Set[str] = field(default_factory=set)
    sync_group: str = ""


@dataclass
class CompiledRobotChain:
    target_id: str
    track_id: int
    robot_ip: str
    robot_port: int
    payload: Dict[str, Any]
    node_uids: List[str] = field(default_factory=list)


@dataclass
class CompiledMultiRobotShow:
    plan_id: str
    run_id: str
    chains: Dict[str, CompiledRobotChain] = field(default_factory=dict)
    gates: Dict[str, BarrierGateSpec] = field(default_factory=dict)
    node_owner: Dict[str, str] = field(default_factory=dict)


def compile_multi_robot_show(
    svc: StudioStateService,
    target_tracks: List[Any],
    resolve_ep_fn: Any,
    plan_id: str = "8001",
    run_id: str = "9001",
) -> CompiledMultiRobotShow:
    """Validate show DAG and compile per-robot lower-computer payloads plus global barrier gates."""
    ensure_block_uids(svc.blocks)
    ok_dag, err_dag = validate_show_dag(svc.blocks, target_tracks)
    if not ok_dag:
        raise ValueError(err_dag)

    actions_by_id = {a.id: a for a in svc.action_repo.list_actions() if a.id is not None}
    show = CompiledMultiRobotShow(plan_id=plan_id, run_id=run_id)
    active_uid_to_tid: Dict[str, str] = {}

    for tr in target_tracks:
        tid = tr.target_id.strip().upper()
        for blk in ordered_track_chain(svc.blocks, tr.id or 0):
            active_uid_to_tid[get_block_uid(blk)] = tid

    for tr in target_tracks:
        tid = tr.target_id.strip().upper()
        blocks = ordered_track_chain(svc.blocks, tr.id or 0)
        if not blocks:
            continue
        ip, port = resolve_ep_fn(svc, tr)
        payload = compile_track_chain_payload(
            tr, svc.blocks, svc.trajectories, svc.sampled_trajs, actions_by_id,
            scene_id=svc.scene.id or 1, plan_id=plan_id,
            stage_to_ros=lambda x, y, yaw, lz=None, t_id=tr.target_id: svc.stage_pose_to_ros(x, y, yaw, target_id=t_id, leveled_z=lz),
        )
        chain_nodes = list(payload.get("chain_nodes") or [])
        node_uids: List[str] = []
        for idx, blk in enumerate(blocks):
            uid = get_block_uid(blk)
            node_uids.append(uid)
            show.node_owner[uid] = tid
            if idx >= len(chain_nodes):
                continue
            cnode = chain_nodes[idx]
            cnode["node_id"] = uid
            sg = get_block_sync_group(blk)
            deps = {d for d in get_block_depends_on(blk) if d in active_uid_to_tid and active_uid_to_tid[d] != tid}
            if sg:
                bid = f"sync:{sg}"
                cnode["barrier_id"] = bid
                gate = show.gates.get(bid)
                if gate is None:
                    gate = BarrierGateSpec(barrier_id=bid, mode="sync_wave", sync_group=sg)
                    show.gates[bid] = gate
                gate.participants.add(tid)
                gate.required_completed_nodes.update(deps)
            elif deps:
                bid = f"dep:{uid}"
                cnode["barrier_id"] = bid
                show.gates[bid] = BarrierGateSpec(
                    barrier_id=bid, mode="handoff", participants={tid}, required_completed_nodes=deps,
                )

        payload["chain_nodes"] = chain_nodes
        show.chains[tid] = CompiledRobotChain(
            target_id=tid, track_id=tr.id or 0, robot_ip=ip, robot_port=port, payload=payload, node_uids=node_uids,
        )
    if not show.chains:
        raise ValueError("所选机器人任务链均为空，请先拖入轨迹或动作节点")

    for bid in list(show.gates.keys()):
        gate = show.gates[bid]
        if gate.mode == "sync_wave" and len(gate.participants) <= 1:
            if not gate.required_completed_nodes:
                show.gates.pop(bid, None)
                for tid in gate.participants:
                    if (chain := show.chains.get(tid)) is not None:
                        for cnode in chain.payload.get("chain_nodes") or []:
                            if cnode.get("barrier_id") == bid:
                                cnode.pop("barrier_id", None)
            else:
                gate.mode = "handoff"
    return show
