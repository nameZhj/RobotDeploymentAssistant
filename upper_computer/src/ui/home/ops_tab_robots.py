# @file: src/ui/home/ops_tab_robots.py
# @brief: Ops Center Tab 1 (Robot Management) with 4-col add/edit form, quick ID chips, LAN scan, probe, and 5-col table.
# @exports: OpsTabRobots

from __future__ import annotations

import ipaddress
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from backend.http_lower_bridge import http_lower_bridge
from src.services.home_conn_ops import get_fleet_snapshot_op, save_fleet_op
from src.services.studio_launcher import notify_studio_fleet_updated
from src.ui.common.async_task import run_in_background
from src.ui.home.home_theme import validate_robot_id


def _btn(text: str, parent: QWidget, variant: str = "", slot: Optional[Callable[[], Any]] = None) -> QPushButton:
    b = QPushButton(text, parent); b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if variant: b.setProperty("homeBtn", variant)
    if slot is not None: b.clicked.connect(slot)
    return b


def _pill(text: str, bg: str, fg: str, border: str, parent: QWidget) -> QLabel:
    lbl = QLabel(text, parent)
    lbl.setStyleSheet(f"background: {bg}; color: {fg}; border: 1px solid {border}; border-radius: 9px; padding: 1px 7px; font-size: 11px; font-weight: 600;")
    return lbl


class OpsTabRobots(QWidget):
    """Tab 1 mirroring #tab-robots (tab_robots.html + js/tab_robots.js)."""

    fleetChanged = Signal()

    def __init__(self, fleet_banner: Optional[Any] = None, toast_mgr: Optional[Any] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._fleet_banner, self._toast_mgr, self._closing = fleet_banner, toast_mgr, False
        self.editing_id: Optional[str] = None
        if fleet_banner is not None:
            fleet_banner.fleetChanged.connect(lambda _f: self._safe_render())
            fleet_banner.healthUpdated.connect(lambda _o, _t: self._safe_render())

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(12)
        root.addWidget(self._build_form_card())
        root.addWidget(self._build_table_card(), 1)
        self.render()

    def _build_form_card(self) -> QFrame:
        card = QFrame(self); card.setProperty("homeCard", True)
        vl = QVBoxLayout(card); vl.setContentsMargins(16, 12, 16, 12); vl.setSpacing(8)
        hdr = QHBoxLayout()
        t = QLabel("新增 / 修改机器人", card); t.setStyleSheet("font-size: 14px; font-weight: 700; color: #f9fafb;")
        self.mode_badge = QLabel("新增模式", card)
        self.mode_badge.setStyleSheet("background: rgba(56,189,248,30); color: #38bdf8; border-radius: 10px; padding: 2px 9px; font-size: 11px; font-weight: 600;")
        hdr.addWidget(t); hdr.addStretch(1); hdr.addWidget(self.mode_badge); vl.addLayout(hdr)

        form = QHBoxLayout(); form.setSpacing(10)
        self.id_input = QLineEdit(card); self.id_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.id_input.setMaxLength(20); self.id_input.setPlaceholderText("如 A、B")
        self.id_input.textChanged.connect(lambda: self.validate_id(False)); self.id_input.returnPressed.connect(self.submit_form)

        self.ip_input = QLineEdit(card); self.ip_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.ip_input.setPlaceholderText("输入机器人 IP"); self.ip_input.returnPressed.connect(self.submit_form)

        self.port_spin = QSpinBox(card); self.port_spin.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        if self.port_spin.lineEdit() is not None:
            self.port_spin.lineEdit().setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.port_spin.setRange(80, 65535); self.port_spin.setValue(8090); self.port_spin.setFixedWidth(96)
        for w in (self.id_input, self.ip_input, self.port_spin):
            w.installEventFilter(self)

        self.btn_save = _btn("添加机器人", card, "primary", self.submit_form)
        self.btn_cancel_edit = _btn("取消修改", card, slot=self.cancel_edit); self.btn_cancel_edit.hide()
        for col_lbl, w, st in (("机器人编号 (ID)", self.id_input, 1), ("IP 地址", self.ip_input, 2), ("端口", self.port_spin, 0)):
            c = QVBoxLayout(); c.setSpacing(3)
            lb = QLabel(col_lbl, card); lb.setStyleSheet("color: #9ca3af; font-size: 11px;")
            c.addWidget(lb); c.addWidget(w); form.addLayout(c, st)
        btn_col = QVBoxLayout(); btn_col.setSpacing(3); btn_col.addWidget(QLabel(" ", card))
        brow = QHBoxLayout(); brow.setSpacing(6); brow.addWidget(self.btn_save); brow.addWidget(self.btn_cancel_edit)
        btn_col.addLayout(brow); form.addLayout(btn_col); vl.addLayout(form)

        self.err_lbl = QLabel("", card); self.err_lbl.setStyleSheet("color: #f87171; font-size: 11px;"); self.err_lbl.hide()
        vl.addWidget(self.err_lbl)

        chips_row = QHBoxLayout(); chips_row.setSpacing(6)
        cl = QLabel("快捷编号", card); cl.setStyleSheet("color: #9ca3af; font-size: 11px;")
        self._chips_lay = QHBoxLayout(); self._chips_lay.setSpacing(6)
        chips_row.addWidget(cl); chips_row.addLayout(self._chips_lay); chips_row.addStretch(1); vl.addLayout(chips_row)
        return card

    def _build_table_card(self) -> QFrame:
        card = QFrame(self); card.setProperty("homeCard", True)
        vl = QVBoxLayout(card); vl.setContentsMargins(16, 12, 16, 12); vl.setSpacing(8)
        hdr = QHBoxLayout()
        t = QLabel("已配置机器人", card); t.setStyleSheet("font-size: 14px; font-weight: 700; color: #f9fafb;")
        self.count_badge = QLabel("0 台", card)
        self.count_badge.setStyleSheet("background: rgba(148,163,184,30); color: #cbd5e1; border-radius: 10px; padding: 2px 8px; font-size: 11px;")
        self.btn_scan = _btn("扫描局域网", card, slot=self.scan_lan)
        self.btn_refresh = _btn("刷新状态", card, slot=self.refresh_status)
        self.btn_probe_all = _btn("探测全部", card, "primary", self.probe_all)
        hdr.addWidget(t); hdr.addWidget(self.count_badge); hdr.addStretch(1)
        for b in (self.btn_scan, self.btn_refresh, self.btn_probe_all): hdr.addWidget(b)
        vl.addLayout(hdr)

        self.table = QTableWidget(0, 5, card)
        self.table.setHorizontalHeaderLabels(["机器人编号", "IP 地址", "端口", "运维状态", "操作"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.verticalHeader().setVisible(False)
        self.table.setStyleSheet("QTableWidget { background: rgba(15,23,42,140); border: 1px solid #1e293b; border-radius: 6px; gridline-color: #1e293b; color: #e2e8f0; } QHeaderView::section { background: #1e293b; color: #94a3b8; border: none; padding: 6px; font-weight: 700; }")
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed); self.table.setColumnWidth(4, 195)
        vl.addWidget(self.table, 1)
        return card

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.KeyPress and hasattr(event, "key"):
            if event.key() == Qt.Key.Key_Escape and self.editing_id:
                self.cancel_edit(); return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and obj is self.port_spin:
                self.submit_form(); return True
        return super().eventFilter(obj, event)

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)

    def _fleet_data(self) -> tuple[List[Dict[str, Any]], Dict[str, Any], int]:
        if self._fleet_banner is not None:
            return list(self._fleet_banner.fleet), dict(self._fleet_banner.health_map), int(self._fleet_banner._state.default_port or 8090)
        snap = get_fleet_snapshot_op()
        return list(snap.get("robots") or []), {}, int(snap.get("default_port") or 8090)

    def validate_id(self, show_error: bool = True) -> tuple[bool, str, str]:
        ok, clean_id, err = validate_robot_id(self.id_input.text())
        fleet, _, _ = self._fleet_data()
        active_ids = {str(r.get("id") or "").upper() for r in fleet}
        if ok and clean_id in active_ids and clean_id != self.editing_id:
            ok, err = False, f"机器人编号 [{clean_id}] 已存在"
        if not ok and show_error:
            self.err_lbl.setText(err); self.err_lbl.show()
        elif ok:
            self.err_lbl.clear(); self.err_lbl.hide()
        return ok, clean_id, err

    def start_edit(self, robot_id: str) -> None:
        fleet, _, def_port = self._fleet_data()
        rec = next((r for r in fleet if r.get("id") == robot_id), None)
        if rec is None: return
        self.editing_id = rec["id"]
        self.id_input.setText(rec["id"]); self.ip_input.setText(str(rec.get("ip") or ""))
        self.port_spin.setValue(int(rec.get("port") or def_port))
        self.mode_badge.setText(f"修改模式 · {rec['id']}"); self.btn_save.setText("保存修改"); self.btn_cancel_edit.show()
        self.validate_id(False); self.ip_input.setFocus()

    def cancel_edit(self) -> None:
        _, _, def_port = self._fleet_data()
        self.editing_id = None; self.id_input.clear(); self.ip_input.clear(); self.port_spin.setValue(def_port)
        self.mode_badge.setText("新增模式"); self.btn_save.setText("添加机器人"); self.btn_cancel_edit.hide(); self.err_lbl.hide()

    def submit_form(self) -> None:
        ok, clean_id, err = self.validate_id(True)
        if not ok: self._toast(err, "error"); self.id_input.setFocus(); return
        ip = self.ip_input.text().strip(); port = int(self.port_spin.value())
        if not ip: self._toast("请输入机器人 IP 地址", "warning"); self.ip_input.setFocus(); return
        try: ipaddress.IPv4Address(ip)
        except ValueError: self._toast("请输入有效的 IPv4 地址", "error"); self.ip_input.setFocus(); return
        was_edit, old_id = bool(self.editing_id), self.editing_id
        self.btn_save.setEnabled(False)
        try:
            if self._fleet_banner is not None:
                self._fleet_banner.update_robot_endpoint(old_id, clean_id, ip, port)
            else:
                fleet, _, _ = self._fleet_data()
                nxt = [r for r in fleet if r.get("id") not in (old_id, clean_id)] + [{"id": clean_id, "ip": ip, "port": port}]
                save_fleet_op(nxt, [clean_id]); notify_studio_fleet_updated()
            self._toast(f"已更新机器人 {clean_id}" if was_edit else f"已添加机器人 {clean_id}", "success")
            self.cancel_edit(); self.render(); self.fleetChanged.emit(); self.id_input.setFocus()
        finally:
            self.btn_save.setEnabled(True)

    def delete_robot(self, robot_id: str) -> None:
        if self.editing_id == robot_id: self.cancel_edit()
        if self._fleet_banner is not None:
            self._fleet_banner.remove_robot(robot_id)
        else:
            fleet, _, _ = self._fleet_data()
            save_fleet_op([r for r in fleet if r.get("id") != robot_id], []); notify_studio_fleet_updated()
        self._toast(f"已移除 Robot {robot_id}", "info"); self.render(); self.fleetChanged.emit()

    def probe_single(self, robot_id: str) -> None:
        tmap = self._fleet_banner.get_targets_map() if self._fleet_banner is not None else {}
        run_in_background(lambda: http_lower_bridge.probe_motion(robot_id, targets_map=tmap), on_done=lambda r: self._on_probe_done(robot_id, r), on_error=lambda e: self._toast(f"探测失败: {e}", "error"))

    def _on_probe_done(self, rid: str, res: Any) -> None:
        if self._closing: return
        item = (res.get("results") or [res])[0] if isinstance(res, dict) else {}
        self._toast(f"[{rid}] {item.get('msg') or ('运控可达' if item.get('ok') else '运控未响应')}", "success" if item.get("ok") else "warning")
        if self._fleet_banner is not None: self._fleet_banner.refresh_fleet_health(True)
        self.render()

    def probe_all(self) -> None:
        fleet, _, _ = self._fleet_data()
        if not fleet: self._toast("请先添加机器人后再探测", "warning"); return
        target_str = ",".join(r["id"] for r in fleet)
        tmap = self._fleet_banner.get_targets_map() if self._fleet_banner is not None else {}
        run_in_background(lambda: http_lower_bridge.probe_motion(target_str, targets_map=tmap), on_done=lambda _r: (self._toast(f"已完成 {len(fleet)} 台机器人运控探测", "success"), self.refresh_status()), on_error=lambda e: self._toast(f"探测异常: {e}", "error"))

    def scan_lan(self) -> None:
        run_in_background(lambda: http_lower_bridge.scan_lan_http_robots(auto_sync_fleet=True), on_done=self._on_scan_done, on_error=lambda e: self._toast(f"局域网扫描失败: {e}", "error"))

    def _on_scan_done(self, res: Any) -> None:
        if self._closing: return
        cnt = len((res or {}).get("devices") or []) if isinstance(res, dict) else 0
        self._toast(f"扫描完成，发现 {cnt} 台在线设备" if cnt else "未在当前网段扫描到新设备", "success" if cnt else "warning")
        notify_studio_fleet_updated()
        if self._fleet_banner is not None: self._fleet_banner.sync_from_registry(); self._fleet_banner.refresh_fleet_health(False)
        self.render()

    def refresh_status(self) -> None:
        if self._fleet_banner is not None: self._fleet_banner.refresh_fleet_health(False)
        self.render()

    def _render_chips(self, active_ids: set[str]) -> None:
        while self._chips_lay.count() > 0:
            if (w := self._chips_lay.takeAt(0).widget()) is not None: w.setParent(None); w.deleteLater()
        cands = [chr(65 + i) for i in range(26) if chr(65 + i) not in active_ids][:4] + [f"R{len(active_ids) + 1}", "G1_02"]
        for s in dict.fromkeys(cands):
            b = _btn(s, self, slot=lambda _c=False, v=s: (self.id_input.setText(v), self.validate_id(False), self.id_input.setFocus()))
            b.setStyleSheet("padding: 2px 9px; font-size: 11px; border-radius: 10px;"); self._chips_lay.addWidget(b)

    def _status_widget(self, h: Optional[Dict[str, Any]]) -> QWidget:
        box = QWidget(self.table); hl = QHBoxLayout(box); hl.setContentsMargins(4, 2, 4, 2); hl.setSpacing(4)
        if not h:
            hl.addWidget(_pill("检测中", "rgba(148,163,184,30)", "#94a3b8", "rgba(148,163,184,80)", box))
        elif not h.get("online"):
            hl.addWidget(_pill("未连接", "rgba(239,68,68,38)", "#f87171", "rgba(239,68,68,120)", box))
        else:
            hl.addWidget(_pill(f"已连接 · {h.get('latency_ms', 0)}ms", "rgba(16,185,129,38)", "#34d399", "rgba(16,185,129,120)", box))
            if ms := h.get("motion_state"):
                ok_s = ms in ("GAIT", "STAND")
                hl.addWidget(_pill(str(ms), "rgba(16,185,129,30)" if ok_s else "rgba(245,158,11,30)", "#34d399" if ok_s else "#fbbf24", "#334155", box))
            if ad := h.get("active_dance"): hl.addWidget(_pill(str(ad), "rgba(16,185,129,30)", "#34d399", "#334155", box))
            if h.get("motion_udp_enabled"):
                reach = bool((h.get("motion_udp") or {}).get("reachable"))
                hl.addWidget(_pill("UDP 正常" if reach else "UDP 异常", "rgba(16,185,129,30)" if reach else "rgba(245,158,11,30)", "#34d399" if reach else "#fbbf24", "#334155", box))
            if nav := h.get("nav_input"): hl.addWidget(_pill(str(nav), "rgba(56,189,248,25)", "#38bdf8", "#334155", box))
            for f in (h.get("active_faults") or [])[:2]:
                fatal = f.get("level") in ("ERROR", "FATAL")
                hl.addWidget(_pill(str(f.get("code") or f.get("level") or "FAULT"), "rgba(239,68,68,38)" if fatal else "rgba(245,158,11,30)", "#f87171" if fatal else "#fbbf24", "#7f1d1d", box))
        hl.addStretch(1); return box

    def _safe_render(self) -> None:
        if not self._closing: self.render()

    def render(self) -> None:
        fleet, hmap, def_port = self._fleet_data()
        self.count_badge.setText(f"{len(fleet)} 台")
        self._render_chips({str(r.get("id") or "").upper() for r in fleet})
        self.table.clearSpans()
        if not fleet:
            self.table.setRowCount(1); self.table.setSpan(0, 0, 1, 5)
            it = QTableWidgetItem("暂未配置机器人，请在上方添加或点击「扫描局域网」")
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter); self.table.setItem(0, 0, it); self.table.setRowHeight(0, 44); return
        self.table.setRowCount(len(fleet))
        for row, r in enumerate(fleet):
            rid = str(r["id"])
            self.table.setRowHeight(row, 40)
            self.table.setItem(row, 0, QTableWidgetItem(rid))
            self.table.setItem(row, 1, QTableWidgetItem(str(r.get("ip") or "未配置")))
            self.table.setItem(row, 2, QTableWidgetItem(str(r.get("port") or def_port)))
            self.table.setCellWidget(row, 3, self._status_widget(hmap.get(rid)))
            act = QWidget(self.table); al = QHBoxLayout(act); al.setContentsMargins(4, 2, 4, 2); al.setSpacing(4)
            al.addWidget(_btn("修改", act, slot=lambda _c=False, x=rid: self.start_edit(x)))
            al.addWidget(_btn("探测", act, slot=lambda _c=False, x=rid: self.probe_single(x)))
            al.addWidget(_btn("删除", act, "danger", lambda _c=False, x=rid: self.delete_robot(x)))
            self.table.setCellWidget(row, 4, act)

    def on_activated(self) -> None:
        self.render()
        if self._fleet_banner is not None: self._fleet_banner.refresh_fleet_health(True)

    def on_deactivated(self) -> None: pass
    def cleanup(self) -> None: self._closing = True
