# @file: src/ui/choreography/timeline_lane_view.py
# @brief: Interactive multi-robot timeline canvas supporting drag-reorder/swap, zero-overlap packing, resize, and Undo/Redo.
# @exports: TimelineLaneView

from __future__ import annotations

import copy
import json
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent, QKeyEvent, QMouseEvent, QPainter, QWheelEvent
from PySide6.QtWidgets import QWidget

from src.core.event_bus import StudioEvent
from src.domain.show_dag import validate_show_dag
from src.domain.timeline_entities import TimelineBlockEntity
from src.services.playback_coordinator import PlaybackCoordinator
from src.services.studio_state_service import StudioStateService
from src.ui.choreography.timeline_block_painter import (
    LANE_H, RULER_H, paint_empty_timeline_hint, paint_lane_blocks, paint_ruler, paint_track_sidebar,
)
from src.ui.choreography.timeline_collision_clamp import (
    compute_all_tracks_visual_rects, compute_insert_index, pack_track_chain, reorder_track_blocks, repack_all_with_dag,
)
from src.ui.choreography.timeline_context_menus import show_block_context_menu, show_track_context_menu
from src.ui.choreography.timeline_dag_ops import prune_orphan_sync_groups, resolve_slot_dep_hint
from src.ui.choreography.track_lib_panel import BLOCK_MIME_TYPE
from src.ui.design_system.tokens import W_TRACK_HEAD


class TimelineLaneView(QWidget):
    """Multi-track lane canvas with hysteresis-free drag-swap, arbitrary-slot drops, and non-overlapping packing."""

    rulerDoubleClicked = Signal(float)
    blockSelected = Signal(object)

    def __init__(self, state: StudioStateService, playback: PlaybackCoordinator, parent=None) -> None:
        super().__init__(parent)
        self.state, self.playback = state, playback
        self.pps, self.scroll_x, self.snap_enabled = 34.0, 0, True
        self.selected_block_id: Optional[int] = None; self.selected_block_ids: Set[int] = set()
        self.selected_track_id: Optional[int] = None
        self._drag_mode: str = ""
        self._drag_block: Optional[TimelineBlockEntity] = None
        self._drag_before_blocks: List[TimelineBlockEntity] = []
        self._drag_state: Optional[Dict[str, Any]] = None
        self._drag_origin_t = self._drag_origin_dur = self._drag_start_x = self._drag_grab_offset_x = 0.0
        self.setAcceptDrops(True); self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus); self.setMinimumHeight(180)
        for ev in (StudioEvent.PLAYHEAD_MOVED, StudioEvent.TIMELINE_UPDATED):
            state.bus.subscribe(ev, lambda _p: self.update())
        for ev in (StudioEvent.TRACKS_UPDATED, StudioEvent.SCENE_CHANGED, StudioEvent.TASK_SWITCHED):
            state.bus.subscribe(ev, lambda _p: self._sync_height())
        self._sync_height()

    def _sync_height(self) -> None:
        self.setMinimumHeight(RULER_H + max(3, len(self.state.tracks)) * LANE_H + 24); self.update()

    def zoom(self, factor: float) -> None:
        self.pps = max(10.0, min(120.0, self.pps * factor)); self.update()

    def _overlap_block_ids(self) -> Set[int]:
        bad: Set[int] = set()
        blks = self.state.blocks
        for i in range(len(blks)):
            for j in range(i + 1, len(blks)):
                if not blks[i].is_ignored and not blks[j].is_ignored and blks[i].overlaps(blks[j]):
                    if blks[i].id is not None: bad.add(blks[i].id)
                    if blks[j].id is not None: bad.add(blks[j].id)
        return bad

    def _snap(self, val: float) -> float:
        return round(max(0.0, val) * 10.0) / 10.0 if self.snap_enabled else max(0.0, val)

    def _is_track_locked(self, track_id: int) -> bool:
        tr = next((t for t in self.state.tracks if t.id == track_id), None)
        return bool(tr and tr.locked)

    def _track_at_y(self, y: float):
        if y < RULER_H: return None
        ridx = int((y - RULER_H) // LANE_H)
        return self.state.tracks[ridx] if 0 <= ridx < len(self.state.tracks) else None

    def _hit_block(self, x: float, y: float) -> Tuple[Optional[TimelineBlockEntity], bool, float, float]:
        tr = self._track_at_y(y) if x >= W_TRACK_HEAD else None
        if tr is None or tr.id is None: return (None, False, 0.0, 0.0)
        rects = compute_all_tracks_visual_rects(self.state.blocks, self.state.tracks, W_TRACK_HEAD, self.pps, self.scroll_x).get(tr.id, [])
        for blk, bx0, bx1 in reversed(rects):
            if bx0 <= x <= bx1: return (blk, x >= bx1 - 8.0, bx0, bx1)
        return (None, False, 0.0, 0.0)

    def _drop_slot_for(self, x: float, y: float):
        if not self.state.tracks or x < W_TRACK_HEAD: return None
        tr = self.state.tracks[max(0, min(len(self.state.tracks) - 1, int((y - RULER_H) // LANE_H)))]
        rects = compute_all_tracks_visual_rects(self.state.blocks, self.state.tracks, W_TRACK_HEAD, self.pps, self.scroll_x).get(tr.id or 0, [])
        ins_idx = compute_insert_index(rects, x)
        ins_x = float(W_TRACK_HEAD) if not rects else (rects[0][1] - 4.0 if ins_idx <= 0 else (rects[-1][2] + 5.0 if ins_idx >= len(rects) else (rects[ins_idx - 1][2] + rects[ins_idx][1]) * 0.5))
        return (tr, ins_idx, ins_x)

    def paintEvent(self, _e) -> None:
        p = QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        lane_w = max(1, max(1, self.width()) - W_TRACK_HEAD)
        paint_track_sidebar(p, W_TRACK_HEAD, self.state.tracks, RULER_H, self.selected_track_id)
        paint_ruler(p, W_TRACK_HEAD, lane_w, self.pps, self.scroll_x, self.state.playhead_s)
        paint_lane_blocks(p, W_TRACK_HEAD, lane_w, RULER_H, self.state.tracks, self.state.blocks, self._overlap_block_ids(), self.pps, self.scroll_x, self.selected_block_id, self.state.playhead_s, drag_state=self._drag_state, selected_block_ids=self.selected_block_ids)
        paint_empty_timeline_hint(p, W_TRACK_HEAD, lane_w, RULER_H, self.state.tracks)

    def dragEnterEvent(self, e: QDragEnterEvent) -> None:
        if e.mimeData().hasFormat(BLOCK_MIME_TYPE): e.acceptProposedAction()

    def dragMoveEvent(self, e: QDragMoveEvent) -> None:
        slot = self._drop_slot_for(e.position().x(), e.position().y()) if e.mimeData().hasFormat(BLOCK_MIME_TYPE) else None
        if slot and not slot[0].locked:
            snap_x, guide_x, dep_lbl, _ = resolve_slot_dep_hint(self.state, e.position().x(), slot[0].id or 0, slot[1], self.state.blocks, W_TRACK_HEAD, self.pps, self.scroll_x)
            self._drag_state = {"kind": "external_drop", "track_id": slot[0].id or 0, "insert_x": snap_x or slot[2], "dep_anchor_x": guide_x, "dep_anchor_label": dep_lbl}
            e.acceptProposedAction()
        else:
            self._drag_state = None; e.ignore()
        self.update()

    def dragLeaveEvent(self, _e: QDragLeaveEvent) -> None: self._drag_state = None; self.update()

    def dropEvent(self, e: QDropEvent) -> None:
        self._drag_state = None
        if not e.mimeData().hasFormat(BLOCK_MIME_TYPE) or not self.state.tracks: return
        slot = self._drop_slot_for(e.position().x(), e.position().y())
        target_track = slot[0] if slot else self.state.tracks[0]
        if target_track.locked:
            self.state.notify(f"轨道 {target_track.name} 已锁定，禁止拖入编辑", "warn"); self.update(); return
        data = json.loads(bytes(e.mimeData().data(BLOCK_MIME_TYPE)).decode("utf-8"))
        blk = TimelineBlockEntity(task_id=self.state.task.id or 1, track_id=target_track.id or 1, block_type=str(data.get("block_type", "trajectory")), ref_id=int(data.get("ref_id", 0)), code_no=str(data.get("code_no", "")), title=str(data.get("title", "任务节点")), start_time=0.0, duration=max(0.5, float(data.get("duration", 5.0))))
        tid, ins_idx = target_track.id or 1, (slot[1] if slot else 9999)
        before = [copy.deepcopy(b) for b in self.state.blocks]
        _sx, _gx, _dl, dep_uid = resolve_slot_dep_hint(self.state, e.position().x(), tid, ins_idx, before, W_TRACK_HEAD, self.pps, self.scroll_x)
        if dep_uid: blk.extra["depends_on"] = [dep_uid]
        packed = reorder_track_blocks([b for b in before if b.track_id == tid], blk, ins_idx)
        saved = self.state.commit_track_layout_change(before, repack_all_with_dag([b for b in before if b.track_id != tid] + packed, self.state.tracks), f"插入 {blk.title}")
        self.selected_block_id = next((s.id for s in saved if s.title == blk.title and s.id not in {b.id for b in before}), None)
        self.selected_block_ids = {self.selected_block_id} if self.selected_block_id is not None else set()
        e.acceptProposedAction()

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if e.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.selected_block_id is not None:
            self.delete_selected_block(); return
        super().keyPressEvent(e)

    def mousePressEvent(self, e: QMouseEvent) -> None:
        pos = e.position(); self._drag_start_x = pos.x()
        if e.button() == Qt.MouseButton.RightButton:
            if pos.x() < W_TRACK_HEAD:
                self._show_track_menu(self._track_at_y(pos.y()), e.globalPosition().toPoint()); return
            blk, _, _, _ = self._hit_block(pos.x(), pos.y())
            if blk is not None:
                self.selected_block_id, self.selected_track_id = blk.id, blk.track_id
                if blk.id is not None and blk.id not in self.selected_block_ids:
                    self.selected_block_ids = {blk.id}
                self.blockSelected.emit(blk)
                self.update()
                self._show_block_menu(blk, e.globalPosition().toPoint()); return
        if e.button() in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton):
            self._drag_mode, self._drag_origin_t = "pan", float(self.scroll_x); return
        if pos.x() < W_TRACK_HEAD:
            tr = self._track_at_y(pos.y())
            if tr is not None:
                self.selected_track_id = tr.id; self.update()
            return
        if pos.y() < RULER_H:
            self._drag_mode = "scrub"; self.playback.seek(max(0.0, (pos.x() - W_TRACK_HEAD + self.scroll_x) / self.pps)); return

        blk, is_resize, bx0, _ = self._hit_block(pos.x(), pos.y())
        if blk is not None:
            is_multi = bool(e.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier))
            self.selected_block_id, self.selected_track_id = blk.id, blk.track_id
            if blk.id is not None:
                if is_multi: self.selected_block_ids.symmetric_difference_update({blk.id})
                else: self.selected_block_ids = {blk.id}
            self.blockSelected.emit(blk)
            if not is_multi and not self._is_track_locked(blk.track_id):
                self._drag_before_blocks = [copy.deepcopy(b) for b in self.state.blocks]
                self._drag_block = next((b for b in self.state.blocks if b.id == blk.id), blk)
                self._drag_origin_t, self._drag_origin_dur, self._drag_grab_offset_x = blk.start_time, blk.duration, pos.x() - bx0
                self._drag_mode = "resize" if is_resize else "move"
                self.setCursor(Qt.CursorShape.SizeHorCursor if is_resize else Qt.CursorShape.ClosedHandCursor)
        else:
            self.selected_block_id = None; self.selected_block_ids.clear(); self.blockSelected.emit(None)
            self.playback.seek(max(0.0, (pos.x() - W_TRACK_HEAD + self.scroll_x) / self.pps))
        self.update()

    def select_trajectory_block(self, traj_id: Optional[int]) -> Optional[int]:
        blk = next((b for b in self.state.blocks if traj_id is not None and b.block_type == "trajectory" and b.ref_id == traj_id and not b.is_ignored), None)
        self.selected_block_id, self.selected_track_id = (blk.id if blk else None), (blk.track_id if blk else None)
        self.selected_block_ids = {blk.id} if (blk and blk.id is not None) else set()
        self.update(); return self.selected_track_id

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        pos = e.position(); dx = pos.x() - self._drag_start_x
        if not self._drag_mode:
            blk, is_res, _, _ = self._hit_block(pos.x(), pos.y())
            self.setCursor((Qt.CursorShape.SizeHorCursor if is_res else Qt.CursorShape.OpenHandCursor) if (blk and not self._is_track_locked(blk.track_id)) else Qt.CursorShape.ArrowCursor)
            return
        if self._drag_mode == "pan":
            self.scroll_x = max(0, int(self._drag_origin_t - dx)); self.update()
        elif self._drag_mode == "scrub":
            self.playback.seek(max(0.0, (pos.x() - W_TRACK_HEAD + self.scroll_x) / self.pps))
        elif self._drag_mode == "move" and self._drag_block is not None:
            moving = self._drag_block
            old_tid, dst_tr = moving.track_id, self._track_at_y(pos.y())
            new_tid = dst_tr.id if (dst_tr is not None and dst_tr.id is not None and not dst_tr.locked) else old_tid
            all_rects = compute_all_tracks_visual_rects(self.state.blocks, self.state.tracks, W_TRACK_HEAD, self.pps, self.scroll_x)
            ins_idx = compute_insert_index(all_rects.get(new_tid, []), pos.x(), moving_block=(moving if new_tid == old_tid else None))
            drag_left_x = pos.x() - self._drag_grab_offset_x
            _sx, guide_x, dep_lbl, dep_uid = resolve_slot_dep_hint(self.state, drag_left_x, new_tid, ins_idx, self.state.blocks, W_TRACK_HEAD, self.pps, self.scroll_x, moving_block=moving)
            if dep_uid: moving.extra["depends_on"] = [dep_uid]
            else: moving.extra.pop("depends_on", None)
            if new_tid == old_tid:
                packed = reorder_track_blocks([b for b in self.state.blocks if b.track_id == old_tid], moving, ins_idx)
                self.state.blocks = repack_all_with_dag([b for b in self.state.blocks if b.track_id != old_tid] + packed, self.state.tracks)
                self._drag_block = next((b for b in self.state.blocks if (moving.id is not None and b.id == moving.id) or b is packed[ins_idx]), packed[ins_idx])
            else:
                src_pack = pack_track_chain([copy.deepcopy(b) for b in sorted((x for x in self.state.blocks if x.track_id == old_tid and x.id != moving.id), key=lambda z: (round(z.start_time, 4), z.id or 0))])
                dst_pack = reorder_track_blocks([b for b in self.state.blocks if b.track_id == new_tid], moving, ins_idx, new_track_id=new_tid)
                self.state.blocks = repack_all_with_dag([b for b in self.state.blocks if b.track_id not in (old_tid, new_tid)] + src_pack + dst_pack, self.state.tracks)
                self._drag_block = next((b for b in self.state.blocks if (moving.id is not None and b.id == moving.id) or b is dst_pack[ins_idx]), dst_pack[ins_idx])
            self._drag_state = {"kind": "reorder", "block": self._drag_block, "float_x": drag_left_x, "hover_track_id": new_tid, "dep_anchor_x": guide_x, "dep_anchor_label": dep_lbl}
            self.update()
        elif self._drag_mode == "resize" and self._drag_block is not None:
            self._drag_block.duration = round(max(0.5, self._snap(self._drag_origin_dur + dx / self.pps)), 2)
            self.state.blocks = repack_all_with_dag(self.state.blocks, self.state.tracks); self.update()

    def mouseReleaseEvent(self, _e: QMouseEvent) -> None:
        if self._drag_mode in ("move", "resize") and self._drag_block is not None and self._drag_before_blocks:
            sig = lambda rows: {b.id: (b.track_id, round(b.start_time, 2), round(b.duration, 2), tuple(b.extra.get("depends_on") or ())) for b in rows}
            ok_dag, err_dag = validate_show_dag(self.state.blocks, self.state.tracks)
            if not ok_dag:
                self.state.notify(err_dag, "warn"); self.state.blocks = self._drag_before_blocks
            elif sig(self._drag_before_blocks) != sig(self.state.blocks):
                verb = "调整排序" if self._drag_mode == "move" else "调整时长"
                self.state.commit_track_layout_change(self._drag_before_blocks, list(self.state.blocks), f"{verb} {self._drag_block.title}")
            else:
                self.state.blocks = self._drag_before_blocks
        self._drag_mode, self._drag_block, self._drag_before_blocks, self._drag_state = "", None, [], None
        self.setCursor(Qt.CursorShape.ArrowCursor); self.update()

    def mouseDoubleClickEvent(self, e: QMouseEvent) -> None:
        if e.position().x() < W_TRACK_HEAD:
            tr = self._track_at_y(e.position().y())
            if tr is not None:
                from src.ui.modals.add_track_dialog import AddTrackDialog
                AddTrackDialog(self.state, self, track=tr).exec()
            return
        if e.position().y() <= RULER_H and e.position().x() >= W_TRACK_HEAD:
            self.rulerDoubleClicked.emit(max(0.0, (e.position().x() - W_TRACK_HEAD + self.scroll_x) / self.pps))

    def wheelEvent(self, e: QWheelEvent) -> None:
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom(1.12 if e.angleDelta().y() > 0 else 0.89)
        else:
            self.scroll_x = max(0, self.scroll_x - int(e.angleDelta().y() * 0.4)); self.update()

    def _show_track_menu(self, tr, global_pt) -> None:
        self.selected_track_id = show_track_context_menu(self, self.state, tr, global_pt)

    def _show_block_menu(self, blk: TimelineBlockEntity, global_pt) -> None:
        show_block_context_menu(self, blk, global_pt)

    def delete_selected_track(self) -> None:
        if self.selected_track_id is not None:
            name = self.state.delete_track_with_undo(self.selected_track_id)
            if name:
                self.selected_track_id = None; self.state.notify(f"已删除轨道 {name} (支持 Ctrl+Z 撤销)", "info")

    def delete_selected_block(self, target_ids: Optional[Set[int]] = None) -> None:
        ids = {i for i in target_ids if i is not None} if target_ids is not None else (
            set(self.selected_block_ids) if self.selected_block_ids else ({self.selected_block_id} if self.selected_block_id is not None else set())
        )
        targets = [b for b in self.state.blocks if b.id is not None and b.id in ids]
        if not targets:
            return
        deletable = [b for b in targets if not self._is_track_locked(b.track_id)]
        if not deletable:
            self.state.notify("轨道已锁定，请先解锁后再删除节点", "warn")
            return
        del_ids = {b.id for b in deletable if b.id is not None}
        affected_tids = {b.track_id for b in deletable}
        before = [copy.deepcopy(b) for b in self.state.blocks]
        after: List[TimelineBlockEntity] = [copy.deepcopy(b) for b in self.state.blocks if b.id not in del_ids and b.track_id not in affected_tids]
        for tid in affected_tids:
            rem = sorted((copy.deepcopy(b) for b in self.state.blocks if b.track_id == tid and b.id not in del_ids), key=lambda b: (round(b.start_time, 4), b.id or 0))
            after.extend(pack_track_chain(rem))
        prune_orphan_sync_groups(after)
        desc = f"删除 {len(del_ids)} 个节点" if len(del_ids) > 1 else f"删除块 {deletable[0].title}"
        self.state.commit_track_layout_change(before, repack_all_with_dag(after, self.state.tracks), desc)
        self.selected_block_id = None; self.selected_block_ids.clear(); self.blockSelected.emit(None)
