# @file: src/ui/home/ops_wifi_ap_list.py
# @brief: 5G-priority nearby Wi-Fi AP card list, keyword filter, tag renderer, and shared network tab helpers.
# @exports: build_ap_tags, format_transport_badge, OpsWifiApList

from __future__ import annotations

import ipaddress
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLayout, QLineEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from backend.g1_wifi_parser import parse_static_ipv4
from src.network.network_constants import is_wired_mgmt_ip

_TAG_STYLES = {
    "connected": "background: rgba(143, 225, 190, 40); color: #8FE1BE; border: 1px solid rgba(143, 225, 190, 110);",
    "saved": "background: rgba(255, 190, 140, 35); color: #FFD3B0; border: 1px solid rgba(255, 190, 140, 100);",
    "default": "background: rgba(148,163,184,26); color: #B2C4BC; border: 1px solid rgba(148,163,184,70);",
}


def build_ap_tags(net: Dict[str, Any], saved_profiles: Optional[Dict[str, Any]] = None) -> List[Tuple[str, str]]:
    """Build exact 5G-priority/security/connection/saved-IP tag pairs matching tab_panels.js."""
    tags: List[Tuple[str, str]] = []
    sec = str(net.get("security") or "").strip().upper()
    if not sec or sec in ("OPEN", "--"):
        tags.append(("开放", "default"))
    if net.get("in_use"):
        tags.append(("已连接", "connected"))
    if net.get("dual_band"):
        tags.append(("双频·5G优先" if net.get("is_5ghz") else "双频·2.4G降级", "saved"))
    elif net.get("is_5ghz"):
        tags.append(("5GHz", "saved"))
    elif net.get("band") == "2.4GHz":
        tags.append(("2.4G降级", "default"))
    ssid = str(net.get("ssid") or "")
    if net.get("saved") or net.get("saved_ipv4") or (saved_profiles or {}).get(ssid):
        tags.append(("已保存IP", "saved"))
    return tags


def format_transport_badge(transport: str, meta: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    """Return badge text and hex accent color for wired_http / wifi_http / lora_serial / none."""
    m = meta or {}
    lat = m.get("latency_ms")
    lat_str = f" · {lat}ms" if isinstance(lat, (int, float)) and lat >= 0 else ""
    t = transport or "none"
    if t == "wired_http":
        host = m.get("host") or m.get("wired_host") or m.get("http_host") or "192.168.123.164"
        return f"有线连接 ({host}{lat_str})", "#8FE1BE"
    if t == "wifi_http":
        host = m.get("host") or m.get("wifi_host") or m.get("http_host") or ""
        return (f"Wi-Fi ({host}{lat_str})" if host else "Wi-Fi"), "#FFD3B0"
    if t == "lora_serial":
        port = m.get("port") or m.get("lora_port") or "LingBridge"
        return f"LingBridge ({port})", "#F0B85A"
    return "未连接", "#B2C4BC"


def _clear_layout(lay: QLayout) -> None:
    while lay.count() > 0:
        if (w := lay.takeAt(0).widget()) is not None:
            w.hide(); w.deleteLater()


def _btn(text: str, parent: QWidget, variant: str = "", slot: Optional[Callable[[], Any]] = None) -> QPushButton:
    b = QPushButton(text, parent); b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if variant: b.setProperty("homeBtn", variant)
    if slot is not None: b.clicked.connect(slot)
    return b


def mk_edit(placeholder: str, parent: QWidget, text: str = "") -> QLineEdit:
    e = QLineEdit(text, parent); e.setFocusPolicy(Qt.FocusPolicy.ClickFocus); e.setPlaceholderText(placeholder)
    return e


def render_wired_pills(host: QWidget, lay: QLayout, wired_list: List[Dict[str, Any]]) -> None:
    _clear_layout(lay)
    if not wired_list:
        lb = QLabel("eth0 固定只读，仅配置无线网卡", host); lb.setStyleSheet("color: #B2C4BC; font-size: 11px;")
        lay.addWidget(lb); lay.addStretch(1); return
    for w in wired_list:
        dev = w.get("device") or w.get("ifname") or "eth0"
        ip_t = w.get("ip_cidr") or (f"{w['ip_address']}/{w['prefix']}" if w.get("ip_address") and w.get("prefix") else (w.get("ip_address") or w.get("ip") or w.get("state") or "无 IP"))
        pill = QLabel(f"{dev}: {ip_t} (只读)", host)
        pill.setStyleSheet("background: rgba(240, 184, 90, 26); color: #F3DCB2; border: 1px solid rgba(240, 184, 90, 90); border-radius: 3px; padding: 2px 8px; font-size: 11px;")
        lay.addWidget(pill)
    lay.addStretch(1)


def validate_ipv4_payload(mode: str, address: str, netmask: str, gateway: str, dns: str, require_addr: bool = True) -> Tuple[bool, Dict[str, Any], str]:
    if mode != "manual": return True, {"method": "auto"}, ""
    addr, mask, gw = address.strip(), netmask.strip() or "255.255.255.0", gateway.strip()
    if require_addr and not addr: return False, {}, "静态 Wi-Fi IP 模式下请填写目标 IP"
    if not addr:
        return True, {"method": "manual", "address": "", "netmask": mask, "gateway": gw, "dns": dns.strip()}, ""
    if is_wired_mgmt_ip(addr): return False, {}, "禁止将 Wi-Fi 设为 192.168.123.x：该网段为有线管理只读段"
    try:
        dns_list = [d.strip() for d in (dns or "").replace(";", ",").split(",") if d.strip()]
        cfg = parse_static_ipv4(addr, netmask=mask if "/" not in addr else "", gateway=gw, dns=dns_list)
        iface = ipaddress.IPv4Interface(cfg.address)
    except ValueError as exc:
        return False, {}, str(exc)
    return True, {"method": "manual", "address": str(iface.ip), "netmask": str(iface.netmask), "gateway": gw, "dns": dns.strip()}, ""


class OpsWifiApList(QFrame):
    """Left-column nearby Wi-Fi AP list card mirroring #tp-wifi-ap-list."""

    apSelected = Signal(dict)
    scanRequested = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setProperty("homeCard", True)
        self._networks: List[Dict[str, Any]] = []
        self._saved_profiles: Dict[str, Any] = {}
        self._scan_time, self._scan_error, self._transport, self._selected_ssid = "", "", "none", ""

        vl = QVBoxLayout(self); vl.setContentsMargins(14, 12, 14, 12); vl.setSpacing(8)
        hdr = QHBoxLayout(); hdr.setSpacing(6)
        t = QLabel("附近 Wi-Fi", self); t.setStyleSheet("font-size: 13px; font-weight: 700; color: #F2F3EA;")
        self.lbl_count = QLabel("0 个", self)
        self.lbl_count.setStyleSheet("background: rgba(148,163,184,30); color: #B2C4BC; border-radius: 3px; padding: 2px 8px; font-size: 11px;")
        self.ifname_input = QLineEdit("wlan0", self); self.ifname_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.ifname_input.setFixedWidth(68); self.ifname_input.setToolTip("机器人无线网卡接口名")
        self.btn_scan = _btn("刷新", self, "primary", self.scanRequested.emit)
        self.btn_scan.setToolTip("重新扫描机器人周边 Wi-Fi 热点")
        hdr.addWidget(t); hdr.addWidget(self.lbl_count); hdr.addStretch(1)
        hdr.addWidget(self.ifname_input); hdr.addWidget(self.btn_scan); vl.addLayout(hdr)

        self.search_input = QLineEdit(self); self.search_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.search_input.setPlaceholderText("搜索 Wi-Fi"); self.search_input.textChanged.connect(lambda _t: self.render_cards())
        vl.addWidget(self.search_input)

        self._scroll = QScrollArea(self); self._scroll.setWidgetResizable(True)
        self._scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
        self._list_host = QWidget(self._scroll)
        self._list_lay = QVBoxLayout(self._list_host); self._list_lay.setContentsMargins(0, 0, 2, 0); self._list_lay.setSpacing(6)
        self._scroll.setWidget(self._list_host); vl.addWidget(self._scroll, 1)
        self.render_cards()

    def ifname(self) -> str:
        return self.ifname_input.text().strip() or "wlan0"

    def set_scanning(self, scanning: bool) -> None:
        self.btn_scan.setEnabled(not scanning)
        self.btn_scan.setText("扫描中..." if scanning else "刷新")
        if scanning:
            _clear_layout(self._list_lay)
            lb = QLabel("正在扫描附近 Wi-Fi 热点...", self._list_host)
            lb.setAlignment(Qt.AlignmentFlag.AlignCenter); lb.setStyleSheet("color: #B2C4BC; padding: 18px;")
            self._list_lay.addWidget(lb); self._list_lay.addStretch(1)

    def set_transport(self, transport: str) -> None:
        self._transport = transport or "none"

    def set_selected_ssid(self, ssid: str) -> None:
        self._selected_ssid = str(ssid or ""); self.render_cards()

    def set_scan_data(self, networks: Optional[List[Dict[str, Any]]], saved_profiles: Optional[Dict[str, Any]] = None, scan_time: str = "", error: str = "") -> None:
        if isinstance(networks, list): self._networks = list(networks)
        if isinstance(saved_profiles, dict): self._saved_profiles = dict(saved_profiles)
        if scan_time: self._scan_time = scan_time
        self._scan_error = error or ""
        self.render_cards()

    def filtered_networks(self) -> List[Dict[str, Any]]:
        q = self.search_input.text().strip().lower()
        return [n for n in self._networks if q in str(n.get("ssid") or "").lower()] if q else list(self._networks)

    def render_cards(self) -> None:
        _clear_layout(self._list_lay)
        filtered = self.filtered_networks()
        suffix = f" · {self._scan_time}" if self._scan_time else ""
        if self.search_input.text().strip() and self._networks:
            self.lbl_count.setText(f"{len(filtered)}/{len(self._networks)} 个{suffix}")
        else:
            self.lbl_count.setText(f"{len(filtered)} 个{suffix}")

        if not filtered:
            if self._networks:
                msg = f"当前筛选条件下无匹配热点（共 {len(self._networks)} 个已扫描热点）。"
            elif self._scan_error:
                msg = f"扫描失败：{self._scan_error}"
            elif self._transport == "none":
                msg = "未检测到可用通道，连接后点击「刷新」获取热点。"
            else:
                msg = "未扫描到可用 Wi-Fi，请点击「刷新」重试。"
            lb = QLabel(msg, self._list_host); lb.setWordWrap(True); lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lb.setStyleSheet("color: #B2C4BC; font-size: 12px; padding: 18px 8px;")
            self._list_lay.addWidget(lb); self._list_lay.addStretch(1); return

        for net in filtered:
            self._list_lay.addWidget(self._build_item(net))
        self._list_lay.addStretch(1)

    def _build_item(self, net: Dict[str, Any]) -> QFrame:
        ssid = str(net.get("ssid") or "")
        selected = bool(ssid and ssid == self._selected_ssid)
        in_use = bool(net.get("in_use"))
        border = "#FFBE8C" if selected else ("rgba(143, 225, 190, 120)" if in_use else "rgba(255,255,255,22)")
        bg = "rgba(255, 190, 140, 24)" if selected else ("rgba(143, 225, 190, 18)" if in_use else "rgba(29, 48, 46, 150)")

        card = QFrame(self._list_host); card.setCursor(Qt.CursorShape.PointingHandCursor)
        card.setStyleSheet(f"QFrame {{ background: {bg}; border: 1px solid {border}; border-radius: 3px; }} QFrame:hover {{ border-color: #FFD3B0; }}")
        hl = QHBoxLayout(card); hl.setContentsMargins(10, 8, 10, 8); hl.setSpacing(8)
        btn = QPushButton(ssid or "<隐藏网络>", card); btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setStyleSheet("QPushButton { text-align: left; background: transparent; border: none; color: #F2F3EA; font-weight: 700; font-size: 12px; padding: 0; }")
        btn.clicked.connect(lambda _c=False, item=net: self.apSelected.emit(dict(item)))

        left = QVBoxLayout(); left.setSpacing(4); left.addWidget(btn)
        trow = QHBoxLayout(); trow.setSpacing(4)
        for text, kind in build_ap_tags(net, self._saved_profiles):
            tag = QLabel(text, card); tag.setStyleSheet(f"{_TAG_STYLES.get(kind, _TAG_STYLES['default'])} border-radius: 3px; padding: 1px 5px; font-size: 10px; font-weight: 600;")
            trow.addWidget(tag)
        trow.addStretch(1); left.addLayout(trow)

        sig = f"{net['signal']}%" if isinstance(net.get("signal"), (int, float)) else "--"
        band = str(net.get("band") or net.get("frequency") or net.get("freq") or "")
        sec = str(net.get("security") or "OPEN")
        meta = QLabel(" · ".join(x for x in (sig, band, sec) if x), card)
        meta.setStyleSheet("border: none; background: transparent; color: #B2C4BC; font-size: 11px;")
        hl.addLayout(left, 1); hl.addWidget(meta)
        card.mouseReleaseEvent = lambda ev, item=net: (self.apSelected.emit(dict(item)) if ev.button() == Qt.MouseButton.LeftButton else None)
        return card
