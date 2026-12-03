# @file: src/ui/mapping/receipt_console_widget.py
# @brief: Bottom-right live CommandReceipt console with 2,000-entry ring buffer, filters, pause, collapse, and export.
# @exports: ReceiptConsoleWidget

from __future__ import annotations

from collections import deque
from datetime import datetime
import html
import json
from typing import Any, Deque, Dict, Optional
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QFileDialog, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from src.protocol.receipt_bus import CommandReceipt, get_receipt_bus
from src.ui.design_system.tokens import C_BASE, C_CARD, C_DANGER, C_OK, C_TEXT_2, C_WARN, FONT_MONO, H_BTN_XS, LINE
from src.ui.design_system.u_buttons import UButton
from src.ui.design_system.u_inputs import USearchInput, USelect

_MAX_ITEMS = 2000
_LEVEL_COLORS = {
    "INFO": "#94a3b8",
    "SUCCESS": C_OK,
    "WARN": C_WARN,
    "ERROR": C_DANGER,
}


class ReceiptConsoleWidget(QFrame):
    """Collapsible real-time fleet receipt console bounded to 2,000 entries and throttled at ~8 Hz."""

    _receiptSignal = Signal(object)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._items: Deque[Dict[str, Any]] = deque(maxlen=_MAX_ITEMS)
        self._paused = False
        self._collapsed = False
        self._dirty = False
        self._known_robots: set[str] = set()
        self.setStyleSheet(f"ReceiptConsoleWidget {{ background: {C_CARD}; border: 1px solid {LINE}; border-radius: 6px; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(4)
        lbl = QLabel("运行日志与回执", self)
        lbl.setStyleSheet(f"color: {C_TEXT_2}; font-size: 11px; font-weight: 600;")
        top.addWidget(lbl)
        top.addStretch(1)
        self.btn_pause = UButton("暂停", variant="ghost", size="xs", parent=self)
        self.btn_clear = UButton("清空", variant="ghost", size="xs", parent=self)
        self.btn_export = UButton("导出", variant="ghost", size="xs", parent=self)
        self.btn_fold = UButton("收起", variant="ghost", size="xs", parent=self)
        for b in (self.btn_pause, self.btn_clear, self.btn_export, self.btn_fold):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setFixedHeight(H_BTN_XS)
            top.addWidget(b)
        root.addLayout(top)

        self._body = QWidget(self)
        bl = QVBoxLayout(self._body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(4)

        flt = QHBoxLayout()
        flt.setSpacing(4)
        self.robot_sel = USelect([("全部机器", "")], self._body)
        self.level_sel = USelect([("全部级别", ""), ("INFO", "INFO"), ("SUCCESS", "SUCCESS"), ("WARN", "WARN"), ("ERROR", "ERROR")], self._body)
        for s in (self.robot_sel, self.level_sel):
            s.setFixedHeight(H_BTN_XS)
            s.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            flt.addWidget(s)
        self.kw_edit = USearchInput("过滤...", self._body)
        self.kw_edit.setFixedHeight(H_BTN_XS)
        flt.addWidget(self.kw_edit, 1)
        bl.addLayout(flt)

        self.view = QPlainTextEdit(self._body)
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(_MAX_ITEMS)
        self.view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.view.setStyleSheet(f"background: {C_BASE}; font-family: {FONT_MONO}; font-size: 10px; border: 1px solid {LINE}; border-radius: 4px;")
        bl.addWidget(self.view, 1)
        root.addWidget(self._body, 1)

        self.btn_pause.clicked.connect(self._toggle_pause)
        self.btn_clear.clicked.connect(self._clear)
        self.btn_export.clicked.connect(self._export)
        self.btn_fold.clicked.connect(self._toggle_fold)
        self.robot_sel.currentIndexChanged.connect(lambda _i: self._rebuild_view())
        self.level_sel.currentIndexChanged.connect(lambda _i: self._rebuild_view())
        self.kw_edit.textChanged.connect(lambda _t: self._rebuild_view())

        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(120)
        self._flush_timer.timeout.connect(self._flush_if_dirty)
        self._flush_timer.start()

        self._receiptSignal.connect(self._on_receipt_gui, Qt.ConnectionType.QueuedConnection)
        self._bus_cb = lambda rec: self._emit_rec(rec)
        bus = get_receipt_bus()
        for row in bus.recent(limit=300):
            self._append_row(row, rebuild=False)
        self._rebuild_view()
        bus.subscribe(self._bus_cb)
        self.destroyed.connect(lambda: (self._flush_timer.stop(), get_receipt_bus().unsubscribe(self._bus_cb)))

    def _emit_rec(self, rec: CommandReceipt) -> None:
        try:
            self._receiptSignal.emit(rec.to_dict())
        except RuntimeError:
            pass

    def _on_receipt_gui(self, row: object) -> None:
        if isinstance(row, dict):
            self._append_row(row, rebuild=True)

    def _append_row(self, row: Dict[str, Any], rebuild: bool = True) -> None:
        self._items.append(row)
        rid = str(row.get("robot_id") or "").strip().upper()
        if rid and rid not in self._known_robots:
            self._known_robots.add(rid)
            self.robot_sel.addItem(rid, rid)
        if rebuild:
            self._dirty = True

    def _matches(self, row: Dict[str, Any]) -> bool:
        rf = str(self.robot_sel.current_data() or "").strip().upper()
        lf = str(self.level_sel.current_data() or "").strip().upper()
        kw = self.kw_edit.text().strip().lower()
        if rf and str(row.get("robot_id") or "").upper() != rf:
            return False
        if lf and str(row.get("level") or "").upper() != lf:
            return False
        if kw:
            hay = f"{row.get('robot_id', '')} {row.get('code', '')} {row.get('message', '')}".lower()
            if kw not in hay:
                return False
        return True

    @staticmethod
    def _format_html(row: Dict[str, Any]) -> str:
        ts_ms = int(row.get("ts_ms") or 0)
        ts_str = datetime.fromtimestamp(ts_ms / 1000.0).strftime("%H:%M:%S.%f")[:-3] if ts_ms else "--:--:--.---"
        lvl = str(row.get("level") or "INFO").upper()
        color = _LEVEL_COLORS.get(lvl, "#94a3b8")
        rid = str(row.get("robot_id") or "-")
        ip = str(row.get("robot_ip") or "")
        who = f"{rid}({ip})" if ip else rid
        code = str(row.get("code") or "OK")
        msg = html.escape(str(row.get("message") or ""))
        return f"<span style='color:{color};'>[{ts_str}] [{lvl}] [{html.escape(who)}] [{html.escape(code)}] {msg}</span>"

    def _flush_if_dirty(self) -> None:
        if self._dirty and not self._collapsed:
            self._dirty = False
            self._rebuild_view()

    def _rebuild_view(self) -> None:
        sb = self.view.verticalScrollBar()
        prev_val = sb.value() if sb else 0
        lines = [self._format_html(r) for r in self._items if self._matches(r)]
        self.view.clear()
        if lines:
            self.view.appendHtml("<br>".join(lines[-400:]))
        if sb is not None:
            sb.setValue(sb.maximum() if not self._paused else min(prev_val, sb.maximum()))

    def _toggle_pause(self) -> None:
        self._paused = not self._paused
        self.btn_pause.setText("继续" if self._paused else "暂停")

    def _toggle_fold(self) -> None:
        self._collapsed = not self._collapsed
        self._body.setVisible(not self._collapsed)
        self.btn_fold.setText("展开" if self._collapsed else "收起")
        self.setMaximumHeight(36 if self._collapsed else 16777215)

    def _clear(self) -> None:
        self._items.clear()
        self.view.clear()

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "导出回执日志", "fleet_receipts.jsonl", "JSONL (*.jsonl);;Log (*.log)")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as fp:
            for r in self._items:
                if self._matches(r):
                    fp.write(json.dumps(r, ensure_ascii=False) + "\n")
