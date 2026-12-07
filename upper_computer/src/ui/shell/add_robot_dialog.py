# @file: src/ui/shell/add_robot_dialog.py
# @brief: Modal dialog matching Web Console's Add Robot workflow (ID quick-chips, IPv4 & duplicate-IP validation).
# @exports: suggest_next_robot_id, AddRobotDialog

from __future__ import annotations

import ipaddress
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QLineEdit, QWidget

from src.network.fleet_identity_guard import validate_unique_fleet_ips
from src.network.robot_fleet_registry import get_fleet_registry
from src.ui.design_system.tokens import C_DANGER, C_TEXT_2
from src.ui.design_system.u_buttons import UButton
from src.ui.design_system.u_dialog import UDialog

_ROBOT_ID_RE = re.compile(r"^[A-Z0-9_-]{1,16}$")


def suggest_next_robot_id(existing_ids: Iterable[str]) -> str:
    """Pick the next free single-letter ID A..Z, falling back to R<n>."""
    used = {str(x or "").strip().upper() for x in existing_ids if str(x or "").strip()}
    for i in range(26):
        ch = chr(ord("A") + i)
        if ch not in used:
            return ch
    return f"R{len(used) + 1}"


class AddRobotDialog(UDialog):
    """Add Robot modal mirroring Web Console ID suggestion, quick chips, and IPv4 uniqueness validation."""

    def __init__(self, existing_robots: List[Dict[str, Any]], parent: Optional[QWidget] = None) -> None:
        super().__init__(
            title="添加机器人",
            width=430,
            height=300,
            confirm_text="确认添加",
            cancel_text="取消",
            parent=parent,
            help_text="输入机器人编号（如 A/B）和局域网 Wi-Fi IP 地址及服务端口（默认 8090）。与主页机群配置实时同步。",
        )
        self._existing = [dict(r) for r in (existing_robots or []) if r.get("id")]
        self._used_ids = {str(r["id"]).strip().upper() for r in self._existing}
        self._result: Optional[Tuple[str, str, int]] = None
        def_port = get_fleet_registry().default_port

        chips_row = QHBoxLayout()
        chips_row.setSpacing(6)
        chips_lbl = QLabel("快捷编号:", self.body_widget)
        chips_lbl.setStyleSheet(f"color: {C_TEXT_2}; font-size: 11px;")
        chips_row.addWidget(chips_lbl)
        for cid in ("A", "B", "C", "D", "E", "F"):
            btn = UButton(cid, variant="ghost", size="xs", parent=self.body_widget)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setFixedWidth(34)
            btn.setEnabled(cid not in self._used_ids)
            btn.clicked.connect(lambda _=False, c=cid: self._pick_chip(c))
            chips_row.addWidget(btn)
        chips_row.addStretch(1)
        self.body_layout.addLayout(chips_row)

        form = QFormLayout()
        form.setSpacing(10)
        self.id_edit = QLineEdit(suggest_next_robot_id(self._used_ids), self.body_widget)
        self.id_edit.setPlaceholderText("如 A、B、C")
        self.id_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.id_edit.returnPressed.connect(self.accept)

        self.ip_edit = QLineEdit(self.body_widget)
        self.ip_edit.setPlaceholderText("例如 192.168.50.102")
        self.ip_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.ip_edit.returnPressed.connect(self.accept)

        self.port_edit = QLineEdit(str(def_port), self.body_widget)
        self.port_edit.setPlaceholderText(str(def_port))
        self.port_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.port_edit.returnPressed.connect(self.accept)

        form.addRow("机器人编号", self.id_edit)
        form.addRow("Wi-Fi IP", self.ip_edit)
        form.addRow("HTTP 端口", self.port_edit)
        self.body_layout.addLayout(form)

        self.err_lbl = QLabel("", self.body_widget)
        self.err_lbl.setWordWrap(True)
        self.err_lbl.setStyleSheet(f"color: {C_DANGER}; font-size: 11px;")
        self.err_lbl.setVisible(False)
        self.body_layout.addWidget(self.err_lbl)
        self.body_layout.addStretch(1)
        if self.confirm_btn is not None:
            self.confirm_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if self.cancel_btn is not None:
            self.cancel_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.ip_edit.setFocus()

    def _pick_chip(self, cid: str) -> None:
        self.id_edit.setText(cid)
        self.err_lbl.setVisible(False)
        self.ip_edit.setFocus()

    def _show_error(self, msg: str, focus_widget: Optional[QWidget] = None) -> None:
        self.err_lbl.setText(msg)
        self.err_lbl.setVisible(True)
        if focus_widget is not None:
            focus_widget.setFocus()

    def accept(self) -> None:
        rid = self.id_edit.text().strip().upper()
        ip = self.ip_edit.text().strip()
        port_raw = self.port_edit.text().strip()
        if not rid or rid == "ALL" or not _ROBOT_ID_RE.match(rid):
            return self._show_error("请输入有效机器人编号（1-16 位字母/数字/下划线，不能为 ALL）", self.id_edit)
        if rid in self._used_ids:
            return self._show_error(f"机器人 [{rid}] 已存在，请更换编号", self.id_edit)
        if not ip:
            return self._show_error("请输入机器人 Wi-Fi 局域网 IP 地址", self.ip_edit)
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            return self._show_error("请输入有效的 IPv4 地址，例如 192.168.50.102", self.ip_edit)
        try:
            port = int(port_raw) if port_raw else get_fleet_registry().default_port
            if not (1 <= port <= 65535):
                raise ValueError
        except ValueError:
            return self._show_error("端口需为 1-65535 之间的整数", self.port_edit)

        candidate = [*self._existing, {"id": rid, "ip": ip, "port": port}]
        ok_ip, err_ip = validate_unique_fleet_ips(candidate)
        if not ok_ip:
            return self._show_error(err_ip, self.ip_edit)

        self._result = (rid, ip, port)
        super().accept()

    def result_robot(self) -> Optional[Tuple[str, str, int]]:
        return self._result
