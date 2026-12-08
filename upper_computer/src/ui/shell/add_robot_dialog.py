# @file: src/ui/shell/add_robot_dialog.py
# @brief: Modal dialog accepting only robot IP/port, checking HTTP connectivity & onboard ID with automatic IP replacement.
# @exports: suggest_next_robot_id, AddRobotDialog

from __future__ import annotations

import ipaddress
from typing import Any, Dict, Iterable, List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFormLayout, QLabel, QLineEdit, QWidget

from src.network.robot_fleet_registry import get_fleet_registry
from src.services.robot_ip_discovery_service import discover_robot_by_ip_op
from src.ui.common.async_task import run_in_background
from src.ui.design_system.tokens import C_ACCENT_BRIGHT, C_DANGER, C_TEXT_2
from src.ui.design_system.u_dialog import UDialog


def suggest_next_robot_id(existing_ids: Iterable[str]) -> str:
    """Pick the next free single-letter ID A..Z, falling back to R<n>."""
    used = {str(x or "").strip().upper() for x in existing_ids if str(x or "").strip()}
    for i in range(26):
        ch = chr(ord("A") + i)
        if ch not in used:
            return ch
    return f"R{len(used) + 1}"


class AddRobotDialog(UDialog):
    """Add Robot modal accepting IP/port and verifying connectivity and onboard robot_id."""

    def __init__(self, existing_robots: List[Dict[str, Any]], parent: Optional[QWidget] = None) -> None:
        super().__init__(
            title="添加机器人",
            width=430,
            height=250,
            confirm_text="确认添加",
            cancel_text="取消",
            parent=parent,
            help_text="输入机器人局域网 Wi-Fi IP 与端口（默认 8090），系统将自动校验连通性并获取机器人 ID；若 ID 已存在则自动替换其 IP。",
        )
        del existing_robots
        self._probing, self._closed, self._probe_seq = False, False, 0
        self._result: Optional[Tuple[str, str, int]] = None
        self._discovered: Optional[Dict[str, Any]] = None
        def_port = get_fleet_registry().default_port

        hint = QLabel("仅需填写设备 IP，系统将自动连接下位机读取机器人 ID：", self.body_widget)
        hint.setStyleSheet(f"color: {C_TEXT_2}; font-size: 11px;")
        self.body_layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(10)
        self.ip_edit = QLineEdit(self.body_widget)
        self.ip_edit.setPlaceholderText("例如 192.168.50.102")
        self.ip_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.ip_edit.textChanged.connect(lambda: self._clear_status())
        self.ip_edit.returnPressed.connect(self.accept)

        self.port_edit = QLineEdit(str(def_port), self.body_widget)
        self.port_edit.setPlaceholderText(str(def_port))
        self.port_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.port_edit.textChanged.connect(lambda: self._clear_status())
        self.port_edit.returnPressed.connect(self.accept)

        form.addRow("Wi-Fi IP", self.ip_edit)
        form.addRow("HTTP 端口", self.port_edit)
        self.body_layout.addLayout(form)

        self.err_lbl = QLabel("", self.body_widget)
        self.err_lbl.setWordWrap(True)
        self.err_lbl.setVisible(False)
        self.body_layout.addWidget(self.err_lbl)
        self.body_layout.addStretch(1)
        if self.confirm_btn is not None:
            self.confirm_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if self.cancel_btn is not None:
            self.cancel_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.ip_edit.setFocus()

    def _clear_status(self) -> None:
        if not self._probing:
            self.err_lbl.clear()
            self.err_lbl.setVisible(False)

    def _show_error(self, msg: str, focus_widget: Optional[QWidget] = None) -> None:
        self.err_lbl.setStyleSheet(f"color: {C_DANGER}; font-size: 11px;")
        self.err_lbl.setText(msg)
        self.err_lbl.setVisible(True)
        if focus_widget is not None:
            focus_widget.setFocus()

    def _set_busy(self, busy: bool) -> None:
        self._probing = busy
        self.ip_edit.setEnabled(not busy)
        self.port_edit.setEnabled(not busy)
        if self.confirm_btn is not None:
            self.confirm_btn.setEnabled(not busy)
            self.confirm_btn.setText("校验中..." if busy else "确认添加")

    def accept(self) -> None:
        if self._probing:
            return
        ip = self.ip_edit.text().strip()
        port_raw = self.port_edit.text().strip()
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

        self._probe_seq += 1
        seq = self._probe_seq
        self._set_busy(True)
        self.err_lbl.setStyleSheet(f"color: {C_ACCENT_BRIGHT}; font-size: 11px;")
        self.err_lbl.setText(f"正在校验 {ip}:{port} 连通性并查询机器人 ID...")
        self.err_lbl.setVisible(True)
        run_in_background(
            lambda: discover_robot_by_ip_op(ip, port),
            on_done=lambda r, s=seq: self._on_probe_done(s, r),
            on_error=lambda e, s=seq: self._on_probe_err(s, e),
        )

    def _on_probe_done(self, seq: int, res: Any) -> None:
        if self._closed or seq != self._probe_seq:
            return
        self._set_busy(False)
        if not isinstance(res, dict) or not res.get("ok"):
            err = (res or {}).get("msg") if isinstance(res, dict) else "校验失败，请检查机器人连接"
            return self._show_error(str(err or "校验失败"), self.ip_edit)
        self._discovered = res
        self._result = (res["robot_id"], res["ip"], int(res["port"]))
        super().accept()

    def _on_probe_err(self, seq: int, err: str) -> None:
        if self._closed or seq != self._probe_seq:
            return
        self._set_busy(False)
        self._show_error(f"校验异常: {str(err or '').splitlines()[0]}", self.ip_edit)

    def reject(self) -> None:
        self._closed = True
        self._probe_seq += 1
        self._set_busy(False)
        super().reject()

    def closeEvent(self, event: Any) -> None:
        self._closed = True
        self._probe_seq += 1
        self._set_busy(False)
        super().closeEvent(event)

    def result_robot(self) -> Optional[Tuple[str, str, int]]:
        return self._result

    def discovered_robot(self) -> Optional[Dict[str, Any]]:
        return dict(self._discovered) if self._discovered else None
