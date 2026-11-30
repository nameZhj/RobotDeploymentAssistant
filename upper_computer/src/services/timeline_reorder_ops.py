# @file: src/services/timeline_reorder_ops.py
# @brief: Atomic batch Undo/Redo transaction helper for non-overlapping timeline chain reordering, insertion, and deletion.
# @exports: commit_track_layout_change_op

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Dict, List, Sequence, Set

from src.core.event_bus import StudioEvent
from src.core.undo_stack import CallableUndoCommand
from src.domain.timeline_entities import TimelineBlockEntity

if TYPE_CHECKING:
    from src.services.studio_state_service import StudioStateService


def commit_track_layout_change_op(
    svc: StudioStateService,
    before_blocks: Sequence[TimelineBlockEntity],
    after_blocks: Sequence[TimelineBlockEntity],
    description: str,
) -> List[TimelineBlockEntity]:
    """Atomically persist multi-block timeline layout changes with a single reversible Undo/Redo entry."""
    snap_before = [copy.deepcopy(b) for b in before_blocks]
    snap_after = [copy.deepcopy(b) for b in after_blocks]
    cur_live_ids: Set[int] = {b.id for b in snap_before if b.id is not None}
    holder: Dict[str, List[TimelineBlockEntity]] = {"saved": []}

    def _apply(target_snap: List[TimelineBlockEntity]) -> None:
        keep_ids = {b.id for b in target_snap if b.id is not None and b.id in cur_live_ids}
        for stale_id in list(cur_live_ids - keep_ids):
            svc.scene_repo.delete_block(stale_id)
        cur_live_ids.intersection_update(keep_ids)

        saved_rows: List[TimelineBlockEntity] = []
        for blk in target_snap:
            ent = copy.deepcopy(blk)
            if ent.id is not None and ent.id not in cur_live_ids:
                ent.id = None
            saved = svc.scene_repo.upsert_block(ent)
            saved_rows.append(saved)
            if saved.id is not None:
                cur_live_ids.add(saved.id)
        holder["saved"] = saved_rows
        svc.reload_all()
        svc.bus.publish(StudioEvent.TIMELINE_UPDATED, saved_rows[0].id if saved_rows else None)

    svc.undo_stack.push(
        CallableUndoCommand(description, lambda: _apply(snap_after), lambda: _apply(snap_before)),
        execute_redo=True,
    )
    return holder["saved"]
