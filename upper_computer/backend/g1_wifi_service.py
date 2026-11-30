"""
@file: backend/g1_wifi_service.py
@brief: 无感三通道 G1 无线 Wi-Fi 配置服务（有线宽带 HTTP 192.168.123.x:8090 优先 > 无线局域网 HTTP > 模拟串口 LoRa 兜底）
@exports: G1WifiService, g1_wifi_service
"""
from concurrent.futures import ThreadPoolExecutor
import logging
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.g1_wifi_parser import (
    DEFAULT_WIFI_IFNAME,
    IPv4Config,
    parse_scan_output,
    parse_static_ipv4,
)
from backend.lora_wifi_tunnel import LoraWifiTunnel, encode_b64_param, lora_wifi_tunnel
from src.network.local_lan import inspect_wired_ethernet_status
from src.network.network_constants import (
    WIRED_ROBOT_CANDIDATES,
    get_default_http_port,
    is_forbidden_onboard_ifname,
    is_usable_wifi_lan_ip,
    is_wired_mgmt_ip,
)
from src.network.robot_fleet_registry import get_fleet_registry

logger = logging.getLogger("G1WifiService")

DEFAULT_WIRED_CANDIDATES = WIRED_ROBOT_CANDIDATES
_is_forbidden_ifname = is_forbidden_onboard_ifname


class G1WifiService:
    """无感三通道 G1 Wi-Fi 管理服务：自动探测有线 HTTP、无线局域网 HTTP 与模拟串口 LoRa，有线优先，严禁改动有线静态 IP。"""

    def __init__(
        self,
        http_client: Optional[Any] = None,
        serial_mgr: Optional[Any] = None,
        network_mgr: Optional[Any] = None,
        lora_port: str = "COM13",
        lora_baud: int = 9600,
        http_port: Optional[int] = None,
        wired_candidates: Sequence[str] = DEFAULT_WIRED_CANDIDATES,
        tunnel: Optional[LoraWifiTunnel] = None,
    ) -> None:
        self._http = http_client
        self._serial = serial_mgr
        self._net = network_mgr
        self.lora_port = lora_port
        self.lora_baud = int(lora_baud or 9600)
        self.http_port = int(http_port or get_default_http_port())
        self.wired_candidates = tuple(wired_candidates or DEFAULT_WIRED_CANDIDATES)
        self.tunnel = tunnel or lora_wifi_tunnel
        self.tunnel.configure(serial_port=self.lora_port, baudrate=self.lora_baud, target_id="ALL")
        self._cached_wired_host: str = ""
        self._cached_wired_port: int = self.http_port
        self._cached_wifi_host: str = ""
        self._cached_wifi_port: int = self.http_port
        self._last_transport_info: Dict[str, Any] = {}

    def configure_lora_channel(self, lora_port: str, lora_baud: int = 9600, target_id: str = "ALL") -> Dict[str, Any]:
        self.lora_port = (lora_port or "").strip() or self.lora_port
        self.lora_baud = int(lora_baud or 9600)
        self.tunnel.configure(serial_port=self.lora_port, baudrate=self.lora_baud, target_id=target_id or "ALL")
        return {
            "ok": True, "transport": "lora_serial", "lora_port": self.lora_port,
            "lora_baud": self.lora_baud, "target_id": self.tunnel.target_id,
            "message": f"无线配网备用通道已绑定 LoRa 串口 [{self.lora_port} @ {self.lora_baud}]",
        }

    def _get_http(self, timeout_s: float = 2.0) -> Any:
        if self._http is not None:
            return self._http
        from src.protocol.robot_http_client import RobotHttpClient
        return RobotHttpClient(timeout_s=timeout_s)

    def _get_serial(self) -> Any:
        if self._serial is not None:
            return self._serial
        from backend.serial_manager import serial_manager
        return serial_manager

    def _get_net(self) -> Any:
        if self._net is not None:
            return self._net
        from backend.network_manager import network_manager
        return network_manager

    @staticmethod
    def _validate_ifname(ifname: str) -> Optional[Dict[str, Any]]:
        clean = (ifname or "").strip()
        if _is_forbidden_ifname(clean):
            return {
                "ok": False, "error_code": "WIRED_INTERFACE_PROTECTED",
                "message": f"安全保护：禁止修改或操作有线/系统网卡 '{ifname}'，仅允许操作无线网卡（如 wlan0）",
            }
        return None

    def _local_eth_status(self) -> Dict[str, Any]:
        """只读读取本机物理以太网卡状态（绝不自动修改本机网卡 IP）。"""
        interfaces = None
        if self._net is not None:
            try:
                interfaces = self._net.get_local_interfaces() or []
            except Exception:
                interfaces = []
        status = inspect_wired_ethernet_status(interfaces)
        eth_nics = status["eth_nics"]
        return {
            "nic_ready": status["nic_ready"],
            "ready_nic": status["ready_nic"],
            "ready_ip": status["ready_ip"],
            "suggested_nic": status["suggested_nic"],
            "has_physical_up": any(bool(n.get("is_up")) for n in eth_nics),
            "ethernet_nics": eth_nics,
        }

    def _probe_http_endpoints(
        self,
        endpoints: Sequence[Tuple[str, int]],
        ifname: str = DEFAULT_WIFI_IFNAME,
        timeout_s: float = 1.4,
    ) -> Dict[str, Any]:
        cands: List[Tuple[str, int]] = []
        seen: set[Tuple[str, int]] = set()
        for raw_ip, raw_port in endpoints:
            ip = str(raw_ip or "").strip()
            port = int(raw_port or self.http_port)
            if ip and (ip, port) not in seen:
                seen.add((ip, port))
                cands.append((ip, port))

        if not cands:
            return {"available": False, "host": "", "port": self.http_port, "latency_ms": -1.0, "data": {}}

        client = self._get_http(timeout_s=timeout_s)

        def _try_one(ep: Tuple[str, int]) -> Optional[Dict[str, Any]]:
            ip, port = ep
            t0 = time.monotonic()
            resp = client.wifi_status(ip, ifname=ifname, port=port)
            ms = round((time.monotonic() - t0) * 1000.0, 1)
            if resp.ok and isinstance(resp.data, dict) and resp.data.get("ok"):
                return {"available": True, "host": ip, "port": port, "latency_ms": ms, "data": resp.data}
            return None

        if len(cands) == 1:
            hit = _try_one(cands[0])
        else:
            hit = None
            with ThreadPoolExecutor(max_workers=min(4, len(cands))) as pool:
                for res in pool.map(_try_one, cands):
                    if res is not None:
                        hit = res
                        break
        return hit or {"available": False, "host": "", "port": self.http_port, "latency_ms": -1.0, "data": {}}

    def _probe_wired_http(self, ifname: str = DEFAULT_WIFI_IFNAME, wired_candidates: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        eps: List[Tuple[str, int]] = []
        if self._cached_wired_host:
            eps.append((self._cached_wired_host, self._cached_wired_port))
        for ip in (wired_candidates or self.wired_candidates):
            eps.append((str(ip or "").strip(), self.http_port))
        hit = self._probe_http_endpoints(eps, ifname=ifname, timeout_s=1.2)
        if hit["available"]:
            self._cached_wired_host = hit["host"]
            self._cached_wired_port = hit["port"]
        return hit

    def _wifi_http_candidates(self) -> List[Tuple[str, int]]:
        eps: List[Tuple[str, int]] = []
        seen: set[Tuple[str, int]] = set()

        def _add(ip: str, port: Any) -> None:
            clean_ip = str(ip or "").strip()
            if not clean_ip or is_wired_mgmt_ip(clean_ip) or not is_usable_wifi_lan_ip(clean_ip):
                return
            use_port = int(port or self.http_port)
            if (clean_ip, use_port) not in seen:
                seen.add((clean_ip, use_port))
                eps.append((clean_ip, use_port))

        if self._cached_wifi_host:
            _add(self._cached_wifi_host, self._cached_wifi_port)
        try:
            reg = get_fleet_registry()
            robots = reg.get_robots() or []
            by_id = {str(r.get("id", "")).strip().upper(): r for r in robots if isinstance(r, dict)}
            for sid in (reg.get_selected() or []):
                row = by_id.get(str(sid or "").strip().upper())
                if row:
                    _add(str(row.get("ip", "")), row.get("port"))
            if reg.active_robot_ip:
                _add(reg.active_robot_ip, self.http_port)
            for row in robots:
                if isinstance(row, dict):
                    _add(str(row.get("ip", "")), row.get("port"))
        except Exception:
            pass
        return eps

    def _probe_wifi_http(self, ifname: str = DEFAULT_WIFI_IFNAME) -> Dict[str, Any]:
        eps = self._wifi_http_candidates()
        if not eps:
            return {"available": False, "host": "", "port": self.http_port, "latency_ms": -1.0, "data": {}}
        hit = self._probe_http_endpoints(eps, ifname=ifname, timeout_s=1.8)
        if hit["available"]:
            self._cached_wifi_host = hit["host"]
            self._cached_wifi_port = hit["port"]
        return hit

    def _probe_lora_serial(self, ifname: str = DEFAULT_WIFI_IFNAME) -> Dict[str, Any]:
        sm = self._get_serial()
        is_conn = sm.is_connected() if callable(getattr(sm, "is_connected", None)) else bool(getattr(sm, "is_connected", False))
        auto_connected = False
        if not is_conn and hasattr(sm, "list_available_ports") and hasattr(sm, "connect"):
            try:
                ports = sm.list_available_ports() or []
            except Exception:
                ports = []
            # 优先 CH340/CH341/USB-SERIAL，排除蓝牙串口
            preferred = [
                p for p in ports
                if "bluetooth" not in str(p.get("description", "")).lower()
                and any(k in f"{p.get('description','')} {p.get('hwid','')}".upper() for k in ("CH34", "USB", "UART", "CP210", "FTDI"))
            ]
            if not preferred:
                preferred = [p for p in ports if "bluetooth" not in str(p.get("description", "")).lower()]
            for item in preferred:
                port_name = str(item.get("port", "")).strip()
                if not port_name:
                    continue
                ok_conn, _ = sm.connect(port_name, self.lora_baud)
                if ok_conn:
                    auto_connected = True
                    is_conn = True
                    break
        if not is_conn:
            return {"available": False, "port": "", "baudrate": self.lora_baud, "auto_connected": False, "ack_data": {}}

        active_port = str(getattr(sm, "port", "") or self.lora_port)
        active_baud = int(getattr(sm, "baudrate", 0) or self.lora_baud)
        self.tunnel.configure(serial_port=active_port, baudrate=active_baud, target_id="ALL")
        ping = self.tunnel.ping_lora_wifi(serial_mgr=sm, ifname=ifname, timeout_s=1.6)
        if ping.get("ack_received") and isinstance(ping.get("ack_data"), dict):
            return {
                "available": True, "port": active_port, "baudrate": active_baud,
                "auto_connected": auto_connected, "ack_data": ping["ack_data"],
            }
        return {"available": False, "port": active_port, "baudrate": active_baud, "auto_connected": auto_connected, "ack_data": {}}

    def detect_transport(
        self, ifname: str = DEFAULT_WIFI_IFNAME, wired_candidates: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """无感自动探测有线 HTTP、无线局域网 HTTP 与模拟串口 LoRa，按有线 > 无线局域网 > LoRa 优先级选用。"""
        guard = self._validate_ifname(ifname)
        if guard is not None:
            return guard

        with ThreadPoolExecutor(max_workers=3) as pool:
            f_wired = pool.submit(self._probe_wired_http, ifname, wired_candidates)
            f_wifi_lan = pool.submit(self._probe_wifi_http, ifname)
            f_lora = pool.submit(self._probe_lora_serial, ifname)
            wired = f_wired.result()
            wifi_lan = f_wifi_lan.result()
            lora = f_lora.result()

        local_eth = self._local_eth_status()
        avail: List[str] = []
        if wired["available"]:
            avail.append("wired_http")
        if wifi_lan["available"]:
            avail.append("wifi_http")
        if lora["available"]:
            avail.append("lora_serial")

        wifi_state: Dict[str, Any] = {}
        saved_profiles: Dict[str, Any] = {}
        wired_interfaces: List[Dict[str, Any]] = []

        if wired["available"]:
            active = "wired_http"
            wdata = wired["data"]
            wifi_state = dict(wdata.get("state") or {})
            saved_profiles = dict(wdata.get("saved_profiles") or {})
            wired_interfaces = list(wdata.get("wired_interfaces") or [])
            if lora["available"]:
                msg = f"有线宽带 ({wired['host']}:{wired['port']}) 与 LoRa ({lora['port']}) 均在线，已自动优先使用有线通道"
            else:
                msg = f"已通过有线宽带自动连接下位机 ({wired['host']}:{wired['port']})"
        elif wifi_lan["available"]:
            active = "wifi_http"
            wdata = wifi_lan["data"]
            wifi_state = dict(wdata.get("state") or {})
            saved_profiles = dict(wdata.get("saved_profiles") or {})
            wired_interfaces = list(wdata.get("wired_interfaces") or [])
            msg = f"已通过无线局域网 HTTP ({wifi_lan['host']}:{wifi_lan['port']}) 自动连接下位机（切换 Wi-Fi 热点时可能导致当前连接短暂断开）"
        elif lora["available"]:
            active = "lora_serial"
            ad = lora["ack_data"]
            wifi_state = {
                "connected": bool(ad.get("connected")),
                "ssid": str(ad.get("ssid", "")),
                "connection": str(ad.get("ssid", "")),
                "ip_address": str(ad.get("ip_address", "")),
            }
            msg = f"已通过 LoRa 模拟串口自动连接 ({lora['port']} @ {lora['baudrate']})"
        else:
            active = "none"
            if not local_eth["nic_ready"]:
                msg = "未检测到下位机配网通道：请插入有线网线并点击「一键将本机有线口设为 192.168.123.200」、确认已绑定机器人无线 IP，或接入 LoRa 串口"
            else:
                msg = "未探测到有线宽带 (192.168.123.x:8090)、无线局域网机器人 IP 或 LoRa 串口响应，请确认下位机程序已运行"

        res = {
            "ok": active != "none",
            "active_transport": active,
            "available_transports": avail,
            "wired": {k: v for k, v in wired.items() if k != "data"},
            "wifi_http": {k: v for k, v in wifi_lan.items() if k != "data"},
            "lora": {k: v for k, v in lora.items() if k != "ack_data"},
            "wifi_state": wifi_state,
            "saved_profiles": saved_profiles,
            "wired_interfaces": wired_interfaces,
            "local_eth_status": local_eth,
            "message": msg,
        }
        self._last_transport_info = res
        return res

    def _pick_active_transport(self, ifname: str) -> Dict[str, Any]:
        """自动选择可用通道（有线 HTTP > 无线局域网 HTTP > 模拟串口 LoRa）。"""
        wired = self._probe_wired_http(ifname)
        if wired["available"]:
            return {"mode": "wired_http", **wired}
        wifi_lan = self._probe_wifi_http(ifname)
        if wifi_lan["available"]:
            return {"mode": "wifi_http", **wifi_lan}
        lora = self._probe_lora_serial(ifname)
        if lora["available"]:
            return {"mode": "lora_serial", **lora}
        return {"mode": "none", "local_eth_status": self._local_eth_status()}

    @staticmethod
    def _http_host_meta(pick: Dict[str, Any]) -> Dict[str, Any]:
        mode = pick["mode"]
        key = "wired_host" if mode == "wired_http" else "wifi_host"
        return {
            "transport": mode,
            "http_host": pick["host"],
            "http_port": pick["port"],
            "latency_ms": pick.get("latency_ms", -1.0),
            key: pick["host"],
        }

    def probe_network(self, ifname: str = DEFAULT_WIFI_IFNAME) -> Dict[str, Any]:
        guard = self._validate_ifname(ifname)
        if guard is not None:
            return guard
        pick = self._pick_active_transport(ifname)
        if pick["mode"] in ("wired_http", "wifi_http"):
            d = pick["data"]
            ch_label = "有线通道" if pick["mode"] == "wired_http" else "无线局域网通道"
            return {
                "ok": bool(d.get("ok")), **self._http_host_meta(pick), "ifname": ifname,
                "state": d.get("state") or {},
                "saved_profiles": d.get("saved_profiles") or {},
                "wired_interfaces": d.get("wired_interfaces") or [],
                "message": d.get("message") or f"{ch_label}探测成功 ({pick['host']})",
            }
        if pick["mode"] == "lora_serial":
            ack = self.tunnel.emit_and_wait_lora_ack("WIFI_PROBE", ifname, serial_mgr=self._get_serial(), timeout_s=6.0)
            if ack.get("ack_received"):
                ad = ack["ack_data"]
                return {
                    "ok": bool(ad.get("ok")), "transport": "lora_serial",
                    "lora_port": pick["port"], "ifname": ifname,
                    "state": ad.get("state") or {}, "saved_profiles": ad.get("saved_profiles") or {},
                    "wired_interfaces": ad.get("wired_interfaces") or [],
                    "message": ad.get("message", "LoRa 网卡探测完成"),
                }
            return {"ok": False, "transport": "lora_serial", "message": ack.get("message", "LoRa 探测超时")}
        return {"ok": False, "transport": "none", "message": self._no_channel_msg(pick)}

    def scan_wifi(self, ifname: str = DEFAULT_WIFI_IFNAME, rescan: str = "yes") -> Dict[str, Any]:
        guard = self._validate_ifname(ifname)
        if guard is not None:
            return guard
        pick = self._pick_active_transport(ifname)
        if pick["mode"] in ("wired_http", "wifi_http"):
            meta = self._http_host_meta(pick)
            ch_label = "有线通道" if pick["mode"] == "wired_http" else "无线局域网通道"
            client = self._get_http(timeout_s=32.0)
            resp = client.wifi_scan(pick["host"], ifname=ifname, rescan=rescan, port=pick["port"])
            d = resp.data if isinstance(resp.data, dict) else {}
            if not resp.ok:
                return {"ok": False, **meta, "ifname": ifname, "networks": [], "ap_count": 0, "message": d.get("message") or resp.message}
            nets = d.get("networks") if isinstance(d.get("networks"), list) else []
            return {
                "ok": bool(d.get("ok")), **meta,
                "ifname": ifname, "networks": nets, "ap_count": int(d.get("ap_count", len(nets))),
                "message": d.get("message") or f"通过{ch_label}扫描到 {len(nets)} 个 Wi-Fi 网络",
            }
        if pick["mode"] == "lora_serial":
            ack = self.tunnel.emit_and_wait_lora_ack("WIFI_SCAN", ifname, serial_mgr=self._get_serial(), timeout_s=28.0)
            if ack.get("ack_received"):
                ad = ack["ack_data"]
                nets = ad.get("networks") if isinstance(ad.get("networks"), list) else parse_scan_output(ad.get("raw_scan", ""), ifname=ifname).get("networks", [])
                return {
                    "ok": bool(ad.get("ok")), "transport": "lora_serial", "lora_port": pick["port"],
                    "ifname": ifname, "networks": nets, "ap_count": int(ad.get("ap_count", len(nets))),
                    "message": ad.get("message") or f"通过 LoRa 扫描到 {len(nets)} 个 Wi-Fi 网络",
                }
            return {"ok": False, "transport": "lora_serial", "networks": [], "ap_count": 0, "message": ack.get("message", "LoRa 扫描超时")}
        return {"ok": False, "transport": "none", "networks": [], "ap_count": 0, "message": self._no_channel_msg(pick)}

    def connect_wifi(
        self, ssid: str, password: str = "", ifname: str = DEFAULT_WIFI_IFNAME, ipv4: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        guard = self._validate_ifname(ifname)
        if guard is not None:
            return guard
        clean_ssid = (ssid or "").strip()
        if not clean_ssid or any(c in clean_ssid for c in "\r\n\x00"):
            return {"ok": False, "message": "SSID 不能为空且不能包含换行符"}
        if password and any(c in password for c in "\r\n\x00"):
            return {"ok": False, "message": "Wi-Fi 密码不能包含换行符"}
        if ipv4 and str(ipv4.get("method", "")).lower() == "manual":
            try:
                dns_toks = [p.strip() for p in str(ipv4.get("dns", "")).replace(";", ",").split(",") if p.strip()]
                parse_static_ipv4(str(ipv4.get("address", "")), netmask=str(ipv4.get("netmask", "")), gateway=str(ipv4.get("gateway", "")), dns=dns_toks)
            except ValueError as exc:
                return {"ok": False, "message": str(exc)}

        pick = self._pick_active_transport(ifname)
        if pick["mode"] in ("wired_http", "wifi_http"):
            client = self._get_http(timeout_s=70.0)
            resp = client.wifi_connect(pick["host"], clean_ssid, password=password, ifname=ifname, ipv4=ipv4, port=pick["port"])
            d = resp.data if isinstance(resp.data, dict) else {}
            state = dict(d.get("state") or {})
            return {
                "ok": resp.ok and bool(d.get("ok")), **self._http_host_meta(pick),
                "ssid": clean_ssid, "ifname": ifname,
                "state": state, "message": d.get("message") or resp.message,
            }
        if pick["mode"] == "lora_serial":
            sm = self._get_serial()
            ack = self.tunnel.emit_and_wait_lora_ack(
                "WIFI_CONNECT_B64", encode_b64_param(clean_ssid), encode_b64_param(password), ifname,
                serial_mgr=sm, timeout_s=35.0,
            )
            if ack.get("ack_received"):
                ad = ack["ack_data"]
                state = dict(ad.get("state") or {})
                if ad.get("ip_address") and not state.get("ip_address"):
                    state["ip_address"] = ad["ip_address"]
                ok = bool(ad.get("ok"))
                if ok and ipv4 and ipv4.get("method"):
                    ip_res = self.configure_ipv4(
                        ifname=ifname, method=str(ipv4.get("method", "auto")),
                        address=str(ipv4.get("address", "")), netmask=str(ipv4.get("netmask", "255.255.255.0")),
                        gateway=str(ipv4.get("gateway", "")), dns=str(ipv4.get("dns", "")),
                    )
                    if not ip_res.get("ok"):
                        return ip_res
                    state = ip_res.get("state") or state
                return {
                    "ok": ok, "transport": "lora_serial", "lora_port": pick["port"],
                    "ssid": clean_ssid, "ifname": ifname, "state": state,
                    "message": ad.get("message", ""),
                }
            return {"ok": False, "transport": "lora_serial", "message": ack.get("message", "LoRa 连接 Wi-Fi 超时")}
        return {"ok": False, "transport": "none", "message": self._no_channel_msg(pick)}

    def configure_ipv4(
        self,
        ifname: str = DEFAULT_WIFI_IFNAME,
        method: str = "manual",
        address: str = "",
        netmask: str = "",
        gateway: str = "",
        dns: str = "",
    ) -> Dict[str, Any]:
        guard = self._validate_ifname(ifname)
        if guard is not None:
            return guard
        m = (method or "manual").strip().lower()
        if m not in ("manual", "auto"):
            return {"ok": False, "message": "ipv4 method 仅支持 manual 或 auto (DHCP)"}
        try:
            if m == "manual":
                dns_tokens: List[str] = [p.strip() for p in (dns or "").replace(";", ",").split(",") if p.strip()]
                cfg = parse_static_ipv4(address, netmask=netmask, gateway=gateway, dns=dns_tokens)
            else:
                cfg = IPv4Config("auto")
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}

        pick = self._pick_active_transport(ifname)
        if pick["mode"] in ("wired_http", "wifi_http"):
            client = self._get_http(timeout_s=35.0)
            resp = client.wifi_set_ipv4(
                pick["host"], method=cfg.method,
                address=address if "/" not in address else cfg.address.split("/")[0],
                netmask=netmask or "255.255.255.0", gateway=gateway, dns=dns, ifname=ifname, port=pick["port"],
            )
            d = resp.data if isinstance(resp.data, dict) else {}
            return {
                "ok": resp.ok and bool(d.get("ok")), **self._http_host_meta(pick),
                "ifname": ifname, "method": cfg.method,
                "configured_address": cfg.address, "state": d.get("state") or {},
                "message": d.get("message") or resp.message,
            }
        if pick["mode"] == "lora_serial":
            addr_send = cfg.address if cfg.method == "manual" else ""
            ack = self.tunnel.emit_and_wait_lora_ack(
                "WIFI_IPV4", m, address, netmask or "255.255.255.0", gateway, dns, ifname,
                serial_mgr=self._get_serial(), timeout_s=20.0,
            )
            if ack.get("ack_received"):
                ad = ack["ack_data"]
                state = dict(ad.get("state") or {})
                if ad.get("ip_address") and not state.get("ip_address"):
                    state["ip_address"] = ad["ip_address"]
                return {
                    "ok": bool(ad.get("ok")), "transport": "lora_serial",
                    "lora_port": pick["port"], "ifname": ifname, "method": cfg.method,
                    "configured_address": addr_send, "state": state,
                    "message": ad.get("message", ""),
                }
            return {"ok": False, "transport": "lora_serial", "message": ack.get("message", "LoRa 配置 IPv4 超时")}
        return {"ok": False, "transport": "none", "message": self._no_channel_msg(pick)}

    @staticmethod
    def _no_channel_msg(pick: Dict[str, Any]) -> str:
        eth = pick.get("local_eth_status") or {}
        if not eth.get("nic_ready"):
            return "未检测到有线宽带 (192.168.123.x:8090)、无线局域网已绑定机器人 IP 或 LoRa 串口通道；若已插网线，请先点击「一键将本机有线口设为 192.168.123.200」"
        return "未检测到有线宽带下位机、无线局域网机器人 IP 或 LoRa 串口，请确认机器人下位机程序已启动或接入 LoRa 模块"


g1_wifi_service = G1WifiService()
