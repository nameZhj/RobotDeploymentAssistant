# @file: src/network/network_constants.py
# @brief: Single authoritative source for G1 wired management subnet, LAN filtering, interface guards, and HTTP ports.
# @exports: WIRED_MGMT_SUBNET, WIRED_MGMT_PREFIX, WIRED_DEFAULT_ROBOT_IP, WIRED_ROBOT_CANDIDATES, WIRED_SCAN_PRIORITY_IPS, WIRED_PC_STATIC_IP, WIRED_PC_NETMASK, WIRED_PC_GATEWAY, DEFAULT_ROBOT_HTTP_PORT, VIRTUAL_IFACE_KEYWORDS, FORBIDDEN_ONBOARD_IFACE_PREFIXES, is_wired_mgmt_ip, is_usable_wifi_lan_ip, is_forbidden_onboard_ifname, get_default_http_port

from __future__ import annotations

import ipaddress
import re
from typing import Tuple

from src.core.settings import get_settings

WIRED_MGMT_SUBNET: str = "192.168.123.0/24"
WIRED_MGMT_PREFIX: str = "192.168.123."
WIRED_DEFAULT_ROBOT_IP: str = "192.168.123.164"
WIRED_ROBOT_CANDIDATES: Tuple[str, ...] = (
    "192.168.123.164",
    "192.168.123.161",
    "192.168.123.162",
)
WIRED_SCAN_PRIORITY_IPS: Tuple[str, ...] = (
    "192.168.123.164",
    "192.168.123.161",
    "192.168.123.162",
    "192.168.123.10",
    "192.168.123.14",
)
WIRED_PC_STATIC_IP: str = "192.168.123.200"
WIRED_PC_NETMASK: str = "255.255.255.0"
WIRED_PC_GATEWAY: str = "192.168.123.1"

DEFAULT_ROBOT_HTTP_PORT: int = 8090

VIRTUAL_IFACE_KEYWORDS: Tuple[str, ...] = (
    "tun",
    "tap",
    "clash",
    "mihomo",
    "sing-box",
    "singbox",
    "wireguard",
    "tailscale",
    "vethernet",
    "wsl",
    "docker",
    "bluetooth",
    "vmware",
    "virtualbox",
    "meta",
    "zerotier",
)

FORBIDDEN_ONBOARD_IFACE_PREFIXES: Tuple[str, ...] = (
    "eth",
    "en",
    "docker",
    "br-",
    "br0",
    "l4tbr",
    "rndis",
    "usb",
    "veth",
    "virbr",
    "tun",
    "tap",
    "dummy",
    "p2p",
)


def is_wired_mgmt_ip(ip: str) -> bool:
    """Return True when IPv4 belongs to the protected 192.168.123.x G1 wired subnet."""
    return (ip or "").strip().startswith(WIRED_MGMT_PREFIX)


def is_usable_wifi_lan_ip(ip: str, iface_name: str = "") -> bool:
    """Return True for valid non-virtual, non-TUN, non-CGNAT IPv4 LAN addresses."""
    s = (ip or "").strip()
    low_name = (iface_name or "").strip().lower()
    if low_name and any(tok in low_name for tok in VIRTUAL_IFACE_KEYWORDS):
        return False
    if not s or s.startswith(("127.", "169.254.", "198.18.", "198.19.")):
        return False
    try:
        addr = ipaddress.IPv4Address(s)
        if addr.is_loopback or addr.is_link_local or addr.is_multicast:
            return False
        if addr in ipaddress.IPv4Network("100.64.0.0/10"):
            return False
    except ValueError:
        return False
    return True


def is_forbidden_onboard_ifname(ifname: str) -> bool:
    """Block wired/system interfaces on the robot so only wireless interfaces (e.g. wlan0) can be modified."""
    clean = (ifname or "").strip().lower()
    if not clean or clean in ("lo", "docker0"):
        return True
    return any(clean.startswith(pref) for pref in FORBIDDEN_ONBOARD_IFACE_PREFIXES) or not re.match(
        r"^[a-zA-Z0-9_.-]+$", clean
    )


def get_default_http_port() -> int:
    """Read unified lower-computer HTTP port from shared StudioSettings YAML config."""
    try:
        return int(get_settings().virtual_interfaces.http_default_port)
    except (AttributeError, TypeError, ValueError):
        return DEFAULT_ROBOT_HTTP_PORT
