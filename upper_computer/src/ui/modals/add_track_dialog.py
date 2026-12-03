# @file: src/ui/modals/add_track_dialog.py
# @brief: Modal dialog for adding or editing a real robot timeline track with LRMP uniqueness validation.
# @exports: AddTrackDialog

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional
from PySide6.QtWidgets import QFormLayout, QLabel, QLineEdit, QWidget

from src.domain.track_entities import TrackEntity, default_target_alias, pick_track_color
from src.network.fleet_identity_guard import validate_unique_fleet_ips
from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.network_constants import is_wired_mgmt_ip
from src.network.robot_fleet_registry import get_fleet_registry
from src.services.studio_state_service import StudioStateService
from src.ui.design_system.tokens import C_DANGER, C_WARN
from src.ui.design_system.u_dialog import UDialog
from src.ui.design_system.u_inputs import UInputNumber, USelect


class AddTrackDialog(UDialog):
    """Modal dialog creating a Homepage-bound TrackEntity or editing an existing track."""

    def __init__(
        self,
        state: StudioStateService,
        parent: Optional[QWidget] = None,
        track: Optional[TrackEntity] = None,
    ) -> None:
        is_edit = track is not None
        super().__init__(
            "编辑机器人轨道" if is_edit else "添加机器人轨道",
            width=450,
            height=410 if not is_edit else 380,
            confirm_text="保存修改" if is_edit else "创建轨道",
            parent=parent,
        )
        self.state = state
        self._editing = copy.deepcopy(track) if track else None
        next_no = track.track_no if track else max((t.track_no for t in state.tracks), default=0) + 1
        alias = track.target_id if track else default_target_alias(next_no)

        form = QFormLayout()
        form.setSpacing(8)
        self.fleet_sel: Optional[USelect] = None

        if not is_edit:
            fleet = get_fleet_selection_store().get_robots() or get_fleet_registry().get_robots()
            existing_tids = {t.target_id.strip().upper() for t in state.tracks}
            items: List[tuple[str, Any]] = []
            first_avail_idx = -1
            for r in fleet:
                rid = str(r.get("id") or "").strip().upper()
                rip = str(r.get("ip") or "").strip()
                if not rid:
                    continue
                exists = rid in existing_tids
                ip_txt = rip or "未配置IP"
                label = f"{rid} ({ip_txt})" + (" [已有轨道]" if exists else "")
                if not exists and first_avail_idx < 0:
                    first_avail_idx = len(items)
                items.append((label, {"id": rid, "ip": rip, "exists": exists}))
            if not items:
                items = [("首页暂无机器人，请先在首页添加", None)]
            self.fleet_sel = USelect(items, self)
            if first_avail_idx >= 0:
                self.fleet_sel.setCurrentIndex(first_avail_idx)
            form.addRow("首页机器人", self.fleet_sel)

        self.name_edit = QLineEdit(track.name if track else f"G1-{next_no:02d}", self)
        self.target_edit = QLineEdit(alias, self)
        prefill_ip = track.robot_ip if track else get_fleet_registry().get_ip_map().get(alias.upper(), "")
        if not track and is_wired_mgmt_ip(prefill_ip):
            prefill_ip = ""
        self.ip_edit = QLineEdit(prefill_ip, self)
        self.ip_edit.setPlaceholderText("输入机器人无线地址（可留空）")
        if not is_edit:
            self.target_edit.setReadOnly(True)
            self.ip_edit.setReadOnly(True)

        self.model_sel = USelect([("G1-29DOF", "G1-29DOF"), ("G1-Edu", "G1-Edu")], self)
        if track:
            self.model_sel.set_current_data(track.robot_model)
        self.init_x = UInputNumber(track.init_x if track else (next_no - 1) * 1.2 - 1.8, -30.0, 30.0, 0.2, 2, "m", self)
        self.init_y = UInputNumber(track.init_y if track else 0.0, -30.0, 30.0, 0.2, 2, "m", self)
        self.init_yaw = UInputNumber(track.init_yaw if track else 1.5708, -6.28, 6.28, 0.1, 3, "rad", self)

        form.addRow("轨道名称", self.name_edit)
        form.addRow("机器人编号", self.target_edit)
        form.addRow("设备地址", self.ip_edit)
        form.addRow("机型", self.model_sel)
        form.addRow("初始 X", self.init_x)
        form.addRow("初始 Y", self.init_y)
        form.addRow("初始朝向", self.init_yaw)
        self.body_layout.addLayout(form)

        self.err_lbl = QLabel("", self)
        self.err_lbl.setWordWrap(True)
        self.err_lbl.setStyleSheet(f"color: {C_DANGER}; font-size: 11px;")
        self.body_layout.addWidget(self.err_lbl)

        if self.fleet_sel is not None:
            self.fleet_sel.currentIndexChanged.connect(self._on_fleet_robot_changed)
            self._on_fleet_robot_changed()

        if self.confirm_btn:
            self.confirm_btn.clicked.disconnect()
            self.confirm_btn.clicked.connect(self._on_submit)

    def _on_fleet_robot_changed(self) -> None:
        if self.fleet_sel is None:
            return
        meta = self.fleet_sel.current_data()
        if not isinstance(meta, dict):
            self.name_edit.setText("")
            self.target_edit.setText("")
            self.ip_edit.setText("")
            self.err_lbl.setStyleSheet(f"color: {C_WARN}; font-size: 11px;")
            self.err_lbl.setText("请先在主控首页「设备管理 / 扫描」添加机器人，再返回舞台创建轨道。")
            if self.confirm_btn:
                self.confirm_btn.setEnabled(False)
            return
        rid = str(meta.get("id") or "").strip().upper()
        rip = str(meta.get("ip") or "").strip()
        exists = bool(meta.get("exists"))
        self.target_edit.setText(rid)
        self.ip_edit.setText(rip)
        self.name_edit.setText(f"G1-{rid}")
        if exists:
            self.err_lbl.setStyleSheet(f"color: {C_WARN}; font-size: 11px;")
            self.err_lbl.setText(f"机器人 [{rid}] 已有轨道，请选择其他首页已添加但未入轨的机器人。")
            if self.confirm_btn:
                self.confirm_btn.setEnabled(False)
        else:
            self.err_lbl.setStyleSheet(f"color: {C_DANGER}; font-size: 11px;")
            self.err_lbl.setText("")
            if self.confirm_btn:
                self.confirm_btn.setEnabled(True)

    def _on_submit(self) -> None:
        if self._editing is None and self.fleet_sel is not None:
            meta = self.fleet_sel.current_data()
            if not isinstance(meta, dict) or meta.get("exists"):
                msg = "请选择首页已添加且尚未创建轨道的机器人"
                self.err_lbl.setStyleSheet(f"color: {C_DANGER}; font-size: 11px;")
                self.err_lbl.setText(msg)
                self.state.notify(msg, "warn")
                return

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
        tr.name = self.name_edit.text().strip() or f"G1-{tr.track_no:02d}"
        tr.target_id = self.target_edit.text().strip().upper() or default_target_alias(tr.track_no)
        tr.robot_ip = self.ip_edit.text().strip()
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
