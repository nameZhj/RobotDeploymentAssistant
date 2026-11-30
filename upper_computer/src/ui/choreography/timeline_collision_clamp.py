# @file: src/ui/choreography/timeline_collision_clamp.py
# @brief: Collision clamps, visual rect layout, hysteresis-free insert index, and non-overlapping chain packing helpers.
# @exports: CHAIN_BLOCK_GAP_PX, compute_chain_block_width, same_type_siblings, clamp_move_start, clamp_resize_duration, resolve_non_overlapping_slot, compute_track_visual_rects, compute_insert_index, pack_track_chain, reorder_track_blocks

from __future__ import annotations

import copy
from typing import Iterable, List, Optional, Sequence, Tuple

from src.domain.timeline_entities import TimelineBlockEntity

CHAIN_BLOCK_GAP_PX = 10.0


def compute_chain_block_width(title: str, duration: float, pps: float) -> float:
    """Compute legible task-chain node width guaranteeing Chinese/ASCII action names never clip."""
    est_text_w = sum(13.0 if ord(ch) > 127 else 7.5 for ch in (title or "")) + 20.0
    return max(56.0, est_text_w, duration * pps - CHAIN_BLOCK_GAP_PX)


def compute_track_visual_rects(
    blocks: Sequence[TimelineBlockEntity], x0: float, pps: float, scroll_x: int,
) -> List[Tuple[TimelineBlockEntity, float, float]]:
    """Return ordered (block, left_px, right_px) tuples matching exact painter chain geometry."""
    ordered = sorted(blocks, key=lambda b: (round(b.start_time, 4), b.id or 0))
    rects: List[Tuple[TimelineBlockEntity, float, float]] = []
    prev_right: Optional[float] = None
    for blk in ordered:
        bx0 = x0 + blk.start_time * pps - scroll_x
        bw = compute_chain_block_width(blk.title, blk.duration, pps)
        if prev_right is not None and bx0 < prev_right + CHAIN_BLOCK_GAP_PX:
            bx0 = prev_right + CHAIN_BLOCK_GAP_PX
        bx1 = bx0 + bw
        rects.append((blk, bx0, bx1))
        prev_right = bx1
    return rects


def compute_insert_index(
    rects: Sequence[Tuple[TimelineBlockEntity, float, float]],
    cursor_x: float,
    moving_block: Optional[TimelineBlockEntity] = None,
) -> int:
    """Resolve hysteresis-free insertion slot index in [0..N] using visual midpoints."""
    cur_idx = next(
        (i for i, (b, _, _) in enumerate(rects)
         if moving_block is not None and (b is moving_block or (moving_block.id is not None and b.id == moving_block.id))),
        None,
    )
    if cur_idx is None:
        return sum(1 for _, x0, x1 in rects if (x0 + x1) * 0.5 < cursor_x)
    left_crossed = sum(1 for _, x0, x1 in rects[:cur_idx] if cursor_x < (x0 + x1) * 0.5)
    right_crossed = sum(1 for _, x0, x1 in rects[cur_idx + 1:] if cursor_x > (x0 + x1) * 0.5)
    return max(0, min(len(rects) - 1, cur_idx - left_crossed + right_crossed))


def pack_track_chain(ordered_blocks: Sequence[TimelineBlockEntity]) -> List[TimelineBlockEntity]:
    """Pack a track's ordered blocks tightly from t=0.0 with zero overlap and zero gaps."""
    cursor = 0.0
    out: List[TimelineBlockEntity] = []
    for blk in ordered_blocks:
        blk.start_time = round(cursor, 2)
        blk.duration = max(0.5, round(float(blk.duration), 2))
        cursor += blk.duration
        out.append(blk)
    return out


def reorder_track_blocks(
    track_blocks: Sequence[TimelineBlockEntity],
    moving_block: TimelineBlockEntity,
    target_idx: int,
    new_track_id: Optional[int] = None,
) -> List[TimelineBlockEntity]:
    """Move or insert moving_block into target_idx on track_blocks and re-pack cleanly."""
    others = [
        copy.deepcopy(b) for b in sorted(track_blocks, key=lambda x: (round(x.start_time, 4), x.id or 0))
        if not (b is moving_block or (moving_block.id is not None and b.id == moving_block.id))
    ]
    moved = copy.deepcopy(moving_block)
    if new_track_id is not None:
        moved.track_id = new_track_id
    clamped_idx = max(0, min(len(others), int(target_idx)))
    others.insert(clamped_idx, moved)
    return pack_track_chain(others)


def same_type_siblings(
    blocks: Iterable[TimelineBlockEntity], track_id: int, block_type: str, exclude_id: Optional[int] = None,
) -> List[TimelineBlockEntity]:
    """Return active sibling blocks of the same block_type on track_id sorted by start_time."""
    sibs = [
        b for b in blocks
        if b.track_id == track_id and b.block_type == block_type and not b.is_ignored
        and (exclude_id is None or b.id != exclude_id)
    ]
    sibs.sort(key=lambda b: (b.start_time, b.end_time))
    return sibs


def _is_free(start: float, dur: float, siblings: List[TimelineBlockEntity], tol: float = 1e-4) -> bool:
    end = start + dur
    return not any(start < s.end_time - tol and s.start_time < end - tol for s in siblings)


def clamp_move_start(target_start: float, duration: float, origin_start: float, siblings: List[TimelineBlockEntity]) -> float:
    """Resolve non-overlapping start time when dragging a block horizontally."""
    t, dur = max(0.0, float(target_start)), max(0.5, float(duration))
    if _is_free(t, dur, siblings):
        return round(t, 2)
    moving_right = t >= origin_start
    blocking = [s for s in siblings if t < s.end_time - 1e-4 and s.start_time < t + dur - 1e-4]
    if blocking:
        s = blocking[0] if moving_right else blocking[-1]
        wall = round(s.start_time - dur, 2) if moving_right else round(s.end_time, 2)
        if wall >= 0.0 and _is_free(wall, dur, siblings):
            return max(0.0, wall)
    cands = [e for s in siblings for e in (round(s.start_time - dur, 2), round(s.end_time, 2)) if e >= 0.0 and _is_free(e, dur, siblings)]
    return round(origin_start, 2) if not cands else max(0.0, min(cands, key=lambda c: abs(c - t)))


def clamp_resize_duration(start_time: float, target_duration: float, siblings: List[TimelineBlockEntity], min_dur: float = 0.5) -> float:
    """Clamp resized block duration so its right edge stops cleanly at the next sibling block."""
    dur = max(min_dur, float(target_duration))
    later = [s.start_time for s in siblings if s.start_time >= start_time - 1e-4]
    return round(min(dur, max(min_dur, min(later) - start_time)) if later else dur, 2)


def resolve_non_overlapping_slot(target_start: float, duration: float, siblings: List[TimelineBlockEntity]) -> float:
    """Place a dropped/inserted block at target_start or slide to nearest collision-free interval."""
    t, dur = max(0.0, float(target_start)), max(0.5, float(duration))
    if _is_free(t, dur, siblings):
        return round(t, 2)
    cands = [e for s in siblings for e in (s.end_time, s.start_time - dur) if e >= 0.0 and _is_free(e, dur, siblings)]
    if not cands:
        return round(max((s.end_time for s in siblings), default=0.0), 2)
    fwd = [c for c in cands if c >= t - 1e-4]
    return round(max(0.0, min(fwd or cands, key=lambda c: abs(c - t))), 2)
