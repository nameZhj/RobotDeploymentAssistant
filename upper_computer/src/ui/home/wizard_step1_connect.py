# @file: src/ui/home/wizard_step1_connect.py
# @brief: Deployment Wizard Step 1 page for robot connection params, PC Ethernet NIC direct config, and LAN device scan.
# @exports: WizardStep1Connect

from __future__ import annotations

import html
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QLayout, QLineEdit,
    QPushButton, QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from backend.ssh_client import ssh_manager
from src.services.home_conn_ops import connect_wizard_ssh_op, probe_wizard_ch340_op
from src.services.home_wifi_ops import auto_connect_op, configure_nic_static_op, list_interfaces_op, restore_nic_dhcp_op, scan_multi_subnet_op
from src.ui.common.async_task import run_in_background


def _clear_layout(lay: QLayout) -> None:
    while lay.count() > 0:
        item = lay.takeAt(0)
        if (w := item.widget()) is not None:
            w.setParent(None); w.deleteLater()


def _mk_btn(parent: QWidget, text: str, slot: Any, tip: str = "", home_btn: str = "", css: str = "", min_h: int = 0) -> QPushButton:
    btn = QPushButton(text, parent)
    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus); btn.setCursor(Qt.CursorShape.PointingHandCursor)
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
    """Step 1 pane mirroring #wizard-step-1 in wizard_modal.html."""

    nextRequested, advanceToStepRequested, statusChanged = Signal(), Signal(int, bool), Signal()
    targetConnected, loraOnlyDetected = Signal(str, int), Signal(str)

    def __init__(self, toast_mgr: Optional[Any] = None, target_ip_getter: Optional[Callable[[], str]] = None, embedded: bool = False, parent: Optional[QWidget] = None, target_ctx_getter: Optional[Callable[[], Dict[str, Any]]] = None) -> None:
        super().__init__(parent)
        self._toast_mgr, self._target_ip_getter, self._target_ctx_getter, self._closing = toast_mgr, target_ip_getter, target_ctx_getter, False
        self._probe_seq, self._cached_nics = 0, []
        root = QHBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(14)

        left = QFrame(self); left.setProperty("homeCard", True); left.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        ll = QVBoxLayout(left); ll.setContentsMargins(16, 14, 16, 14); ll.setSpacing(8)
        lh = QHBoxLayout(); lh.addWidget(QLabel("SSH 连接", left)); lh.addStretch(1)
        b_seg = QLabel("有线 / Wi-Fi / LoRa", left); b_seg.setProperty("homeBadge", True); lh.addWidget(b_seg); ll.addLayout(lh)

        ll.addWidget(QLabel("机器人 IP", left))
        self.host_input = _mk_edit(left, "192.168.123.164"); ll.addWidget(self.host_input)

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
        self.lora_combo.addItem("自动探测 LoRa 串口", "")
        self._btn_lora_refresh = _mk_btn(left, "刷新", self.refresh_lora_ports, css="padding: 5px 10px; font-size: 12px;", min_h=34)
        self._btn_lora_connect = _mk_btn(left, "LoRa SSH", self.connect_lora_ssh, css="padding: 5px 12px; font-size: 12px; background: rgba(139,92,246,45); border: 1px solid rgba(167,139,250,140); color: #ddd6fe; font-weight: 600;", min_h=34)
        lora_row.addWidget(self.lora_combo, 1); lora_row.addWidget(self._btn_lora_refresh); lora_row.addWidget(self._btn_lora_connect)
        ll.addLayout(lora_row); ll.addStretch(1)
        lb = QHBoxLayout(); lb.setSpacing(10)
        self._btn_connect = _mk_btn(left, "有线 / Wi-Fi 连接", self.connect_manual, home_btn="primary", min_h=36)
        lb.addWidget(self._btn_connect, 1)
        if not embedded: lb.addWidget(_mk_btn(left, "下一步", self.nextRequested.emit, min_h=36))
        ll.addLayout(lb)

        right = QFrame(self); right.setProperty("homeCard", True); right.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        rl = QVBoxLayout(right); rl.setContentsMargins(16, 14, 16, 14); rl.setSpacing(8)
        rh = QHBoxLayout(); rh.addWidget(QLabel("本机网卡", right)); rh.addStretch(1)
        b_gd = QLabel("已就绪", right); b_gd.setStyleSheet("background: rgba(16,185,129,51); color: #10b981; border-radius: 10px; padding: 2px 8px; font-size: 12px;")
        rh.addWidget(b_gd); rl.addLayout(rh)

        nic_box = QFrame(right); nic_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        nic_box.setStyleSheet("QFrame { background: rgba(15,23,42,140); border: 1px solid rgba(56,189,248,51); border-radius: 8px; }")
        nl = QVBoxLayout(nic_box); nl.setContentsMargins(12, 10, 12, 10); nl.setSpacing(8)
        nh = QHBoxLayout(); nh.addWidget(QLabel("以太网卡", nic_box)); nh.addStretch(1)
        nh.addWidget(_mk_btn(nic_box, "刷新", self.refresh_interfaces, "刷新网卡列表", css="padding: 4px 10px; font-size: 11px;", min_h=26))
        nh.addWidget(_mk_btn(nic_box, "恢复 DHCP", self.restore_nic_dhcp, "恢复自动获取 IP", css="padding: 4px 10px; font-size: 11px;", min_h=26))
        nl.addLayout(nh)

        self.nic_combo = QComboBox(nic_box); self.nic_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.nic_combo.setMinimumHeight(34)
        self.nic_combo.addItem("正在检测网卡...", ""); self.nic_combo.currentIndexChanged.connect(self._on_nic_selected); nl.addWidget(self.nic_combo)
        self.nic_badge = QLabel("正在读取网卡状态...", nic_box); self.nic_badge.setMinimumHeight(28)
        self.nic_badge.setStyleSheet("font-size: 12px; padding: 5px 8px; border-radius: 4px; background: rgba(255,255,255,10); color: #9ca3af;")
        nl.addWidget(self.nic_badge)

        nb = QHBoxLayout(); nb.setSpacing(8)
        self._btn_static = _mk_btn(
            nic_box, "设为 192.168.123.200", self.set_selected_nic_static, "将选中以太网卡设为 192.168.123.200",
            css="QPushButton { padding: 6px 12px; background: rgba(245,158,11,41); border: 1px solid rgba(251,191,36,140); color: #fcd34d; font-size: 12px; font-weight: 700; }", min_h=34,
        )
        self._btn_auto = _mk_btn(
            nic_box, "一键直连", self.one_click_direct_connect,
            css="QPushButton { padding: 6px 12px; background: qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #0284c7,stop:1 #2563eb); border: none; color: #ffffff; font-size: 12px; font-weight: 700; }", min_h=34,
        )
        nb.addWidget(self._btn_static, 1); nb.addWidget(self._btn_auto, 1); nl.addLayout(nb); rl.addWidget(nic_box)

        sh = QHBoxLayout(); sh.addWidget(QLabel("设备扫描", right)); sh.addStretch(1)
        self._btn_scan = _mk_btn(right, "扫描", self.run_network_scan, home_btn="primary", css="padding: 4px 12px; font-size: 12px;", min_h=28)
        sh.addWidget(self._btn_scan); rl.addLayout(sh)

        scroll = QScrollArea(right); scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(78 if embedded else 96); scroll.setMaximumHeight(112 if embedded else 135)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
        self._scan_host = QWidget(scroll)
        self._scan_lay = QVBoxLayout(self._scan_host); self._scan_lay.setContentsMargins(0, 0, 0, 0); self._scan_lay.setSpacing(6)
        self._scan_lay.addWidget(QLabel("点击扫描同网段设备", self._scan_host))
        scroll.setWidget(self._scan_host); rl.addWidget(scroll, 1)
        root.addWidget(left, 1); root.addWidget(right, 1)

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)

    def _current_host(self) -> str:
        return self.host_input.text().strip() or (str(self._target_ip_getter() or "").strip() if self._target_ip_getter else "192.168.123.164")

    def on_enter(self, auto_trigger: bool = True) -> None:
        self.refresh_interfaces(); self.refresh_lora_ports()
        if ssh_manager.is_connected():
            self.host_input.setText(ssh_manager.host); self.port_spin.setValue(int(ssh_manager.port or 22))
            if auto_trigger: self.targetConnected.emit(ssh_manager.host, int(ssh_manager.port or 22))

    def refresh_lora_ports(self) -> None: run_in_background(probe_wizard_ch340_op, on_done=self._on_lora_ports_loaded)

    def _on_lora_ports_loaded(self, ports: Any) -> None:
        if self._closing or not isinstance(ports, list): return
        self.lora_combo.blockSignals(True); self.lora_combo.clear()
        if not ports: self.lora_combo.addItem("未检测到 LoRa 串口", "")
        else:
            for p in ports: self.lora_combo.addItem(f"{p['port']} · {'CH340' if p.get('is_ch340') else 'USB串口'}", p["port"])
        self.lora_combo.blockSignals(False)

    def connect_manual(self) -> None:
        host, port = self.host_input.text().strip() or "192.168.123.164", int(self.port_spin.value())
        user, pwd = self.user_input.text().strip() or "unitree", self.pass_input.text() or "123"
        run_in_background(
            lambda: connect_wizard_ssh_op(host=host, port=port, username=user, password=pwd, transport_mode="tcp"),
            busy_widgets=[self._btn_connect, self._btn_lora_connect],
            button_labels={self._btn_connect: "正在建立有线 SSH..."},
            on_done=lambda r: self._on_manual_conn_done(host, r),
            on_error=lambda e: self._toast(f"SSH 连接异常: {e}", "error"),
        )

    def connect_lora_ssh(self) -> None:
        host, port = self.host_input.text().strip() or "192.168.123.164", int(self.port_spin.value())
        user, pwd = self.user_input.text().strip() or "unitree", self.pass_input.text() or "123"
        com_port = str(self.lora_combo.currentData() or "").strip()
        self._toast("正在通过 CH32 LoRa (9600bps) 握手并建立 SSH，预计 5~15 秒...", "info")
        run_in_background(
            lambda: connect_wizard_ssh_op(host=host, port=port, username=user, password=pwd, transport_mode="lora_serial", serial_port=com_port),
            busy_widgets=[self._btn_lora_connect, self._btn_connect],
            button_labels={self._btn_lora_connect: "LoRa 握手中..."},
            on_done=lambda r: self._on_manual_conn_done(host, r),
            on_error=lambda e: self._toast(f"LoRa SSH 异常: {e}", "error"),
        )

    def _on_manual_conn_done(self, host: str, r: Any) -> None:
        if self._closing or not isinstance(r, dict):
            return
        ok = bool(r.get("success"))
        if ok:
            self.targetConnected.emit(str(r.get("host") or host), int(r.get("port") or 22))
        self._toast(r.get("msg") or ("SSH 连接成功，正在自动执行环境预检..." if ok else "SSH 连接失败"), "success" if ok else "error")
        self.statusChanged.emit()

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
            self.nic_badge.setStyleSheet("font-size: 12px; padding: 5px 8px; border-radius: 4px; background: rgba(255,255,255,10); color: #6b7280;")
        elif nic.get("is_robot_subnet"):
            self.nic_badge.setText(f"网卡就绪：{nic.get('ip') or ''}")
            self.nic_badge.setStyleSheet("font-size: 12px; padding: 5px 8px; border-radius: 4px; background: rgba(16,185,129,31); border: 1px solid rgba(16,185,129,76); color: #10b981; font-weight: 600;")
        else:
            self.nic_badge.setText(f"当前 IP：{nic.get('ip') or '未分配'}，请先设为同网段")
            self.nic_badge.setStyleSheet("font-size: 12px; padding: 5px 8px; border-radius: 4px; background: rgba(245,158,11,31); border: 1px solid rgba(245,158,11,76); color: #f59e0b; font-weight: 600;")

    def set_selected_nic_static(self) -> None:
        nic_name = str(self.nic_combo.currentData() or "")
        if not nic_name:
            return self._toast("请先选择本机以太网卡", "warning")
        run_in_background(
            lambda: configure_nic_static_op(nic_name, "192.168.123.200"), busy_widgets=[self._btn_static],
            on_done=lambda r: self._on_static_done(nic_name, r), on_error=lambda e: self._toast(f"配置本机网卡异常: {e}", "error"),
        )

    def _on_static_done(self, nic_name: str, res: Any) -> None:
        if self._closing: return
        if isinstance(res, dict) and res.get("success"):
            self.refresh_interfaces(); self.nic_badge.setText(f"网卡 [{html.escape(nic_name)}] 已设为 192.168.123.200")
            self.nic_badge.setStyleSheet("font-size: 11px; padding: 4px 8px; border-radius: 4px; background: rgba(16,185,129,31); color: #34d399; font-weight: 600;")
        else: self._toast((res.get("msg") if isinstance(res, dict) else "") or "设置本机网卡 IP 失败（可能需要管理员权限）", "error")

    def restore_nic_dhcp(self) -> None:
        if not (nic_name := str(self.nic_combo.currentData() or "")): return self._toast("请先选择需要恢复的网卡", "warning")
        run_in_background(lambda: restore_nic_dhcp_op(nic_name), on_done=lambda r: (self._toast(r.get("msg", "已恢复 DHCP"), "success" if r.get("success") else "error"), QTimer.singleShot(1200, self.refresh_interfaces)), on_error=lambda e: self._toast(f"恢复异常: {e}", "error"))

    def one_click_direct_connect(self) -> None:
        target_ip, ssh_port = self.host_input.text().strip() or "192.168.123.164", int(self.port_spin.value() or 22)
        user, pwd = self.user_input.text().strip() or "unitree", self.pass_input.text() or "123"
        def _probe_and_ssh() -> Dict[str, Any]:
            auto = auto_connect_op(force_nic=True, update_global_active=False, preferred_host=target_ip)
            from backend.network_manager import network_manager
            cands = list(dict.fromkeys([c for c in (target_ip, str((auto or {}).get("target_ip") or "").strip(), "192.168.123.164", "192.168.123.161", "192.168.123.162") if c]))
            for cand in cands:
                if network_manager.probe_ssh_banner(cand, ssh_port, timeout_s=1.2):
                    return connect_wizard_ssh_op(host=cand, port=ssh_port, username=user, password=pwd, transport_mode="tcp")
            return auto
        run_in_background(_probe_and_ssh, busy_widgets=[self._btn_auto], button_labels={self._btn_auto: "正在配置网卡并探测 SSH..."}, on_done=self._on_one_click_done, on_error=lambda e: self._toast(f"一键直连异常: {e}", "error"))

    def _on_one_click_done(self, res: Any) -> None:
        if self._closing: return
        self.refresh_interfaces()
        if isinstance(res, dict) and res.get("connected"):
            tip = str(res.get("host") or res.get("target_ip") or self._current_host())
            if tip: self.host_input.setText(tip)
            if res.get("ssh_connected"):
                self.port_spin.setValue(int(res.get("port") or 22))
            self.targetConnected.emit(tip, int(res.get("port") or (22 if res.get("ssh_connected") else 8090)))
            self._toast(res.get("msg") or "成功连接至机器人，正在自动执行环境预检...", "success"); self.statusChanged.emit()
        else:
            msg = str(res.get("msg") or "") if isinstance(res, dict) else ""
            self._toast(msg or "未能探测到在线机器人，请检查网线或改用 LoRa 串口无线连接", "error" if ("管理员" in msg or "权限" in msg) else "warning")

    def run_network_scan(self) -> None:
        _clear_layout(self._scan_lay); lbl = QLabel("正在扫描当前局域网 SSH(:22) 与服务(:8090) ...", self._scan_host); lbl.setStyleSheet("color: #00f0ff; font-size: 12px;")
        self._scan_lay.addWidget(lbl)
        ips = [self.host_input.text().strip()] + [str(n.get("ip") or "") for n in self._cached_nics]
        run_in_background(lambda: scan_multi_subnet_op(ips, include_ssh=True), busy_widgets=[self._btn_scan], on_done=lambda r: self.render_scan_results((r or {}).get("devices") if isinstance(r, dict) else []), on_error=lambda e: self.render_scan_results(None, error_msg=f"扫描失败: {e}"))

    def render_scan_results(self, devices: Optional[List[Dict[str, Any]]], error_msg: str = "") -> None:
        if self._closing: return
        _clear_layout(self._scan_lay)
        if error_msg or not devices:
            txt = error_msg or "未发现活跃设备。请确认网线已连接、电脑网卡已配置为 192.168.123.x 网段且机器人已开机。"
            lbl = QLabel(txt, self._scan_host); lbl.setWordWrap(True)
            lbl.setStyleSheet(f"color: {'#f87171' if error_msg else '#fbbf24'}; font-size: 12px;")
            return self._scan_lay.addWidget(lbl)
        for dev in devices:
            ip, port = str(dev.get("ip") or ""), int(dev.get("port") or 8090)
            row = QFrame(self._scan_host); row.setProperty("homeCard", True); rl = QHBoxLayout(row); rl.setContentsMargins(10, 8, 10, 8)
            info = QVBoxLayout(); info.setSpacing(2)
            t = QLabel(f"{ip}:{port}", row); t.setStyleSheet("font-family: Consolas, monospace; font-weight: 700; color: #ffffff;")
            d = QLabel(f"{dev.get('device_type', '')} - {dev.get('default_hint', '')}", row); d.setStyleSheet("font-size: 11px; color: #9ca3af;")
            info.addWidget(t); info.addWidget(d); rl.addLayout(info, 1)
            rl.addWidget(_mk_btn(row, "SSH 连接", lambda _=False, h=ip: (self.host_input.setText(h), self.port_spin.setValue(22), self.connect_manual()), home_btn="primary", css="padding: 4px 10px; font-size: 12px;"))
            self._scan_lay.addWidget(row)

    def cleanup(self) -> None:
        self._closing = True
