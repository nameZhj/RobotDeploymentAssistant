# @file: src/commands/lora_wifi_agent.py
# @brief: Dual-mode onboard Wi-Fi manager (HTTP :8090 & LoRa serial) with strict wired-interface read-only locks.
# @exports: LoraWifiAgent

from __future__ import annotations

import base64
import ipaddress
import os
import shlex
import signal
import subprocess
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.commands.wifi_nmcli_ops import build_configure_ipv4_script, build_connect_script, check_and_rollback_conflict, discover_wifi_ifname
from src.commands.wifi_nmcli_parser import (
    is_forbidden_iface_name,
    parse_device_state,
    parse_saved_wifi_profiles,
    parse_scan_networks,
    parse_wired_interfaces,
    validate_wifi_static_ipv4,
)

ShellFn = Callable[[str, float], Tuple[int, str, str]]


def _default_shell(cmd: str, timeout_s: float) -> Tuple[int, str, str]:
    kwargs: Dict[str, Any] = {"shell": True, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True}
    if os.name == "posix":
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **kwargs)
    try:
        out, err = proc.communicate(timeout=timeout_s)
        return int(proc.returncode or 0), (out or "").strip(), (err or "").strip()
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
        else:
            proc.kill()
        proc.communicate()
        return 124, "", f"nmcli 命令超时 ({timeout_s:.1f}s)"
    except OSError as ex:
        return 127, "", f"nmcli 调用失败: {ex}"


def _decode_b64(val: str) -> str:
    raw = (val or "").strip()
    if not raw:
        return ""
    padded = raw + "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")


class LoraWifiAgent:
    """Manages robot wireless interfaces via nmcli/ip while enforcing strict read-only wired Ethernet protection."""

    def __init__(self, shell_fn: Optional[ShellFn] = None, host_bridge: Optional[Any] = None) -> None:
        self._shell = shell_fn or _default_shell
        self._bridge = host_bridge

    def _assert_wifi_device(self, ifname: str) -> Optional[Dict[str, Any]]:
        clean = (ifname or "").strip()
        if is_forbidden_iface_name(clean):
            return {
                "ok": False, "error_code": "WIRED_INTERFACE_PROTECTED",
                "message": f"安全保护：禁止通过 Wi-Fi 接口修改或操作有线/系统网卡 '{ifname}'",
            }
        if self._bridge is not None:
            return None
        q_if = shlex.quote(clean)
        rc, out, err_s = self._shell(f"nmcli -g GENERAL.TYPE device show {q_if}", 6.0)
        kind = (out or "").strip().lower()
        if rc == 0 and kind and ":" not in kind and kind not in ("wifi", "802-11-wireless"):
            return {
                "ok": False, "error_code": "WIRED_INTERFACE_PROTECTED",
                "message": f"安全保护：接口 '{clean}' 类型为 {kind}，严禁修改非无线网卡",
            }
        if rc != 0 and "not found" in (out + err_s).lower():
            return {"ok": False, "error_code": "INVALID_PARAM", "message": f"未找到无线网卡 '{clean}'"}
        return None

    def _resolve_wifi_ifname(self, ifname: str) -> Tuple[str, Optional[Dict[str, Any]]]:
        clean = (ifname or "").strip() or "wlan0"
        guard = self._assert_wifi_device(clean)
        if guard is not None and guard.get("error_code") == "INVALID_PARAM" and clean == "wlan0" and self._bridge is None:
            alt = discover_wifi_ifname(self._shell)
            if alt:
                return alt, self._assert_wifi_device(alt)
        return clean, guard

    def _read_wired_context(self) -> Tuple[List[Dict[str, Any]], List[ipaddress.IPv4Network]]:
        rc, out, _ = self._shell("ip -4 -o addr show 2>/dev/null || true", 5.0)
        return parse_wired_interfaces(out if rc == 0 else "")

    def _read_saved_profiles(self) -> Dict[str, Dict[str, Any]]:
        cmd = (
            'for u in $(nmcli -t -f UUID,TYPE connection show 2>/dev/null | '
            'awk -F: \'$2 ~ /wireless|wifi/{print $1}\'); do '
            'nmcli -t -f connection.id,connection.type,802-11-wireless.ssid,'
            'ipv4.method,ipv4.addresses,ipv4.gateway,ipv4.dns connection show uuid "$u" 2>/dev/null; '
            'echo "---"; done'
        )
        rc, out, _ = self._shell(cmd, 8.0)
        return parse_saved_wifi_profiles(out if rc == 0 else "")

    def handle_lora_wifi_command(self, command: str, params: List[str]) -> Dict[str, Any]:
        cmd = (command or "").strip().upper()
        if cmd == "WIFI_PING":
            ifname = (params[0] if params else "") or "wlan0"
            st = self.get_status(ifname)
            dev_st = st.get("state") or {}
            return {
                "ok": bool(st.get("ok")), "ifname": ifname,
                "connected": bool(dev_st.get("connected")),
                "ssid": dev_st.get("ssid", ""), "ip_address": dev_st.get("ip_address", ""),
                "message": "PONG",
            }
        if cmd == "WIFI_PROBE":
            return self.get_status((params[0] if params else "") or "wlan0")
        if cmd == "WIFI_SCAN":
            return self.scan_networks((params[0] if params else "") or "wlan0", rescan="yes", max_items=15)
        if cmd == "WIFI_CONNECT_B64":
            if not params:
                return {"ok": False, "error_code": "INVALID_PARAM", "message": "WIFI_CONNECT_B64 缺少 SSID"}
            try:
                ssid = _decode_b64(params[0])
                pwd = _decode_b64(params[1]) if len(params) > 1 else ""
            except Exception as ex:
                return {"ok": False, "error_code": "INVALID_PARAM", "message": f"Base64 解码失败: {ex}"}
            ifname = (params[2] if len(params) > 2 else "") or "wlan0"
            return self.connect(ssid, pwd, ifname)
        if cmd == "WIFI_CONNECT":
            if not params or not params[0]:
                return {"ok": False, "error_code": "INVALID_PARAM", "message": "WIFI_CONNECT 缺少 SSID 参数"}
            return self.connect(params[0], params[1] if len(params) > 1 else "", (params[2] if len(params) > 2 else "") or "wlan0")
        if cmd == "WIFI_IPV4":
            method = (params[0] if params else "manual").lower() or "manual"
            address = params[1] if len(params) > 1 else ""
            netmask = (params[2] if len(params) > 2 else "") or "255.255.255.0"
            gateway = params[3] if len(params) > 3 else ""
            if len(params) >= 6:
                dns, ifname = params[4], params[5] or "wlan0"
            else:
                dns, ifname = "", (params[4] if len(params) > 4 else "") or "wlan0"
            return self.configure_ipv4(ifname, method, address, netmask, gateway, dns)
        return {"ok": False, "error_code": "INVALID_PARAM", "message": f"未知 LingBridge 配网命令: {cmd}"}

    def get_status(self, ifname: str = "wlan0") -> Dict[str, Any]:
        ifname, guard = self._resolve_wifi_ifname(ifname)
        if guard is not None: return guard
        if self._bridge is not None:
            return self._bridge.wifi_status(ifname=ifname)
        q_if = shlex.quote(ifname)
        cmd = (
            f"nmcli -f GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show {q_if} && "
            f'(nmcli --mode tabular --colors no -t --escape yes -f IN-USE,FREQ,SIGNAL device wifi list ifname {q_if} --rescan no 2>/dev/null | '
            f'awk -F: \'$1=="*"{{print "WIFI.ACTIVE_FREQ:" $2; print "WIFI.ACTIVE_SIGNAL:" $3; exit}}\' || true)'
        )
        rc, out, err_s = self._shell(cmd, 10.0)
        state = parse_device_state(out)
        wired_items, _ = self._read_wired_context()
        profiles = self._read_saved_profiles()
        cur_ssid = state.get("ssid", "")
        if cur_ssid and cur_ssid in profiles:
            state["ipv4_method"] = profiles[cur_ssid].get("method", "auto")
        return {
            "ok": rc == 0, "ifname": ifname, "state": state, "saved_profiles": profiles,
            "wired_interfaces": wired_items, "raw_state": out, "ip_address": state.get("ip_address", ""),
            "message": "无线网卡探测成功" if rc == 0 else (err_s or f"nmcli 退出码 {rc}"),
        }

    def probe(self, ifname: str = "wlan0") -> Dict[str, Any]:
        return self.get_status(ifname=ifname)

    def scan_networks(self, ifname: str = "wlan0", rescan: str = "yes", max_items: int = 30) -> Dict[str, Any]:
        ifname, guard = self._resolve_wifi_ifname(ifname)
        if guard is not None: return guard
        if self._bridge is not None:
            return self._bridge.wifi_scan(ifname=ifname, rescan=rescan, max_items=max_items)
        q_if = shlex.quote(ifname)
        mode = rescan if rescan in ("auto", "no", "yes") else "yes"
        cols = "--mode tabular --colors no --terse --escape yes --fields IN-USE,SSID,BSSID,CHAN,FREQ,SIGNAL,SECURITY"
        env_prefix = "export LC_ALL=C TERM=dumb PAGER= && (nmcli radio wifi on >/dev/null 2>&1 || true) && "
        rescan_cmd = f"{env_prefix}(nmcli device wifi rescan ifname {q_if} >/dev/null 2>&1 || true) && sleep 1.8 && nmcli {cols} device wifi list ifname {q_if} --rescan no"
        cmd = rescan_cmd if mode == "yes" else f"{env_prefix}nmcli {cols} device wifi list ifname {q_if} --rescan {mode}"
        rc, out, err_s = self._shell(cmd, 25.0)
        lines1 = [ln for ln in (out or "").splitlines() if ln.strip()]
        if mode in ("yes", "auto") and rc == 0 and len(lines1) <= 1:
            retry_cmd = f"{env_prefix}sleep 1.5 && nmcli {cols} device wifi list ifname {q_if} --rescan auto" if mode == "yes" else rescan_cmd
            rc2, out2, err2 = self._shell(retry_cmd, 25.0)
            lines2 = [ln for ln in (out2 or "").splitlines() if ln.strip()]
            if rc2 == 0 and len(lines2) > len(lines1):
                out, err_s = out2, err2
        if rc != 0:
            return {"ok": False, "ifname": ifname, "networks": [], "ap_count": 0, "raw_scan": out, "message": err_s or f"Wi-Fi 扫描失败 (code={rc})"}
        parsed = parse_scan_networks(out, ifname=ifname, saved_profiles=self._read_saved_profiles(), max_items=max_items)
        return {
            "ok": True, "ifname": ifname, "networks": parsed["networks"], "ap_count": parsed["ap_count"],
            "total_unique": parsed["total_unique"], "raw_scan": out, "message": f"扫描到 {len(parsed['networks'])} 个可用 Wi-Fi 网络",
        }

    def scan(self, ifname: str = "wlan0") -> Dict[str, Any]:
        return self.scan_networks(ifname=ifname, rescan="yes")

    def connect(
        self, ssid: str, password: str = "", ifname: str = "wlan0", ipv4: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        ifname, guard = self._resolve_wifi_ifname(ifname)
        if guard is not None: return guard
        clean_ssid = (ssid or "").strip()
        if not clean_ssid or any(c in clean_ssid for c in "\r\n\x00"):
            return {"ok": False, "error_code": "INVALID_PARAM", "message": "SSID 不能为空且不能包含换行符"}
        if password and any(c in password for c in "\r\n\x00"):
            return {"ok": False, "error_code": "INVALID_PARAM", "message": "Wi-Fi 密码不能包含换行符"}
        if self._bridge is not None:
            return self._bridge.wifi_connect(ssid=clean_ssid, password=password, ifname=ifname, ipv4=ipv4)
        if isinstance(ipv4, dict) and str(ipv4.get("method", "")).strip().lower() == "manual":
            _, wired_subnets = self._read_wired_context()
            dns_t = [p.strip() for p in str(ipv4.get("dns", "") or "").replace(";", ",").split(",") if p.strip()]
            try:
                validate_wifi_static_ipv4(str(ipv4.get("address", "")), netmask=str(ipv4.get("netmask", "255.255.255.0")), gateway=str(ipv4.get("gateway", "")), dns=dns_t, wired_subnets=wired_subnets)
            except ValueError as exc:
                return {"ok": False, "error_code": "SUBNET_CONFLICT" if "重叠" in str(exc) else "INVALID_PARAM", "message": str(exc)}

        cmd = build_connect_script(ifname, clean_ssid, password)
        rc, out, err_s = self._shell(cmd, 70.0)
        if rc != 0:
            return {"ok": False, "ssid": clean_ssid, "ifname": ifname, "raw_output": (out or err_s).strip(), "message": err_s or f"连接 Wi-Fi '{clean_ssid}' 失败 (code={rc})"}
        if ipv4 and isinstance(ipv4, dict) and ipv4.get("method"):
            ip_res = self.configure_ipv4(
                ifname=ifname, method=str(ipv4.get("method", "auto")), address=str(ipv4.get("address", "")),
                netmask=str(ipv4.get("netmask", "255.255.255.0")), gateway=str(ipv4.get("gateway", "")),
                dns=str(ipv4.get("dns", "")), target_ssid=clean_ssid, skip_if_same_auto=True,
            )
            if not ip_res.get("ok"):
                return ip_res
            return {"ok": True, "ssid": clean_ssid, "ifname": ifname, "state": ip_res.get("state", {}), "ip_address": ip_res.get("ip_address", ""), "raw_output": ip_res.get("raw_output", out), "message": f"已连接 Wi-Fi '{clean_ssid}' 并更新无线 IP ({ip_res.get('ip_address') or ipv4.get('method')})"}
        state = parse_device_state(out)
        ip_txt = state.get("ip_address", "")
        _, wired_subnets = self._read_wired_context()
        conflict = check_and_rollback_conflict(ifname, state.get("ip_cidr") or ip_txt, wired_subnets, self._shell)
        if conflict:
            return conflict
        return {"ok": True, "ssid": clean_ssid, "ifname": ifname, "state": state, "ip_address": ip_txt, "raw_output": out, "message": f"已连接 Wi-Fi '{clean_ssid}'" + (f" (无线 IP: {ip_txt})" if ip_txt else "")}

    def configure_ipv4(
        self, ifname: str = "wlan0", method: str = "manual", address: str = "",
        netmask: str = "255.255.255.0", gateway: str = "", dns: str = "",
        target_ssid: str = "", skip_if_same_auto: bool = False,
    ) -> Dict[str, Any]:
        ifname, guard = self._resolve_wifi_ifname(ifname)
        if guard is not None: return guard
        mode = (method or "manual").strip().lower()
        if mode not in ("manual", "auto"):
            return {"ok": False, "error_code": "INVALID_PARAM", "message": "method 仅支持 manual 或 auto (DHCP)"}
        if self._bridge is not None:
            return self._bridge.wifi_configure_ipv4(ifname, mode, address, netmask, gateway, dns)

        _, wired_subnets = self._read_wired_context()
        if mode == "manual":
            dns_tokens = [p.strip() for p in (dns or "").replace(";", ",").split(",") if p.strip()]
            try:
                cfg = validate_wifi_static_ipv4(address, netmask=netmask, gateway=gateway, dns=dns_tokens, wired_subnets=wired_subnets)
            except ValueError as exc:
                code = "SUBNET_CONFLICT" if "重叠" in str(exc) else "INVALID_PARAM"
                return {"ok": False, "error_code": code, "message": str(exc)}
            addr_str, gw_str, dns_str, ign_dns = cfg["address"], cfg["gateway"], ",".join(cfg["dns"]), "yes"
        else:
            addr_str, gw_str, dns_str, ign_dns = "", "", "", "no"

        cmd = build_configure_ipv4_script(
            ifname=ifname, mode=mode, addr_str=addr_str, gw_str=gw_str,
            dns_str=dns_str, ign_dns=ign_dns, target_ssid=target_ssid, skip_if_same_auto=skip_if_same_auto,
        )
        rc, out, err_s = self._shell(cmd, 35.0)
        state = parse_device_state(out)
        if rc == 0:
            conflict = check_and_rollback_conflict(ifname, state.get("ip_cidr") or state.get("ip_address", ""), wired_subnets, self._shell)
            if conflict:
                return conflict
        if not state.get("ip_address") and mode == "manual":
            state["ip_address"] = address.split("/", 1)[0]
        return {
            "ok": rc == 0, "ifname": ifname, "method": mode, "state": state, "ip_address": state.get("ip_address", ""),
            "raw_output": out,
            "message": (
                f"无线 Wi-Fi IPv4 已更新 ({mode}: {state.get('ip_address') or 'DHCP'})"
                if rc == 0 else (err_s or out or f"IPv4 配置失败 ({rc})")
            ),
        }

