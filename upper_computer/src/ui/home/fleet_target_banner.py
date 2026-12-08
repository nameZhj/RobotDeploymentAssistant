# @file: src/ui/home/fleet_target_banner.py
# @brief: Top fleet target banner with multi-select anti-race barrier, 4s health polling, Ctrl+1..9/A shortcuts, and Studio sync.
# @exports: FleetTargetBanner

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QFrame, QHBoxLayout, QLabel, QLayout,
    QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QTextEdit, QVBoxLayout, QWidget,
)

from backend.http_lower_bridge import http_lower_bridge
from src.network.robot_fleet_registry import get_fleet_registry
from src.services.home_conn_ops import confirm_fleet_identity_op, get_fleet_snapshot_op, save_fleet_op
from src.services.ai_log_reporter import get_ai_log_reporter
from src.services.robot_ip_discovery_service import format_robot_upsert_feedback
from src.services.studio_launcher import notify_studio_fleet_updated
from src.ui.common.async_task import run_in_background
from src.ui.home.fleet_robot_card import FleetRobotCard
from src.ui.home.fleet_state_model import FleetStateModel
from src.ui.home.home_modals import HomeAddRobotModal
from src.ui.home.home_overlays import HelpBubbleIcon

_HELP_TEXT = (
    "操作指南\n"
    "设备管理：添加并选择机器人即可直接控制；如需调整设备连接设置，请进入设置中的「运维与调试中心」。\n"
    "目标编队：左键单选 / Ctrl+左键多选 / Ctrl+A 全选\n"
    "姿态控制：1 解锁站立 / 2 激活步态 / 空格 全队急停（按 1 解锁站立或点卡片复位解除；趴下卸力仅支持点击按钮确认）\n"
    "移动转向：W/A/S/D 移动，Q/E 原地转向（按住连续移动）"
)


def _clear_layout(lay: QLayout) -> None:
    while lay.count() > 0:
        item = lay.takeAt(0)
        if (w := item.widget()) is not None:
            w.setParent(None)
            w.deleteLater()


def _mk_btn(parent: QWidget, text: str, tip: str, slot: Any, home_btn: str = "") -> QPushButton:
    btn = QPushButton(text, parent)
    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    btn.setToolTip(tip)
    if home_btn:
        btn.setProperty("homeBtn", home_btn)
    btn.clicked.connect(slot)
    return btn


class FleetTargetBanner(QFrame):
    """Top horizontal fleet selection & health monitor banner mirroring .ctrl-target-banner."""

    selectionChanged, fleetChanged = Signal(list), Signal(list)
    healthUpdated, terminalLog = Signal(int, int), Signal(str, str)
    _registryExternalChanged = Signal()

    def __init__(self, toast_mgr: Optional[Any] = None, parent: Optional[QWidget] = None, auto_start: bool = True) -> None:
        super().__init__(parent)
        self._toast_mgr, self._closing = toast_mgr, False
        self._state = FleetStateModel()
        self._health_poll_inflight = False
        self._add_modal: Optional[HomeAddRobotModal] = None

        self.setObjectName("FleetTargetBanner")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet("QFrame#FleetTargetBanner { background-color: #111827; border: 1px solid rgba(59, 130, 246, 51); border-radius: 10px; }")
        root = QVBoxLayout(self); root.setContentsMargins(14, 10, 14, 10); root.setSpacing(10)
        hdr = QHBoxLayout(); hdr.setSpacing(10)
        title = QLabel("控制目标与编队", self); title.setStyleSheet("font-size: 14px; font-weight: 700; color: #f9fafb;")
        hdr.addWidget(title); hdr.addStretch(1)

        pill = QFrame(self); pill.setStyleSheet("QFrame { background: rgba(15, 23, 42, 184); border: 1px solid rgba(255, 255, 255, 26); border-radius: 14px; }")
        p_lay = QHBoxLayout(pill); p_lay.setContentsMargins(10, 4, 10, 4); p_lay.setSpacing(6)
        dot = QFrame(pill); dot.setFixedSize(8, 8); dot.setStyleSheet("QFrame { background: #10b981; border: none; border-radius: 4px; }")
        self._summary_lbl = QLabel("已选: 无", pill); self._summary_lbl.setStyleSheet("color: #cbd5e1; font-size: 12px; background: transparent; border: none;")
        p_lay.addWidget(dot); p_lay.addWidget(self._summary_lbl)

        self._btn_select_all = _mk_btn(self, "全选", "全选 (Ctrl+A)", self.toggle_select_all)
        self._btn_add = _mk_btn(self, "添加机器人", "添加机器人", self.open_add_robot_modal, home_btn="primary")
        for w in (pill, self._btn_select_all, self._btn_add, HelpBubbleIcon(_HELP_TEXT, align_right=True, parent=self)):
            hdr.addWidget(w)
        root.addLayout(hdr)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True); self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFixedHeight(92)
        self._scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
        self._flow_host = QWidget(self._scroll)
        self._flow_lay = QHBoxLayout(self._flow_host); self._flow_lay.setContentsMargins(0, 2, 0, 4); self._flow_lay.setSpacing(10)
        self._scroll.setWidget(self._flow_host)
        root.addWidget(self._scroll)

        self._registry = get_fleet_registry()
        self._registryExternalChanged.connect(self.sync_from_registry, Qt.ConnectionType.QueuedConnection)
        self._reg_cb = lambda _snap: (None if self._closing else self._registryExternalChanged.emit())
        self._registry.subscribe(self._reg_cb)

        self._health_timer = QTimer(self); self._health_timer.setInterval(4000)
        self._health_timer.timeout.connect(lambda: self.refresh_fleet_health(True))
        self.sync_from_registry()
        if auto_start:
            self._health_timer.start(); QTimer.singleShot(0, lambda: self.refresh_fleet_health(False))
        self.destroyed.connect(self.cleanup)

    @property
    def fleet(self) -> List[Dict[str, Any]]: return self._state.fleet
    @property
    def selected_targets(self) -> set[str]: return self._state.selected_targets
    @property
    def health_map(self) -> Dict[str, Dict[str, Any]]: return self._state.health_map
    @property
    def _selection_edit_seq(self) -> int: return self._state.selection_edit_seq
    @property
    def _saving_selection_count(self) -> int: return self._state.saving_selection_count

    def sync_from_registry(self) -> None:
        if self._closing or self._state.saving_selection_count > 0: return
        snap = get_fleet_snapshot_op(); self._state.default_port = int(snap.get("default_port") or 8090)
        changed, sel_changed = self._state.apply_backend_sync(snap.get("robots"), selected_list=snap.get("selected"), force_replace=True)
        if changed or not self._flow_lay.count(): self.render_target_cards()
        if changed: self.fleetChanged.emit([dict(r) for r in self._state.fleet])
        if sel_changed: self.selectionChanged.emit(self.get_effective_selected_robots())

    def get_effective_selected_robots(self) -> List[str]: return self._state.effective_selected()
    def get_targets_map(self) -> Dict[str, Dict[str, Any]]: return self._state.targets_map()
    def get_selection_summary_text(self) -> str: return self._state.summary_text()
    def get_command_prefix_text(self) -> str: return self._state.command_prefix()
    def _dec_saving(self) -> None: self._state.saving_selection_count = max(0, self._state.saving_selection_count - 1)

    def _save_stored_fleet(self, rebind_identity: Optional[tuple[str, str]] = None) -> None:
        self._state.selection_edit_seq += 1
        self._state.saving_selection_count += 1
        robots_snap, sel_snap = [dict(r) for r in self._state.fleet], sorted(self._state.selected_targets)
        run_in_background(
            lambda: (save_fleet_op(robots_snap, sel_snap, rebind_identity=rebind_identity), notify_studio_fleet_updated())[0],
            on_done=lambda _r: self._on_save_done(_r),
            on_error=lambda msg: (self._dec_saving(), self.terminalLog.emit("error", f"[HTTP FLEET] 机队配置保存失败: {msg}")),
        )

    def _on_save_done(self, res: Any) -> None:
        self._dec_saving()
        if isinstance(res, dict) and res.get("success") is False:
            msg = str(res.get("msg") or "机队配置保存失败")
            self.terminalLog.emit("error", f"[HTTP FLEET] {msg}"); self._toast(msg, "error")

    def _commit_change(self, emit_fleet: bool, log_msg: str, rebind_identity: Optional[tuple[str, str]] = None) -> None:
        self._save_stored_fleet(rebind_identity=rebind_identity)
        self.render_target_cards()
        if emit_fleet: self.fleetChanged.emit([dict(r) for r in self._state.fleet])
        self.selectionChanged.emit(self.get_effective_selected_robots())
        self.terminalLog.emit("system", log_msg)

    def handle_card_click(self, robot_id: str, is_multi: bool) -> None:
        changed, msg = self._state.click_robot(robot_id, is_multi)
        if msg: self.terminalLog.emit("system", msg)
        if changed: self._commit_change(False, f"[TARGET] 控制目标已切换: {self.get_selection_summary_text()}")

    def toggle_select_all(self) -> None:
        changed, msg = self._state.toggle_select_all()
        if msg: self.terminalLog.emit("system", msg)
        if changed: self._commit_change(False, f"[TARGET] 控制目标已切换: {self.get_selection_summary_text()}")

    def select_by_index(self, index: int) -> bool:
        if 0 <= index < len(self._state.fleet):
            self.handle_card_click(self._state.fleet[index]["id"], False); return True
        return False

    def handle_shortcut_key(self, key: int, modifiers: Qt.KeyboardModifier) -> bool:
        if not (modifiers & Qt.KeyboardModifier.ControlModifier) or (modifiers & Qt.KeyboardModifier.AltModifier):
            return False
        if QApplication.activeModalWidget() is not None or isinstance(QApplication.focusWidget(), (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
            return False
        if key == Qt.Key.Key_A: self.toggle_select_all(); return True
        return self.select_by_index(int(key - Qt.Key.Key_1)) if Qt.Key.Key_1 <= key <= Qt.Key.Key_9 else False

    def open_add_robot_modal(self) -> None:
        if self._add_modal is None: self._add_modal = HomeAddRobotModal(self._toast_mgr, self)
        self._add_modal.prepare_for_fleet(self._state.fleet, self._state.default_port)
        if self._add_modal.exec() and (r := self._add_modal.result_robot):
            self.add_robot(r["id"], r["ip"], r["port"], r.get("uuid", ""), r.get("health"))

    def add_robot(self, robot_id: str, ip: str, port: Optional[int] = None, robot_uuid: str = "", health: Optional[Dict[str, Any]] = None) -> None:
        info = self._state.upsert_robot_by_id(robot_id, ip, port, health=health)
        toast_msg, log_msg = format_robot_upsert_feedback(info)
        self._commit_change(True, log_msg, rebind_identity=(info["id"], robot_uuid) if robot_uuid else None)
        self._toast(toast_msg, "success" if info["action"] != "unchanged" else "info")
        self.refresh_fleet_health(False)

    def update_robot_endpoint(self, old_id: Optional[str], new_id: str, ip: str, port: Optional[int] = None) -> None:
        rid, use_port = self._state.update_robot_endpoint(old_id, new_id, ip, port)
        act = "更新" if old_id else "添加"
        self._commit_change(True, f"[HTTP FLEET] 已{act}机器人 [{rid}] -> http://{ip.strip()}:{use_port}")
        self.refresh_fleet_health(False)

    def remove_robot(self, robot_id: str) -> None:
        self._state.remove_robot(robot_id)
        self._commit_change(True, f"[HTTP FLEET] 已移除机器人: [{robot_id}] (当前共 {len(self._state.fleet)} 台)")

    def _run_card_op(self, fn: Callable[[], Dict[str, Any]], fallback: str, ok_kind: str) -> None:
        run_in_background(
            fn, on_done=lambda r: (self._toast(r.get("msg", fallback), ok_kind if r.get("ok") else "error"), self.refresh_fleet_health(True)),
        )

    def confirm_robot_identity(self, robot_id: str) -> None:
        self._run_card_op(lambda: confirm_fleet_identity_op(robot_id), "身份已确认", "success")

    def clear_robot_estop(self, robot_id: str) -> None:
        tmap = self.get_targets_map()
        self._run_card_op(lambda: http_lower_bridge.clear_estop(robot_id, tmap), "已复位急停", "info")

    def refresh_fleet_health(self, silent: bool = True) -> None:
        if self._closing or self._health_poll_inflight:
            return
        if not self._state.fleet:
            return self.healthUpdated.emit(0, 0)
        self._health_poll_inflight = True
        req_seq, fleet_snap = self._state.selection_edit_seq, [dict(r) for r in self._state.fleet]
        run_in_background(
            lambda: http_lower_bridge.check_fleet_health(fleet_snap),
            on_done=lambda res: self._on_health_result(req_seq, silent, res),
            on_error=lambda _e: setattr(self, "_health_poll_inflight", False),
        )

    def _on_health_result(self, req_seq: int, silent: bool, res: Any) -> None:
        self._health_poll_inflight = False
        if self._closing or not isinstance(res, dict) or not isinstance(res.get("robots"), dict): return
        if self._state.saving_selection_count == 0 and req_seq == self._state.selection_edit_seq:
            changed, sel_changed = self._state.apply_backend_sync(res.get("fleet"), res.get("rebound"), res.get("selected"))
            if changed: self.fleetChanged.emit([dict(r) for r in self._state.fleet])
            if sel_changed: self.selectionChanged.emit(self.get_effective_selected_robots())
        self._state.health_map = dict(res["robots"]); self.render_target_cards()
        get_ai_log_reporter().update_fleet_connectivity(self._state.health_map, self.get_targets_map())
        online_cnt = sum(1 for h in self._state.health_map.values() if isinstance(h, dict) and h.get("online"))
        self.healthUpdated.emit(online_cnt, len(self._state.fleet))
        if not silent:
            self.terminalLog.emit("system", f"[HTTP HEALTH] 局域网在线检测完成: {online_cnt}/{len(self._state.fleet)} 台在线")

    def _set_select_all_ui(self, enabled: bool, is_all: bool) -> None:
        self._btn_select_all.setEnabled(enabled)
        self._btn_select_all.setText("取消全选" if (enabled and is_all) else "全选")
        self._btn_select_all.setProperty("homeBtn", "primary" if (enabled and is_all) else "")
        self._btn_select_all.style().polish(self._btn_select_all)

    def render_target_cards(self) -> None:
        _clear_layout(self._flow_lay)
        if not self._state.fleet:
            empty = QWidget(self._flow_host); el = QVBoxLayout(empty); el.setAlignment(Qt.AlignmentFlag.AlignCenter)
            for txt, css in (("暂无在线机器人", "color: #f9fafb; font-size: 13px; font-weight: 600;"), ("点击扫描、添加机器人，或在运维中心管理设备", "color: #6b7280; font-size: 12px;")):
                lbl = QLabel(txt, empty); lbl.setAlignment(Qt.AlignmentFlag.AlignCenter); lbl.setStyleSheet(css); el.addWidget(lbl)
            self._flow_lay.addWidget(empty, 1); self._set_select_all_ui(False, False); self._summary_lbl.setText("已选: 无")
        else:
            eff = set(self.get_effective_selected_robots())
            for idx, robot in enumerate(self._state.fleet):
                rid = robot["id"]
                card = FleetRobotCard(robot, idx, rid in eff, self._state.health_map.get(rid), self._flow_host)
                card.cardClicked.connect(self.handle_card_click); card.removeRequested.connect(self.remove_robot)
                card.confirmIdentityRequested.connect(self.confirm_robot_identity); card.clearEstopRequested.connect(self.clear_robot_estop)
                self._flow_lay.addWidget(card)
            self._flow_lay.addStretch(1); self._set_select_all_ui(True, len(eff) == len(self._state.fleet))
            self._summary_lbl.setText(f"已选: {self.get_selection_summary_text()}")
        self._sync_scroll_height(); QTimer.singleShot(0, self._sync_scroll_height)

    def _sync_scroll_height(self) -> None:
        if self._closing: return
        heights = [w.sizeHint().height() for i in range(self._flow_lay.count()) if (w := self._flow_lay.itemAt(i).widget()) is not None]
        needed = max(heights, default=80) + 6
        vp_w = max(1, self._scroll.viewport().width())
        if self._flow_host.sizeHint().width() > vp_w or self._scroll.horizontalScrollBar().isVisible():
            needed += max(14, self._scroll.horizontalScrollBar().sizeHint().height()) + 2
        if needed > 192:
            self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded); target_h = 192
        else:
            self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff); target_h = max(92, needed)
        if self._scroll.height() != target_h:
            self._scroll.setFixedHeight(target_h); self.updateGeometry()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event); self._sync_scroll_height()

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)

    def cleanup(self) -> None:
        self._closing = True
        self._health_timer.stop()
        self._registry.unsubscribe(self._reg_cb)
