# @file: src/ui/choreography/timeline_context_menus.py
# @brief: Streamlined track header and task-chain node right-click context menus (sync group, wait deps, delete).
# @exports: show_track_context_menu, show_block_context_menu

from __future__ import annotations

from typing import Optional, Set
from PySide6.QtWidgets import QMenu, QWidget

from src.core.event_bus import StudioEvent
from src.domain.show_dag import get_block_depends_on, get_block_sync_group
from src.domain.timeline_entities import TimelineBlockEntity
from src.domain.track_entities import TrackEntity
from src.services.studio_state_service import StudioStateService
from src.ui.choreography.timeline_dag_ops import (
    clear_blocks_sync_group,
    next_sync_group_name,
    open_dependency_picker_dialog,
    open_sync_group_picker_dialog,
    set_block_dependencies,
    set_block_sync_peers,
    set_blocks_sync_group,
)


def show_track_context_menu(
    parent: QWidget, state: StudioStateService, tr: Optional[TrackEntity], global_pt,
) -> Optional[int]:
    """Show right-click track menu (Edit, Mute, Lock, Delete); return remaining selected track_id."""
    if tr is None or tr.id is None:
        return None
    menu = QMenu(parent)
    act_edit = menu.addAction(f"编辑 {tr.name} [{tr.target_id}]...")
    act_mute = menu.addAction("取消静音" if tr.muted else "静音轨道 (Mute)")
    act_lock = menu.addAction("解锁轨道" if tr.locked else "锁定轨道 (Lock)")
    act_del = menu.addAction("删除机器人轨道")
    chosen = menu.exec(global_pt)
    if chosen == act_edit:
        from src.ui.modals.add_track_dialog import AddTrackDialog
        AddTrackDialog(state, parent, track=tr).exec()
    elif chosen == act_mute:
        tr.muted = not tr.muted
        state.scene_repo.upsert_track(tr)
        state.reload_all()
        state.bus.publish(StudioEvent.TRACKS_UPDATED, tr.id)
    elif chosen == act_lock:
        tr.locked = not tr.locked
        state.scene_repo.upsert_track(tr)
        state.reload_all()
        state.bus.publish(StudioEvent.TRACKS_UPDATED, tr.id)
    elif chosen == act_del:
        name = state.delete_track_with_undo(tr.id)
        if name:
            state.notify(f"已删除轨道 {name} (支持 Ctrl+Z 撤销)", "info")
            return None
    return tr.id


def show_block_context_menu(lane_view, blk: TimelineBlockEntity, global_pt) -> None:
    """Show streamlined context menu keeping only essential Sync Group, Pre-Wait, and Delete actions."""
    state: StudioStateService = lane_view.state
    sel_ids: Set[int] = {bid for bid in getattr(lane_view, "selected_block_ids", ()) if bid is not None}
    if blk.id is not None and blk.id not in sel_ids:
        sel_ids = {blk.id}
    sel_tracks = {b.track_id for b in state.blocks if b.id in sel_ids}
    locked_tids = {t.id for t in state.tracks if t.id is not None and t.locked}
    is_locked = blk.track_id in locked_tids
    any_sel_locked = any(tid in locked_tids for tid in sel_tracks)
    has_other_nodes = any(not b.is_ignored and b.track_id != blk.track_id for b in state.blocks)
    cur_sg = get_block_sync_group(blk)
    has_any_sg = any(bool(get_block_sync_group(b)) for b in state.blocks if b.id in sel_ids)
    cur_deps = get_block_depends_on(blk)

    menu = QMenu(lane_view)

    def _add(text: str, cmd: str, enabled: bool = True) -> None:
        act = menu.addAction(text)
        act.setData((cmd, None))
        act.setEnabled(enabled)

    if len(sel_ids) >= 2 and len(sel_tracks) >= 2:
        nxt_sg = next_sync_group_name(state.blocks)
        _add(f"⚡ 设为同步齐发组 ({nxt_sg})", "multi_sync", enabled=not any_sel_locked)
        if has_any_sg:
            _add("取消同步齐发", "multi_clear_sync", enabled=not any_sel_locked)
    else:
        if cur_sg:
            sync_lbl = f"⚡ 编辑同步齐发 [{cur_sg}]..."
        elif has_other_nodes:
            sync_lbl = "⚡ 设置同步齐发..."
        else:
            sync_lbl = "⚡ 设置同步齐发（需添加其他机器人节点）"
        _add(sync_lbl, "pick_sync", enabled=(not is_locked and has_other_nodes))
        if cur_sg:
            _add(f"取消同步齐发 [{cur_sg}]", "clear_sync", enabled=not is_locked)

    dep_lbl = f"↳ 设置前置等待... ({len(cur_deps)})" if cur_deps else "↳ 设置前置等待..."
    _add(dep_lbl, "pick_deps", enabled=(not is_locked and (has_other_nodes or bool(cur_deps))))
    if cur_deps:
        _add("清除前置等待", "clear_deps", enabled=not is_locked)

    menu.addSeparator()
    del_lbl = f"删除所选 {len(sel_ids)} 个节点 (Del)" if len(sel_ids) > 1 else "删除节点 (Del)"
    all_sel_locked = is_locked if len(sel_ids) <= 1 else all(tid in locked_tids for tid in sel_tracks)
    _add(del_lbl, "delete", enabled=not all_sel_locked)

    chosen = menu.exec(global_pt)
    if chosen is None or not isinstance(chosen.data(), tuple):
        return
    cmd, _payload = chosen.data()
    if cmd == "multi_sync":
        set_blocks_sync_group(state, sel_ids, next_sync_group_name(state.blocks))
    elif cmd == "multi_clear_sync":
        clear_blocks_sync_group(state, sel_ids)
    elif cmd == "pick_sync" and blk.id is not None:
        peers = open_sync_group_picker_dialog(lane_view, state, blk)
        if peers is not None:
            set_block_sync_peers(state, blk.id, peers)
    elif cmd == "clear_sync" and blk.id is not None:
        clear_blocks_sync_group(state, {blk.id})
    elif cmd == "pick_deps" and blk.id is not None:
        picked = open_dependency_picker_dialog(lane_view, state, blk)
        if picked is not None:
            set_block_dependencies(state, blk.id, picked)
    elif cmd == "clear_deps" and blk.id is not None:
        set_block_dependencies(state, blk.id, [])
    elif cmd == "delete":
        lane_view.delete_selected_block(sel_ids)
    lane_view.update()
