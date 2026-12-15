# @file: src/ui/home/wizard_ssh_wifi_card.py
# @brief: Collapsible SSH soft Wi-Fi provisioning card for Deployment Wizard Step 1 with LoRa->Wi-Fi SSH auto-upgrade.
# @exports: WizardSshWifiCard

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from backend.network_manager import network_manager
from backend.ssh_client import ssh_manager
from backend.ssh_wifi_ops import ssh_connect_wifi, ssh_probe_wifi, ssh_scan_wifi
from src.ui.common.async_task import run_in_background
from src.ui.home.ops_wifi_ap_list import validate_ipv4_payload


def _mk_btn(text: str, parent: QWidget, slot: Any, home_btn: str = "", css: str = "", min_h: int = 0) -> QPushButton:
    b = QPushButton(text, parent)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if home_btn:
        b.setProperty("homeBtn", home_btn)
    if css:
        b.setStyleSheet(css)
    if min_h > 0:
        b.setMinimumHeight(min_h)
    b.clicked.connect(slot)
    return b


def _mk_edit(parent: QWidget, ph: str, pw: bool = False, text: str = "") -> QLineEdit:
    ed = QLineEdit(text, parent)
    ed.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    ed.setMinimumHeight(32)
    ed.setPlaceholderText(ph)
    if pw:
        ed.setEchoMode(QLineEdit.EchoMode.Password)
    return ed


class WizardSshWifiCard(QFrame):
    """Collapsible SSH soft Wi-Fi card protecting 192.168.123.0/24 & wired routes, upgrading LoRa->Wi-Fi SSH."""

    wifiUpgraded = Signal(str, int)

    def __init__(self, toast_mgr: Optional[Any] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._toast_mgr, self._closing, self._expanded = toast_mgr, False, False
        self.setProperty("homeCard", True)
        root = QVBoxLayout(self); root.setContentsMargins(14, 10, 14, 10); root.setSpacing(8)

        hdr = QHBoxLayout(); hdr.setSpacing(8)
        self._btn_toggle = _mk_btn("▶ 无线 Wi-Fi 配置", self, self.toggle_expanded, css="text-align: left; font-weight: 700; color: #bae6fd; background: transparent; border: none; padding: 2px;")
        self._lbl_status = QLabel("待连接 SSH", self)
        self._lbl_status.setStyleSheet("color: #94a3b8; font-size: 11px;")
        self._btn_scan = _mk_btn("扫描 Wi-Fi", self, self.scan_wifi, css="padding: 4px 10px; font-size: 11px;", min_h=28)
        hdr.addWidget(self._btn_toggle); hdr.addStretch(1); hdr.addWidget(self._lbl_status); hdr.addWidget(self._btn_scan)
        root.addLayout(hdr)

        self._body = QWidget(self)
        bl = QVBoxLayout(self._body); bl.setContentsMargins(0, 4, 0, 0); bl.setSpacing(6)

        r1 = QHBoxLayout(); r1.setSpacing(8)
        self.ap_combo = QComboBox(self._body); self.ap_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.ap_combo.setMinimumHeight(32)
        self.ap_combo.addItem("扫描或输入目标 SSID", "")
        self.ap_combo.currentIndexChanged.connect(self._on_ap_chosen)
        self.ssid_input = _mk_edit(self._body, "目标 SSID")
        self.pwd_input = _mk_edit(self._body, "Wi-Fi 密码（留空复用）", pw=True)
        r1.addWidget(self.ap_combo, 2); r1.addWidget(self.ssid_input, 2); r1.addWidget(self.pwd_input, 2)
        bl.addLayout(r1)

        r2 = QHBoxLayout(); r2.setSpacing(8)
        self.ip_mode_combo = QComboBox(self._body); self.ip_mode_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.ip_mode_combo.setMinimumHeight(32)
        self.ip_mode_combo.addItem("DHCP 自动", "auto"); self.ip_mode_combo.addItem("静态 IP", "manual")
        self.ip_mode_combo.currentIndexChanged.connect(self._on_ip_mode_changed)
        self.static_ip_input = _mk_edit(self._body, "无线 IP")
        self.mask_input = _mk_edit(self._body, "子网掩码", text="255.255.255.0"); self.mask_input.setFixedWidth(120)
        self.gw_input = _mk_edit(self._body, "默认网关"); self.gw_input.setFixedWidth(120)
        self._btn_connect = _mk_btn("连接 Wi-Fi", self._body, self.apply_wifi_connect, home_btn="primary", css="padding: 5px 14px; font-size: 12px;", min_h=32)
        for w, st in ((self.ip_mode_combo, 0), (self.static_ip_input, 1), (self.mask_input, 0), (self.gw_input, 0), (self._btn_connect, 0)):
            r2.addWidget(w, st)
        bl.addLayout(r2)
        root.addWidget(self._body)
        self.set_expanded(False)
        self._on_ip_mode_changed()

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None:
            self._toast_mgr.show_toast(msg, kind)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self._body.setVisible(self._expanded)
        arrow = "▼" if self._expanded else "▶"
        self._btn_toggle.setText(f"{arrow} 无线 Wi-Fi 配置")

    def toggle_expanded(self) -> None:
        self.set_expanded(not self._expanded)

    def _on_ip_mode_changed(self) -> None:
        is_manual = self.ip_mode_combo.currentData() == "manual"
        for w in (self.static_ip_input, self.mask_input, self.gw_input):
            w.setVisible(is_manual)

    def _on_ap_chosen(self) -> None:
        ssid = str(self.ap_combo.currentData() or "").strip()
        if ssid:
            self.ssid_input.setText(ssid)

    def reset_state(self) -> None:
        self.set_expanded(False)
        self._lbl_status.setText("待连接 SSH")
        self._lbl_status.setStyleSheet("color: #94a3b8; font-size: 11px;")
        self.ssid_input.clear(); self.pwd_input.clear(); self.static_ip_input.clear()

    def on_ssh_connected(self) -> None:
        if not ssh_manager.is_connected():
            return
        if not ssh_manager.is_high_speed:
            self.set_expanded(True)
        run_in_background(ssh_probe_wifi, on_done=self._on_probed)

    def _on_probed(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict) or not res.get("ok"):
            return
        st = res.get("state") or {}
        ip_s = str(st.get("ip_address") or res.get("ip_address") or "").strip()
        conn = str(st.get("connection") or "").strip()
        band = str(st.get("band") or "").strip()
        if ip_s:
            self._lbl_status.setText(f"wlan0: {conn or '已连'} ({ip_s} {band})")
            self._lbl_status.setStyleSheet("color: #34d399; font-size: 11px; font-weight: 600;")
        else:
            self._lbl_status.setText("wlan0 未分配无线 IP")
            self._lbl_status.setStyleSheet("color: #fbbf24; font-size: 11px;")

    def scan_wifi(self) -> None:
        if not ssh_manager.is_connected():
            return self._toast("请先连接机器人 SSH（有线或 LoRa 串口）", "warning")
        self.set_expanded(True)
        self._lbl_status.setText("正在扫描附近 Wi-Fi (5GHz 优先)...")
        run_in_background(ssh_scan_wifi, busy_widgets=[self._btn_scan], on_done=self._on_scanned, on_error=lambda e: self._toast(f"扫描异常: {e}", "error"))

    def _on_scanned(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict):
            return
        nets: List[Dict[str, Any]] = res.get("networks") or []
        self.ap_combo.blockSignals(True); self.ap_combo.clear()
        if not nets:
            self.ap_combo.addItem("未扫描到 Wi-Fi 热点，请手动输入 SSID", "")
        else:
            for ap in nets:
                s = str(ap.get("ssid") or "")
                b = f"5G" if ap.get("is_5ghz") else "2.4G"
                sig = ap.get("signal") or "--"
                mark = "★ " if ap.get("in_use") else ""
                self.ap_combo.addItem(f"{mark}{s} [{b} · {sig}% · {ap.get('security') or 'OPEN'}]", s)
            if not self.ssid_input.text().strip():
                self.ssid_input.setText(str(nets[0].get("ssid") or ""))
        self.ap_combo.blockSignals(False)
        self._toast(str(res.get("message") or "扫描完成"), "success" if res.get("ok") else "warning")

    def apply_wifi_connect(self) -> None:
        if not ssh_manager.is_connected():
            return self._toast("请先连接机器人 SSH", "warning")
        ssid = self.ssid_input.text().strip()
        if not ssid:
            return self._toast("请先选择或输入 Wi-Fi SSID", "warning")
        mode = str(self.ip_mode_combo.currentData() or "auto")
        ok_ip, ipv4_payload, err_ip = validate_ipv4_payload(mode, self.static_ip_input.text(), self.mask_input.text(), self.gw_input.text(), "")
        if not ok_ip:
            return self._toast(err_ip, "error")
        pwd = self.pwd_input.text()
        was_lora = not ssh_manager.is_high_speed
        self._lbl_status.setText(f"正在连接 '{ssid}' 并校验路由安全...")
        run_in_background(
            lambda: self._connect_and_maybe_upgrade(ssid, pwd, ipv4_payload, was_lora),
            busy_widgets=[self._btn_connect],
            on_done=self._on_connect_done,
            on_error=lambda e: self._toast(f"SSH 软配网异常: {e}", "error"),
        )

    @staticmethod
    def _connect_and_maybe_upgrade(ssid: str, pwd: str, ipv4_payload: Dict[str, Any], was_lora: bool) -> Dict[str, Any]:
        res = ssh_connect_wifi(ssid=ssid, password=pwd, ipv4=ipv4_payload)
        if not res.get("ok"):
            return res
        wifi_ip = str(res.get("ip_address") or (res.get("state") or {}).get("ip_address") or "").strip()
        res["upgraded_ssh"] = False
        if was_lora and wifi_ip:
            cur_u, cur_p, cur_port = ssh_manager.username, ssh_manager.password, int(ssh_manager.port or 22)
            for _ in range(3):
                if network_manager.probe_ssh_banner(wifi_ip, cur_port, timeout_s=2.0):
                    try:
                        import paramiko
                        probe = paramiko.SSHClient()
                        probe.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                        probe.connect(wifi_ip, port=cur_port, username=cur_u, password=cur_p, timeout=5.0, banner_timeout=10.0, auth_timeout=10.0, look_for_keys=False, allow_agent=False)
                        probe.close()
                    except Exception:
                        time.sleep(1.2)
                        continue
                    ssh_manager.set_credentials(host=wifi_ip, port=cur_port, username=cur_u, password=cur_p, transport_mode="tcp", serial_port="")
                    ok_up, _ = ssh_manager.connect(timeout=6.0)
                    if ok_up:
                        res["upgraded_ssh"] = True
                        res["upgraded_ip"] = wifi_ip
                        res["upgraded_port"] = cur_port
                        break
                time.sleep(1.2)
        return res

    def _on_connect_done(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict):
            return
        if not res.get("ok"):
            msg = str(res.get("message") or "Wi-Fi 配置失败")
            self._lbl_status.setText(msg); self._lbl_status.setStyleSheet("color: #f87171; font-size: 11px;")
            return self._toast(msg, "error")
        wifi_ip = str(res.get("ip_address") or "").strip()
        if res.get("upgraded_ssh") and wifi_ip:
            up_port = int(res.get("upgraded_port") or 22)
            self._lbl_status.setText(f"已升速至 Wi-Fi SSH ({wifi_ip}:{up_port})")
            self._lbl_status.setStyleSheet("color: #34d399; font-size: 11px; font-weight: 700;")
            self._toast(f"Wi-Fi 配网成功，已自动从 LoRa 切换至高速 Wi-Fi SSH ({wifi_ip}:{up_port})！", "success")
            self.wifiUpgraded.emit(wifi_ip, up_port)
        else:
            self._lbl_status.setText(f"Wi-Fi 已就绪 ({wifi_ip or '已连接'})")
            self._lbl_status.setStyleSheet("color: #34d399; font-size: 11px; font-weight: 600;")
            self._toast(str(res.get("message") or "Wi-Fi 配置成功"), "success")

    def cleanup(self) -> None:
        self._closing = True
