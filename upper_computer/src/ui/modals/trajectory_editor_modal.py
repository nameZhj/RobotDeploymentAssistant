# @file: src/ui/modals/trajectory_editor_modal.py
# @brief: Clean ROS-aligned waypoint editor dialog with per-waypoint heading control, 2D map drawing, and HTTP upload.
# @exports: TrajectoryEditorModal

from __future__ import annotations

import copy
import json
import math
from typing import List, Optional
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QVBoxLayout, QWidget

from src.core.event_bus import StudioEvent
from src.domain.trajectory_entities import ControlPoint2D, TrajectoryEntity
from src.math.trajectory_sampler import sample_trajectory_50fps
from src.network.fleet_selection_store import get_fleet_selection_store
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import TaskHandle, run_in_background
from src.ui.design_system.tokens import C_SHEET, C_SHEET_DIVIDER, C_SHEET_EMPHASIS, C_SHEET_TEXT_2, FONT_MONO
from src.ui.design_system.u_buttons import UBadge, UButton, USegmented
from src.ui.design_system.u_dialog import UDialog, show_confirm_dialog
from src.ui.design_system.u_inputs import UInputNumber, USelect
from src.ui.modals.teleop_waypoint_helper import TeleopWaypointPanel
from src.ui.modals.trajectory_draw_canvas import TrajectoryDrawCanvas


class TrajectoryEditorModal(UDialog):
    """Waypoint & navigation-goal editor with per-point heading control aligned with ROS execution."""

    def __init__(
        self,
        state: StudioStateService,
        traj: Optional[TrajectoryEntity] = None,
        initial_points: Optional[List[ControlPoint2D]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            title="编辑航点路线" if traj else "新建航点路线",
            width=1020, height=660, confirm_text="确认保存", cancel_text="取消", parent=parent,
            help_text="点击地图选中航点并拖拽黄色箭头或右侧输入角度修改朝向；也可开启「遥控打点」实机移动按回车键快捷打点。",
        )
        self.state = state
        groups = state.list_groups()
        default_gid = groups[0].id if groups else 1
        default_no = state.traj_repo.next_trajectory_no(1)
        self._is_existing = traj is not None and traj.id is not None
        cur_map_id = state.scene.active_map_id
        self.traj = copy.deepcopy(traj) if traj is not None else TrajectoryEntity(
            group_id=default_gid or 1, map_id=cur_map_id, no=default_no,
            name=state.traj_repo.next_trajectory_name("导航到点", map_id=cur_map_id, filter_by_map=True),
            duration=6.0, control_points=copy.deepcopy(initial_points) if initial_points else [], interpolation_mode="linear",
        )
        self.saved_traj: Optional[TrajectoryEntity] = None

        row = QHBoxLayout()
        row.setSpacing(10)
        left_col = QVBoxLayout()
        left_col.setSpacing(6)
        tools = QHBoxLayout()
        self.tool_seg = USegmented(["点击落点", "拖拽调整"], default="点击落点", parent=self)
        self.tool_seg.currentChanged.connect(self._on_tool_changed)
        tools.addWidget(self.tool_seg)
        self.teleop_btn = UButton("遥控打点", variant="device", size="xs", parent=self)
        self.teleop_btn.setCheckable(True)
        self.teleop_btn.toggled.connect(self._on_teleop_toggled)
        undo_btn = UButton("撤销一点", variant="default", size="xs", icon_name="undo", parent=self)
        undo_btn.clicked.connect(lambda: self.canvas.undo_point())
        clr_btn = UButton("清空", variant="danger", size="xs", icon_name="trash", parent=self)
        clr_btn.clicked.connect(lambda: self.canvas.clear_points())
        tools.addStretch(1); tools.addWidget(self.teleop_btn); tools.addWidget(undo_btn); tools.addWidget(clr_btn)
        left_col.addLayout(tools)

        self.canvas = TrajectoryDrawCanvas(state, self.traj, self)
        self.canvas.pointsChanged.connect(self._recalc_metrics)
        self.canvas.pointSelected.connect(self._on_point_selected)
        left_col.addWidget(self.canvas, 1)
        row.addLayout(left_col, 1)

        right_card = QWidget(self)
        right_card.setProperty("paperSheet", True)
        right_card.setObjectName("WaypointPaperCard"); right_card.setFixedWidth(306)
        right_card.setStyleSheet(f"QWidget#WaypointPaperCard {{ background: {C_SHEET}; border: 1px solid {C_SHEET_DIVIDER}; border-radius: 3px; }}")
        rl = QVBoxLayout(right_card)
        rl.setContentsMargins(12, 10, 12, 10); rl.setSpacing(8)

        form = QFormLayout()
        form.setSpacing(8)
        self.name_edit = QLineEdit(self.traj.name, right_card); self.name_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.no_edit = QLineEdit(str(self.traj.no), right_card); self.no_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.no_edit.setStyleSheet(f"font-family: {FONT_MONO};")
        self.group_sel = USelect([(g.name, g.id) for g in groups] or [("默认分组", 1)], right_card)
        self.group_sel.set_current_data(self.traj.group_id)

        self.sel_wp_lbl = QLabel("未选中航点", right_card)
        self.sel_wp_lbl.setStyleSheet(f"color: {C_SHEET_EMPHASIS}; font-family: {FONT_MONO}; font-size: 11px; font-weight: 700; border: none;")
        self.wp_yaw_deg_spin = UInputNumber(0.0, -180.0, 180.0, 5.0, 1, unit="°", parent=right_card, paper=True)
        self.wp_yaw_deg_spin.valueChanged.connect(self._on_wp_yaw_deg_changed)
        self.align_yaw_btn = UButton("沿路线方向", variant="ghost", size="xs", parent=right_card, paper=True)
        self.align_yaw_btn.clicked.connect(self._on_align_selected_yaw)
        yaw_row = QHBoxLayout(); yaw_row.setSpacing(6); yaw_row.addWidget(self.wp_yaw_deg_spin, 1); yaw_row.addWidget(self.align_yaw_btn)

        last_yaw = self.traj.control_points[-1].yaw if self.traj.control_points else self.traj.end_yaw
        self.end_yaw_spin = UInputNumber(last_yaw, -6.28, 6.28, 0.1, 2, unit="rad", parent=right_card, paper=True); self.end_yaw_spin.hide()
        self.end_yaw_spin.valueChanged.connect(self._on_end_yaw_rad_changed)
        self.dur_spin = UInputNumber(self.traj.duration, 0.5, 300.0, 0.5, 1, unit="s", parent=right_card, paper=True)
        self.dur_spin.setToolTip("仅用于舞台预演条比例参考；机器人实际按到达目标点切换")
        for lbl_txt, w in [("路线名称", self.name_edit), ("路线编号", self.no_edit), ("归属分组", self.group_sel), ("选中航点", self.sel_wp_lbl), ("航点朝向", yaw_row), ("预演参考时长", self.dur_spin)]:
            form.addRow(lbl_txt, w)
        rl.addLayout(form)

        self.metrics_lbl = QLabel("航点数: 0 | 总航程: 0.00m", right_card)
        self.metrics_lbl.setStyleSheet(f"color: {C_SHEET_TEXT_2}; font-size: 11px; font-family: {FONT_MONO}; border: none;")
        rl.addWidget(self.metrics_lbl)
        self.csv_btn = UButton("查看航点数据", variant="default", size="xs", icon_name="file", parent=right_card, paper=True); self.csv_btn.clicked.connect(self._show_waypoints_dialog)
        rl.addWidget(self.csv_btn)
        btn_row2 = QHBoxLayout()
        self.http_btn = UButton("发送任务链测试", variant="device", size="xs", icon_name="upload", parent=right_card, paper=True); self.http_btn.clicked.connect(self._upload_http)
        self.del_btn = UButton("删除", variant="danger", size="xs", icon_name="trash", parent=right_card, paper=True); self.del_btn.setVisible(self._is_existing); self.del_btn.clicked.connect(self._on_delete)
        btn_row2.addWidget(self.http_btn); btn_row2.addWidget(self.del_btn)
        rl.addLayout(btn_row2)

        self.http_badge = UBadge("待下发", tone="neutral", parent=right_card)
        rl.addWidget(self.http_badge)
        self.teleop_panel = TeleopWaypointPanel(state, self, right_card)
        self.teleop_panel.livePoseChanged.connect(self.canvas.set_live_robot_pose)
        self.teleop_panel.targetLocked.connect(self.canvas.set_teleop_target_filter)
        self.teleop_panel.markPointRequested.connect(self._on_teleop_mark)
        self.teleop_panel.activeChanged.connect(self._sync_teleop_btn)
        rl.addWidget(self.teleop_panel)
        rl.addStretch(1)
        row.addWidget(right_card)

        self.body_layout.addLayout(row, 1)
        self.dur_spin.valueChanged.connect(lambda _v: self._sync_fields_and_preview())
        for b in (*self.tool_seg.findChildren(UButton), self.teleop_btn, undo_btn, clr_btn, self.align_yaw_btn, self.csv_btn, self.http_btn, self.del_btn, self.confirm_btn, self.cancel_btn):
            if b is not None:
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if self.confirm_btn:
            self.confirm_btn.clicked.disconnect()
            self.confirm_btn.clicked.connect(self._on_save)
        self._recalc_metrics()
        self._on_point_selected(self.canvas.selected_idx if self.canvas.selected_idx is not None else -1)
        if not state.live_poses.get_all_stage_poses(selected_only=True):
            store = get_fleet_selection_store()
            sel = set(store.get_selected_ids()) if store.get_robots() else None
            for r_ip in sorted({str(t.robot_ip).strip() for t in state.tracks if getattr(t, "robot_ip", "").strip() and (sel is None or t.target_id.strip().upper() in sel)}):
                run_in_background(lambda rip=r_ip: state.http_rpc.ensure_localization(rip, prepare_posture=False, allow_interrupt_mapping=False, wait_timeout_s=4.0, wait_for_planner=False), busy_text=None)

    def done(self, r: int) -> None:
        self.teleop_panel.stop_teleop(); self.canvas.cleanup(); super().done(r)

    def _on_teleop_toggled(self, checked: bool) -> None:
        if not self.teleop_panel.set_active(checked) and checked: self._sync_teleop_btn(False)

    def _sync_teleop_btn(self, active: bool) -> None:
        self.teleop_btn.blockSignals(True); self.teleop_btn.setChecked(active)
        self.teleop_btn.setText("退出遥控打点" if active else "遥控打点")
        self.teleop_btn.set_variant("primary" if active else "device"); self.teleop_btn.blockSignals(False)

    def _on_teleop_mark(self, x: float, y: float, yaw: float) -> None:
        self.canvas.append_waypoint(x, y, yaw, leveled_z=self.teleop_panel.latest_leveled_z)
        self.end_yaw_spin.blockSignals(True); self.end_yaw_spin.setValue(round(yaw, 4)); self.end_yaw_spin.blockSignals(False)
        self._recalc_metrics()

    def _on_tool_changed(self, txt: str) -> None:
        self.canvas.set_tool({"点击落点": "click", "拖拽调整": "move"}.get(txt, "click"))

    def _on_point_selected(self, idx: int) -> None:
        pts = self.traj.control_points
        valid = 0 <= idx < len(pts)
        self.wp_yaw_deg_spin.setEnabled(valid)
        self.align_yaw_btn.setEnabled(valid and len(pts) >= 2)
        if not valid:
            self.sel_wp_lbl.setText("未选中（点击画布中航点）")
            return
        role = "起点" if idx == 0 else ("终点" if idx == len(pts) - 1 else "途经点")
        self.sel_wp_lbl.setText(f"P{idx + 1} ({role})")
        deg = round(((math.degrees(pts[idx].yaw) + 180.0) % 360.0) - 180.0, 1)
        self.wp_yaw_deg_spin.blockSignals(True); self.wp_yaw_deg_spin.setValue(deg); self.wp_yaw_deg_spin.blockSignals(False)

    def _on_wp_yaw_deg_changed(self, deg: float) -> None:
        yaw_rad = math.radians(deg)
        self.canvas.set_selected_yaw(yaw_rad)
        if self.traj.control_points and self.canvas.selected_idx == len(self.traj.control_points) - 1:
            self.end_yaw_spin.blockSignals(True); self.end_yaw_spin.setValue(round(yaw_rad, 4)); self.end_yaw_spin.blockSignals(False)
        self._recalc_metrics()

    def _on_end_yaw_rad_changed(self, val: float) -> None:
        self.traj.end_yaw = float(val)
        if self.traj.control_points:
            self.traj.control_points[-1].yaw = float(val)
            self.traj.end_turn = True
            if self.canvas.selected_idx == len(self.traj.control_points) - 1:
                self._on_point_selected(self.canvas.selected_idx)
        self.canvas.refresh_preview()

    def _on_align_selected_yaw(self) -> None:
        if (sy := self.canvas.segment_yaw_for_selected()) is not None:
            self.canvas.set_selected_yaw(sy)
            if self.canvas.selected_idx is not None:
                self._on_point_selected(self.canvas.selected_idx)

    def _sync_fields_and_preview(self) -> None:
        self.traj.name = self.name_edit.text().strip() or "未命名航线"
        try:
            self.traj.no = int(self.no_edit.text().strip())
        except ValueError:
            pass
        self.traj.group_id = int(self.group_sel.current_data() or 1)
        self.traj.duration = max(0.5, self.dur_spin.value())
        if self.traj.control_points:
            self.traj.end_yaw = self.traj.control_points[-1].yaw
            self.traj.end_turn = True
        else:
            self.traj.end_yaw = self.end_yaw_spin.value()
        self.canvas.refresh_preview(); self._recalc_metrics()

    def _recalc_metrics(self) -> None:
        _, m = sample_trajectory_50fps(self.traj)
        n_wp = len(self.traj.control_points)
        end_txt = f"({self.traj.control_points[-1].x:.2f}, {self.traj.control_points[-1].y:.2f})" if n_wp else "(-)"
        self.metrics_lbl.setText(f"航点数:{n_wp} | 航程:{m.arc_length:.2f}m | 终点:{end_txt}")

    def _build_chain_payload(self, target_id: str, robot_ip: str) -> dict:
        pts = self.traj.control_points or [ControlPoint2D(0.0, 0.0, 0.0)]
        ox, oy, oyaw = self.state.stage_pose_to_ros(float(pts[0].x), float(pts[0].y), float(pts[0].yaw), target_id=target_id, leveled_z=pts[0].leveled_z)
        wps = []
        for p in pts:
            rx, ry, ryaw = self.state.stage_pose_to_ros(float(p.x), float(p.y), float(p.yaw), target_id=target_id, leveled_z=p.leveled_z)
            wps.append({"x": round(rx, 4), "y": round(ry, 4), "yaw": round(ryaw, 4)})
        return {
            "plan_id": str(self.traj.no), "target_id": target_id,
            "origin_pose": {"x": round(ox, 4), "y": round(oy, 4), "yaw": round(oyaw, 4)},
            "chain_nodes": [{"node_type": "trajectory", "title": self.traj.name, "waypoints": wps}],
        }

    def _show_waypoints_dialog(self) -> None:
        self._sync_fields_and_preview()
        dlg = UDialog("航点任务数据预览", width=520, height=360, confirm_text="关闭", cancel_text="", parent=self)
        sel_tid, sel_ip = self.teleop_panel.selected_target()
        tgt = sel_tid if sel_ip else (self.state.tracks[0].target_id if self.state.tracks else "A")
        ip = sel_ip or (self.state.tracks[0].robot_ip if self.state.tracks else "")
        txt = QPlainTextEdit(json.dumps(self._build_chain_payload(tgt, ip), ensure_ascii=False, indent=2), dlg)
        txt.setReadOnly(True); txt.setStyleSheet(f"font-family: {FONT_MONO}; font-size: 11px;")
        dlg.body_layout.addWidget(txt, 1); dlg.exec()

    def _upload_http(self) -> Optional[TaskHandle]:
        """Upload the waypoint chain to the robot in the background; badge updates when done."""
        self._sync_fields_and_preview()
        if not self.traj.control_points:
            self.http_badge.setText("请先在画布添加至少 1 个航点"); self.http_badge.set_tone("warn"); return None
        sel_tid, sel_ip = self.teleop_panel.selected_target()
        if sel_ip:
            tgt, ip = sel_tid, sel_ip
        else:
            st = get_fleet_selection_store(); sel = set(st.get_selected_ids()) if st.get_robots() else None
            pick = next((t for t in self.state.tracks if t.robot_ip and (sel is None or t.target_id.strip().upper() in sel)), None) or next((t for t in self.state.tracks if t.robot_ip), None)
            ip, tgt = (pick.robot_ip.strip(), pick.target_id) if pick else ("", "A")
        if not ip:
            self.http_badge.setText("未配置机器人地址"); self.http_badge.set_tone("warn"); return None
        payload = self._build_chain_payload(tgt, ip)
        self.http_badge.setText("发送中..."); self.http_badge.set_tone("accent")
        return run_in_background(
            lambda: self.state.http_rpc.upload_task_chain(ip, tgt, payload),
            on_done=self._on_upload_done, busy_text="正在发送轨迹任务链...", notifier=self.state.notify,
        )

    def _on_upload_done(self, res) -> None:
        self.http_badge.setText("已发送" if res.ok else "发送失败")
        self.http_badge.set_tone("ok" if res.ok else "warn")

    def _on_delete(self) -> None:
        if self.traj.id is None:
            return
        if show_confirm_dialog(
            self, "确认删除", f"删除航线「{self.traj.name}」将同步清除任务链关联节点，是否继续？",
            confirm_text="确认删除", cancel_text="取消", danger=True, tone="danger",
        ):
            self.state.traj_repo.delete_trajectory(self.traj.id); self.state.reload_all()
            self.state.bus.publish(StudioEvent.TRAJECTORY_LIB_UPDATED, self.traj.id)
            self.state.bus.publish(StudioEvent.TIMELINE_UPDATED, None); self.reject()

    def _on_save(self) -> None:
        was_existing = self.traj.id is not None
        self._sync_fields_and_preview()
        if self.traj.map_id is None:
            self.traj.map_id = self.state.scene.active_map_id
        self.traj.interpolation_mode = "linear"
        self.traj.name = self.state.traj_repo.ensure_unique_name(self.traj.name, exclude_id=self.traj.id, map_id=self.traj.map_id, filter_by_map=True)
        sel_tid, sel_ip = self.teleop_panel.selected_target()
        if (cur_lz := self.state.live_poses.get_robot_leveled_z(target_id=(sel_tid if sel_ip else ""), default=None)) is not None:
            for cp in self.traj.control_points:
                if cp.leveled_z is None: cp.leveled_z = round(float(cur_lz), 4)
        self.name_edit.setText(self.traj.name); sample_trajectory_50fps(self.traj)
        self.saved_traj = self.state.traj_repo.upsert_trajectory(self.traj); self.state.reload_all()
        self.state.bus.publish(StudioEvent.TRAJECTORY_LIB_UPDATED, self.saved_traj.id)
        if was_existing: self.state.bus.publish(StudioEvent.TIMELINE_UPDATED, None)
        self.state.notify(f"已保存航线 #{self.saved_traj.no} {self.saved_traj.name}", "ok"); self.accept()
