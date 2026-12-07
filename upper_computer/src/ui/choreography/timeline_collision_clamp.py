# @file: src/ui/choreography/timeline_collision_clamp.py
# @brief: Collision clamps, visual rect layout, hysteresis-free insert index, and non-overlapping chain packing helpers.
# @exports: CHAIN_BLOCK_GAP_PX, compute_chain_block_width, same_type_siblings, clamp_move_start, clamp_resize_duration, resolve_non_overlapping_slot, compute_track_visual_rects, compute_all_tracks_visual_rects, resolve_cross_track_dep_anchor, compute_insert_index, pack_track_chain, reorder_track_blocks, repack_all_with_dag

from __future__ import annotations

import copy
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from src.domain.show_dag import (
    compute_dag_layout, ensure_block_uids, get_block_depends_on, get_block_sync_group, get_block_uid, validate_show_dag,
)
from src.domain.timeline_entities import TimelineBlockEntity

CHAIN_BLOCK_GAP_PX = 10.0


def compute_chain_block_width(title: str, duration: float, pps: float, badge_extra_px: float = 0.0) -> float:
    """Compute legible task-chain node width guaranteeing Chinese/ASCII names and DAG badges never clip."""
    est_text_w = sum(13.0 if ord(ch) > 127 else 7.5 for ch in (title or "")) + 20.0 + float(badge_extra_px)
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
        badge_px = (38.0 if get_block_sync_group(blk) else 0.0) + (38.0 if get_block_depends_on(blk) else 0.0)
        bw = compute_chain_block_width(blk.title, blk.duration, pps, badge_extra_px=badge_px)
        if prev_right is not None and bx0 < prev_right + CHAIN_BLOCK_GAP_PX:
            bx0 = prev_right + CHAIN_BLOCK_GAP_PX
        bx1 = bx0 + bw
        rects.append((blk, bx0, bx1))
        prev_right = bx1
    return rects


def compute_all_tracks_visual_rects(
    blocks: Sequence[TimelineBlockEntity], tracks: Sequence[Any], x0: float, pps: float, scroll_x: int,
) -> Dict[int, List[Tuple[TimelineBlockEntity, float, float]]]:
    """Compute cross-track visual (left_px, right_px) honoring intra-track order, depends_on, and sync_group."""
    track_ids = [tr.id for tr in tracks if tr.id is not None]
    by_track: Dict[int, List[TimelineBlockEntity]] = {tid: [] for tid in track_ids}
    for blk in blocks:
        if blk.track_id in by_track:
            by_track[blk.track_id].append(blk)
    key_of = lambda b: get_block_uid(b) or f"__tmp_{id(b)}"
    prev_key: Dict[str, str] = {}
    all_blks: List[TimelineBlockEntity] = []
    for tid, lst in by_track.items():
        lst.sort(key=lambda b: (round(b.start_time, 4), b.id or 0))
        for i, b in enumerate(lst):
            all_blks.append(b)
            if i > 0:
                prev_key[key_of(b)] = key_of(lst[i - 1])
    uid_set = {get_block_uid(b) for b in all_blks if get_block_uid(b)}
    left_of: Dict[str, float] = {}
    right_of: Dict[str, float] = {}
    for _pass in range(max(2, len(all_blks) + 1)):
        changed = False
        sync_max: Dict[str, float] = {}
        for b in all_blks:
            k = key_of(b)
            bx0 = x0 + b.start_time * pps - scroll_x
            if (pk := prev_key.get(k)) in right_of:
                bx0 = max(bx0, right_of[pk] + CHAIN_BLOCK_GAP_PX)
            for du in get_block_depends_on(b):
                if du in uid_set and du in right_of:
                    bx0 = max(bx0, right_of[du] + CHAIN_BLOCK_GAP_PX)
            sg = get_block_sync_group(b)
            if sg and not b.is_ignored:
                sync_max[sg] = max(sync_max.get(sg, float("-inf")), bx0)
            badge_px = (38.0 if sg else 0.0) + (38.0 if get_block_depends_on(b) else 0.0)
            bw = compute_chain_block_width(b.title, b.duration, pps, badge_extra_px=badge_px)
            if abs(left_of.get(k, -1e9) - bx0) > 0.05 or abs(right_of.get(k, -1e9) - (bx0 + bw)) > 0.05:
                left_of[k], right_of[k], changed = bx0, bx0 + bw, True
        for b in all_blks:
            sg = get_block_sync_group(b)
            if sg and not b.is_ignored and sg in sync_max and sync_max[sg] > left_of[key_of(b)] + 0.05:
                k, bx0 = key_of(b), sync_max[sg]
                bw = right_of[k] - left_of[k]
                left_of[k], right_of[k], changed = bx0, bx0 + bw, True
        if not changed:
            break
    return {tid: [(b, left_of[key_of(b)], right_of[key_of(b)]) for b in lst] for tid, lst in by_track.items()}


def resolve_cross_track_dep_anchor(
    drag_left_x: float, target_track_id: int, all_blocks: Sequence[TimelineBlockEntity], tracks: Sequence[Any],
    x0: float, pps: float, scroll_x: int, moving_block: Optional[TimelineBlockEntity] = None,
    own_prev_right_x: Optional[float] = None,
) -> Optional[Tuple[TimelineBlockEntity, float]]:
    """Find best upstream block (and its visual right_px) on another track when dragging right of it."""
    rects_by_track = compute_all_tracks_visual_rects(all_blocks, tracks, x0, pps, scroll_x)
    prev_edge = float(own_prev_right_x) if own_prev_right_x is not None else float(x0 - scroll_x)
    if drag_left_x <= prev_edge + 14.0:
        return None
    ensure_block_uids(all_blocks)
    cands: List[Tuple[float, TimelineBlockEntity]] = []
    for tid, rects in rects_by_track.items():
        if tid == target_track_id:
            continue
        for cand_blk, _cx0, cx1 in rects:
            if cand_blk.is_ignored or cand_blk is moving_block:
                continue
            if moving_block is not None and moving_block.id is not None and cand_blk.id == moving_block.id:
                continue
            if cx1 > prev_edge + 6.0 and cx1 <= drag_left_x + 28.0:
                cands.append((cx1, cand_blk))
    cands.sort(key=lambda item: item[0], reverse=True)
    for cx1, cand_blk in cands:
        if moving_block is None:
            return (cand_blk, cx1)
        sim = [copy.deepcopy(b) for b in all_blocks]
        target_sim = next((b for b in sim if (moving_block.id is not None and b.id == moving_block.id) or get_block_uid(b) == get_block_uid(moving_block)), None)
        if target_sim is not None:
            target_sim.extra["depends_on"] = [get_block_uid(cand_blk)]
        if validate_show_dag(sim, tracks)[0]:
            return (cand_blk, cx1)
    return None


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


def repack_all_with_dag(
    blocks: Sequence[TimelineBlockEntity], tracks: Sequence[Any],
) -> List[TimelineBlockEntity]:
    """Recompute start_times across all tracks honoring sync_groups & depends_on; fallback cleanly if cyclic."""
    all_blks = list(blocks)
    ensure_block_uids(all_blks)
    try:
        compute_dag_layout(all_blks, tracks)
        return all_blks
    except ValueError:
        by_track: dict[int, List[TimelineBlockEntity]] = {}
        for b in all_blks:
            by_track.setdefault(b.track_id, []).append(b)
        for t_blks in by_track.values():
            t_blks.sort(key=lambda x: (round(x.start_time, 4), x.id or 0))
            pack_track_chain(t_blks)
        return all_blks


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
