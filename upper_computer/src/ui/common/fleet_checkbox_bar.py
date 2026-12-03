# @file: src/ui/common/fleet_checkbox_bar.py
# @brief: Compact multi-robot selection bar bidirectionally bound to GlobalFleetSelectionStore with show lock support.
# @exports: FleetSelectionCheckboxBar

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QCheckBox, QFrame, QHBoxLayout, QLabel, QWidget

from src.core.event_bus import StudioEvent, get_event_bus
from src.network.fleet_selection_store import get_fleet_selection_store
from src.ui.design_system.tokens import C_CONTROL, C_TEXT_2, C_WARN, H_BTN_XS, LINE
from src.ui.design_system.u_buttons import UButton


class FleetSelectionCheckboxBar(QFrame):
    """Reusable horizontal checkbox bar keeping Qt Monitor selection synchronized with Homepage fleet."""

    _storeSnapshotSignal = Signal(object)
    _statusSignal = Signal(object)
    selectionChanged = Signal(list)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._syncing = False
        self._locked = False
        self._online_ids: Set[str] = set()
        self._boxes: Dict[str, QCheckBox] = {}
        self.setFixedHeight(32)
        self.setStyleSheet(
            f"FleetSelectionCheckboxBar {{ background: {C_CONTROL}; border: 1px solid {LINE}; border-radius: 6px; }}"
        )

        hl = QHBoxLayout(self)
        hl.setContentsMargins(8, 2, 8, 2)
        hl.setSpacing(6)

        lbl = QLabel("受控机群:", self)
        lbl.setStyleSheet(f"color: {C_TEXT_2}; font-size: 11px; border: none; background: transparent;")
        hl.addWidget(lbl)

        self._box_host = QWidget(self)
        self._box_host.setStyleSheet("background: transparent; border: none;")
        self._box_layout = QHBoxLayout(self._box_host)
        self._box_layout.setContentsMargins(0, 0, 0, 0)
        self._box_layout.setSpacing(8)
        hl.addWidget(self._box_host, 1)

        self.lock_lbl = QLabel("演出中已锁定勾选", self)
        self.lock_lbl.setStyleSheet(f"color: {C_WARN}; font-size: 11px; border: none; background: transparent;")
        self.lock_lbl.setVisible(False)
        hl.addWidget(self.lock_lbl)

        self.btn_all = UButton("全选", variant="ghost", size="xs", parent=self)
        self.btn_online = UButton("仅在线", variant="ghost", size="xs", parent=self)
        self.btn_first = UButton("仅首台", variant="ghost", size="xs", parent=self)
        for btn in (self.btn_all, self.btn_online, self.btn_first):
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedHeight(H_BTN_XS)
            hl.addWidget(btn)

        self.btn_all.clicked.connect(self._on_select_all)
        self.btn_online.clicked.connect(self._on_select_online)
        self.btn_first.clicked.connect(self._on_select_first)

        self._storeSnapshotSignal.connect(self._apply_snapshot, Qt.ConnectionType.QueuedConnection)
        self._statusSignal.connect(self._apply_status, Qt.ConnectionType.QueuedConnection)
        self._store_cb = lambda snap: self._emit_snapshot(snap)
        self._status_sub = get_event_bus().subscribe(StudioEvent.GLOBAL_STATUS_UPDATED, lambda p: self._emit_status(p))
        store = get_fleet_selection_store()
        store.subscribe(self._store_cb)
        self.destroyed.connect(lambda: (get_fleet_selection_store().unsubscribe(self._store_cb), get_event_bus().unsubscribe(StudioEvent.GLOBAL_STATUS_UPDATED, self._status_sub.callback)))
        self._apply_snapshot(store.snapshot())

    def _emit_snapshot(self, snap: object) -> None:
        try:
            self._storeSnapshotSignal.emit(snap)
        except RuntimeError:
            pass

    def _emit_status(self, payload: object) -> None:
        try:
            self._statusSignal.emit(payload)
        except RuntimeError:
            pass

    def _apply_status(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        ip = str(payload.get("ip") or "").strip()
        if not ip:
            return
        online = bool(payload.get("online"))
        for rid, cb in self._boxes.items():
            if str(cb.property("robot_ip") or "").strip() == ip:
                if online:
                    self._online_ids.add(rid)
                else:
                    self._online_ids.discard(rid)
                cb.setToolTip(f"{rid} ({ip}) · {'在线' if online else '离线'}")

    def set_online_ids(self, online_ids: Iterable[str]) -> None:
        self._online_ids = {str(x or "").strip().upper() for x in online_ids if str(x or "").strip()}
        for rid, cb in self._boxes.items():
            tag = "在线" if rid in self._online_ids else "离线/未检测"
            ip = str(cb.property("robot_ip") or "").strip() or "未配置IP"
            cb.setToolTip(f"{rid} ({ip}) · {tag}")

    def set_locked(self, locked: bool, reason: str = "") -> None:
        self._locked = bool(locked)
        self.lock_lbl.setText(reason or "演出中已锁定勾选")
        self.lock_lbl.setVisible(self._locked)
        for cb in self._boxes.values():
            cb.setEnabled(not self._locked)
        for btn in (self.btn_all, self.btn_online, self.btn_first):
            btn.setEnabled(not self._locked)

    def _apply_snapshot(self, snap: object) -> None:
        if not isinstance(snap, dict):
            return
        robots = [r for r in (snap.get("robots") or []) if isinstance(r, dict) and r.get("id")]
        selected = {str(x or "").strip().upper() for x in (snap.get("selected_ids") or [])}
        self._syncing = True
        try:
            old_ids = list(self._boxes.keys())
            new_ids = [str(r["id"]).strip().upper() for r in robots]
            if old_ids != new_ids:
                while self._box_layout.count():
                    item = self._box_layout.takeAt(0)
                    w = item.widget()
                    if w is not None:
                        w.deleteLater()
                self._boxes.clear()
                for r in robots:
                    rid = str(r["id"]).strip().upper()
                    rip = str(r.get("ip") or "").strip()
                    cb = QCheckBox(rid, self._box_host)
                    cb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                    cb.setProperty("robot_ip", rip)
                    cb.setEnabled(not self._locked)
                    tag = "在线" if rid in self._online_ids else "未检测"
                    cb.setToolTip(f"{rid} ({rip or '未配置IP'}) · {tag}")
                    cb.toggled.connect(self._on_box_toggled)
                    self._box_layout.addWidget(cb)
                    self._boxes[rid] = cb
                self._box_layout.addStretch(1)
            for rid, cb in self._boxes.items():
                cb.blockSignals(True)
                cb.setChecked(rid in selected)
                cb.blockSignals(False)
        finally:
            self._syncing = False

    def _commit_ids(self, ids: List[str]) -> None:
        if self._locked:
            return
        applied = get_fleet_selection_store().set_selected_ids(ids)
        self.selectionChanged.emit(applied)

    def _on_box_toggled(self, _checked: bool) -> None:
        if self._syncing:
            return
        chosen = [rid for rid, cb in self._boxes.items() if cb.isChecked()]
        if not chosen:
            target_cb = self.sender() if isinstance(self.sender(), QCheckBox) else next(iter(self._boxes.values()), None)
            if target_cb is not None:
                self._syncing = True
                try:
                    target_cb.setChecked(True)
                finally:
                    self._syncing = False
            return
        self._commit_ids(chosen)

    def _on_select_all(self) -> None:
        self._commit_ids(list(self._boxes.keys()))

    def _on_select_online(self) -> None:
        if self._online_ids:
            chosen = [rid for rid in self._boxes if rid in self._online_ids]
            if chosen:
                self._commit_ids(chosen)
                return
        self._on_select_all()

    def _on_select_first(self) -> None:
        first = next(iter(self._boxes.keys()), "")
        if first:
            self._commit_ids([first])
