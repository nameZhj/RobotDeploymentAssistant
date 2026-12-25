# @file: src/services/wizard_auto_connect.py
# @brief: Smart single-button Wizard SSH auto-connect prioritizing wired Ethernet > CH32 LoRa serial > Wi-Fi.
# @exports: connect_wizard_auto_op

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

from backend.drivers.ch32_lora_bridge import probe_ch340_ports
from backend.network_manager import network_manager
from src.network.local_lan import inspect_wired_ethernet_status
from src.network.network_constants import WIRED_DEFAULT_ROBOT_IP, WIRED_ROBOT_CANDIDATES, is_usable_wifi_lan_ip, is_wired_mgmt_ip
from src.services.home_conn_ops import connect_wizard_ssh_op


def _dedup_hosts(values: List[str]) -> List[str]:
    out: List[str] = []
    for raw in values:
        h = str(raw or "").strip()
        if h and h not in out:
            out.append(h)
    return out


def _try_tcp_candidates(
    hosts: List[str], port: int, username: str, password: str, probe_ssh_fn: Callable[..., bool], connect_ssh_fn: Callable[..., Dict[str, Any]], label: str,
) -> Optional[Dict[str, Any]]:
    for cand in hosts:
        if probe_ssh_fn(cand, port, timeout_s=1.5):
            res = connect_ssh_fn(host=cand, port=port, username=username, password=password, transport_mode="tcp")
            if res.get("success") or res.get("connected"):
                res["channel_label"] = label
                return res
            return res
    return None


def connect_wizard_auto_op(
    host: str = WIRED_DEFAULT_ROBOT_IP,
    port: int = 22,
    username: str = "unitree",
    password: str = "123",
    serial_port: str = "",
    fallback_wifi_host: str = "",
    probe_ssh_fn: Callable[..., bool] = network_manager.probe_ssh_banner,
    inspect_eth_fn: Callable[[], Dict[str, Any]] = inspect_wired_ethernet_status,
    heal_nic_fn: Callable[..., Dict[str, Any]] = network_manager.auto_heal_nic,
    probe_ports_fn: Callable[[], List[Dict[str, Any]]] = probe_ch340_ports,
    connect_ssh_fn: Callable[..., Dict[str, Any]] = connect_wizard_ssh_op,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Connect single target over best available channel: wired Ethernet > CH32 LoRa serial > Wi-Fi."""
    clean_host = (host or "").strip() or WIRED_DEFAULT_ROBOT_IP
    use_port = int(port or 22)
    clean_user = (username or "unitree").strip()
    clean_pw = password if password is not None else "123"
    hints: List[str] = []

    def _try_lora() -> Optional[Dict[str, Any]]:
        use_com = (serial_port or "").strip()
        if not use_com:
            ports = probe_ports_fn() or []
            use_com = str(ports[0].get("port") or "").strip() if ports else ""
        if not use_com:
            hints.append("未检测到可用 LingBridge 串口")
            return None
        res = connect_ssh_fn(
            host=WIRED_DEFAULT_ROBOT_IP, port=use_port, username=clean_user, password=clean_pw,
            transport_mode="lora_serial", serial_port=use_com,
        )
        if res.get("success") or res.get("connected"):
            res["channel_label"] = "LingBridge"
            return res
        hints.append(str(res.get("msg") or f"LingBridge ({use_com}) 握手失败"))
        return None

    # 1. Explicit non-wired (Wi-Fi/LAN) host selected or entered by user
    if clean_host and not is_wired_mgmt_ip(clean_host):
        res = _try_tcp_candidates([clean_host], use_port, clean_user, clean_pw, probe_ssh_fn, connect_ssh_fn, "无线 Wi-Fi SSH")
        if res is not None:
            if res.get("success") or res.get("connected"):
                return res
            return res
        hints.append(f"Wi-Fi {clean_host}:{use_port} 不可达")
        if (lora_res := _try_lora()) is not None:
            return lora_res
        return {"success": False, "connected": False, "host": clean_host, "port": use_port, "msg": "；".join(hints)}

    # 2A. Priority 1: Wired Ethernet SSH (auto-heal PC NIC if Ethernet link is up on wrong subnet)
    wired_hosts = _dedup_hosts([clean_host, WIRED_DEFAULT_ROBOT_IP, *WIRED_ROBOT_CANDIDATES])
    res = _try_tcp_candidates(wired_hosts, use_port, clean_user, clean_pw, probe_ssh_fn, connect_ssh_fn, "有线 SSH")
    if res is not None:
        return res

    eth_info = inspect_eth_fn() or {}
    if not eth_info.get("nic_ready") and eth_info.get("suggested_nic"):
        heal = heal_nic_fn() or {}
        if heal.get("healed"):
            sleep_fn(0.8)
            res = _try_tcp_candidates(wired_hosts, use_port, clean_user, clean_pw, probe_ssh_fn, connect_ssh_fn, "有线 SSH")
            if res is not None:
                return res
        elif heal.get("msg"):
            hints.append(str(heal["msg"]))
    hints.append("有线直连未检测到 SSH")

    # 2B. Priority 2: CH32 LoRa Serial SSH
    if (lora_res := _try_lora()) is not None:
        return lora_res

    # 2C. Priority 3: Discovered wireless Wi-Fi SSH fallback
    wifi_ip = (fallback_wifi_host or "").strip()
    if wifi_ip and not is_wired_mgmt_ip(wifi_ip) and is_usable_wifi_lan_ip(wifi_ip):
        res = _try_tcp_candidates([wifi_ip], use_port, clean_user, clean_pw, probe_ssh_fn, connect_ssh_fn, "无线 Wi-Fi SSH")
        if res is not None:
            return res
        hints.append(f"无线 {wifi_ip}:{use_port} 不可达")

    return {"success": False, "connected": False, "host": clean_host, "port": use_port, "msg": "；".join(hints)}
