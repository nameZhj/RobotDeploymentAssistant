# @file: src/services/home_wifi_ops.py
# @brief: In-process Python service ops for PC NIC config, LAN scanning, LoRa Wi-Fi tunnel, and onboard Wi-Fi provisioning.
# @exports: list_interfaces_op, configure_nic_static_op, restore_nic_dhcp_op, auto_connect_op, get_auto_network_status_op, toggle_auto_network_op, scan_network_op, scan_multi_subnet_op, get_wifi_transport_status_op, configure_lora_tunnel_op, probe_robot_wifi_op, scan_robot_wifi_op, connect_robot_wifi_op, configure_wifi_ipv4_op

from __future__ import annotations

from typing import Any, Dict, Optional

from backend.g1_wifi_service import g1_wifi_service
from backend.http_lower_bridge import http_lower_bridge
from backend.lora_wifi_tunnel import lora_wifi_tunnel
from backend.network_manager import network_manager
from src.network.network_constants import (
    WIRED_MGMT_PREFIX,
    WIRED_PC_GATEWAY,
    WIRED_PC_STATIC_IP,
    is_usable_wifi_lan_ip,
    is_wired_mgmt_ip,
)
from src.services.studio_launcher import notify_studio_fleet_updated


def _sync_wifi_ip_to_fleet(res: Dict[str, Any], sync_to_fleet: bool = True) -> Dict[str, Any]:
    """Sync discovered onboard wireless IP into fleet registry without altering Home selection."""
    if not sync_to_fleet or not isinstance(res, dict) or not res.get("ok"):
        return res
    state = res.get("state") or res.get("wifi_state") or {}
    wifi_ip = str(state.get("ip_address", "")).strip()
    if wifi_ip and not is_wired_mgmt_ip(wifi_ip):
        http_lower_bridge.sync_robot_wifi_ip(wifi_ip=wifi_ip, auto_select=False)
        res["synced_fleet"] = http_lower_bridge.get_fleet().get("robots", [])
        notify_studio_fleet_updated()
    return res


def _wrap_wifi_res(res: Dict[str, Any], sync_to_fleet: bool = True) -> Dict[str, Any]:
    synced = _sync_wifi_ip_to_fleet(dict(res), sync_to_fleet=sync_to_fleet)
    status_code = 403 if synced.get("error_code") == "WIRED_INTERFACE_PROTECTED" else 200
    return {
        "success": bool(synced.get("ok")),
        "msg": synced.get("message", ""),
        "status_code": status_code,
        **synced,
    }


def list_interfaces_op() -> Dict[str, Any]:
    """List PC-side network interfaces."""
    return {"success": True, "interfaces": network_manager.get_local_interfaces()}


def configure_nic_static_op(
    nic_name: str,
    ip: str = WIRED_PC_STATIC_IP,
    netmask: str = "255.255.255.0",
    gateway: str = WIRED_PC_GATEWAY,
) -> Dict[str, Any]:
    """Configure a PC Ethernet NIC to static management subnet IP."""
    if not nic_name:
        return {"success": False, "msg": "未指定网卡名称"}
    return network_manager.configure_nic_static(nic_name, ip, netmask, gateway)


def restore_nic_dhcp_op(nic_name: str) -> Dict[str, Any]:
    """Restore a PC NIC back to automatic DHCP."""
    if not nic_name:
        return {"success": False, "msg": "未指定网卡名称"}
    return network_manager.configure_nic_dhcp(nic_name)


def auto_connect_op(
    force_nic: bool = True,
    timeout: float = 2.5,
    update_global_active: bool = False,
    preferred_host: str = "",
) -> Dict[str, Any]:
    """Auto-configure PC NIC if requested and probe/connect to online robot."""
    return network_manager.auto_detect_and_connect(
        force_configure_nic=force_nic,
        timeout=timeout,
        update_global_active=update_global_active,
        preferred_host=preferred_host,
    )


def get_auto_network_status_op() -> Dict[str, Any]:
    """Return current auto-network & online HTTP endpoint snapshot."""
    http_ip, _, http_info = http_lower_bridge.find_online_http_endpoint()
    return {
        "auto_connect_enabled": False,
        "auto_detecting": network_manager.auto_detecting,
        "last_msg": network_manager.last_auto_status_msg,
        "connected": bool(http_info.get("online")),
        "host": http_ip,
    }


def toggle_auto_network_op(enabled: bool = True) -> Dict[str, Any]:
    """Toggle auto-connect flag on NetworkManager."""
    network_manager.auto_connect_enabled = bool(enabled)
    return {"success": True, "auto_connect_enabled": network_manager.auto_connect_enabled}


def scan_network_op(subnet: str = WIRED_MGMT_PREFIX, include_ssh: bool = False) -> Dict[str, Any]:
    """Scan local LAN subnet for G1 robots (:8090 and optional :22 SSH)."""
    devices = network_manager.scan_network(target_subnet=subnet, include_ssh=include_ssh)
    return {"success": True, "devices": devices, "count": len(devices)}


def scan_multi_subnet_op(extra_ips: Optional[list] = None, include_ssh: bool = True) -> Dict[str, Any]:
    """Scan 192.168.123.x plus valid non-virtual LAN /24 prefixes and merge deduplicated robot nodes."""
    prefixes = [WIRED_MGMT_PREFIX]
    for raw_ip in (extra_ips or []):
        ip_s = str(raw_ip or "").strip()
        if ip_s.count(".") == 3 and (is_wired_mgmt_ip(ip_s) or is_usable_wifi_lan_ip(ip_s)):
            pref = ip_s.rsplit(".", 1)[0] + "."
            if pref not in prefixes:
                prefixes.append(pref)
    seen: Dict[str, Dict[str, Any]] = {}
    for pref in prefixes[:3]:
        for d in network_manager.scan_network(target_subnet=pref, include_ssh=include_ssh):
            if isinstance(d, dict) and d.get("ip") and d["ip"] not in seen:
                seen[d["ip"]] = d
    devices = list(seen.values())
    return {"success": True, "devices": devices, "count": len(devices)}


def get_wifi_transport_status_op(
    ifname: str = "wlan0",
    target_host: str = "",
    allow_fleet_fallback: bool = True,
    sync_to_fleet: bool = False,
    expected_robot_id: str = "",
    transport_mode: str = "",
) -> Dict[str, Any]:
    """Detect best active provisioning transport (wired_http > lora_serial > wifi_http)."""
    raw = g1_wifi_service.detect_transport(
        ifname=ifname,
        target_host=target_host,
        allow_fleet_fallback=allow_fleet_fallback,
        expected_robot_id=expected_robot_id,
        transport_mode=transport_mode,
    )
    res = _sync_wifi_ip_to_fleet(dict(raw), sync_to_fleet=sync_to_fleet)
    return {"success": bool(res.get("ok")), "msg": res.get("message", ""), **res}


def configure_lora_tunnel_op(
    serial_port: Optional[str] = None,
    baudrate: Optional[int] = None,
    target_id: Optional[str] = None,
    target_ip: Optional[str] = None,
) -> Dict[str, Any]:
    """Update CH32 LoRa serial port & tunnel endpoint parameters."""
    if serial_port:
        g1_wifi_service.configure_lora_channel(serial_port, int(baudrate or 9600), target_id or "ALL")
    res = lora_wifi_tunnel.configure(
        serial_port=serial_port,
        baudrate=baudrate,
        target_id=target_id,
        target_ip=target_ip,
    )
    return {"success": bool(res.get("ok")), **res}


def probe_robot_wifi_op(
    ifname: str = "wlan0",
    target_host: str = "",
    allow_fleet_fallback: bool = True,
    sync_to_fleet: bool = False,
    expected_robot_id: str = "",
    transport_mode: str = "",
) -> Dict[str, Any]:
    """Probe onboard wireless adapter state and saved profiles."""
    return _wrap_wifi_res(
        g1_wifi_service.probe_network(
            ifname=ifname,
            target_host=target_host,
            allow_fleet_fallback=allow_fleet_fallback,
            expected_robot_id=expected_robot_id,
            transport_mode=transport_mode,
        ),
        sync_to_fleet=sync_to_fleet,
    )


def scan_robot_wifi_op(
    ifname: str = "wlan0",
    rescan: str = "yes",
    target_host: str = "",
    allow_fleet_fallback: bool = True,
    expected_robot_id: str = "",
    transport_mode: str = "",
) -> Dict[str, Any]:
    """Scan nearby Wi-Fi APs using onboard adapter with 5GHz priority metadata."""
    return _wrap_wifi_res(
        g1_wifi_service.scan_wifi(
            ifname=ifname,
            rescan=rescan,
            target_host=target_host,
            allow_fleet_fallback=allow_fleet_fallback,
            expected_robot_id=expected_robot_id,
            transport_mode=transport_mode,
        ),
        sync_to_fleet=False,
    )


def connect_robot_wifi_op(
    ssid: str,
    password: str = "",
    ifname: str = "wlan0",
    ipv4: Optional[Dict[str, Any]] = None,
    target_host: str = "",
    allow_fleet_fallback: bool = True,
    sync_to_fleet: bool = False,
    expected_robot_id: str = "",
    transport_mode: str = "",
) -> Dict[str, Any]:
    """Connect onboard wireless adapter to target SSID without mutating Home fleet unless requested."""
    return _wrap_wifi_res(
        g1_wifi_service.connect_wifi(
            ssid=ssid,
            password=password,
            ifname=ifname,
            ipv4=ipv4,
            target_host=target_host,
            allow_fleet_fallback=allow_fleet_fallback,
            expected_robot_id=expected_robot_id,
            transport_mode=transport_mode,
        ),
        sync_to_fleet=sync_to_fleet,
    )


def configure_wifi_ipv4_op(
    ifname: str = "wlan0",
    method: str = "manual",
    address: str = "",
    netmask: str = "",
    gateway: str = "",
    dns: str = "",
    target_host: str = "",
    allow_fleet_fallback: bool = True,
    sync_to_fleet: bool = False,
    expected_robot_id: str = "",
    transport_mode: str = "",
) -> Dict[str, Any]:
    """Configure DHCP or static IPv4 for onboard wireless adapter without mutating Home fleet."""
    return _wrap_wifi_res(
        g1_wifi_service.configure_ipv4(
            ifname=ifname,
            method=method,
            address=address,
            netmask=netmask,
            gateway=gateway,
            dns=dns,
            target_host=target_host,
            allow_fleet_fallback=allow_fleet_fallback,
            expected_robot_id=expected_robot_id,
            transport_mode=transport_mode,
        ),
        sync_to_fleet=sync_to_fleet,
    )
