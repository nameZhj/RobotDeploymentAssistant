# @file: src/ui/choreography/task_editor_widget.py
# @brief: stage TaskEditor container combining 38px TimelineHeader, 40px EditorOpbar, and scrollable TimelineLaneView.
# @exports: TaskEditorWidget

from __future__ import annotations

from typing import Any, Dict, Optional
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from src.services.common_action_pool import get_common_action_pool
from src.services.playback_coordinator import PlaybackCoordinator
from src.services.studio_state_service import StudioStateService
from src.services.task_chain_pruner import prune_invalid_chain_actions, restore_prune_snapshot
from src.ui.choreography.editor_opbar import EditorOpbar
from src.ui.choreography.timeline_header import TimelineHeader
from src.ui.choreography.timeline_lane_view import TimelineLaneView
from src.ui.design_system.tokens import C_BASE, C_WARN, LINE
from src.ui.design_system.u_buttons import UButton


class TaskEditorWidget(QFrame):
    """Bottom-left multi-track timeline editor composite widget with dynamic common-pool prune banner."""

    _poolChangedSignal = Signal(object)

    def __init__(self, state: StudioStateService, playback: PlaybackCoordinator, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self.playback = playback
        self._last_prune_snapshot: Optional[Dict[str, Any]] = None
        self.setStyleSheet(f"TaskEditorWidget {{ background: {C_BASE}; border: 1px solid {LINE}; border-radius: 6px; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.header = TimelineHeader(state, self)
        root.addWidget(self.header)

        self.prune_banner = self._build_prune_banner()
        self.prune_banner.setVisible(False)
        root.addWidget(self.prune_banner)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self.opbar = EditorOpbar(self)
        self.opbar.toolClicked.connect(self._on_op)
        body.addWidget(self.opbar)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.lane_view = TimelineLaneView(state, playback, self.scroll)
        self.scroll.setWidget(self.lane_view)
        body.addWidget(self.scroll, 1)

        root.addLayout(body, 1)

        self._poolChangedSignal.connect(self._on_common_pool_changed, Qt.ConnectionType.QueuedConnection)
        self._pool_cb = lambda evt: self._emit_pool_changed(evt)
        get_common_action_pool().subscribe(self._pool_cb)
        self.destroyed.connect(lambda: get_common_action_pool().unsubscribe(self._pool_cb))

    def _build_prune_banner(self) -> QFrame:
        banner = QFrame(self)
        banner.setStyleSheet(
            f"QFrame {{ background: rgba(245, 158, 11, 0.14); border-bottom: 1px solid {C_WARN}; }}"
        )
        hl = QHBoxLayout(banner)
        hl.setContentsMargins(10, 4, 10, 4)
        hl.setSpacing(8)
        self.prune_banner_lbl = QLabel("", banner)
        self.prune_banner_lbl.setWordWrap(True)
        self.prune_banner_lbl.setStyleSheet(f"color: {C_WARN}; font-size: 11px; background: transparent; border: none;")
        self.btn_undo_prune = UButton("撤销本次变更", variant="primary", size="xs", parent=banner)
        self.btn_undo_prune.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_undo_prune.clicked.connect(self._on_undo_prune)
        self.btn_close_prune = UButton("关闭", variant="ghost", size="xs", parent=banner)
        self.btn_close_prune.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_close_prune.clicked.connect(lambda: self.prune_banner.setVisible(False))
        hl.addWidget(self.prune_banner_lbl, 1)
        hl.addWidget(self.btn_undo_prune)
        hl.addWidget(self.btn_close_prune)
        return banner

    def _emit_pool_changed(self, evt: object) -> None:
        try:
            self._poolChangedSignal.emit(evt)
        except RuntimeError:
            pass

    def _on_common_pool_changed(self, evt: object) -> None:
        if not isinstance(evt, dict) or not evt.get("changed") or not evt.get("removed_action_ids"):
            return
        if self.state.is_show_running:
            return
        next_ids = list(evt.get("next_ids") or [])
        uncached = list(evt.get("uncached_robots") or [])
        if not next_ids and uncached:
            self.state.notify(
                f"已选机器人 [{','.join(uncached)}] 尚未同步动作库缓存，暂保留当前任务链",
                "warn",
            )
            return
        reason = str(evt.get("trigger_reason") or "机群选择变化")
        report = prune_invalid_chain_actions(
            self.state,
            next_ids,
            trigger_reason=reason,
            before_selected_ids=evt.get("prev_selected_ids"),
            selected_ids=evt.get("selected_ids"),
        )
        if report["pruned_count"] <= 0:
            return
        self._last_prune_snapshot = report["undo_snapshot"]
        titles_txt = "、".join(report["pruned_titles"][:6])
        if len(report["pruned_titles"]) > 6:
            titles_txt += f" 等共{report['pruned_count']}项"
        reason_cn = "机群选择变化" if reason == "selection_changed" else reason
        msg = f"公有动作库收缩（{reason_cn}）：已自动清理 {report['pruned_count']} 个不兼容动作节点 [{titles_txt}]"
        self.prune_banner_lbl.setText(msg)
        self.prune_banner.setVisible(True)
        self.state.notify(msg, "warn")

    def _on_undo_prune(self) -> None:
        if not self._last_prune_snapshot:
            self.prune_banner.setVisible(False)
            return
        snap = self._last_prune_snapshot
        self._last_prune_snapshot = None
        restore_prune_snapshot(self.state, snap)
        self.prune_banner.setVisible(False)
        self.state.notify("已撤销公有动作库裁剪，并恢复原机群勾选与任务链", "ok")

    def _on_op(self, action: str) -> None:
        if action == "select":
            self.lane_view.setFocus()
            self.state.notify("任务链已切换至选择与拖拽排序模式", "info")
        elif action == "stop_origin":
            self.playback.reset_preview()
        elif action == "delete":
            self.lane_view.delete_selected_block()
        elif action == "split":
            self.lane_view.split_selected_or_at_playhead()
        elif action == "duplicate":
            self.lane_view.duplicate_selected_block()
        elif action == "ignore":
            self.lane_view.toggle_ignore_selected_block()
        elif action == "zoom_in":
            self.lane_view.zoom(1.18)
        elif action == "zoom_out":
            self.lane_view.zoom(0.84)
        elif action == "snap" and self.opbar.snap_btn is not None:
            self.lane_view.snap_enabled = self.opbar.snap_btn.isChecked()
        elif action == "undo":
            desc = self.state.undo_stack.undo()
            if desc:
                self.state.notify(f"已撤销: {desc}", "ok")
        elif action == "redo":
            desc = self.state.undo_stack.redo()
            if desc:
                self.state.notify(f"已重做: {desc}", "ok")
