# @file: src/ui/home/wizard_ssh_wifi_card.py
# @brief: Two-column Step 1 SSH soft Wi-Fi pane with scrollable AP card list and LoRa->Wi-Fi SSH auto-upgrade.
# @exports: WizardSshWifiCard

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from backend.network_manager import network_manager
from backend.ssh_client import ssh_manager
from backend.ssh_wifi_ops import ssh_connect_wifi, ssh_probe_wifi, ssh_scan_wifi
from src.ui.common.async_task import run_in_background
from src.ui.home.ops_wifi_ap_list import OpsWifiApList, validate_ipv4_payload


def _mk_btn(text: str, parent: QWidget, slot: Any, home_btn: str = "", css: str = "", min_h: int = 34) -> QPushButton:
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
    ed.setMinimumHeight(34)
    ed.setPlaceholderText(ph)
    if pw:
        ed.setEchoMode(QLineEdit.EchoMode.Password)
    return ed


def _mk_field(parent: QWidget, label: str, widget: QWidget, as_widget: bool = False) -> Any:
    host: Optional[QWidget] = None
    if as_widget:
        host = QWidget(parent)
        host.setObjectName("WizFieldWrap")
        host.setStyleSheet("QWidget#WizFieldWrap { background: transparent; border: none; }")
    vl = QVBoxLayout(host) if host is not None else QVBoxLayout()
    vl.setContentsMargins(0, 0, 0, 0); vl.setSpacing(4)
    vl.addWidget(QLabel(label, host or parent)); vl.addWidget(widget)
    return host if host is not None else vl


class WizardSshWifiCard(QWidget):
    """Two-column SSH soft Wi-Fi pane protecting 192.168.123.0/24 & wired routes, upgrading LoRa->Wi-Fi SSH."""

    wifiUpgraded = Signal(str, int)

    def __init__(self, toast_mgr: Optional[Any] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._toast_mgr, self._closing, self._expanded = toast_mgr, False, True

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        self.ap_list = OpsWifiApList(self)
        self.ap_list.ifname_input.hide()
        self.ap_list.setMinimumHeight(215)
        self._btn_scan = self.ap_list.btn_scan
        self.ap_list.scanRequested.connect(lambda: self.scan_wifi(silent_toast=False))
        self.ap_list.apSelected.connect(self._on_ap_selected)
        root.addWidget(self.ap_list, 1)

        self._form_card = QFrame(self)
        self._form_card.setProperty("homeCard", True)
        fl = QVBoxLayout(self._form_card)
        fl.setContentsMargins(16, 12, 16, 12)
        fl.setSpacing(10)

        hdr = QHBoxLayout()
        title = QLabel("无线 Wi-Fi 配置", self._form_card)
        self._lbl_status = QLabel("待连接 SSH", self._form_card)
        self._lbl_status.setProperty("homeMuted", True)
        self._lbl_status.setStyleSheet("font-size: 11px;")
        hdr.addWidget(title); hdr.addStretch(1); hdr.addWidget(self._lbl_status)
        fl.addLayout(hdr)

        r1 = QHBoxLayout(); r1.setSpacing(10)
        self.ssid_input = _mk_edit(self._form_card, "选择左侧热点或输入")
        self.pwd_input = _mk_edit(self._form_card, "留空复用已保存", pw=True)
        r1.addLayout(_mk_field(self._form_card, "目标 SSID", self.ssid_input), 1)
        r1.addLayout(_mk_field(self._form_card, "Wi-Fi 密码", self.pwd_input), 1)
        fl.addLayout(r1)

        r2 = QHBoxLayout(); r2.setSpacing(10)
        self.ip_mode_combo = QComboBox(self._form_card)
        self.ip_mode_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.ip_mode_combo.setMinimumHeight(34)
        self.ip_mode_combo.addItem("DHCP 自动", "auto")
        self.ip_mode_combo.addItem("静态 IP", "manual")
        self.ip_mode_combo.currentIndexChanged.connect(self._on_ip_mode_changed)
        self.static_ip_input = _mk_edit(self._form_card, "例如 192.168.31.100")
        self._static_ip_wrap = _mk_field(self._form_card, "无线 IP", self.static_ip_input, as_widget=True)
        r2.addLayout(_mk_field(self._form_card, "IP 分配", self.ip_mode_combo), 1)
        r2.addWidget(self._static_ip_wrap, 1)
        fl.addLayout(r2)

        self._static_extra_wrap = QWidget(self._form_card)
        self._static_extra_wrap.setObjectName("WizFieldWrap")
        self._static_extra_wrap.setStyleSheet("QWidget#WizFieldWrap { background: transparent; border: none; }")
        r3 = QHBoxLayout(self._static_extra_wrap)
        r3.setContentsMargins(0, 0, 0, 0); r3.setSpacing(10)
        self.mask_input = _mk_edit(self._static_extra_wrap, "255.255.255.0", text="255.255.255.0")
        self.gw_input = _mk_edit(self._static_extra_wrap, "例如 192.168.31.1")
        r3.addLayout(_mk_field(self._static_extra_wrap, "子网掩码", self.mask_input), 1)
        r3.addLayout(_mk_field(self._static_extra_wrap, "默认网关", self.gw_input), 1)
        fl.addWidget(self._static_extra_wrap)
        fl.addStretch(1)

        bottom = QHBoxLayout(); bottom.setSpacing(10)
        self._btn_connect = _mk_btn("连接 Wi-Fi", self._form_card, self.apply_wifi_connect, home_btn="primary", css="padding: 6px 16px; font-size: 12px;", min_h=34)
        bottom.addStretch(1); bottom.addWidget(self._btn_connect)
        fl.addLayout(bottom)

        root.addWidget(self._form_card, 1)
        self.set_expanded(True)
        self._on_ip_mode_changed()

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None:
            self._toast_mgr.show_toast(msg, kind)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.ap_list.setVisible(self._expanded)
        self._form_card.setVisible(self._expanded)

    def toggle_expanded(self) -> None:
        self.set_expanded(not self._expanded)

    def _on_ip_mode_changed(self) -> None:
        is_manual = self.ip_mode_combo.currentData() == "manual"
        self._static_ip_wrap.setVisible(is_manual)
        self._static_extra_wrap.setVisible(is_manual)

    def _on_ap_selected(self, item: Dict[str, Any]) -> None:
        ssid = str(item.get("ssid") or "").strip()
        if ssid:
            self.ssid_input.setText(ssid)
            self.ap_list.set_selected_ssid(ssid)

    def _set_status(self, text: str, color: str = "#B2C4BC", bold: bool = False) -> None:
        w = " font-weight: 600;" if bold else ""
        self._lbl_status.setText(text)
        self._lbl_status.setStyleSheet(f"color: {color}; font-size: 11px;{w}")

    def reset_state(self) -> None:
        self.set_expanded(True)
        self._set_status("待连接 SSH")
        self.ap_list.set_transport("none")
        self.ap_list.set_scan_data([], error="")
        self.ssid_input.clear(); self.pwd_input.clear(); self.static_ip_input.clear()

    def on_ssh_connected(self) -> None:
        if not ssh_manager.is_connected():
            return
        self.set_expanded(True)
        self.ap_list.set_transport("ssh")
        run_in_background(ssh_probe_wifi, on_done=self._on_probed)
        if ssh_manager.is_high_speed:
            self.scan_wifi(silent_toast=True)
        else:
            self._set_status("LingBridge 已连，点击「刷新」扫描 Wi-Fi", "#F3DCB2")

    def _on_probed(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict) or not res.get("ok"):
            return
        st = res.get("state") or {}
        ip_s = str(st.get("ip_address") or res.get("ip_address") or "").strip()
        conn = str(st.get("connection") or "").strip()
        band = str(st.get("band") or "").strip()
        if ip_s:
            self._set_status(f"wlan0: {conn or '已连'} ({ip_s} {band})".strip(), "#8FE1BE", bold=True)
        else:
            self._set_status("wlan0 未分配无线 IP", "#F0B85A")

    def scan_wifi(self, silent_toast: bool = False) -> None:
        if not ssh_manager.is_connected():
            if not silent_toast:
                self._toast("请先连接机器人 SSH", "warning")
            return
        self.set_expanded(True)
        self.ap_list.set_transport("ssh")
        self.ap_list.set_scanning(True)
        self._lbl_status.setText("正在扫描附近 Wi-Fi...")
        run_in_background(
            ssh_scan_wifi,
            busy_widgets=[self._btn_scan],
            on_done=lambda res: self._on_scanned(res, silent_toast=silent_toast),
            on_error=lambda e: self._on_scan_error(str(e)),
        )

    def _on_scan_error(self, err: str) -> None:
        if self._closing:
            return
        self.ap_list.set_scanning(False)
        self.ap_list.set_scan_data([], error=err)
        self._toast(f"扫描异常: {err}", "error")

    def _on_scanned(self, res: Any, silent_toast: bool = False) -> None:
        if self._closing or not isinstance(res, dict):
            return
        self.ap_list.set_scanning(False)
        nets: List[Dict[str, Any]] = res.get("networks") or []
        err = "" if res.get("ok") else str(res.get("message") or "扫描失败")
        self.ap_list.set_scan_data(nets, scan_time=time.strftime("%H:%M:%S"), error=err)
        if nets and not self.ssid_input.text().strip():
            first_ssid = str(nets[0].get("ssid") or "").strip()
            if first_ssid:
                self.ssid_input.setText(first_ssid)
                self.ap_list.set_selected_ssid(first_ssid)
        if not silent_toast:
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
        self._lbl_status.setText(f"正在连接 '{ssid}'...")
        run_in_background(
            lambda: self._connect_and_maybe_upgrade(ssid, pwd, ipv4_payload, was_lora),
            busy_widgets=[self._btn_connect],
            on_done=self._on_connect_done,
            on_error=lambda e: self._toast(f"SSH 配网异常: {e}", "error"),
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
                        res["upgraded_ssh"], res["upgraded_ip"], res["upgraded_port"] = True, wifi_ip, cur_port
                        break
                time.sleep(1.2)
        return res

    def _on_connect_done(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict):
            return
        if not res.get("ok"):
            msg = str(res.get("message") or "Wi-Fi 配置失败")
            self._set_status(msg, "#FF968F")
            return self._toast(msg, "error")
        wifi_ip = str(res.get("ip_address") or "").strip()
        if res.get("upgraded_ssh") and wifi_ip:
            up_port = int(res.get("upgraded_port") or 22)
            self._set_status(f"已切至 Wi-Fi SSH ({wifi_ip}:{up_port})", "#8FE1BE", bold=True)
            self._toast(f"Wi-Fi 配网成功，已自动切换至 Wi-Fi SSH ({wifi_ip}:{up_port})", "success")
            self.wifiUpgraded.emit(wifi_ip, up_port)
        else:
            self._set_status(f"Wi-Fi 已就绪 ({wifi_ip or '已连接'})", "#8FE1BE", bold=True)
            self._toast(str(res.get("message") or "Wi-Fi 配置成功"), "success")

    def cleanup(self) -> None:
        self._closing = True
