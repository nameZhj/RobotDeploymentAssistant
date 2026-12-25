# @file: src/ui/choreography/action_lib_panel.py
# @brief: Right-Bottom Action Library listing grouped LRMP dances & custom NPZ motion bindings.
# @exports: ActionLibPanel, format_action_display_name

from __future__ import annotations

from pathlib import Path
import re
import shutil
from typing import Dict, List, Optional, Tuple
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.core.event_bus import StudioEvent
from src.core.paths import get_paths
from src.domain.action_entities import ActionEntity
from src.network.fleet_selection_store import get_fleet_selection_store
from src.services.common_action_pool import get_common_action_pool
from src.services.studio_state_service import StudioStateService
from src.ui.choreography.action_lib_widgets import (
    ActionGroupCard,
    DraggableActionRow,
    format_action_display_name,
    has_bound_npz,
)
from src.ui.common.async_task import TaskHandle, run_in_background
from src.ui.design_system.tokens import C_ACCENT, C_SHEET, C_SHEET_TEXT_2, C_TEXT_2
from src.ui.design_system.u_buttons import UButton, UIconButton
from src.ui.design_system.u_dialog import UDialog
from src.ui.design_system.u_inputs import UInputNumber, USearchInput, USelect
from src.ui.design_system.u_panels import UEmpty, UPanel
from src.viewport3d.dance_motion_player import DanceMotionPlayer


def _fallback_group_title(gid: str) -> str:
    if gid == "IMPORTED":
        return "导入动作组"
    return f"{gid} 动作组"


class ActionLibPanel(UPanel):
    """Right-bottom Action Library populated via Wi-Fi HTTP GET /api/v1/actions/list."""

    _poolSignal = Signal(object)

    def __init__(self, state: StudioStateService, parent=None) -> None:
        super().__init__(title="动作库", header_widgets=[], parent=parent, paper=True)
        self.state = state
        self._expanded_groups: Dict[str, bool] = {}
        self._sync_in_flight: bool = False
        self._sel_sync_timer = QTimer(self)
        self._sel_sync_timer.setSingleShot(True)
        self._sel_sync_timer.setInterval(200)
        self._sel_sync_timer.timeout.connect(self._sync_from_http_silent)
        self.body_layout.setContentsMargins(6, 6, 6, 6)
        self.body_layout.setSpacing(6)

        self.sync_btn = UIconButton("refresh", tooltip="从机器人同步动作库", size=24, color=C_SHEET_TEXT_2, parent=self)
        self.sync_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sync_btn.clicked.connect(self._sync_from_http)
        self.header_bar.layout().addWidget(self.sync_btn)
        self.set_help_text(
            "点击右上角刷新同步机载动作库；动作按机器人分组折叠展示（默认展开第一组），"
            "点击文件夹图标可上传 .npz 绑定预览舞蹈，拖拽动作即可加入任务链轨道。",
            title="动作库",
        )

        flt = QHBoxLayout()
        flt.setSpacing(6)
        self.search_box = USearchInput("搜索动作...", self.body_widget)
        self.search_box.textChanged.connect(lambda _t: self.refresh())
        self.cat_sel = USelect([("全部分组", "ALL")], self.body_widget)
        self.cat_sel.setFixedWidth(104)
        self.cat_sel.currentIndexChanged.connect(lambda _i: self.refresh())
        flt.addWidget(self.search_box, 1)
        flt.addWidget(self.cat_sel)
        self.body_layout.addLayout(flt)

        self.scope_lbl = QLabel("", self.body_widget)
        self.scope_lbl.setStyleSheet(f"color: {C_SHEET_TEXT_2}; font-size: 11px;")
        self.body_layout.addWidget(self.scope_lbl)

        self.scroll = QScrollArea(self.body_widget)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.container = QWidget(self.scroll)
        self.container.setStyleSheet(f"background: {C_SHEET}; border: none;")
        self.list_layout = QVBoxLayout(self.container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(2)
        self.scroll.setWidget(self.container)
        self.body_layout.addWidget(self.scroll, 1)

        state.bus.subscribe(StudioEvent.ACTION_LIB_UPDATED, self._on_actions_updated)
        self._poolSignal.connect(self._on_pool_changed, Qt.ConnectionType.QueuedConnection)
        self._pool_cb = lambda evt: self._emit_pool_changed(evt)
        get_common_action_pool().subscribe(self._pool_cb)
        self.destroyed.connect(lambda: get_common_action_pool().unsubscribe(self._pool_cb))
        self.refresh()

    def _emit_pool_changed(self, evt: object) -> None:
        try:
            self._poolSignal.emit(evt)
        except RuntimeError:
            pass

    def _on_pool_changed(self, evt: object) -> None:
        if not isinstance(evt, dict) or (not evt.get("changed") and not evt.get("selection_changed")):
            return
        reason = str(evt.get("trigger_reason") or "")
        if reason == "studio_sync_http":
            self._refresh_scope_label(len(self.state.action_repo.list_actions(keyword="", robot_model="ALL")))
            return
        groups = list(evt.get("groups") or [])
        if groups:
            self.state.action_repo.replace_serial_actions(groups)
        else:
            self.state.action_repo.clear_serial_actions()
        self._expanded_groups.clear()
        self.refresh()
        if reason == "selection_changed" and evt.get("selected_ids"):
            self._sel_sync_timer.start()

    def _sync_from_http_silent(self) -> None:
        if self._sync_in_flight or not get_fleet_selection_store().get_selected_ids():
            return
        self._sync_in_flight = True
        run_in_background(
            self.state.sync_actions_from_http,
            on_done=lambda _r: setattr(self, "_sync_in_flight", False),
            on_error=lambda _e: setattr(self, "_sync_in_flight", False),
            busy_text=None,
        )

    def _refresh_scope_label(self, action_count: int) -> None:
        sel = get_fleet_selection_store().get_selected_ids()
        if not sel:
            txt = "请先在顶部机群栏选择机器人"
        elif len(sel) == 1:
            txt = f"当前范围: Robot {sel[0]} · {action_count} 项动作" if action_count else f"当前范围: Robot {sel[0]} · 暂无同步动作"
        else:
            txt = f"共有动作 [{','.join(sel)}] · {action_count} 项" if action_count else f"共有动作 [{','.join(sel)}] · 无共有动作"
        self.scope_lbl.setText(txt)

    def _on_actions_updated(self, payload) -> None:
        if payload is None:
            self._expanded_groups.clear()
        self.refresh()

    def _group_actions(self, actions: List[ActionEntity]) -> List[Tuple[str, str, List[ActionEntity]]]:
        meta = self.state.action_repo.list_group_meta()
        title_map = {m["group_id"]: m["title"] for m in meta}
        order = [m["group_id"] for m in meta]
        buckets: Dict[str, List[ActionEntity]] = {}
        for act in actions:
            gid = (act.category or "G1").strip() or "G1"
            buckets.setdefault(gid, []).append(act)
            if gid not in order:
                order.append(gid)
        return [
            (gid, title_map.get(gid) or _fallback_group_title(gid), buckets[gid])
            for gid in order
            if buckets.get(gid)
        ]

    def _sync_category_options(self, all_groups: List[Tuple[str, str, List[ActionEntity]]]) -> None:
        current = str(self.cat_sel.current_data() or "ALL")
        opts: List[Tuple[str, object]] = [("全部分组", "ALL")] + [(title, gid) for gid, title, _items in all_groups]
        existing = [(self.cat_sel.itemText(i), self.cat_sel.itemData(i)) for i in range(self.cat_sel.count())]
        if existing == opts:
            return
        self.cat_sel.blockSignals(True)
        try:
            self.cat_sel.clear()
            for label, val in opts:
                self.cat_sel.addItem(label, val)
            idx = self.cat_sel.findData(current)
            self.cat_sel.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.cat_sel.blockSignals(False)

    def _on_group_toggled(self, group_id: str, expanded: bool) -> None:
        self._expanded_groups[group_id] = expanded

    def refresh(self) -> None:
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        all_actions = self.state.action_repo.list_actions(keyword="", robot_model="ALL")
        self._refresh_scope_label(len(all_actions))
        self._sync_category_options(self._group_actions(all_actions))

        kw = self.search_box.text().strip()
        cat = str(self.cat_sel.current_data() or "ALL")
        actions = self.state.action_repo.list_actions(keyword=kw, robot_model="ALL") if kw else all_actions
        if cat != "ALL":
            actions = [a for a in actions if ((a.category or "G1").strip() or "G1") == cat]

        grouped = self._group_actions(actions)
        if not grouped:
            self.list_layout.addWidget(UEmpty("暂无动作", "连接机器人后点击右上角同步", self.container))
        force_expand = bool(kw) or cat != "ALL"
        for idx, (gid, title, items) in enumerate(grouped):
            expanded = True if force_expand else self._expanded_groups.get(gid, idx == 0)
            card = ActionGroupCard(gid, title, len(items), expanded=expanded, parent=self.container)
            if not force_expand:
                card.toggled.connect(self._on_group_toggled)
            for act in items:
                row = DraggableActionRow(act, card.content_holder)
                row.bindMotionRequested.connect(self._bind_motion_npz)
                row.editRequested.connect(self._edit_action)
                card.content_layout.addWidget(row)
            self.list_layout.addWidget(card)
        self.list_layout.addStretch(1)

    def _sync_from_http(self) -> Optional[TaskHandle]:
        """Fetch the onboard action registry on a background thread (never blocks the GUI)."""
        return run_in_background(
            self.state.sync_actions_from_http,
            busy_widgets=[self.sync_btn],
            busy_text="正在从机器人同步机载动作库...",
            notifier=self.state.notify,
            button_labels={self.sync_btn: "同步中..."},
        )

    def _bind_motion_npz(self, act: ActionEntity) -> None:
        if act.id is None:
            return
        label = format_action_display_name(act)
        path_str, _ = QFileDialog.getOpenFileName(self, f"上传预览舞蹈 - {label}", "", "舞蹈动作文件 (*.npz)")
        if not path_str:
            return
        src = Path(path_str)
        if not src.is_file() or DanceMotionPlayer()._load_file(src) is None:
            self.state.notify("所选 .npz 舞蹈文件格式不支持或已损坏", "warn")
            return
        safe_code = re.sub(r"[^A-Za-z0-9_-]", "_", act.lrmp_code or str(act.no)).strip("_") or f"act_{act.id}"
        safe_stem = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]", "_", src.stem).strip("_") or "dance"
        custom_dir = get_paths().runtime_dir / "custom_motions"
        custom_dir.mkdir(parents=True, exist_ok=True)
        dst = custom_dir / f"{safe_code}_{safe_stem}.npz"
        if src.resolve() != dst.resolve():
            tmp = dst.with_name(f".{dst.name}.tmp")
            shutil.copy2(src, tmp)
            tmp.replace(dst)
        self.state.action_repo.bind_motion_file(act.id, str(dst))
        self.state.bus.publish(StudioEvent.ACTION_LIB_UPDATED, act.id)
        self.state.bus.publish(StudioEvent.TIMELINE_UPDATED, None)
        self.state.notify(f"已为动作「{label}」绑定预览舞蹈 {src.name}", "ok")

    def _edit_action(self, act: ActionEntity) -> None:
        dlg = UDialog(f"编辑动作 [{act.no}]", width=400, height=270, confirm_text="保存", parent=self)
        form = QFormLayout()
        n_ed = QLineEdit(act.name, dlg)
        c_ed = QLineEdit(act.lrmp_code, dlg)
        d_sp = UInputNumber(act.duration, 0.5, 300.0, 0.5, 1, "s", dlg)
        bound = has_bound_npz(act)
        bind_lbl = QLabel(Path(act.motion_file_path).name if bound else "默认预览舞蹈", dlg)
        bind_lbl.setStyleSheet(f"color: {C_ACCENT if bound else C_TEXT_2}; font-size: 11px;")
        form.addRow("动作名称", n_ed)
        form.addRow("动作代号", c_ed)
        form.addRow("持续时长", d_sp)
        form.addRow("预览舞蹈", bind_lbl)
        reset_flag = [False]
        if bound and act.id is not None:
            clr_btn = UButton("恢复默认舞蹈", variant="ghost", size="xs", parent=dlg)
            clr_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            def _mark_reset() -> None:
                reset_flag[0] = True
                bind_lbl.setText("默认预览舞蹈（保存后生效）")
                clr_btn.setEnabled(False)
            clr_btn.clicked.connect(_mark_reset)
            form.addRow("", clr_btn)
        dlg.body_layout.addLayout(form)
        if dlg.exec():
            act.name = n_ed.text().strip() or act.name
            act.lrmp_code = c_ed.text().strip().upper() or act.lrmp_code
            act.duration = d_sp.value()
            self.state.action_repo.upsert_action(act)
            if reset_flag[0] and act.id is not None:
                res_act = self.state.action_repo.bind_motion_file(act.id, "")
                if res_act is not None:
                    act.motion_file_path = res_act.motion_file_path
            self.state.bus.publish(StudioEvent.ACTION_LIB_UPDATED, act.id)
            self.state.bus.publish(StudioEvent.TIMELINE_UPDATED, None)
            self.state.notify(f"已更新动作 {act.name}", "ok")
