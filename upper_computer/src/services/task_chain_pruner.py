# @file: src/services/task_chain_pruner.py
# @brief: Dynamic task-chain invalid action pruning with sequential compaction, receipt logging, and one-click undo snapshot restore.
# @exports: normalize_block_action_id, prune_invalid_chain_actions, restore_prune_snapshot

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional

from src.network.fleet_selection_store import get_fleet_selection_store
from src.protocol.receipt_bus import get_receipt_bus

if TYPE_CHECKING:
    from src.domain.action_entities import ActionEntity
    from src.domain.timeline_entities import TimelineBlockEntity
    from src.services.studio_state_service import StudioStateService


def normalize_block_action_id(
    blk: TimelineBlockEntity,
    actions_by_id: Dict[int, ActionEntity],
) -> str:
    """Resolve normalized action_id/alias from a timeline action block."""
    raw = str(getattr(blk, "code_no", "") or "").strip()
    if not raw and actions_by_id:
        act = actions_by_id.get(getattr(blk, "ref_id", 0))
        if act is not None:
            raw = str(getattr(act, "lrmp_code", "") or getattr(act, "name", "") or "").strip()
    if not raw:
        raw = str(getattr(blk, "title", "") or "").strip()
    if raw.upper().startswith("DANCE,"):
        raw = raw.split(",", 1)[1].strip()
    return raw


def _pack_affected_tracks(
    blocks: List[TimelineBlockEntity],
    affected_track_ids: set[int],
) -> List[TimelineBlockEntity]:
    out: List[TimelineBlockEntity] = [copy.deepcopy(b) for b in blocks if b.track_id not in affected_track_ids]
    for tid in sorted(affected_track_ids):
        rem = sorted(
            (copy.deepcopy(b) for b in blocks if b.track_id == tid),
            key=lambda b: (round(b.start_time, 4), b.id or 0),
        )
        cursor = 0.0
        for blk in rem:
            blk.start_time = round(cursor, 4)
            cursor += max(0.2, float(blk.duration))
            out.append(blk)
    return out


def prune_invalid_chain_actions(
    state: StudioStateService,
    valid_action_ids: Iterable[str],
    trigger_reason: str = "",
    before_selected_ids: Optional[Iterable[str]] = None,
    selected_ids: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Prune action blocks absent from valid_action_ids without modifying trajectory/other blocks."""
    valid_set = {str(x).strip().lower() for x in valid_action_ids if str(x).strip()}
    before_blocks = [copy.deepcopy(b) for b in state.blocks]
    sel_scope = {str(x).strip().upper() for x in selected_ids if str(x).strip()} if selected_ids is not None else None
    track_tid = {tr.id: str(tr.target_id or "").strip().upper() for tr in state.tracks if tr.id is not None}
    if before_selected_ids is not None:
        resolved_before_sel = [str(x).strip().upper() for x in before_selected_ids if str(x).strip()]
    else:
        resolved_before_sel = list(get_fleet_selection_store().snapshot().get("prev_selected_ids") or get_fleet_selection_store().get_selected_ids())
    actions_by_id = {a.id: a for a in state.action_repo.list_actions() if a.id is not None}

    removed: List[TimelineBlockEntity] = []
    surviving: List[TimelineBlockEntity] = []
    affected_tracks: set[int] = set()
    for blk in before_blocks:
        if blk.block_type != "action" or (sel_scope is not None and track_tid.get(blk.track_id) not in sel_scope):
            surviving.append(blk)
            continue
        aid = normalize_block_action_id(blk, actions_by_id)
        if aid.lower() not in valid_set:
            removed.append(blk)
            affected_tracks.add(blk.track_id)
        else:
            surviving.append(blk)

    if not removed:
        return {
            "pruned_count": 0,
            "pruned_titles": [],
            "trigger_reason": trigger_reason,
            "undo_snapshot": None,
        }

    after_blocks = _pack_affected_tracks(surviving, affected_tracks)
    titles = [str(b.title or normalize_block_action_id(b, actions_by_id)) for b in removed]
    state.commit_track_layout_change(before_blocks, after_blocks, "公有动作库收缩自动清理失效动作")
    get_receipt_bus().emit(
        robot_id="FLEET",
        category="CHOREO",
        level="WARN",
        code="PRUNE_CHAIN",
        message=f"自动移除 {len(removed)} 个不兼容动作节点: {', '.join(titles)} ({trigger_reason or 'common_pool'})",
    )
    return {
        "pruned_count": len(removed),
        "pruned_titles": titles,
        "trigger_reason": trigger_reason,
        "undo_snapshot": {
            "before_blocks": before_blocks,
            "before_selected_ids": resolved_before_sel,
        },
    }


def restore_prune_snapshot(state: StudioStateService, snapshot: Dict[str, Any]) -> bool:
    """Restore both fleet selection and pre-prune timeline blocks from an undo snapshot."""
    if not isinstance(snapshot, dict):
        return False
    prev_sel = list(snapshot.get("before_selected_ids") or [])
    if prev_sel:
        get_fleet_selection_store().set_selected_ids(prev_sel)
    prev_blocks = [copy.deepcopy(b) for b in (snapshot.get("before_blocks") or [])]
    cur_blocks = [copy.deepcopy(b) for b in state.blocks]
    state.commit_track_layout_change(cur_blocks, prev_blocks, "撤销公有动作库裁剪")
    return True
