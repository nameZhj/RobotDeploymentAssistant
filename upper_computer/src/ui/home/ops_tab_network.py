# @file: src/ui/home/ops_tab_network.py
# @brief: Ops Center Tab 2 (Network Management) with 3-transport banner, PC NIC/CH341 drawer, 5G AP list, and Wi-Fi IPv4 config.
# @exports: OpsTabNetwork

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget

from backend.http_lower_bridge import http_lower_bridge
from src.network.network_constants import WIRED_DEFAULT_ROBOT_IP, WIRED_PC_STATIC_IP, is_forbidden_onboard_ifname, is_wired_mgmt_ip
from src.protocol.http_keepalive_pool import get_http_keepalive_pool
from src.services.home_conn_ops import check_win_ch341_op, install_win_ch341_op
from src.services.home_wifi_ops import (
    configure_nic_static_op, configure_wifi_ipv4_op, connect_robot_wifi_op, get_wifi_transport_status_op, list_interfaces_op, probe_robot_wifi_op, restore_nic_dhcp_op, scan_robot_wifi_op,
)
from src.services.studio_launcher import notify_studio_fleet_updated
from src.ui.common.async_task import run_in_background
from src.ui.home.home_console_strip import ExpandableConsoleStrip
from src.ui.home.home_overlays import HelpBubbleIcon
from src.ui.home.home_theme import validate_robot_id
from src.ui.home.ops_wifi_ap_list import OpsWifiApList, _btn, format_transport_badge, mk_edit, render_wired_pills, validate_ipv4_payload


class OpsTabNetwork(QWidget):
    """Tab 2 mirroring #tab-network + TabNetwork in js/tab_panels.js."""

    statusChanged, wiredTargetRequested = Signal(), Signal(str)

    def __init__(self, fleet_banner: Optional[Any] = None, toast_mgr: Optional[Any] = None, target_ip_getter: Optional[Callable[[], str]] = None, target_ctx_getter: Optional[Callable[[], Dict[str, Any]]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._fleet_banner, self._toast_mgr, self._target_ip_getter, self._target_ctx_getter, self._closing = fleet_banner, toast_mgr, target_ip_getter, target_ctx_getter, False
        self._detect_seq, self._scan_seq, self._eth_attention = 0, 0, False
        self._active_transport, self.current_wifi_ip = "none", ""
        self._saved_profiles, self._wifi_state, self._local_eth_status = {}, {}, None
        self._ch341_recheck_timer = QTimer(self); self._ch341_recheck_timer.setSingleShot(True); self._ch341_recheck_timer.timeout.connect(self.load_win_ch341)
        self._eth_recheck_timer = QTimer(self); self._eth_recheck_timer.setSingleShot(True); self._eth_recheck_timer.timeout.connect(self._on_eth_settled)

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(10)
        root.addWidget(self._build_transport_banner()); root.addWidget(self._build_pc_tools_drawer())
        cols = QHBoxLayout(); cols.setSpacing(12)
        self.ap_list = OpsWifiApList(self); self.ap_list.apSelected.connect(self.select_wifi_network)
        self.ap_list.scanRequested.connect(lambda: self.scan_robot_wifi(True)); cols.addWidget(self.ap_list, 1)

        right = QWidget(self); rl = QVBoxLayout(right); rl.setContentsMargins(0, 0, 0, 0); rl.setSpacing(10)
        rl.addWidget(self._build_connect_card()); rl.addWidget(self._build_ipv4_card()); rl.addWidget(self._build_wired_card()); rl.addStretch(1)
        cols.addWidget(right, 1); root.addLayout(cols, 1)
        self.console_strip = ExpandableConsoleStrip(title="操作日志", toast_mgr=toast_mgr, parent=self)
        self.console_strip.append_line("就绪。", "info"); root.addWidget(self.console_strip); self.on_ipv4_mode_change()

    def _build_transport_banner(self) -> QFrame:
        bar = QFrame(self); bar.setProperty("homeCard", True); hl = QHBoxLayout(bar); hl.setContentsMargins(14, 10, 14, 10); hl.setSpacing(8)
        self.transport_badge = QLabel("检测中...", bar)
        self.transport_badge.setStyleSheet("background: rgba(148,163,184,35); color: #94a3b8; border-radius: 10px; padding: 3px 10px; font-size: 12px; font-weight: 700;")
        self.transport_desc = QLabel("正在检测有线、串口与 Wi-Fi 通道", bar); self.transport_desc.setStyleSheet("color: #cbd5e1; font-size: 12px;")
        self.btn_set_eth = _btn(f"设为 {WIRED_PC_STATIC_IP}", bar, "primary", self.set_pc_eth_static)
        self.btn_set_eth.setToolTip(f"将本机物理以太网卡主动设为 {WIRED_PC_STATIC_IP}，不会在后台静默更改您的网卡")
        for w, st in ((self.transport_badge, 0), (self.transport_desc, 1), (self.btn_set_eth, 0), (_btn("重新检测", bar, slot=self.detect_transport_and_load), 0), (_btn("网卡/串口", bar, slot=self.toggle_pc_tools), 0)):
            hl.addWidget(w, st)
        return bar

    def _build_pc_tools_drawer(self) -> QFrame:
        self.pc_tools_drawer = QFrame(self); self.pc_tools_drawer.setProperty("homeCard", True); self.pc_tools_drawer.hide()
        hl = QHBoxLayout(self.pc_tools_drawer); hl.setContentsMargins(14, 10, 14, 10); hl.setSpacing(12)
        self.nic_combo = QComboBox(self.pc_tools_drawer); self.nic_combo.setMinimumWidth(200)
        self.lbl_ch341 = QLabel("正在检测 Windows 串口...", self.pc_tools_drawer); self.lbl_ch341.setStyleSheet("color: #94a3b8; font-size: 11px;")
        for w, st in ((QLabel("本机以太网卡", self.pc_tools_drawer), 0), (self.nic_combo, 1), (_btn("刷新", self.pc_tools_drawer, slot=self.load_nics), 0), (_btn("恢复 DHCP", self.pc_tools_drawer, slot=self.restore_dhcp), 0), (QLabel("LoRa 串口驱动", self.pc_tools_drawer), 0), (self.lbl_ch341, 1), (_btn("刷新", self.pc_tools_drawer, slot=self.load_win_ch341), 0), (_btn("安装驱动", self.pc_tools_drawer, "primary", self.install_win_ch341), 0)):
            hl.addWidget(w, st)
        return self.pc_tools_drawer

    def _build_connect_card(self) -> QFrame:
        c = QFrame(self); c.setProperty("homeCard", True); vl = QVBoxLayout(c); vl.setContentsMargins(14, 10, 14, 10); vl.setSpacing(8)
        hdr = QHBoxLayout(); t = QLabel("连接 Wi-Fi", c); t.setStyleSheet("font-size: 13px; font-weight: 700; color: #f9fafb;")
        hdr.addWidget(t); hdr.addStretch(1); hdr.addWidget(_btn("刷新状态", c, slot=self.probe_robot_wifi))
        hdr.addWidget(HelpBubbleIcon("配网通道优先级\n按 有线 > LoRa 串口 > 无线 Wi-Fi 优先级自动选择通道，均无需 SSH。", align_right=True, parent=c)); vl.addLayout(hdr)
        r1 = QHBoxLayout(); r1.addWidget(QLabel("Wi-Fi 名", c)); self.ssid_input = mk_edit("Wi-Fi 名称", c); r1.addWidget(self.ssid_input, 1); vl.addLayout(r1)
        r2 = QHBoxLayout(); r2.addWidget(QLabel("密码", c))
        self.pwd_input = mk_edit("密码（开放网络留空）", c); self.pwd_input.setEchoMode(QLineEdit.EchoMode.Password); self.pwd_input.returnPressed.connect(self.connect_robot_wifi)
        self.btn_toggle_pwd = _btn("显示", c, slot=self.toggle_password_visibility); self.btn_connect = _btn("连接", c, "success", self.connect_robot_wifi)
        r2.addWidget(self.pwd_input, 1); r2.addWidget(self.btn_toggle_pwd); r2.addWidget(self.btn_connect); vl.addLayout(r2); return c

    def _build_ipv4_card(self) -> QFrame:
        c = QFrame(self); c.setProperty("homeCard", True); vl = QVBoxLayout(c); vl.setContentsMargins(14, 10, 14, 10); vl.setSpacing(8)
        hdr = QHBoxLayout(); t = QLabel("无线 IP 配置", c); t.setStyleSheet("font-size: 13px; font-weight: 700; color: #f9fafb;")
        self.lbl_profile_hint = QLabel("未选中热点", c); self.lbl_profile_hint.setStyleSheet("color: #38bdf8; font-size: 11px;")
        hdr.addWidget(t); hdr.addStretch(1); hdr.addWidget(self.lbl_profile_hint); vl.addLayout(hdr)
        r1 = QHBoxLayout(); self.ipv4_mode_combo = QComboBox(c)
        self.ipv4_mode_combo.addItem("DHCP 自动", "auto"); self.ipv4_mode_combo.addItem("静态 Wi-Fi IP", "manual")
        self.ipv4_mode_combo.currentIndexChanged.connect(lambda _i: self.on_ipv4_mode_change())
        self.static_ip_input = mk_edit("如 192.168.10.88", c); self.static_ip_input.setToolTip("禁止与 192.168.123.0/24 有线管理段重叠")
        self.netmask_input = mk_edit("255.255.255.0", c, "255.255.255.0")
        r1.addWidget(self.ipv4_mode_combo); r1.addWidget(self.static_ip_input, 1); r1.addWidget(self.netmask_input, 1); vl.addLayout(r1)
        r2 = QHBoxLayout(); self.gateway_input = mk_edit("网关（可选）", c); self.dns_input = mk_edit("DNS（可选）", c); self.btn_apply_ipv4 = _btn("应用 IP", c, "primary", self.set_robot_wifi_ipv4)
        r2.addWidget(self.gateway_input, 1); r2.addWidget(self.dns_input, 1); r2.addWidget(self.btn_apply_ipv4); vl.addLayout(r2)
        r3 = QHBoxLayout(); self.lbl_current_wifi_ip = QLabel("当前无线 IP: 未知", c); self.lbl_current_wifi_ip.setStyleSheet("color: #cbd5e1; font-size: 12px;")
        self.bind_id_input = mk_edit("ID", c, "A"); self.bind_id_input.setMaxLength(20); self.bind_id_input.setFixedWidth(64)
        r3.addWidget(self.lbl_current_wifi_ip, 1); r3.addWidget(self.bind_id_input); r3.addWidget(_btn("绑定到群控", c, "primary", self.bind_wifi_to_fleet)); vl.addLayout(r3); return c

    def _build_wired_card(self) -> QFrame:
        c = QFrame(self); c.setProperty("homeCard", True); vl = QVBoxLayout(c); vl.setContentsMargins(14, 10, 14, 10); vl.setSpacing(6)
        hdr = QHBoxLayout(); t = QLabel("有线网口", c); t.setStyleSheet("font-size: 13px; font-weight: 700; color: #f9fafb;")
        b = QLabel("只读", c); b.setStyleSheet("background: rgba(245,158,11,35); color: #fbbf24; border-radius: 9px; padding: 1px 8px; font-size: 11px; font-weight: 700;")
        hdr.addWidget(t); hdr.addStretch(1); hdr.addWidget(b); vl.addLayout(hdr)
        w = QWidget(c); self._wired_lay = QHBoxLayout(w); self._wired_lay.setContentsMargins(0, 0, 0, 0); self._wired_lay.setSpacing(6)
        vl.addWidget(w); self._render_wired_readonly([]); return c

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)
    def _log(self, msg: str, level: str = "info") -> None:
        if not self._closing: self.console_strip.append_line(msg, level)
    def set_eth_attention(self, needed: bool) -> None:
        self._eth_attention = bool(needed); self.btn_set_eth.setProperty("homeBtn", "" if self._eth_attention else "primary")
        self.btn_set_eth.setStyleSheet("QPushButton { background: rgba(245,158,11,220); border: 1px solid #fbbf24; color: #111827; font-weight: 700; }" if self._eth_attention else "")
        self.btn_set_eth.style().polish(self.btn_set_eth)
    def _apply_transport_badge(self, transport: str, meta: Optional[Dict[str, Any]] = None) -> None:
        text, color = format_transport_badge(transport, meta); self.transport_badge.setText(text)
        self.transport_badge.setStyleSheet(f"background: rgba(15,23,42,180); color: {color}; border: 1px solid {color}; border-radius: 10px; padding: 3px 10px; font-size: 12px; font-weight: 700;")
        if meta and meta.get("message"): self.transport_desc.setText(str(meta["message"]))
    def toggle_pc_tools(self) -> None: self.pc_tools_drawer.setVisible(not self.pc_tools_drawer.isVisible())
    def _render_wired_readonly(self, wired_list: List[Dict[str, Any]]) -> None: render_wired_pills(self, self._wired_lay, wired_list)
    def load_nics(self) -> None: run_in_background(list_interfaces_op, on_done=self._on_nics_loaded)
    def _target_ip(self) -> str: return str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""

    def _target_params(self) -> tuple[str, str, str]:
        if self._target_ctx_getter is not None and isinstance(c := self._target_ctx_getter(), dict):
            return str(c.get("mode") or "auto"), str(c.get("expected_robot_id") or ""), str(c.get("configured_ip") or "").strip()
        return "", "", self._target_ip()

    def reset_for_target_change(self) -> None:
        self._detect_seq += 1; self._scan_seq += 1; self._active_transport = "none"; self.current_wifi_ip = ""
        self._wifi_state = {}; self._saved_profiles = {}; self.ap_list.set_transport("none"); self.ap_list.set_scan_data([], {}, error="")
        self._update_wifi_ip_label({}); self._render_wired_readonly([]); self._apply_transport_badge("none", {"message": "已切换目标，准备重新检测通道..."})

    def toggle_password_visibility(self) -> None:
        show = self.pwd_input.echoMode() == QLineEdit.EchoMode.Password
        self.pwd_input.setEchoMode(QLineEdit.EchoMode.Normal if show else QLineEdit.EchoMode.Password); self.btn_toggle_pwd.setText("隐藏" if show else "显示")

    def on_ipv4_mode_change(self) -> None:
        is_auto = (self.ipv4_mode_combo.currentData() or "auto") == "auto"
        for w in (self.static_ip_input, self.netmask_input, self.gateway_input, self.dns_input): w.setEnabled(not is_auto)

    def _update_wifi_ip_label(self, state: Optional[Dict[str, Any]]) -> None:
        ip = str((state or {}).get("ip_address") or "").strip(); self.current_wifi_ip = ip
        conn = str((state or {}).get("ssid") or (state or {}).get("connection") or "").strip()
        self.lbl_current_wifi_ip.setText((f"当前无线 IP: {ip} ({conn})" if conn else f"当前无线 IP: {ip}") if ip else "当前无线 IP: 未知")

    def _on_transport_done(self, res: Any, seq: int = 0) -> None:
        if self._closing or (seq and seq != self._detect_seq) or not isinstance(res, dict): return
        t = str(res.get("active_transport") or "none"); self._active_transport = t; self.ap_list.set_transport(t)
        if (det_if := str(res.get("ifname") or "").strip()) and not is_forbidden_onboard_ifname(det_if) and self.ap_list.ifname() == "wlan0":
            self.ap_list.ifname_input.setText(det_if)
        self._saved_profiles, self._wifi_state, self._local_eth_status = dict(res.get("saved_profiles") or {}), dict(res.get("wifi_state") or {}), res.get("local_eth_status")
        meta = dict(res.get("wired" if t == "wired_http" else ("wifi_http" if t == "wifi_http" else "lora")) or {}); meta["message"] = res.get("message") or ""
        self._apply_transport_badge(t, meta); self.set_eth_attention(t == "none" and not bool((self._local_eth_status or {}).get("nic_ready")))
        self._update_wifi_ip_label(self._wifi_state); self._render_wired_readonly(res.get("wired_interfaces") or [])
        self._log(f"通道检测: {res.get('message') or t}", "warning" if (res.get("ok") and res.get("wifi_ok") is False) else ("success" if res.get("ok") else "info"))
        if res.get("ok"): self.scan_robot_wifi(False)
        else: self.ap_list.set_scan_data([], self._saved_profiles, error=str(res.get("message") or ""))

    def _on_nics_loaded(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict): return
        cands = [n for n in (res.get("interfaces") or []) if not n.get("is_loopback")]
        pref = str((self._local_eth_status or {}).get("ready_nic") or (self._local_eth_status or {}).get("suggested_nic") or ""); self.nic_combo.clear()
        for idx, n in enumerate(cands):
            self.nic_combo.addItem(f"{n['name']} ({n.get('ip') or '未分配IP'} / {'已连接' if n.get('is_up') else '未连接'})", n["name"])
            if (pref and n["name"] == pref) or (not pref and n.get("is_robot_subnet")): self.nic_combo.setCurrentIndex(idx)

    def set_pc_eth_static(self) -> None:
        nic = str(self.nic_combo.currentData() or (self._local_eth_status or {}).get("suggested_nic") or (self._local_eth_status or {}).get("ready_nic") or "")
        if not nic: self._toast("未检测到可用的本机有线网卡，请展开「网卡/串口」选择", "warning"); return
        self._log(f"正在将本机物理有线口 [{nic}] 设为 {WIRED_PC_STATIC_IP}/24 ...")
        run_in_background(lambda: configure_nic_static_op(nic, WIRED_PC_STATIC_IP), busy_widgets=[self.btn_set_eth], on_done=self._on_eth_done, on_error=lambda e: self._toast(f"网卡配置异常: {e}", "error"))

    def _on_eth_done(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict): return
        if res.get("success"): get_http_keepalive_pool().close_all(); self._log(res.get("msg") or "本机有线口配置成功，等待网卡生效后切换有线目标探测...", "success"); self.load_nics(); self._eth_recheck_timer.start(1800)
        else: self._toast(f"配置失败: {res.get('msg')}", "error")

    def _on_eth_settled(self) -> None:
        if self._closing: return
        tip = self._target_ip(); self.wiredTargetRequested.emit(tip if is_wired_mgmt_ip(tip) else WIRED_DEFAULT_ROBOT_IP)

    def restore_dhcp(self) -> None:
        if nic := str(self.nic_combo.currentData() or ""):
            run_in_background(lambda: restore_nic_dhcp_op(nic), on_done=lambda r: (self._log(r.get("msg") or "", "success" if r.get("success") else "error"), self.load_nics() if r.get("success") else None))

    def load_win_ch341(self) -> None: run_in_background(check_win_ch341_op, on_done=self._on_ch341_checked)
    def install_win_ch341(self) -> None:
        run_in_background(install_win_ch341_op, on_done=lambda r: (self._toast(r.get("msg") or "CH341 安装程序已启动", "info" if r.get("success") else "error"), self._ch341_recheck_timer.start(4000) if r.get("success") else None))
    def _on_ch341_checked(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict): return
        ports = ((res.get("data") or {}).get("ports") or []) if res.get("success") else []
        self.lbl_ch341.setText(f"已识别：{', '.join(p['port'] for p in ports)}" if ports else "未检测到串口设备")

    def select_wifi_network(self, net: Dict[str, Any]) -> None:
        ssid = str(net.get("ssid") or ""); self.ap_list.set_selected_ssid(ssid); self.ssid_input.setText(ssid)
        prof = net.get("saved_ipv4") or net.get("saved_profile") or self._saved_profiles.get(ssid) or {}
        if isinstance(prof, dict) and prof.get("method") == "manual" and (pip := str(prof.get("ip_address") or prof.get("address") or "")):
            self.ipv4_mode_combo.setCurrentIndex(1); self.static_ip_input.setText(pip); self.netmask_input.setText(str(prof.get("netmask") or "255.255.255.0"))
            self.gateway_input.setText(str(prof.get("gateway") or "")); dns = prof.get("dns")
            self.dns_input.setText(", ".join(dns) if isinstance(dns, list) else str(dns or "")); self.lbl_profile_hint.setText(f"已自动填入 [{ssid}] 的静态 IP")
        elif net.get("in_use") and self._wifi_state.get("ip_address"):
            manual = self._wifi_state.get("ipv4_method") == "manual"
            self.ipv4_mode_combo.setCurrentIndex(1 if manual else 0); self.static_ip_input.setText(str(self._wifi_state["ip_address"]) if manual else "")
            self.lbl_profile_hint.setText(f"已连接 ({self._wifi_state['ip_address']})")
        else:
            self.ipv4_mode_combo.setCurrentIndex(0); self.static_ip_input.clear(); self.gateway_input.clear(); self.dns_input.clear()
            self.lbl_profile_hint.setText(f"已选中 [{ssid}] · DHCP 自动")
        self.on_ipv4_mode_change(); self.pwd_input.setFocus(); self.pwd_input.selectAll()

    def _guard_ifname(self) -> Optional[str]:
        if is_forbidden_onboard_ifname(ifname := self.ap_list.ifname()): self._toast(f"安全保护：严禁操作有线/系统网卡 {ifname}", "error"); return None
        return ifname

    def validate_manual_ipv4(self, require_addr: bool = True) -> tuple[bool, Dict[str, Any], str]:
        return validate_ipv4_payload(str(self.ipv4_mode_combo.currentData() or "auto"), self.static_ip_input.text(), self.netmask_input.text(), self.gateway_input.text(), self.dns_input.text(), require_addr)

    def probe_robot_wifi(self) -> None:
        if not (ifname := self._guard_ifname()): return
        tmode, erid, tip = self._target_params(); seq = self._detect_seq
        run_in_background(lambda: probe_robot_wifi_op(ifname, target_host=tip, allow_fleet_fallback=False, sync_to_fleet=False, expected_robot_id=erid, transport_mode=tmode), on_done=lambda r, s=seq: (None if self._closing or s != self._detect_seq else (self._log(r.get("msg") or "探测完成", "success" if r.get("success") else "error"), (self._wifi_state.update(r.get("state") or {}), self._saved_profiles.update(r.get("saved_profiles") or {}), self._update_wifi_ip_label(r.get("state")), self._render_wired_readonly(r.get("wired_interfaces") or [])) if r.get("success") else None)))

    def scan_robot_wifi(self, show_feedback: bool = True) -> None:
        if not (ifname := self._guard_ifname()): return
        self._scan_seq += 1; seq = self._scan_seq; self.ap_list.set_scanning(True); tmode, erid, tip = self._target_params()
        run_in_background(lambda: scan_robot_wifi_op(ifname, "yes", target_host=tip, allow_fleet_fallback=False, expected_robot_id=erid, transport_mode=tmode), on_done=lambda r, s=seq: self._on_wifi_scanned(r, show_feedback, s), on_error=lambda e, s=seq: self._on_wifi_scan_err(str(e), s))

    def _on_wifi_scan_err(self, err: str, seq: int) -> None:
        if self._closing or seq != self._scan_seq: return
        self.ap_list.set_scanning(False); self.ap_list.set_scan_data(None, error=err); self._log(f"Wi-Fi 扫描失败: {err}", "error")

    def _on_wifi_scanned(self, res: Any, show_feedback: bool, seq: int = 0) -> None:
        if self._closing or (seq and seq != self._scan_seq) or not isinstance(res, dict): return
        self.ap_list.set_scanning(False)
        if res.get("transport"): self._active_transport = res["transport"]; self._apply_transport_badge(res["transport"], res)
        if res.get("success"):
            nets = res.get("networks") or []; self.ap_list.set_scan_data(nets, res.get("saved_profiles") or self._saved_profiles, datetime.now().strftime("%H:%M:%S"))
            if show_feedback: self._toast(f"Wi-Fi 列表已刷新，共发现 {len(nets)} 个热点", "success")
        else:
            err = str(res.get("msg") or res.get("message") or "Wi-Fi 扫描失败"); self.ap_list.set_scan_data(None, error=err); self._log(f"Wi-Fi 扫描失败: {err}", "error"); self._toast(err, "error")

    def connect_robot_wifi(self) -> None:
        if not (ifname := self._guard_ifname()): return
        if not (ssid := self.ssid_input.text().strip()): self._toast("请先选择或输入 Wi-Fi 名称", "warning"); return
        ok_ip, ipv4, err = self.validate_manual_ipv4(True)
        if not ok_ip: self._toast(err, "warning"); return
        self._log(f"正在连接 Wi-Fi: {ssid} ({ifname}) ..."); tmode, erid, tip = self._target_params(); seq = self._detect_seq
        run_in_background(lambda: connect_robot_wifi_op(ssid, self.pwd_input.text(), ifname, ipv4, target_host=tip, allow_fleet_fallback=False, sync_to_fleet=False, expected_robot_id=erid, transport_mode=tmode), busy_widgets=[self.btn_connect], on_done=lambda r, s=seq: (self._on_connect_done(r) if s == self._detect_seq else None), on_error=lambda e: self._toast(f"连接异常: {e}", "error"))

    def detect_transport_and_load(self) -> None:
        self._detect_seq += 1; seq = self._detect_seq; self.transport_badge.setText("检测中...")
        self.ap_list.set_scan_data([], {}, error=""); tmode, erid, tip = self._target_params()
        run_in_background(lambda: get_wifi_transport_status_op(self.ap_list.ifname(), target_host=tip, allow_fleet_fallback=False, sync_to_fleet=False, expected_robot_id=erid, transport_mode=tmode), on_done=lambda r, s=seq: self._on_transport_done(r, s), on_error=lambda e, s=seq: (self._log(f"通道探测异常: {e}", "error") if s == self._detect_seq else None))

    def _on_connect_done(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict): return
        if res.get("switching_over_wifi"):
            self.lbl_current_wifi_ip.setText("当前无线 IP: 切换中（请连至目标 Wi-Fi 后重新检测）"); self.current_wifi_ip = ""
            self._toast("切换指令已送达机器人，请切换电脑 Wi-Fi 后重新检测", "success"); return
        if res.get("state"): self._wifi_state = res["state"]; self._update_wifi_ip_label(res["state"])
        self._log(res.get("msg") or "", "success" if res.get("success") else "error")
        if res.get("success"): self.scan_robot_wifi(True)
        else: self._toast(res.get("msg") or "连接 Wi-Fi 失败", "error")

    def set_robot_wifi_ipv4(self) -> None:
        if not (ifname := self._guard_ifname()): return
        ok_ip, ipv4, err = self.validate_manual_ipv4(True)
        if not ok_ip: self._toast(err, "error"); return
        tmode, erid, tip = self._target_params(); seq = self._detect_seq
        run_in_background(lambda: configure_wifi_ipv4_op(ifname, ipv4.get("method", "auto"), ipv4.get("address", ""), ipv4.get("netmask", ""), ipv4.get("gateway", ""), ipv4.get("dns", ""), target_host=tip, allow_fleet_fallback=False, sync_to_fleet=False, expected_robot_id=erid, transport_mode=tmode), busy_widgets=[self.btn_apply_ipv4], on_done=lambda r, s=seq: (self._on_ipv4_done(r) if s == self._detect_seq else None), on_error=lambda e: self._toast(f"IPv4 配置异常: {e}", "error"))

    def _on_ipv4_done(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict): return
        if res.get("switching_over_wifi"): self._toast("无线 IP 修改指令已送达，请重新检测新地址", "success"); return
        if res.get("state"): self._wifi_state = res["state"]; self._update_wifi_ip_label(res["state"])
        msg = res.get("msg") or ("IPv4 配置完成" if res.get("success") else "IPv4 配置失败")
        self._log(msg, "success" if res.get("success") else "error"); (None if res.get("success") else self._toast(msg, "error"))

    def bind_wifi_to_fleet(self) -> None:
        ip = self.current_wifi_ip or self.static_ip_input.text().strip()
        if not ip: self._toast("尚未获取到机器人无线 IP", "warning"); return
        ok_id, rid, err = validate_robot_id(self.bind_id_input.text())
        if not ok_id: self._toast(f"绑定编号无效: {err}", "error"); return
        run_in_background(lambda: http_lower_bridge.set_robot_endpoint(target_id=rid, robot_ip=ip, port=8090, auto_select=False), on_done=lambda r: self._on_bound_done(rid, ip, r))

    def _on_bound_done(self, rid: str, ip: str, res: Any) -> None:
        if self._closing: return
        if isinstance(res, dict) and res.get("ok"):
            self._log(f"已将无线 IP {ip}:8090 绑定至 Robot {rid}", "success"); notify_studio_fleet_updated()
            if self._fleet_banner is not None: self._fleet_banner.sync_from_registry(); self._fleet_banner.refresh_fleet_health(False)
            self.statusChanged.emit()
        else:
            self._toast(f"绑定失败: {(res or {}).get('msg') or '未知原因'}", "error")

    def on_activated(self) -> None: self.on_ipv4_mode_change(); self.load_nics(); self.load_win_ch341(); self.detect_transport_and_load()
    def on_deactivated(self) -> None: self._ch341_recheck_timer.stop(); self._eth_recheck_timer.stop()
    def cleanup(self) -> None: self._closing = True; self.on_deactivated()
