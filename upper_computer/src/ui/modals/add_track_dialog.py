# @file: src/ui/modals/add_track_dialog.py
# @brief: Modal dialog for adding or editing a real robot timeline track with LRMP uniqueness validation.
# @exports: AddTrackDialog

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QFormLayout, QLabel, QLineEdit, QWidget

from src.domain.track_entities import TrackEntity, pick_track_color
from src.network.fleet_identity_guard import validate_unique_fleet_ips
from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.robot_fleet_registry import get_fleet_registry
from src.services.studio_state_service import StudioStateService
from src.ui.design_system.tokens import C_DANGER, C_WARN
from src.ui.design_system.u_dialog import UDialog
from src.ui.design_system.u_inputs import UInputNumber, USelect


class AddTrackDialog(UDialog):
    """Modal dialog creating a Homepage-bound TrackEntity or editing an existing track."""

    _fleetChangedSignal = Signal()

    def __init__(
        self,
        state: StudioStateService,
        parent: Optional[QWidget] = None,
        track: Optional[TrackEntity] = None,
    ) -> None:
        is_edit = track is not None
        super().__init__(
            "编辑机器人轨道" if is_edit else "添加机器人轨道",
            width=440,
            height=340,
            confirm_text="保存修改" if is_edit else "创建轨道",
            parent=parent,
        )
        self.state = state
        self._editing = copy.deepcopy(track) if track else None
        self._selected_ip: str = str(track.robot_ip or "").strip() if track else ""
        self._last_auto_name: str = ""
        self._cleaned = False
        self._last_mtime_ns: int = self._fleet_mtime_ns()
        next_no = track.track_no if track else max((t.track_no for t in state.tracks), default=0) + 1

        form = QFormLayout()
        form.setSpacing(8)
        self.name_edit = QLineEdit(track.name if track else f"G1-{next_no:02d}", self)
        self.robot_sel = USelect([], self)
        self.model_sel = USelect([("G1-29DOF", "G1-29DOF"), ("G1-Edu", "G1-Edu")], self)
        if track:
            self.model_sel.set_current_data(track.robot_model)
        self.init_x = UInputNumber(track.init_x if track else (next_no - 1) * 1.2 - 1.8, -30.0, 30.0, 0.2, 2, "m", self)
        self.init_y = UInputNumber(track.init_y if track else 0.0, -30.0, 30.0, 0.2, 2, "m", self)
        self.init_yaw = UInputNumber(track.init_yaw if track else 1.5708, -6.28, 6.28, 0.1, 3, "rad", self)

        form.addRow("轨道名称", self.name_edit)
        form.addRow("机器人编号", self.robot_sel)
        form.addRow("机型", self.model_sel)
        form.addRow("初始 X", self.init_x)
        form.addRow("初始 Y", self.init_y)
        form.addRow("初始朝向", self.init_yaw)
        self.body_layout.addLayout(form)

        self.err_lbl = QLabel("", self)
        self.err_lbl.setWordWrap(True)
        self.err_lbl.setStyleSheet(f"color: {C_DANGER}; font-size: 11px;")
        self.body_layout.addWidget(self.err_lbl)

        self.robot_sel.currentIndexChanged.connect(self._on_robot_selected)
        get_fleet_registry().reload()
        self._refresh_robot_choices()

        self._fleetChangedSignal.connect(self._refresh_robot_choices, Qt.ConnectionType.QueuedConnection)
        self._fleet_cb = lambda _snap: self._emit_fleet_changed()
        get_fleet_selection_store().subscribe(self._fleet_cb)
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(1000)
        self._sync_timer.timeout.connect(self._poll_fleet_file)
        self._sync_timer.start()
        self.finished.connect(self._cleanup_sync)
        self.destroyed.connect(self._cleanup_sync)

        if self.confirm_btn:
            self.confirm_btn.clicked.disconnect()
            self.confirm_btn.clicked.connect(self._on_submit)

    @staticmethod
    def _fleet_mtime_ns() -> int:
        try:
            st = get_fleet_registry().storage_file.stat()
            return int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
        except OSError:
            return -1

    def _emit_fleet_changed(self) -> None:
        try:
            self._fleetChangedSignal.emit()
        except RuntimeError:
            pass

    def _poll_fleet_file(self) -> None:
        mtime = self._fleet_mtime_ns()
        if mtime != self._last_mtime_ns:
            self._last_mtime_ns = mtime
            get_fleet_registry().reload()
            self._refresh_robot_choices()

    def _cleanup_sync(self, *_args: Any) -> None:
        if self._cleaned:
            return
        self._cleaned = True
        try:
            self._sync_timer.stop()
        except RuntimeError:
            pass
        get_fleet_selection_store().unsubscribe(self._fleet_cb)

    def _refresh_robot_choices(self) -> None:
        prev_meta = self.robot_sel.current_data()
        prev_id = str(prev_meta.get("id") or "").strip().upper() if isinstance(prev_meta, dict) else ""
        if not prev_id and self._editing is not None:
            prev_id = str(self._editing.target_id or "").strip().upper()

        fleet = get_fleet_selection_store().get_robots() or get_fleet_registry().get_robots()
        edit_id = self._editing.id if self._editing is not None else None
        used_tids = {
            t.target_id.strip().upper()
            for t in self.state.tracks
            if edit_id is None or t.id != edit_id
        }
        items: List[tuple[str, Any]] = []
        seen: set[str] = set()
        first_avail_idx = -1
        for r in fleet:
            rid = str(r.get("id") or "").strip().upper()
            if not rid or rid in seen:
                continue
            seen.add(rid)
            rip = str(r.get("ip") or "").strip()
            exists = rid in used_tids
            label = f"{rid} [已有轨道]" if exists else rid
            if not exists and first_avail_idx < 0:
                first_avail_idx = len(items)
            items.append((label, {"id": rid, "ip": rip, "exists": exists}))

        if self._editing is not None:
            cur_tid = str(self._editing.target_id or "").strip().upper()
            if cur_tid and cur_tid not in seen:
                items.insert(0, (f"{cur_tid} [当前轨道]", {"id": cur_tid, "ip": str(self._editing.robot_ip or "").strip(), "exists": False}))
                if first_avail_idx >= 0:
                    first_avail_idx += 1

        if not items:
            items = [("首页暂无机器人，请先在首页添加", None)]

        target_idx = 0
        if prev_id:
            matched = next((i for i, (_lbl, m) in enumerate(items) if isinstance(m, dict) and m.get("id") == prev_id), -1)
            if matched >= 0:
                target_idx = matched
            elif first_avail_idx >= 0:
                target_idx = first_avail_idx
        elif first_avail_idx >= 0:
            target_idx = first_avail_idx

        self.robot_sel.blockSignals(True)
        self.robot_sel.clear()
        for lbl, data in items:
            self.robot_sel.addItem(lbl, data)
        if 0 <= target_idx < self.robot_sel.count():
            self.robot_sel.setCurrentIndex(target_idx)
        self.robot_sel.blockSignals(False)
        self._on_robot_selected()

    def _on_robot_selected(self) -> None:
        meta = self.robot_sel.current_data()
        if not isinstance(meta, dict):
            self._selected_ip = ""
            if self._editing is None:
                self.name_edit.setText("")
                self._last_auto_name = ""
            self.err_lbl.setStyleSheet(f"color: {C_WARN}; font-size: 11px;")
            self.err_lbl.setText("请先在首页添加机器人，列表将自动同步。")
            if self.confirm_btn:
                self.confirm_btn.setEnabled(False)
            return

        rid = str(meta.get("id") or "").strip().upper()
        rip = str(meta.get("ip") or "").strip() or get_fleet_registry().get_ip_map().get(rid, "")
        if not rip and self._editing is not None and rid == str(self._editing.target_id or "").strip().upper():
            rip = str(self._editing.robot_ip or "").strip()
        self._selected_ip = rip
        exists = bool(meta.get("exists"))

        if self._editing is None:
            cur_name = self.name_edit.text().strip()
            auto_name = f"G1-{rid}"
            if not cur_name or cur_name == self._last_auto_name or cur_name.startswith("G1-0"):
                self.name_edit.setText(auto_name)
                self._last_auto_name = auto_name

        if exists:
            self.err_lbl.setStyleSheet(f"color: {C_WARN}; font-size: 11px;")
            self.err_lbl.setText(f"机器人 [{rid}] 已有轨道，请选择其他尚未入轨的机器人。")
            if self.confirm_btn:
                self.confirm_btn.setEnabled(False)
        else:
            self.err_lbl.setStyleSheet(f"color: {C_DANGER}; font-size: 11px;")
            self.err_lbl.setText("")
            if self.confirm_btn:
                self.confirm_btn.setEnabled(True)

    def _on_submit(self) -> None:
        meta = self.robot_sel.current_data()
        if not isinstance(meta, dict) or meta.get("exists"):
            msg = "请选择首页已添加且尚未创建轨道的机器人"
            self.err_lbl.setStyleSheet(f"color: {C_DANGER}; font-size: 11px;")
            self.err_lbl.setText(msg)
            self.state.notify(msg, "warn")
            return

        rid = str(meta.get("id") or "").strip().upper()
        rip = str(meta.get("ip") or "").strip() or get_fleet_registry().get_ip_map().get(rid, "") or self._selected_ip
        if not rip and self._editing is not None and rid == str(self._editing.target_id or "").strip().upper():
            rip = str(self._editing.robot_ip or "").strip()

        if self._editing is not None:
            tr = self._editing
        else:
            next_no = max((t.track_no for t in self.state.tracks), default=0) + 1
            tr = TrackEntity(
                task_id=self.state.task.id or 1,
                track_no=next_no,
                robot_id=f"g1_{next_no:02d}",
                color_hex=pick_track_color(next_no),
            )
        tr.name = self.name_edit.text().strip() or f"G1-{rid}"
        tr.target_id = rid
        tr.robot_ip = rip
        tr.robot_model = str(self.model_sel.current_data() or "G1-29DOF")
        tr.init_x = self.init_x.value()
        tr.init_y = self.init_y.value()
        tr.init_yaw = self.init_yaw.value()

        if tr.robot_ip:
            fleet_rows = [
                r for r in get_fleet_registry().get_robots()
                if str(r.get("id") or "").strip().upper() != tr.target_id.upper()
            ] + [
                {"id": t.target_id, "ip": t.robot_ip}
                for t in self.state.tracks
                if (self._editing is None or t.id != self._editing.id) and t.target_id.upper() != tr.target_id.upper()
            ] + [{"id": tr.target_id, "ip": tr.robot_ip}]
            ok_ip, err_ip = validate_unique_fleet_ips(fleet_rows)
            if not ok_ip:
                self.err_lbl.setText(err_ip)
                self.state.notify(err_ip, "err")
                return

        try:
            saved = self.state.upsert_track_validated(tr)
        except ValueError as exc:
            self.err_lbl.setText(str(exc))
            self.state.notify(str(exc), "err")
            return
        verb = "更新" if self._editing else "添加"
        self.state.notify(f"已{verb}轨道 {saved.name} [{saved.target_id}]", "ok")
        self.accept()
