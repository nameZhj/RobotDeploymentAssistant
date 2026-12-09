# @file: src/ui/shell/studio_fleet_bar.py
# @brief: Compact 38px outer-shell robot bar synced with Web Console offering simple click-to-toggle selection.
# @exports: StudioFleetBar

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QWidget

from src.core.event_bus import StudioEvent
from src.network.fleet_identity_guard import verify_robot_identity
from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.robot_discovery import scan_lan_http_robots
from src.network.robot_fleet_registry import get_fleet_registry
from src.protocol.robot_http_client import RobotHttpClient
from src.services.fleet_ip_sync import delete_studio_tracks_for_robot
from src.services.robot_ip_discovery_service import upsert_discovered_robot_to_registry
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import run_in_background
from src.ui.design_system.tokens import C_CONTROL, C_PANEL, C_TEXT_2, C_TEXT_3, LINE
from src.ui.design_system.u_buttons import UButton, UIconButton
from src.ui.shell.add_robot_dialog import AddRobotDialog
from src.ui.shell.studio_fleet_card import StudioFleetCard


class StudioFleetBar(QFrame):
    """Sleek 38px outer robot fleet bar with click-to-toggle pills, add/scan controls, and silent health polling."""

    _fleetChangedSignal = Signal()

    def __init__(self, state: StudioStateService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.state = state
        self._health_map: Dict[str, Dict[str, Any]] = {}
        self._poll_in_flight: bool = False
        self._running: bool = False
        self._card_order: List[str] = []
        self._card_widgets: Dict[str, StudioFleetCard] = {}
        self.setObjectName("StudioFleetBar")
        self.setFixedHeight(56)
        self.setStyleSheet(f"#StudioFleetBar {{ background: {C_PANEL}; border-bottom: 1px solid {LINE}; }}")

        root = QHBoxLayout(self)
        root.setContentsMargins(10, 0, 10, 0)
        root.setSpacing(8)

        hdr = QLabel("受控机群", self)
        hdr.setStyleSheet(f"color: {C_TEXT_2}; font-size: 11px; font-weight: 600; background: transparent;")
        self.count_badge = QLabel("0", self)
        self.count_badge.setStyleSheet(
            f"background: {C_CONTROL}; color: {C_TEXT_2}; border: 1px solid {LINE}; border-radius: 9px; padding: 1px 7px; font-size: 10px;"
        )
        self.mode_badge = QLabel("", self)
        self.mode_badge.setVisible(False)
        self.mode_badge.setStyleSheet(
            "background: rgba(245, 158, 11, 0.16); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.55); border-radius: 9px; padding: 1px 8px; font-size: 10px; font-weight: 600;"
        )
        self.mode_badge.setToolTip("处于建图页面或建图状态时，遥控严格仅控制当前建图单机，不受顶部多选/全选群控影响；切回非建图页面即可按顶部勾选进行群控")
        root.addWidget(hdr); root.addWidget(self.count_badge); root.addWidget(self.mode_badge)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setFixedHeight(50)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; } QScrollBar:horizontal { height: 5px; background: transparent; } QScrollBar::handle:horizontal { background: rgba(148,163,184,0.35); border-radius: 2px; min-width: 24px; }")
        self.cards_host = QWidget(self.scroll)
        self.cards_host.setStyleSheet("background: transparent;")
        self.cards_lay = QHBoxLayout(self.cards_host)
        self.cards_lay.setContentsMargins(2, 3, 2, 3)
        self.cards_lay.setSpacing(6)
        self.scroll.setWidget(self.cards_host)
        root.addWidget(self.scroll, 1)

        self.sel_all_b = UButton("全选", variant="default", size="xs", parent=self)
        self.add_b = UButton("+ 添加", variant="primary", size="xs", parent=self)
        self.scan_b = UButton("扫描", variant="default", size="xs", icon_name="radar", tooltip="扫描局域网在线下位机", parent=self)
        self.refresh_b = UIconButton("refresh", tooltip="刷新机群在线状态", size=24, parent=self)
        for w in (self.sel_all_b, self.add_b, self.scan_b, self.refresh_b):
            w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            root.addWidget(w)

        self.sel_all_b.clicked.connect(self._on_toggle_select_all)
        self.add_b.clicked.connect(self._on_add_robot)
        self.scan_b.clicked.connect(self._on_scan_lan)
        self.refresh_b.clicked.connect(lambda: self.refresh_health_async(manual=True))

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(4000)
        self._poll_timer.timeout.connect(lambda: self.refresh_health_async(manual=False))

        self._fleetChangedSignal.connect(self.render_cards, Qt.ConnectionType.QueuedConnection)
        self._store_cb = lambda _s: self._emit_store_changed()
        get_fleet_selection_store().subscribe(self._store_cb)
        self.destroyed.connect(lambda: get_fleet_selection_store().unsubscribe(self._store_cb))
        self.render_cards()

    def set_teleop_mode_hint(self, text: str, tone: str = "neutral", visible: bool = False) -> None:
        self.mode_badge.setText(text)
        self.mode_badge.setVisible(bool(visible and text))

    def _emit_store_changed(self) -> None:
        try: self._fleetChangedSignal.emit()
        except RuntimeError: pass

    def start(self) -> None:
        self._running = True
        get_fleet_selection_store().subscribe(self._store_cb)
        self.render_cards()
        if not self._poll_timer.isActive():
            self._poll_timer.start()
        self.refresh_health_async(manual=False)

    def stop(self) -> None:
        self._running = False
        self._poll_timer.stop()
        get_fleet_selection_store().unsubscribe(self._store_cb)

    def render_cards(self) -> None:
        store = get_fleet_selection_store()
        robots = store.get_robots()
        sel_ids = store.get_selected_ids()
        sel_set, conflicts = set(sel_ids), store.get_all_identity_conflicts()
        self.count_badge.setText(f"{len(sel_ids)}/{len(robots)}" if robots else "0")
        is_all = bool(robots) and len(sel_ids) == len(robots)
        self.sel_all_b.setEnabled(bool(robots))
        self.sel_all_b.setText("取消全选" if is_all else "全选")

        order = [str(r.get("id") or "").strip().upper() for r in robots if r.get("id")]
        if order and order == self._card_order and all(rid in self._card_widgets for rid in order):
            for r in robots:
                rid = str(r.get("id") or "").strip().upper()
                if rid in self._card_widgets:
                    self._card_widgets[rid].update_state(r, rid in sel_set, self._health_map.get(rid), conflicts.get(rid))
            return

        self._card_order.clear(); self._card_widgets.clear()
        while self.cards_lay.count():
            item = self.cards_lay.takeAt(0)
            if item.widget(): item.widget().deleteLater()
        if not robots:
            empty = QLabel("暂无机器人，点击右侧「+ 添加」或「扫描」接入", self.cards_host)
            empty.setStyleSheet(f"color: {C_TEXT_3}; font-size: 11px;")
            self.cards_lay.addWidget(empty); self.cards_lay.addStretch(1); return
        for r in robots:
            rid = str(r.get("id") or "").strip().upper()
            card = StudioFleetCard(r, rid in sel_set, self._health_map.get(rid), conflicts.get(rid), self.cards_host)
            card.toggled.connect(self._on_card_toggled); card.removeClicked.connect(self._on_remove_robot)
            card.rebindClicked.connect(self._on_rebind_identity); card.clearEstopClicked.connect(self._on_clear_estop)
            self._card_order.append(rid); self._card_widgets[rid] = card
            self.cards_lay.addWidget(card)
        self.cards_lay.addStretch(1)

    def _on_card_toggled(self, rid: str) -> None:
        store = get_fleet_selection_store()
        robots = store.get_robots()
        if not robots: return
        all_ids = [str(r["id"]).strip().upper() for r in robots if r.get("id")]
        cur_sel = set(store.get_selected_ids())
        if rid in cur_sel:
            cur_sel.discard(rid)
        else:
            cur_sel.add(rid)
        store.set_selected_ids([x for x in all_ids if x in cur_sel])

    def _on_toggle_select_all(self) -> None:
        store = get_fleet_selection_store()
        robots = store.get_robots()
        if not robots: return
        all_ids = [str(r["id"]).strip().upper() for r in robots if r.get("id")]
        cur_sel = store.get_selected_ids()
        store.set_selected_ids([] if len(cur_sel) == len(all_ids) else all_ids)

    def _on_add_robot(self) -> None:
        reg = get_fleet_registry()
        dlg = AddRobotDialog(reg.get_robots(), parent=self.window())
        if not dlg.exec():
            return
        discovered = dlg.discovered_robot()
        if not discovered:
            picked = dlg.result_robot()
            if not picked:
                return
            discovered = {"robot_id": picked[0], "ip": picked[1], "port": picked[2], "robot_uuid": ""}
        out = upsert_discovered_robot_to_registry(discovered)
        if not out.get("ok"):
            self.state.notify(str(out.get("msg") or "添加机器人失败"), "warn")
            return
        self.state.reload_all()
        self.state.bus.publish(StudioEvent.TRACKS_UPDATED, None)
        self.state.notify(out["toast_msg"], "ok" if out["action"] != "unchanged" else "info")
        self.refresh_health_async(manual=False)

    def _on_remove_robot(self, rid: str) -> None:
        if getattr(self.state, "is_show_running", False):
            self.state.notify("演出执行中，禁止移除机器人", "warn"); return
        sc = self.state.slam_client.state
        if sc.active and (sc.target_id or "").strip().upper() == rid:
            self.state.notify(f"机器人 G1-{rid} 正在建图，请先结束建图后再移除", "warn"); return
        reg = get_fleet_registry()
        prev_sel = get_fleet_selection_store().get_selected_ids()
        robots = [r for r in reg.get_robots() if str(r.get("id") or "").strip().upper() != rid]
        next_sel = [s for s in prev_sel if s != rid]
        if robots and not next_sel:
            next_sel = ["NONE"]
        reg.save_fleet(robots, next_sel, sync_studio_db=False)
        delete_studio_tracks_for_robot(self.state, rid)
        self.state.reload_all()
        self.state.bus.publish(StudioEvent.TRACKS_UPDATED, None)
        self.state.bus.publish(StudioEvent.TIMELINE_UPDATED, None)
        self._health_map.pop(rid, None)
        self.state.notify(f"已移除机器人 G1-{rid}", "info")

    def _on_rebind_identity(self, rid: str) -> None:
        res = get_fleet_selection_store().confirm_rebind_identity(rid)
        self.state.notify(res.get("msg") or "身份已确认", "ok" if res.get("ok") else "warn")
        self.refresh_health_async(manual=False)

    def _on_clear_estop(self, rid: str) -> None:
        ip, port = get_fleet_registry().resolve_endpoint(rid, allow_active_fallback=False)
        if not ip: return
        run_in_background(
            lambda: self.state.http_rpc.send_command(ip, rid, "CLEAR_ESTOP", [], port=port),
            on_done=lambda r: (self.state.notify(f"[{rid}] 急停复位" if r.ok else f"[{rid}] 复位失败: {r.message}", "ok" if r.ok else "warn"), self.refresh_health_async(manual=False)),
            busy_text=None,
        )

    def _on_scan_lan(self) -> None:
        def _scan_bg() -> Dict[str, Any]:
            return scan_lan_http_robots(registry=get_fleet_registry(), auto_sync_fleet=False)

        def _done(res: Dict[str, Any]) -> None:
            devices = list((res or {}).get("devices") or [])
            reg = get_fleet_registry()
            robots = reg.get_robots()
            was_empty = len(robots) == 0
            by_id = {str(r["id"]).strip().upper(): r for r in robots if r.get("id")}
            ip_owner = {str(r.get("ip") or "").strip(): str(r["id"]).strip().upper() for r in robots if r.get("ip")}
            added = 0
            for dev in devices:
                did, dip, dport = str(dev.get("robot_id") or "").upper(), str(dev.get("ip") or "").strip(), int(dev.get("port") or reg.default_port)
                owner = ip_owner.get(dip)
                if not did or not dip or (owner and owner != did): continue
                if did not in by_id:
                    robots.append({"id": did, "ip": dip, "port": dport}); by_id[did] = robots[-1]; ip_owner[dip] = did; added += 1
            if added > 0:
                next_sel = [str(r["id"]).upper() for r in robots] if was_empty else (get_fleet_selection_store().get_selected_ids() or ["NONE"])
                reg.save_fleet(robots, next_sel, sync_studio_db=True)
                self.state.reload_all(); self.state.bus.publish(StudioEvent.TRACKS_UPDATED, None)
            self.state.notify(f"局域网扫描发现 {len(devices)} 台设备，新增 {added} 台" if devices else "局域网扫描未发现可用下位机 (:8090)", "ok" if devices else "info")
            self.refresh_health_async(manual=False)

        run_in_background(_scan_bg, on_done=_done, busy_widgets=[self.scan_b], busy_text="正在扫描局域网在线下位机...", notifier=self.state.notify, button_labels={self.scan_b: "扫描中..."})

    def refresh_health_async(self, manual: bool = False) -> None:
        if not self._running or self._poll_in_flight or (not manual and not self.isVisible()):
            return
        robots = get_fleet_registry().get_robots()
        if not robots:
            self._health_map.clear(); self.render_cards(); return
        self._poll_in_flight = True

        def _probe_all() -> Dict[str, Dict[str, Any]]:
            fast = RobotHttpClient(timeout_s=1.8)
            def _one(r: Dict[str, Any]) -> tuple[str, Dict[str, Any]]:
                rid = str(r.get("id") or "").strip().upper()
                ip, port = str(r.get("ip") or "").strip(), int(r.get("port") or get_fleet_registry().default_port)
                if not ip: return rid, {"online": False, "ip": "", "port": port}
                resp = fast.health(ip, port=port)
                info: Dict[str, Any] = {"online": resp.ok, "ip": ip, "port": port}
                if resp.ok and isinstance(resp.data, dict):
                    info.update({k: resp.data.get(k) for k in ("robot_uuid", "motion_state", "active_dance", "safety_locked", "estop_locked", "active_faults", "ros_master_reachable", "operational_state", "needs_relocalization", "lock_reason")})
                return rid, info
            with ThreadPoolExecutor(max_workers=min(32, len(robots))) as pool:
                return dict(pool.map(_one, robots))

        def _done(results: Dict[str, Dict[str, Any]]) -> None:
            self._poll_in_flight = False
            store = get_fleet_selection_store()
            for rid, info in results.items():
                if info.get("online"):
                    id_ok, id_msg = verify_robot_identity(store, rid, str(info.get("robot_uuid") or ""), str(info.get("ip") or ""))
                    info["identity_conflict"], info["conflict_reason"] = not id_ok, id_msg
                    self.state.live_poses.update_from_health(rid, str(info.get("ip") or ""), info, publish=True)
                if info.get("ip"):
                    self.state.bus.publish(StudioEvent.GLOBAL_STATUS_UPDATED, {"ip": info["ip"], "online": bool(info.get("online")), "ros_available": bool(info.get("ros_master_reachable")), "robot_state": info})
            self._health_map = results; self.render_cards()
            if manual:
                on_cnt = sum(1 for v in results.values() if v.get("online"))
                self.state.notify(f"机群状态刷新完成: {on_cnt}/{len(results)} 台在线", "ok" if on_cnt else "warn")

        def _err(_msg: str) -> None:
            self._poll_in_flight = False

        run_in_background(_probe_all, on_done=_done, on_error=_err, busy_text=None)
