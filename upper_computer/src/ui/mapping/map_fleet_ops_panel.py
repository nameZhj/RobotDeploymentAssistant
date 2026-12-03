# @file: src/ui/mapping/map_fleet_ops_panel.py
# @brief: Multi-select CAS-HMD map distribution, AB->AC self-healing map switch, and formation relocalization panel.
# @exports: MapFleetOpsPanel

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget

from src.core.event_bus import StudioEvent
from src.network.fleet_selection_store import get_fleet_selection_store
from src.services.cas_hmd_dispatcher import get_cas_hmd_dispatcher
from src.services.host_cas_map_store import sanitize_map_id
from src.services.multi_robot_map_switch import build_formation_preset_poses, get_map_switch_coordinator
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import TaskHandle, run_in_background
from src.ui.common.fleet_checkbox_bar import FleetSelectionCheckboxBar
from src.ui.design_system.tokens import C_CARD, H_BTN_XS, LINE
from src.ui.design_system.u_buttons import UButton
from src.ui.design_system.u_dialog import show_confirm_dialog


class MapFleetOpsPanel(QFrame):
    """Sub-bar under map rotation controls providing global multi-select map distribution and AB->AC switch."""

    def __init__(self, state: StudioStateService, lib_dock: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.state = state
        self.lib_dock = lib_dock
        self._last_switch_info: Optional[Dict[str, Any]] = None
        self.setStyleSheet(f"MapFleetOpsPanel {{ background: {C_CARD}; border-bottom: 1px solid {LINE}; }}")

        vl = QVBoxLayout(self)
        vl.setContentsMargins(8, 4, 8, 4)
        vl.setSpacing(4)

        self.fleet_bar = FleetSelectionCheckboxBar(self)
        vl.addWidget(self.fleet_bar)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_distribute = UButton("下发地图", variant="default", size="xs", icon_name="upload", parent=self)
        self.btn_switch = UButton("多机切换地图", variant="primary", size="xs", icon_name="map", parent=self)
        self.btn_reloc = UButton("编队重定位", variant="default", size="xs", icon_name="target", parent=self)
        for btn in (self.btn_distribute, self.btn_switch, self.btn_reloc):
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedHeight(H_BTN_XS)
            row.addWidget(btn)
        row.addStretch(1)
        vl.addLayout(row)

        self.btn_distribute.clicked.connect(self._on_distribute)
        self.btn_switch.clicked.connect(self._on_preflight_switch)
        self.btn_reloc.clicked.connect(self._on_formation_reloc)

    def set_mapping_active(self, active: bool) -> None:
        enabled = not bool(active)
        self.fleet_bar.set_locked(bool(active), "建图中已锁定")
        for btn in (self.btn_distribute, self.btn_switch, self.btn_reloc):
            btn.setEnabled(enabled)

    def _selected_map_entity(self):
        ent = self.lib_dock._selected_entity() if hasattr(self.lib_dock, "_selected_entity") else None
        return ent or self.state.active_map

    def _map_id_and_path(self) -> tuple[str, str, Optional[Path]]:
        ent = self._selected_map_entity()
        if ent is None:
            raise ValueError("请先在左侧列表选择或加载一张场地地图")
        calib = getattr(ent, "calib_matrix", None)
        is_preview = isinstance(calib, dict) and bool(calib.get("onboard_preview_only"))
        raw_file = Path(ent.file_path) if ent.file_path else None
        pcd_p = None if is_preview else (raw_file if raw_file and raw_file.is_file() else None)
        raw_stem = raw_file.stem if (raw_file and raw_file.stem) else ent.name
        try:
            cid = sanitize_map_id(raw_stem)
        except ValueError:
            cid = sanitize_map_id(f"map_{ent.id or 1}")
        return cid, ent.name, pcd_p

    def _on_distribute(self) -> Optional[TaskHandle]:
        if getattr(self.state.slam_client.state, "active", False):
            self.state.notify("遥控建图进行中，请先结束建图", "warn"); return None
        try:
            cid, disp, pcd_p = self._map_id_and_path()
        except ValueError as ex:
            self.state.notify(str(ex), "warn"); return None
        sel_ids = get_fleet_selection_store().get_selected_ids()
        if not sel_ids:
            self.state.notify("请至少勾选一台目标机器人", "warn"); return None
        return run_in_background(
            lambda: get_cas_hmd_dispatcher().distribute(cid, sel_ids, display_name=disp, local_pcd_path=pcd_p),
            on_done=lambda res: self.state.notify(res.get("message", "下发完成"), "ok" if res.get("ok") else "warn"),
            on_error=lambda err: self.state.notify(f"地图下发异常: {err.splitlines()[0]}", "danger"),
            busy_widgets=[self.btn_distribute, self.btn_switch],
            busy_text=f"正在通过 CAS-HMD 向 {','.join(sel_ids)} 下发地图「{disp}」...",
            notifier=self.state.notify, button_labels={self.btn_distribute: "下发中..."},
        )

    def _on_preflight_switch(self) -> Optional[TaskHandle]:
        if getattr(self.state.slam_client.state, "active", False):
            self.state.notify("遥控建图进行中，请先结束建图后再切换地图", "warn"); return None
        try:
            cid, disp, pcd_p = self._map_id_and_path()
        except ValueError as ex:
            self.state.notify(str(ex), "warn"); return None
        sel_ids = get_fleet_selection_store().get_selected_ids()
        return run_in_background(
            lambda: get_map_switch_coordinator().preflight_switch(cid, selected_ids=sel_ids, display_name=disp, local_pcd_path=pcd_p),
            on_done=lambda pre: self._on_preflight_done(pre, pcd_p),
            on_error=lambda err: self.state.notify(f"切图预检异常: {err.splitlines()[0]}", "danger"),
            busy_widgets=[self.btn_switch, self.btn_distribute],
            busy_text=f"正在检测选中机群对地图「{disp}」的完整性...",
            notifier=self.state.notify, button_labels={self.btn_switch: "预检中..."},
        )

    def _on_preflight_done(self, pre: Dict[str, Any], pcd_p: Optional[Path]) -> None:
        if not pre.get("ok"):
            self.state.notify("; ".join(pre.get("blockers") or ["预检未通过"]), "danger")
            return
        missing = list(pre.get("missing_ids") or [])
        disp = str(pre.get("display_name") or pre.get("map_id") or "")
        if missing:
            ok_go = show_confirm_dialog(
                self, "缺图自愈确认",
                f"检测到已选机器人 [{', '.join(missing)}] 没有地图「{disp}」（或哈希版本不一致）。\n\n是否先通过 CAS-HMD 自动补发至缺图机器人，再同步切换全部选中机器人？",
                confirm_text="立即自动补发并同步切换", cancel_text="取消", tone="warn",
            )
            if not ok_go:
                return
        self._run_switch_exec(pre, pcd_p, allow_partial=False)

    def _run_switch_exec(self, pre: Dict[str, Any], pcd_p: Optional[Path], allow_partial: bool) -> None:
        run_in_background(
            lambda: get_map_switch_coordinator().execute_self_healing_switch(
                pre, auto_backfill=True, local_pcd_path=pcd_p, allow_partial_switch=allow_partial,
            ),
            on_done=lambda res: self._on_switch_done(res, pre, pcd_p),
            on_error=lambda err: self.state.notify(f"多机切图异常: {err.splitlines()[0]}", "danger"),
            busy_widgets=[self.btn_switch, self.btn_distribute, self.btn_reloc],
            busy_text="正在执行补发并原子切换机群地图...",
            notifier=self.state.notify, button_labels={self.btn_switch: "切换中..."},
        )

    def _on_switch_done(self, res: Dict[str, Any], pre: Dict[str, Any], pcd_p: Optional[Path]) -> None:
        if res.get("code") == "BACKFILL_FAILED" and res.get("partial_ready_ids"):
            ready = ", ".join(res["partial_ready_ids"])
            bad = ", ".join(res.get("failed_ids") or [])
            if show_confirm_dialog(
                self, "补发失败二次确认",
                f"向 [{bad}] 补发地图失败，默认已中止整组切图防止编队割裂。\n\n是否改为仅切换已持图机器人 [{ready}]？",
                confirm_text="仅切换已持图机器人", cancel_text="取消", danger=True, tone="danger",
            ):
                self._run_switch_exec(pre, pcd_p, allow_partial=True)
                return
        self._last_switch_info = res
        switched_ids = list(res.get("switched_ids") or [])
        if switched_ids:
            self.state.live_poses.clear_poses_for_targets(switched_ids, mark_needs_reloc=True)
        if res.get("ok"):
            ent = self._selected_map_entity()
            if ent is not None and ent.id is not None:
                self.state.switch_active_map(ent.id)
                self.state.bus.publish(StudioEvent.MAP_LIST_UPDATED, ent.id)
                self.state.bus.publish(StudioEvent.MAP_LOADED, ent.id)
        self.state.notify(res.get("message", "多机切图结束"), "ok" if res.get("ok") else "warn")

    def _on_formation_reloc(self) -> Optional[TaskHandle]:
        p = self.parentWidget()
        while p is not None and not hasattr(p, "_rot_helper"):
            p = p.parentWidget()
        if p is not None and getattr(getattr(p, "_rot_helper", None), "has_unsaved_changes", False):
            self.state.notify("地图校准尚未保存，请先点击「保存校准」后再执行编队重定位", "warn"); return None
        sel_ids = get_fleet_selection_store().get_selected_ids()
        if not sel_ids:
            self.state.notify("请先勾选需要重定位的机器人", "warn"); return None
        info = self._last_switch_info or {}
        cid = str(info.get("map_id") or "")
        exp_hash = str(info.get("expected_hash") or "")
        if not cid:
            try:
                cid, _, _ = self._map_id_and_path()
            except ValueError:
                cid = ""
        stage_poses = build_formation_preset_poses(sel_ids, tracks=self.state.tracks, min_sep_m=0.8)
        poses: Dict[str, Dict[str, float]] = {}
        for rid, sp in stage_poses.items():
            rx, ry, ryaw = self.state.stage_pose_to_ros(sp["x"], sp["y"], sp["yaw"], target_id=rid)
            poses[rid] = {"x": round(rx, 4), "y": round(ry, 4), "yaw": round(ryaw, 4)}
        return run_in_background(
            lambda: get_map_switch_coordinator().apply_formation_initial_poses(cid, exp_hash, poses),
            on_done=lambda res: self.state.notify(res.get("message", "重定位已下发"), "ok" if res.get("ok") else "warn"),
            on_error=lambda err: self.state.notify(f"编队重定位异常: {err.splitlines()[0]}", "danger"),
            busy_widgets=[self.btn_reloc], busy_text="正在下发编队初始站位并等待重定位收敛...",
            notifier=self.state.notify, button_labels={self.btn_reloc: "重定位中..."},
        )
