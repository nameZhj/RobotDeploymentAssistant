# @file: backend/ssh_wifi_ops.py
# @brief: Wizard-only soft Wi-Fi provisioning over active SSH (wired or CH32 LoRa)
# @exports: ssh_probe_wifi, ssh_scan_wifi, ssh_connect_wifi, ssh_set_wifi_ipv4
"""
部署向导专属 SSH 软配网服务（裸机尚未部署 lower_computer :8090 之前使用）：
- 所有操作严格限定在 `wifi|802-11-wireless` 无线网卡 UUID 内，绝不触碰有线网卡及底层 netplan/interfaces
- 静态与 DHCP 均执行 192.168.123.0/24 及有线网段冲突校验，发现 DHCP 冲突立即回滚断开
- 自动注入 `ipv4.route-metric 600`，确保默认有线管理/雷达/运控路由优先级始终最高
"""
from __future__ import annotations

import ipaddress
import shlex
from typing import Any, Dict, List, Optional, Tuple

from backend.g1_wifi_parser import (
    DEFAULT_WIFI_IFNAME,
    IPv4Config,
    build_connect_cmd,
    build_ipv4_cmd,
    build_scan_cmd,
    parse_device_state,
    parse_scan_output,
    parse_static_ipv4,
    validate_acquired_wifi_ipv4,
)
from backend.ssh_client import ssh_manager
from src.network.network_constants import WIRED_MGMT_SUBNET, is_forbidden_onboard_ifname


def _rollback_conflicting_wifi_ssh(ifname: str) -> None:
    q_if = shlex.quote(ifname)
    cmd = (
        f'_act=$(nmcli -t -f UUID,DEVICE connection show --active 2>/dev/null | awk -F: -v d={q_if} \'$2==d{{print $1; exit}}\')\n'
        '[ -n "$_act" ] && nmcli connection modify uuid "$_act" connection.autoconnect no >/dev/null 2>&1 || true\n'
        f'nmcli device disconnect {q_if} >/dev/null 2>&1 || true'
    )
    ssh_manager.execute_command(cmd, sudo=True, timeout=10.0)


def _read_wired_context_ssh() -> Tuple[List[Dict[str, str]], List[ipaddress.IPv4Network]]:
    rc, out, _ = ssh_manager.execute_command("ip -4 -o addr show 2>/dev/null || true", sudo=False, timeout=12.0)
    items: List[Dict[str, str]] = []
    nets: List[ipaddress.IPv4Network] = [ipaddress.IPv4Network(WIRED_MGMT_SUBNET)]
    if rc != 0 or not out:
        return items, nets
    for raw in out.splitlines():
        parts = raw.split()
        if len(parts) < 4 or parts[2] != "inet":
            continue
        dev = parts[1].strip()
        cidr = parts[3].strip()
        if dev == "lo" or dev.startswith(("wl", "wlan")):
            continue
        try:
            iface = ipaddress.IPv4Interface(cidr)
            nets.append(iface.network)
        except ValueError:
            pass
        items.append({"device": dev, "ip_cidr": cidr, "ip_address": cidr.split("/", 1)[0]})
    return items, list(dict.fromkeys(nets))


def _resolve_wifi_ifname_ssh(ifname: str = DEFAULT_WIFI_IFNAME) -> Tuple[str, Optional[str]]:
    clean = (ifname or DEFAULT_WIFI_IFNAME).strip()
    if is_forbidden_onboard_ifname(clean):
        return clean, f"安全保护：禁止通过无线配网修改非无线网卡 '{clean}'"
    cmd = (
        "export LC_ALL=C TERM=dumb PAGER= && "
        f"kind=$(nmcli -g GENERAL.TYPE device show {shlex.quote(clean)} 2>/dev/null || true); "
        'if [ "$kind" = "wifi" ] || [ "$kind" = "802-11-wireless" ]; then echo "$kind"; '
        'else nmcli -t -f DEVICE,TYPE device status 2>/dev/null | awk -F: \'$2~/wifi|802-11-wireless/{print "ALT:"$1; exit}\'; fi'
    )
    rc, out, _ = ssh_manager.execute_command(cmd, sudo=False, timeout=12.0)
    txt = (out or "").strip()
    if txt.startswith("ALT:") and clean == DEFAULT_WIFI_IFNAME:
        alt = txt[4:].strip()
        if alt and not is_forbidden_onboard_ifname(alt):
            return alt, None
    if rc == 0 and txt in ("wifi", "802-11-wireless"):
        return clean, None
    if clean == DEFAULT_WIFI_IFNAME:
        return clean, None
    return clean, f"未在机器人上找到无线网卡 '{clean}'"


def ssh_probe_wifi(ifname: str = DEFAULT_WIFI_IFNAME) -> Dict[str, Any]:
    if not ssh_manager.is_connected():
        return {"ok": False, "message": "向导 SSH 未连接"}
    iface, err = _resolve_wifi_ifname_ssh(ifname)
    if err:
        return {"ok": False, "message": err}
    q_if = shlex.quote(iface)
    cmd = (
        f"export LC_ALL=C TERM=dumb PAGER= && "
        f"nmcli -f GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show {q_if} && "
        f'(nmcli --mode tabular --colors no -t --escape yes -f IN-USE,FREQ,SIGNAL device wifi list ifname {q_if} --rescan no 2>/dev/null | '
        f'awk -F: \'$1=="*"{{print "WIFI.ACTIVE_FREQ:" $2; print "WIFI.ACTIVE_SIGNAL:" $3; exit}}\' || true)'
    )
    rc, out, err_s = ssh_manager.execute_command(cmd, sudo=False, timeout=15.0)
    state = parse_device_state(out)
    wired_items, _ = _read_wired_context_ssh()
    return {
        "ok": rc == 0,
        "ifname": iface,
        "state": state,
        "ip_address": state.get("ip_address", ""),
        "wired_interfaces": wired_items,
        "message": "SSH 无线状态探测成功" if rc == 0 else (err_s or f"nmcli 退出码 {rc}"),
    }


_SCAN_IFACE_CACHE: Dict[Tuple[str, str, int, str, str], str] = {}


def ssh_scan_wifi(ifname: str = DEFAULT_WIFI_IFNAME, rescan: str = "yes") -> Dict[str, Any]:
    if not ssh_manager.is_connected():
        return {"ok": False, "networks": [], "message": "向导 SSH 未连接"}
    req_if = (ifname or DEFAULT_WIFI_IFNAME).strip()
    cache_key = (
        str(getattr(ssh_manager, "transport_mode", "") or ""),
        str(getattr(ssh_manager, "host", "") or ""),
        int(getattr(ssh_manager, "port", 22) or 22),
        str(getattr(ssh_manager, "serial_port", "") or ""),
        req_if,
    )
    iface = _SCAN_IFACE_CACHE.get(cache_key, "")
    if not iface:
        iface, err = _resolve_wifi_ifname_ssh(req_if)
        if err:
            return {"ok": False, "networks": [], "message": err}
        _SCAN_IFACE_CACHE[cache_key] = iface
    cmd = build_scan_cmd(iface, rescan=rescan)
    timeout = 32.0 if ssh_manager.is_high_speed else 55.0
    rc, out, err_s = ssh_manager.execute_command(cmd, sudo=False, timeout=timeout)
    parsed = parse_scan_output(out, ifname=iface) if rc == 0 else {"networks": [], "ap_count": 0}
    nets = parsed.get("networks", [])
    # Unprivileged nmcli over PolicyKit can return <=1 cached AP or permission failure; retry once with sudo.
    if getattr(ssh_manager, "password", "") and (rc != 0 or (rescan == "yes" and len(nets) <= 1)):
        rc2, out2, err2 = ssh_manager.execute_command(cmd, sudo=True, timeout=timeout)
        if rc2 == 0:
            parsed2 = parse_scan_output(out2, ifname=iface)
            nets2 = parsed2.get("networks", [])
            if rc != 0 or len(nets2) > len(nets):
                rc, out, err_s, parsed, nets = rc2, out2, err2, parsed2, nets2
    if rc != 0:
        _SCAN_IFACE_CACHE.pop(cache_key, None)
        return {"ok": False, "ifname": iface, "networks": [], "message": err_s or f"Wi-Fi 扫描失败 (code={rc})"}
    return {
        "ok": True,
        "ifname": iface,
        "networks": nets,
        "ap_count": parsed.get("ap_count", len(nets)),
        "message": f"扫描到 {len(nets)} 个 Wi-Fi 网络 (5GHz 优先)",
    }


def ssh_set_wifi_ipv4(
    ifname: str = DEFAULT_WIFI_IFNAME,
    method: str = "manual",
    address: str = "",
    netmask: str = "255.255.255.0",
    gateway: str = "",
    dns: str = "",
) -> Dict[str, Any]:
    if not ssh_manager.is_connected():
        return {"ok": False, "message": "向导 SSH 未连接"}
    iface, err = _resolve_wifi_ifname_ssh(ifname)
    if err:
        return {"ok": False, "message": err}
    mode = (method or "manual").strip().lower()
    _, wired_subnets = _read_wired_context_ssh()
    if mode == "manual":
        dns_list = [d.strip() for d in (dns or "").replace(";", ",").split(",") if d.strip()]
        raw_addr = (address or "").strip()
        try:
            cfg = parse_static_ipv4(raw_addr, netmask="" if "/" in raw_addr else netmask, gateway=gateway, dns=dns_list, wired_subnets=wired_subnets)
        except ValueError as exc:
            err_code = "SUBNET_CONFLICT" if "重叠" in str(exc) else "INVALID_PARAM"
            return {"ok": False, "error_code": err_code, "message": str(exc)}
    elif mode == "auto":
        cfg = IPv4Config(method="auto")
    else:
        return {"ok": False, "message": "method 仅支持 manual 或 auto (DHCP)"}

    cmd = build_ipv4_cmd(iface, cfg)
    rc, out, err_s = ssh_manager.execute_command(cmd, sudo=True, timeout=45.0)
    state = parse_device_state(out)
    acquired = state.get("ip_cidr") or state.get("ip_address") or ""
    conflict_msg = validate_acquired_wifi_ipv4(acquired, wired_subnets=wired_subnets)
    if conflict_msg:
        _rollback_conflicting_wifi_ssh(iface)
        return {"ok": False, "error_code": "SUBNET_CONFLICT", "message": conflict_msg}
    if not state.get("ip_address") and mode == "manual":
        state["ip_address"] = address.split("/", 1)[0].strip()
    return {
        "ok": rc == 0,
        "ifname": iface,
        "method": mode,
        "state": state,
        "ip_address": state.get("ip_address", ""),
        "message": f"无线 IPv4 已更新 ({state.get('ip_address') or mode})" if rc == 0 else (err_s or out or f"IPv4 配置失败 ({rc})"),
    }


def ssh_connect_wifi(
    ssid: str,
    password: str = "",
    ifname: str = DEFAULT_WIFI_IFNAME,
    ipv4: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if not ssh_manager.is_connected():
        return {"ok": False, "message": "向导 SSH 未连接"}
    clean_ssid = (ssid or "").strip()
    if not clean_ssid or any(c in clean_ssid for c in "\r\n\x00"):
        return {"ok": False, "message": "SSID 不能为空或包含换行符"}
    iface, err = _resolve_wifi_ifname_ssh(ifname)
    if err:
        return {"ok": False, "message": err}
    _, wired_subnets = _read_wired_context_ssh()
    req_method = str(ipv4.get("method", "")).strip().lower() if isinstance(ipv4, dict) else ""
    if req_method == "manual":
        dns_list = [d.strip() for d in str(ipv4.get("dns", "") or "").replace(";", ",").split(",") if d.strip()]
        raw_addr = str(ipv4.get("address", "")).strip()
        try:
            parse_static_ipv4(raw_addr, netmask="" if "/" in raw_addr else str(ipv4.get("netmask", "255.255.255.0")), gateway=str(ipv4.get("gateway", "")), dns=dns_list, wired_subnets=wired_subnets)
        except ValueError as exc:
            err_code = "SUBNET_CONFLICT" if "重叠" in str(exc) else "INVALID_PARAM"
            return {"ok": False, "error_code": err_code, "message": str(exc)}

    cmd = build_connect_cmd(clean_ssid, password=password, ifname=iface)
    rc, out, err_s = ssh_manager.execute_command(cmd, sudo=True, timeout=90.0)
    if rc != 0:
        return {"ok": False, "ifname": iface, "message": err_s or out or f"连接 Wi-Fi '{clean_ssid}' 失败 (code={rc})"}

    state = parse_device_state(out)
    if req_method == "manual":
        return ssh_set_wifi_ipv4(
            ifname=iface,
            method="manual",
            address=str(ipv4.get("address", "")),
            netmask=str(ipv4.get("netmask", "255.255.255.0")),
            gateway=str(ipv4.get("gateway", "")),
            dns=str(ipv4.get("dns", "")),
        )

    acquired = state.get("ip_cidr") or state.get("ip_address") or ""
    conflict_msg = validate_acquired_wifi_ipv4(acquired, wired_subnets=wired_subnets)
    if conflict_msg:
        _rollback_conflicting_wifi_ssh(iface)
        return {"ok": False, "error_code": "SUBNET_CONFLICT", "message": conflict_msg}
    ip_txt = state.get("ip_address", "")
    return {
        "ok": True,
        "ifname": iface,
        "ssid": clean_ssid,
        "state": state,
        "ip_address": ip_txt,
        "message": f"已连接 Wi-Fi '{clean_ssid}'" + (f" (无线 IP: {ip_txt})" if ip_txt else ""),
    }
