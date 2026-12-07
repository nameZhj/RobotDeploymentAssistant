# @file: src/ui/choreography/timeline_dag_ops.py
# @brief: Undoable timeline DAG operations (sync-wave grouping, cross-robot dependency picker dialog, cycle-safe layout).
# @exports: apply_dag_layout_safe, list_existing_sync_groups, next_sync_group_name, prune_orphan_sync_groups, set_blocks_sync_group, set_block_sync_peers, clear_blocks_sync_group, set_block_dependencies, open_sync_group_picker_dialog, open_dependency_picker_dialog, resolve_slot_dep_hint

from __future__ import annotations

import copy
from typing import Dict, List, Optional, Sequence, Set, Tuple
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget

from src.domain.show_dag import (
    compute_dag_layout,
    ensure_block_uids,
    get_block_depends_on,
    get_block_sync_group,
    get_block_uid,
    validate_show_dag,
)
from src.domain.timeline_entities import TimelineBlockEntity
from src.domain.track_entities import TrackEntity
from src.services.studio_state_service import StudioStateService
from src.ui.choreography.timeline_collision_clamp import (
    CHAIN_BLOCK_GAP_PX, compute_all_tracks_visual_rects, resolve_cross_track_dep_anchor,
)
from src.ui.design_system.tokens import C_ACCENT, C_BASE, C_CARD, C_TEXT_1, C_TEXT_2, LINE
from src.ui.design_system.u_dialog import UDialog


def apply_dag_layout_safe(blocks: Sequence[TimelineBlockEntity], tracks: Sequence[TrackEntity]) -> Tuple[bool, str]:
    """Ensure node UIDs and apply topological DAG start_time alignment without raising."""
    try:
        ensure_block_uids(blocks)
        compute_dag_layout(blocks, tracks)
        return True, ""
    except ValueError as ex:
        return False, str(ex)


def list_existing_sync_groups(blocks: Sequence[TimelineBlockEntity]) -> List[str]:
    """Return sorted distinct non-empty sync-wave group names present across blocks."""
    groups = {get_block_sync_group(b) for b in blocks if not b.is_ignored}
    return sorted(g for g in groups if g)


def next_sync_group_name(blocks: Sequence[TimelineBlockEntity]) -> str:
    """Suggest next unused sync-wave name S1, S2, S3, ..."""
    used = set(list_existing_sync_groups(blocks))
    idx = 1
    while f"S{idx}" in used:
        idx += 1
    return f"S{idx}"


def prune_orphan_sync_groups(blocks: Sequence[TimelineBlockEntity]) -> None:
    """Clear sync_group tags from groups that have fewer than 2 active members."""
    counts: Dict[str, int] = {}
    for blk in blocks:
        if not blk.is_ignored and (sg := get_block_sync_group(blk)):
            counts[sg] = counts.get(sg, 0) + 1
    for blk in blocks:
        if (sg := get_block_sync_group(blk)) and counts.get(sg, 0) < 2:
            if isinstance(blk.extra, dict):
                blk.extra.pop("sync_group", None)


def _prune_internal_sync_deps(blocks: Sequence[TimelineBlockEntity], gname: str) -> None:
    """Remove depends_on edges between members of the same sync_group so sync overrides prior waits."""
    same_uids = {get_block_uid(b) for b in blocks if not b.is_ignored and get_block_sync_group(b) == gname}
    same_uids.discard("")
    if not same_uids:
        return
    for blk in blocks:
        if not blk.is_ignored and get_block_sync_group(blk) == gname:
            deps = [d for d in get_block_depends_on(blk) if d not in same_uids]
            if deps:
                blk.extra["depends_on"] = deps
            elif isinstance(blk.extra, dict):
                blk.extra.pop("depends_on", None)


def _has_locked_track(state: StudioStateService, blocks: Sequence[TimelineBlockEntity], block_ids: Set[int], action_msg: str) -> bool:
    locked_tids = {t.id for t in state.tracks if t.id is not None and t.locked}
    if any(b.id in block_ids and b.track_id in locked_tids for b in blocks):
        state.notify(action_msg, "warn")
        return True
    return False


def _commit_dag_edit(state: StudioStateService, before: List[TimelineBlockEntity], after: List[TimelineBlockEntity], desc: str, notice: str, tone: str = "ok") -> bool:
    ok, err = validate_show_dag(after, state.tracks)
    if not ok:
        state.notify(err, "warn")
        return False
    compute_dag_layout(after, state.tracks)
    state.commit_track_layout_change(before, after, desc)
    state.notify(notice, tone)
    return True


def set_blocks_sync_group(state: StudioStateService, block_ids: Set[int], group_name: str) -> bool:
    """Assign matching blocks to sync_group with lock/duplicate checks, DAG validation, alignment, and Undo."""
    gname = str(group_name or "").strip().upper()
    if not gname or not block_ids:
        return False
    before = [copy.deepcopy(b) for b in state.blocks]
    after = [copy.deepcopy(b) for b in state.blocks]
    if _has_locked_track(state, after, block_ids, "轨道已锁定，无法修改同步组"):
        return False
    matched = [b for b in after if b.id is not None and b.id in block_ids and not b.is_ignored]
    if not matched:
        return False
    if len({b.track_id for b in matched}) < len(matched):
        state.notify("同一机器人轨道不能有两个节点同时同步齐发", "warn")
        return False
    ensure_block_uids(after)
    for blk in matched:
        blk.extra["sync_group"] = gname
    _prune_internal_sync_deps(after, gname)
    prune_orphan_sync_groups(after)
    return _commit_dag_edit(state, before, after, f"编入同步齐发组 {gname}", f"已将 {len(matched)} 个节点编入同步齐发组 [{gname}]")


def set_block_sync_peers(state: StudioStateService, anchor_block_id: int, peer_block_ids: Sequence[int]) -> bool:
    """Configure a single-block sync group together with selected peer nodes from other robot tracks."""
    peers = [int(pid) for pid in peer_block_ids if int(pid) != int(anchor_block_id)]
    if not peers:
        return clear_blocks_sync_group(state, {int(anchor_block_id)})
    chosen_ids: Set[int] = {int(anchor_block_id)} | set(peers)
    before = [copy.deepcopy(b) for b in state.blocks]
    after = [copy.deepcopy(b) for b in state.blocks]
    if _has_locked_track(state, after, chosen_ids, "轨道已锁定，无法修改同步组"):
        return False
    ensure_block_uids(after)
    anchor = next((b for b in after if b.id == anchor_block_id and not b.is_ignored), None)
    if anchor is None:
        return False
    matched = [b for b in after if b.id is not None and b.id in chosen_ids and not b.is_ignored]
    if len({b.track_id for b in matched}) < len(matched):
        state.notify("同一机器人轨道不能有两个节点同时同步齐发", "warn")
        return False
    old_sg = get_block_sync_group(anchor)
    gname = old_sg or next_sync_group_name(after)
    if old_sg:
        for blk in after:
            if get_block_sync_group(blk) == old_sg and blk.id not in chosen_ids:
                blk.extra.pop("sync_group", None)
    for blk in matched:
        blk.extra["sync_group"] = gname
    _prune_internal_sync_deps(after, gname)
    prune_orphan_sync_groups(after)
    return _commit_dag_edit(state, before, after, f"设置同步齐发组 {gname}", f"已将 {len(matched)} 个节点设为同步齐发 [{gname}]")


def clear_blocks_sync_group(state: StudioStateService, block_ids: Set[int]) -> bool:
    """Remove sync_group tag from selected blocks, prune orphans, and re-align timeline with Undo."""
    if not block_ids:
        return False
    before = [copy.deepcopy(b) for b in state.blocks]
    after = [copy.deepcopy(b) for b in state.blocks]
    if _has_locked_track(state, after, block_ids, "轨道已锁定，无法取消同步组"):
        return False
    ensure_block_uids(after)
    touched = sum(1 for b in after if b.id is not None and b.id in block_ids and b.extra.pop("sync_group", None))
    if not touched:
        return False
    prune_orphan_sync_groups(after)
    return _commit_dag_edit(state, before, after, "取消同步齐发组", f"已取消 {touched} 个节点的同步齐发组", tone="info")


def set_block_dependencies(state: StudioStateService, block_id: int, dep_uids: List[str]) -> bool:
    """Update cross-robot depends_on list for block_id with lock/conflict checks, DAG validation, and Undo."""
    before = [copy.deepcopy(b) for b in state.blocks]
    after = [copy.deepcopy(b) for b in state.blocks]
    if _has_locked_track(state, after, {block_id}, "轨道已锁定，无法修改前置等待"):
        return False
    ensure_block_uids(after)
    target = next((b for b in after if b.id == block_id), None)
    if target is None:
        return False
    clean = list(dict.fromkeys(str(u or "").strip() for u in dep_uids if str(u or "").strip()))
    cur_sg = get_block_sync_group(target)
    if cur_sg and clean:
        clean_set = set(clean)
        if any(get_block_uid(b) in clean_set and get_block_sync_group(b) == cur_sg for b in after if not b.is_ignored):
            target.extra.pop("sync_group", None)
            prune_orphan_sync_groups(after)
    if clean:
        target.extra["depends_on"] = clean
    else:
        target.extra.pop("depends_on", None)
    label = f"设置「{target.title}」前置等待 ({len(clean)} 项)" if clean else f"清除「{target.title}」前置等待"
    return _commit_dag_edit(state, before, after, label, label, tone="ok" if clean else "info")


def _open_other_tracks_picker_dialog(
    parent: QWidget, state: StudioStateService, blk: TimelineBlockEntity,
    title: str, hint_text: str, confirm_text: str, checked_pred, single_per_track: bool = False,
) -> Optional[List[TimelineBlockEntity]]:
    blks_copy = [copy.deepcopy(b) for b in state.blocks]
    ensure_block_uids(blks_copy)
    cur = next((b for b in blks_copy if b.id == blk.id), blk)
    dlg = UDialog(title, width=440, height=390, confirm_text=confirm_text, cancel_text="取消", parent=parent)
    hint = QLabel(hint_text, dlg.body_widget)
    hint.setWordWrap(True); hint.setStyleSheet(f"color: {C_TEXT_2}; font-size: 11px;")
    dlg.body_layout.addWidget(hint)
    scroll = QScrollArea(dlg.body_widget)
    scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setStyleSheet(f"QScrollArea {{ background: {C_BASE}; border: 1px solid {LINE}; border-radius: 6px; }}")
    host = QWidget(scroll); lay = QVBoxLayout(host); lay.setContentsMargins(10, 8, 10, 8); lay.setSpacing(6)
    entries: List[Tuple[TimelineBlockEntity, QCheckBox]] = []
    for tr in [t for t in state.tracks if t.id is not None and t.id != blk.track_id]:
        t_blks = sorted((b for b in blks_copy if b.track_id == tr.id and not b.is_ignored), key=lambda b: (round(b.start_time, 4), b.id or 0))
        if not t_blks:
            continue
        hdr = QLabel(f"{tr.name} [{tr.target_id}]", host)
        hdr.setStyleSheet(f"color: {tr.color_hex or C_ACCENT}; font-size: 11px; font-weight: 700; margin-top: 4px;")
        lay.addWidget(hdr)
        track_cbs: List[QCheckBox] = []
        for idx, cand in enumerate(t_blks, 1):
            sg = get_block_sync_group(cand)
            cb = QCheckBox(f"{idx}. {cand.title} ({cand.duration:.1f}s){f' [⚡{sg}]' if sg else ''}", host)
            cb.setFocusPolicy(Qt.FocusPolicy.NoFocus); cb.setChecked(bool(checked_pred(cur, cand)))
            cb.setStyleSheet(f"QCheckBox {{ color: {C_TEXT_1}; font-size: 11px; background: {C_CARD}; padding: 4px 6px; border-radius: 4px; }}")
            lay.addWidget(cb); track_cbs.append(cb); entries.append((cand, cb))
        if single_per_track and len(track_cbs) > 1:
            for cb in track_cbs:
                cb.toggled.connect(lambda on, src=cb, peers=list(track_cbs): [p.setChecked(False) for p in peers if on and p is not src and p.isChecked()])
    if not entries:
        empty = QLabel("其他机器人轨道暂无可选任务节点，请先向其他轨道添加动作或轨迹。", host)
        empty.setWordWrap(True); empty.setStyleSheet(f"color: {C_TEXT_2}; font-size: 11px;"); lay.addWidget(empty)
    lay.addStretch(1); scroll.setWidget(host); dlg.body_layout.addWidget(scroll, 1)
    for btn in (dlg.confirm_btn, dlg.cancel_btn):
        if btn is not None:
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    return [cand for cand, cb in entries if cb.isChecked()] if dlg.exec() else None


def open_sync_group_picker_dialog(parent: QWidget, state: StudioStateService, blk: TimelineBlockEntity) -> Optional[List[int]]:
    """Open per-track single-select dialog to pick peer robot steps that run simultaneously with blk."""
    cur_sg = get_block_sync_group(blk)
    picked = _open_other_tracks_picker_dialog(
        parent, state, blk, f"设置同步齐发 — {blk.title}",
        "勾选要与当前节点同时齐发执行的其他机器人步骤（每台机器人最多选 1 个节点，全部取消则退出同步）：",
        "应用同步", lambda _cur, cand: bool(cur_sg and get_block_sync_group(cand) == cur_sg), single_per_track=True,
    )
    return [b.id for b in picked if b.id is not None] if picked is not None else None


def open_dependency_picker_dialog(parent: QWidget, state: StudioStateService, blk: TimelineBlockEntity) -> Optional[List[str]]:
    """Open multi-select dialog listing all candidate steps on OTHER robot tracks."""
    existing = set(get_block_depends_on(blk))
    picked = _open_other_tracks_picker_dialog(
        parent, state, blk, f"设置跨机前置等待 — {blk.title}",
        "勾选必须先完成的前置机器人步骤（当前节点将在全部勾选项完成后才启动）：",
        "应用依赖", lambda _cur, cand: get_block_uid(cand) in existing, single_per_track=False,
    )
    return [get_block_uid(b) for b in picked] if picked is not None else None


def resolve_slot_dep_hint(
    state: StudioStateService, drag_left_x: float, track_id: int, ins_idx: int,
    base_blocks: Sequence[TimelineBlockEntity], x0: float, pps: float, scroll_x: int,
    moving_block: Optional[TimelineBlockEntity] = None,
) -> Tuple[Optional[float], Optional[float], str, str]:
    """Resolve cross-track dependency snap info: (insert_x, guide_x, label, uid)."""
    rects_by_tr = compute_all_tracks_visual_rects(base_blocks, state.tracks, x0, pps, scroll_x)
    tr_rects = [r for r in rects_by_tr.get(track_id, []) if r[0] is not moving_block and (moving_block is None or moving_block.id is None or r[0].id != moving_block.id)]
    own_prev = tr_rects[ins_idx - 1][2] if (0 < ins_idx <= len(tr_rects)) else float(x0 - scroll_x)
    anchor = resolve_cross_track_dep_anchor(
        drag_left_x, track_id, base_blocks, state.tracks, x0, pps, scroll_x,
        moving_block=moving_block, own_prev_right_x=own_prev,
    )
    if anchor is None:
        return None, None, "", ""
    cand_blk, cx1 = anchor
    snap_x = max(own_prev + CHAIN_BLOCK_GAP_PX, cx1 + CHAIN_BLOCK_GAP_PX)
    tr = next((t for t in state.tracks if t.id == cand_blk.track_id), None)
    tname = (tr.target_id or tr.name).strip().upper() if tr else "?"
    return snap_x, cx1 + CHAIN_BLOCK_GAP_PX, f"[{tname}] {cand_blk.title}", get_block_uid(cand_blk)
