# @file: src/network/local_lan.py
# @brief: Unified PC-side network interface discovery, LAN prefix detection, wired status inspection, and peer route resolver.
# @exports: list_local_interfaces, detect_wifi_lan_prefixes, detect_local_wifi_lan_ip, resolve_local_ip_for_peer, inspect_wired_ethernet_status

from __future__ import annotations

import socket
from typing import Any, Dict, List, Optional

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]

from src.network.network_constants import (
    get_default_http_port,
    is_usable_wifi_lan_ip,
    is_wired_mgmt_ip,
)


def list_local_interfaces() -> List[Dict[str, Any]]:
    """Enumerate local IPv4 network adapters with wired-subnet and virtual/TUN safety flags."""
    interfaces: List[Dict[str, Any]] = []
    if psutil is None:
        return interfaces

    addrs = psutil.net_if_addrs()
    stats = psutil.net_if_stats()
    for nic_name, nic_addrs in addrs.items():
        stat = stats.get(nic_name)
        is_up = bool(stat.isup) if stat else False
        speed = int(stat.speed) if stat else 0
        ipv4 = ""
        netmask = ""
        mac = ""
        for addr in nic_addrs:
            if addr.family == socket.AF_INET:
                ipv4 = addr.address
                netmask = addr.netmask or ""
            elif getattr(addr, "family", None) == getattr(psutil, "AF_LINK", -1) or "link" in str(addr.family).lower():
                mac = addr.address
        is_loopback = ipv4.startswith("127.") or "loopback" in nic_name.lower()
        interfaces.append(
            {
                "name": nic_name,
                "ip": ipv4,
                "netmask": netmask,
                "mac": mac,
                "is_up": is_up,
                "speed_mbps": speed,
                "is_robot_subnet": is_wired_mgmt_ip(ipv4),
                "is_loopback": is_loopback,
                "is_usable_wifi_lan": is_usable_wifi_lan_ip(ipv4, nic_name),
            }
        )
    return interfaces


def detect_wifi_lan_prefixes(interfaces: Optional[List[Dict[str, Any]]] = None) -> List[str]:
    """Return candidate /24 prefixes (e.g. '192.168.10.') ordered Wi-Fi first, skipping TUN and 192.168.123.x."""
    nics = interfaces if interfaces is not None else list_local_interfaces()
    wifi_prefixes: List[str] = []
    other_lan_prefixes: List[str] = []

    for nic in nics:
        if not nic.get("is_up") or nic.get("is_loopback"):
            continue
        name = str(nic.get("name", ""))
        ip = str(nic.get("ip", "")).strip()
        if not is_usable_wifi_lan_ip(ip, name) or is_wired_mgmt_ip(ip):
            continue
        parts = ip.split(".")
        if len(parts) != 4:
            continue
        prefix = f"{parts[0]}.{parts[1]}.{parts[2]}."
        low = name.lower()
        if any(k in low for k in ("wlan", "wi-fi", "wifi", "wireless")) or "无线" in name:
            if prefix not in wifi_prefixes:
                wifi_prefixes.append(prefix)
        elif ip.startswith(("192.168.", "10.")):
            if prefix not in other_lan_prefixes:
                other_lan_prefixes.append(prefix)

    merged: List[str] = []
    for p in wifi_prefixes + other_lan_prefixes:
        if p not in merged:
            merged.append(p)
    if merged:
        return merged

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            local_ip = s.getsockname()[0]
            if is_usable_wifi_lan_ip(local_ip) and not is_wired_mgmt_ip(local_ip):
                parts = local_ip.split(".")
                if len(parts) == 4:
                    return [f"{parts[0]}.{parts[1]}.{parts[2]}."]
    except OSError:
        pass
    return ["192.168.1."]


def detect_local_wifi_lan_ip(interfaces: Optional[List[Dict[str, Any]]] = None) -> str:
    """Return this host's primary non-TUN Wi-Fi/LAN IPv4 address for Studio status display."""
    nics = interfaces if interfaces is not None else list_local_interfaces()
    wifi_ips: List[str] = []
    lan_ips: List[str] = []
    for nic in nics:
        if not nic.get("is_up") or nic.get("is_loopback"):
            continue
        name = str(nic.get("name", ""))
        ip = str(nic.get("ip", "")).strip()
        if not is_usable_wifi_lan_ip(ip, name) or is_wired_mgmt_ip(ip):
            continue
        low = name.lower()
        if any(k in low for k in ("wlan", "wi-fi", "wifi", "wireless")) or "无线" in name:
            wifi_ips.append(ip)
        elif ip.startswith(("192.168.", "10.", "172.")):
            lan_ips.append(ip)
    if wifi_ips:
        return wifi_ips[0]
    if lan_ips:
        return lan_ips[0]

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.1.1", 80))
            ip = s.getsockname()[0]
            if is_usable_wifi_lan_ip(ip):
                return ip
    except OSError:
        pass
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


def resolve_local_ip_for_peer(peer_ip: str, port: Optional[int] = None) -> str:
    """Resolve outbound local IP reachable by peer_ip for webhook callbacks."""
    clean = (peer_ip or "").strip()
    if clean in ("127.0.0.1", "localhost"):
        return "127.0.0.1"
    use_port = int(port or get_default_http_port())
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((clean, use_port))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def inspect_wired_ethernet_status(interfaces: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Read-only inspection of PC Ethernet NICs and 192.168.123.x readiness (never mutates NIC IP)."""
    nics = interfaces if interfaces is not None else list_local_interfaces()
    eth_nics: List[Dict[str, Any]] = []
    for n in nics:
        name = str(n.get("name", ""))
        low = name.lower()
        if n.get("is_loopback") or any(
            k in low for k in ("vethernet", "wsl", "tun", "wlan", "wi-fi", "bluetooth", "virtual")
        ):
            continue
        if "以太网" in name or "ethernet" in low or n.get("is_robot_subnet"):
            eth_nics.append(n)
    ready = next((n for n in eth_nics if n.get("is_robot_subnet") and n.get("is_up")), None)
    suggested = next((n for n in eth_nics if n.get("is_up")), eth_nics[0] if eth_nics else None)
    return {
        "nic_ready": ready is not None,
        "ready_nic": ready.get("name", "") if ready else "",
        "ready_ip": ready.get("ip", "") if ready else "",
        "suggested_nic": suggested.get("name", "") if suggested else "",
        "eth_nics": eth_nics,
    }
