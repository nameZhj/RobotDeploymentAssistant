# @file: src/ui/home/wizard_step1_connect.py
# @brief: Deployment Wizard Step 1 page with single smart Connect action, NIC setup, and LAN scan auto-fill.
# @exports: WizardStep1Connect

from __future__ import annotations

import html
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget

from backend.ssh_client import ssh_manager
from src.network.network_constants import is_wired_mgmt_ip
from src.services.home_conn_ops import probe_wizard_ch340_op
from src.services.home_wifi_ops import configure_nic_static_op, list_interfaces_op, restore_nic_dhcp_op, scan_multi_subnet_op
from src.services.wizard_auto_connect import connect_wizard_auto_op
from src.ui.common.async_task import run_in_background


def _mk_btn(parent: QWidget, text: str, slot: Any, tip: str = "", home_btn: str = "", css: str = "", min_h: int = 0) -> QPushButton:
    btn = QPushButton(text, parent); btn.setFocusPolicy(Qt.FocusPolicy.NoFocus); btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip: btn.setToolTip(tip)
    if home_btn: btn.setProperty("homeBtn", home_btn)
    if css: btn.setStyleSheet(css)
    if min_h > 0: btn.setMinimumHeight(min_h)
    btn.clicked.connect(slot)
    return btn


def _mk_edit(parent: QWidget, text: str = "", ph: str = "", pw: bool = False) -> QLineEdit:
    ed = QLineEdit(text, parent); ed.setFocusPolicy(Qt.FocusPolicy.ClickFocus); ed.setMinimumHeight(34)
    ed.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    if ph: ed.setPlaceholderText(ph)
    if pw: ed.setEchoMode(QLineEdit.EchoMode.Password)
    return ed


class WizardStep1Connect(QWidget):
    """Step 1 pane with unified smart connection (Wired > LoRa Serial > Wi-Fi)."""

    nextRequested, advanceToStepRequested, statusChanged = Signal(), Signal(int, bool), Signal()
    targetConnected, loraOnlyDetected = Signal(str, int), Signal(str)

    def __init__(
        self, toast_mgr: Optional[Any] = None, target_ip_getter: Optional[Callable[[], str]] = None,
        embedded: bool = False, parent: Optional[QWidget] = None, target_ctx_getter: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> None:
        super().__init__(parent)
        self._toast_mgr, self._target_ip_getter, self._target_ctx_getter, self._closing = toast_mgr, target_ip_getter, target_ctx_getter, False
        self._cached_nics: List[Dict[str, Any]] = []
        self._last_wifi_scan_ip = ""
        root = QHBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(14)

        left = QFrame(self); left.setProperty("homeCard", True); left.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        ll = QVBoxLayout(left); ll.setContentsMargins(16, 14, 16, 14); ll.setSpacing(8)
        ll.addWidget(QLabel("连接机器人", left))

        ll.addWidget(QLabel("机器人 IP", left))
        self.host_input = _mk_edit(left, "192.168.123.164", "有线或同网段 Wi-Fi IP"); ll.addWidget(self.host_input)

        row_pu = QHBoxLayout(); row_pu.setSpacing(10)
        c_p = QVBoxLayout(); c_p.setSpacing(4); c_p.addWidget(QLabel("SSH 端口", left))
        self.port_spin = QSpinBox(left); self.port_spin.setFocusPolicy(Qt.FocusPolicy.ClickFocus); self.port_spin.setRange(1, 65535); self.port_spin.setValue(22)
        self.port_spin.setFixedHeight(34); self.port_spin.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        if (le := self.port_spin.lineEdit()) is not None: le.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        c_p.addWidget(self.port_spin)
        c_u = QVBoxLayout(); c_u.setSpacing(4); c_u.addWidget(QLabel("用户名", left))
        self.user_input = _mk_edit(left, "unitree", "用户名"); c_u.addWidget(self.user_input)
        row_pu.addLayout(c_p, 1); row_pu.addLayout(c_u, 1); ll.addLayout(row_pu)

        ll.addWidget(QLabel("SSH 密码", left))
        self.pass_input = _mk_edit(left, "123", "密码", pw=True); ll.addWidget(self.pass_input)

        lora_row = QHBoxLayout(); lora_row.setSpacing(6)
        self.lora_combo = QComboBox(left); self.lora_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.lora_combo.setMinimumHeight(34)
        self.lora_combo.addItem("正在检测串口...", "")
        self._btn_lora_refresh = _mk_btn(left, "刷新", self.refresh_lora_ports, css="padding: 5px 10px; font-size: 12px;", min_h=34)
        lora_row.addWidget(self.lora_combo, 1); lora_row.addWidget(self._btn_lora_refresh)
        ll.addLayout(lora_row); ll.addStretch(1)

        lb = QHBoxLayout(); lb.setSpacing(10)
        self._btn_connect = _mk_btn(left, "连接", self.connect_auto, home_btn="primary", min_h=36)
        lb.addWidget(self._btn_connect, 1)
        if not embedded: lb.addWidget(_mk_btn(left, "下一步", self.nextRequested.emit, min_h=36))
        ll.addLayout(lb)

        right = QFrame(self); right.setProperty("homeCard", True); right.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        rl = QVBoxLayout(right); rl.setContentsMargins(16, 14, 16, 14); rl.setSpacing(8)
        rl.addWidget(QLabel("本机网卡与扫描", right))

        nic_box = QFrame(right); nic_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        nic_box.setStyleSheet("QFrame { background: rgba(29, 48, 46, 140); border: 1px solid rgba(255, 190, 140, 51); border-radius: 3px; }")
        nl = QVBoxLayout(nic_box); nl.setContentsMargins(12, 10, 12, 10); nl.setSpacing(8)
        nh = QHBoxLayout(); nh.addWidget(QLabel("以太网卡", nic_box)); nh.addStretch(1)
        nh.addWidget(_mk_btn(nic_box, "刷新", self.refresh_interfaces, css="padding: 4px 10px; font-size: 11px;", min_h=26))
        nh.addWidget(_mk_btn(nic_box, "恢复 DHCP", self.restore_nic_dhcp, css="padding: 4px 10px; font-size: 11px;", min_h=26))
        nl.addLayout(nh)

        self.nic_combo = QComboBox(nic_box); self.nic_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.nic_combo.setMinimumHeight(34)
        self.nic_combo.addItem("正在检测网卡...", ""); self.nic_combo.currentIndexChanged.connect(self._on_nic_selected); nl.addWidget(self.nic_combo)
        self.nic_badge = QLabel("正在读取网卡状态...", nic_box); self.nic_badge.setMinimumHeight(28)
        self.nic_badge.setStyleSheet("font-size: 12px; padding: 5px 8px; border-radius: 3px; background: rgba(255,255,255,10); color: #B2C4BC;")
        nl.addWidget(self.nic_badge)
        self._btn_static = _mk_btn(
            nic_box, "设为 192.168.123.200", self.set_selected_nic_static,
            css="QPushButton { padding: 6px 12px; background: rgba(240, 184, 90, 41); border: 1px solid rgba(251,191,36,140); color: #F3DCB2; font-size: 12px; font-weight: 700; }", min_h=34,
        )
        nl.addWidget(self._btn_static); rl.addWidget(nic_box)

        sh = QHBoxLayout(); sh.addWidget(QLabel("设备扫描", right)); sh.addStretch(1)
        self._lbl_scan_status = QLabel("未扫描", right); self._lbl_scan_status.setStyleSheet("color: #B2C4BC; font-size: 11px;")
        self._btn_scan = _mk_btn(right, "扫描", self.run_network_scan, home_btn="primary", css="padding: 4px 12px; font-size: 12px;", min_h=28)
        sh.addWidget(self._lbl_scan_status); sh.addWidget(self._btn_scan); rl.addLayout(sh)

        self.scan_combo = QComboBox(right); self.scan_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.scan_combo.setMinimumHeight(34)
        self.scan_combo.addItem("点击「扫描」发现同网段设备", "")
        self.scan_combo.currentIndexChanged.connect(self._on_scan_device_selected)
        rl.addWidget(self.scan_combo); rl.addStretch(1)
        root.addWidget(left, 1); root.addWidget(right, 1)

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)

    def on_enter(self, auto_trigger: bool = True) -> None:
        self.refresh_interfaces(); self.refresh_lora_ports()
        if ssh_manager.is_connected():
            self.host_input.setText(ssh_manager.host); self.port_spin.setValue(int(ssh_manager.port or 22))
            if auto_trigger: self.targetConnected.emit(ssh_manager.host, int(ssh_manager.port or 22))

    def refresh_lora_ports(self) -> None: run_in_background(probe_wizard_ch340_op, on_done=self._on_lora_ports_loaded)

    def _on_lora_ports_loaded(self, ports: Any) -> None:
        if self._closing or not isinstance(ports, list): return
        self.lora_combo.blockSignals(True); self.lora_combo.clear()
        if not ports:
            self.lora_combo.addItem("未检测到可用串口", "")
        else:
            for p in ports: self.lora_combo.addItem(f"{p['port']} · {'CH340' if p.get('is_ch340') else 'USB串口'}", p["port"])
        self.lora_combo.blockSignals(False)

    def connect_auto(self) -> None:
        host, port = self.host_input.text().strip() or "192.168.123.164", int(self.port_spin.value() or 22)
        user, pwd = self.user_input.text().strip() or "unitree", self.pass_input.text() or "123"
        com_port = str(self.lora_combo.currentData() or "").strip()
        fallback_wifi = self._last_wifi_scan_ip
        run_in_background(
            lambda: connect_wizard_auto_op(host=host, port=port, username=user, password=pwd, serial_port=com_port, fallback_wifi_host=fallback_wifi),
            busy_widgets=[self._btn_connect, self._btn_static, self._btn_scan],
            button_labels={self._btn_connect: "正在智能连接..."},
            on_done=lambda r: self._on_connect_done(host, r),
            on_error=lambda e: self._toast(f"连接异常: {e}", "error"),
        )

    connect_manual = connect_auto

    def _on_connect_done(self, req_host: str, r: Any) -> None:
        if self._closing or not isinstance(r, dict):
            return
        self.refresh_interfaces()
        ok = bool(r.get("success") or r.get("connected"))
        if ok:
            real_host = str(r.get("host") or req_host).strip()
            real_port = int(r.get("port") or 22)
            if real_host: self.host_input.setText(real_host)
            self.port_spin.setValue(real_port)
            self.targetConnected.emit(real_host, real_port)
            ch = str(r.get("channel_label") or ("LingBridge" if r.get("transport_mode") == "lora_serial" else "SSH"))
            self._toast(f"{ch} 已连接 ({real_host})", "success")
            self.statusChanged.emit()
        else:
            msg = str(r.get("msg") or "未能建立连接，请检查网线、串口或 Wi-Fi")
            self._toast(msg, "error" if ("管理员" in msg or "权限" in msg) else "warning")

    def refresh_interfaces(self) -> None:
        run_in_background(list_interfaces_op, on_done=self._on_nics_loaded)

    def _on_nics_loaded(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict):
            return
        self._cached_nics = [n for n in (res.get("interfaces") or []) if isinstance(n, dict) and not n.get("is_loopback")]
        self.nic_combo.blockSignals(True); self.nic_combo.clear()
        if not self._cached_nics:
            self.nic_combo.addItem("未找到可用网卡", ""); self.nic_combo.blockSignals(False)
            return self._update_nic_badge(None)
        pick_idx = next((i for i, n in enumerate(self._cached_nics) if n.get("is_robot_subnet")), None)
        if pick_idx is None:
            pick_idx = next((i for i, n in enumerate(self._cached_nics) if "以太网" in str(n.get("name") or "").lower() or "ethernet" in str(n.get("name") or "").lower()), 0)
        for n in self._cached_nics:
            self.nic_combo.addItem(f"{n.get('name', '')} · {n.get('ip') or '无 IP'} · {'已连接' if n.get('is_up') else '未连线'}", n.get("name", ""))
        self.nic_combo.setCurrentIndex(pick_idx); self.nic_combo.blockSignals(False); self._on_nic_selected()

    def _on_nic_selected(self) -> None:
        name = self.nic_combo.currentData()
        self._update_nic_badge(next((n for n in self._cached_nics if n.get("name") == name), None))

    def _update_nic_badge(self, nic: Optional[Dict[str, Any]]) -> None:
        if not nic:
            self.nic_badge.setText("未检测到网卡")
            self.nic_badge.setStyleSheet("font-size: 12px; padding: 5px 8px; border-radius: 3px; background: rgba(255,255,255,10); color: #7F968C;")
        elif nic.get("is_robot_subnet"):
            self.nic_badge.setText(f"网卡就绪：{nic.get('ip') or ''}")
            self.nic_badge.setStyleSheet("font-size: 12px; padding: 5px 8px; border-radius: 3px; background: rgba(143, 225, 190, 31); border: 1px solid rgba(143, 225, 190, 76); color: #8FE1BE; font-weight: 600;")
        else:
            self.nic_badge.setText(f"当前 IP：{nic.get('ip') or '未分配'}，连接时将自动配置或走串口")
            self.nic_badge.setStyleSheet("font-size: 12px; padding: 5px 8px; border-radius: 3px; background: rgba(240, 184, 90, 31); border: 1px solid rgba(240, 184, 90, 76); color: #F0B85A; font-weight: 600;")

    def set_selected_nic_static(self) -> None:
        if not (nic_name := str(self.nic_combo.currentData() or "")):
            return self._toast("请先选择本机以太网卡", "warning")
        run_in_background(
            lambda: configure_nic_static_op(nic_name, "192.168.123.200"), busy_widgets=[self._btn_static],
            on_done=lambda r: self._on_static_done(nic_name, r), on_error=lambda e: self._toast(f"配置本机网卡异常: {e}", "error"),
        )

    def _on_static_done(self, nic_name: str, res: Any) -> None:
        if self._closing: return
        if isinstance(res, dict) and res.get("success"):
            self.refresh_interfaces(); self.nic_badge.setText(f"网卡 [{html.escape(nic_name)}] 已设为 192.168.123.200")
            self.nic_badge.setStyleSheet("font-size: 11px; padding: 4px 8px; border-radius: 3px; background: rgba(143, 225, 190, 31); color: #8FE1BE; font-weight: 600;")
        else: self._toast((res.get("msg") if isinstance(res, dict) else "") or "设置本机网卡 IP 失败（可能需要管理员权限）", "error")

    def restore_nic_dhcp(self) -> None:
        if not (nic_name := str(self.nic_combo.currentData() or "")): return self._toast("请先选择需要恢复的网卡", "warning")
        run_in_background(lambda: restore_nic_dhcp_op(nic_name), on_done=lambda r: (self._toast(r.get("msg", "已恢复 DHCP"), "success" if r.get("success") else "error"), QTimer.singleShot(1200, self.refresh_interfaces)), on_error=lambda e: self._toast(f"恢复异常: {e}", "error"))

    def _set_scan_combo(self, items: List[tuple], status: str, color: str) -> None:
        self._lbl_scan_status.setText(status); self._lbl_scan_status.setStyleSheet(f"color: {color}; font-size: 11px;")
        self.scan_combo.blockSignals(True); self.scan_combo.clear()
        for label, data in items:
            self.scan_combo.addItem(label, data)
        if items:
            self.scan_combo.setCurrentIndex(0)
        self.scan_combo.blockSignals(False)

    def _on_scan_device_selected(self) -> None:
        if (ip := str(self.scan_combo.currentData() or "").strip()):
            self.host_input.setText(ip)
            self.port_spin.setValue(22)
            if not is_wired_mgmt_ip(ip):
                self._last_wifi_scan_ip = ip

    def run_network_scan(self) -> None:
        self._set_scan_combo([("正在扫描同网段设备...", "")], "扫描中...", "#FFBE8C")
        ips = [self.host_input.text().strip()] + [str(n.get("ip") or "") for n in self._cached_nics if n.get("is_up")]
        run_in_background(lambda: scan_multi_subnet_op(ips, include_ssh=True), busy_widgets=[self._btn_scan], on_done=lambda r: self.render_scan_results((r or {}).get("devices") if isinstance(r, dict) else []), on_error=lambda e: self.render_scan_results(None, error_msg=f"扫描失败: {e}"))

    def render_scan_results(self, devices: Optional[List[Dict[str, Any]]], error_msg: str = "") -> None:
        if self._closing: return
        if error_msg or not devices:
            self._set_scan_combo([(error_msg or "未发现活跃设备", "")], "扫描失败" if error_msg else "未发现设备", "#FF968F" if error_msg else "#F0B85A")
            return self._toast(error_msg or "未发现活跃设备，请检查网线或网段", "error" if error_msg else "warning")
        items = []
        for d in devices:
            ip, port = str(d.get("ip") or ""), int(d.get("port") or 8090)
            parts = [f"{ip}:{port}"]
            for val in (str(d.get("default_hint") or "").strip(), str(d.get("device_type") or "").strip()):
                if val and val not in parts:
                    parts.append(val)
            items.append((" · ".join(parts), ip))
            if ip and not is_wired_mgmt_ip(ip) and not self._last_wifi_scan_ip:
                self._last_wifi_scan_ip = ip
        self._set_scan_combo(items, f"发现 {len(devices)} 台", "#8FE1BE")
        self._on_scan_device_selected()

    def cleanup(self) -> None:
        self._closing = True
