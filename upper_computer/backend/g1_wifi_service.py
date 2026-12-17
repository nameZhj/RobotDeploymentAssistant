# @file: backend/g1_wifi_service.py
# @brief: 无感三通道 G1 无线 Wi-Fi 配置服务（有线宽带 HTTP 192.168.123.x:8090 > LoRa 模拟串口 > 无线局域网 HTTP）
# @exports: G1WifiService, g1_wifi_service

from concurrent.futures import ThreadPoolExecutor, as_completed
import ipaddress
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from urllib.parse import quote
from backend.drivers.ch32_lora_bridge import probe_ch340_ports, request_lora_http_json
from backend.g1_wifi_parser import (
    DEFAULT_WIFI_IFNAME,
    IPv4Config,
    parse_scan_output,
    parse_static_ipv4,
)
from backend.lora_wifi_tunnel import LoraWifiTunnel, lora_wifi_tunnel
from src.network.local_lan import inspect_wired_ethernet_status
from src.network.network_constants import (
    WIRED_DEFAULT_ROBOT_IP,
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
        self._state_lock = threading.RLock()
        self._cached_wired_host: str = ""
        self._cached_wired_port: int = self.http_port
        self._cached_wifi_host: str = ""
        self._cached_wifi_port: int = self.http_port
        self._last_transport_info: Dict[str, Any] = {}
        self._lora_cache: Dict[str, Any] = {}

    def configure_lora_channel(self, lora_port: str, lora_baud: int = 9600, target_id: str = "ALL") -> Dict[str, Any]:
        with self._state_lock:
            self.lora_port = (lora_port or "").strip() or self.lora_port
            self.lora_baud = int(lora_baud or 9600)
            use_port = self.lora_port
            use_baud = self.lora_baud
        cfg = self.tunnel.configure(serial_port=use_port, baudrate=use_baud, target_id=target_id or "ALL")
        return {
            "ok": True, "transport": "lora_serial", "lora_port": use_port,
            "lora_baud": use_baud, "target_id": cfg.get("target_id", target_id or "ALL"),
            "message": f"无线配网备用通道已绑定 LoRa 串口 [{use_port} @ {use_baud}]",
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
        timeout_s: float = 1.5,
        fetch_wifi_status: bool = True,
        wifi_status_timeout_s: float = 6.0,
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
            return {
                "available": False, "wifi_ok": False, "wifi_error": "",
                "host": "", "port": self.http_port, "robot_id": "", "latency_ms": -1.0, "data": {},
            }

        client = self._get_http(timeout_s=timeout_s)
        has_health = callable(getattr(client, "health", None))

        def _try_health(ep: Tuple[str, int]) -> Optional[Dict[str, Any]]:
            ip, port = ep
            t0 = time.monotonic()
            if has_health:
                resp = client.health(ip, port=port)
                ms = round((time.monotonic() - t0) * 1000.0, 1)
                if resp.ok:
                    rid = str((resp.data or {}).get("robot_id") or "").strip().upper() if isinstance(resp.data, dict) else ""
                    return {"host": ip, "port": port, "robot_id": rid, "latency_ms": ms}
                return None
            resp = client.wifi_status(ip, ifname=ifname, port=port)
            ms = round((time.monotonic() - t0) * 1000.0, 1)
            if resp.ok and isinstance(resp.data, dict) and resp.data.get("ok"):
                return {"host": ip, "port": port, "robot_id": "", "latency_ms": ms, "data": resp.data}
            return None

        hit = _try_health(cands[0])
        if hit is None and len(cands) > 1:
            pool = ThreadPoolExecutor(max_workers=min(4, len(cands) - 1))
            try:
                futures = [pool.submit(_try_health, ep) for ep in cands[1:]]
                for fut in as_completed(futures):
                    res = fut.result()
                    if res is not None:
                        hit = res
                        break
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

        if hit is None:
            return {
                "available": False, "wifi_ok": False, "wifi_error": "",
                "host": "", "port": self.http_port, "robot_id": "", "latency_ms": -1.0, "data": {},
            }
        if "data" in hit:
            return {
                "available": True, "wifi_ok": True, "wifi_error": "",
                "host": hit["host"], "port": hit["port"], "robot_id": hit.get("robot_id", ""),
                "latency_ms": hit["latency_ms"], "data": hit["data"],
            }
        if not fetch_wifi_status:
            return {
                "available": True, "wifi_ok": True, "wifi_error": "",
                "host": hit["host"], "port": hit["port"], "robot_id": hit.get("robot_id", ""),
                "latency_ms": hit["latency_ms"], "data": {},
            }

        status_client = self._get_http(timeout_s=wifi_status_timeout_s)
        resp = status_client.wifi_status(hit["host"], ifname=ifname, port=hit["port"])
        d = resp.data if isinstance(resp.data, dict) else {}
        if resp.ok and d.get("ok"):
            return {
                "available": True, "wifi_ok": True, "wifi_error": "",
                "host": hit["host"], "port": hit["port"], "robot_id": hit.get("robot_id", ""),
                "latency_ms": hit["latency_ms"], "data": d,
            }
        err_msg = str(d.get("message") or resp.message or f"HTTP {resp.status_code}")
        return {
            "available": True, "wifi_ok": False, "wifi_error": err_msg,
            "host": hit["host"], "port": hit["port"], "robot_id": hit.get("robot_id", ""),
            "latency_ms": hit["latency_ms"], "data": d,
        }

    @staticmethod
    def _resolve_strict_mode(
        target_host: str,
        allow_fleet_fallback: bool,
        transport_mode: str = "",
        expected_robot_id: str = "",
    ) -> str:
        clean_target = (target_host or "").strip()
        tmode = (transport_mode or "").strip().lower()
        if tmode == "lora_only" or clean_target.upper() == "LORA":
            return "lora_only"
        if tmode == "custom":
            return "wired_custom" if is_wired_mgmt_ip(clean_target) else "wifi_only"
        if tmode == "fleet" or (expected_robot_id or "").strip():
            return "ops_fleet"
        if tmode == "auto":
            return "ops_auto"
        if allow_fleet_fallback or not clean_target:
            return "auto"
        if is_wired_mgmt_ip(clean_target):
            return "wired_only"
        return "wifi_only"

    def _empty_http_probe(self) -> Dict[str, Any]:
        return {
            "available": False, "wifi_ok": False, "wifi_error": "",
            "host": "", "port": self.http_port, "robot_id": "", "latency_ms": -1.0, "data": {},
        }

    def _empty_lora_probe(self) -> Dict[str, Any]:
        return {"available": False, "port": "", "baudrate": self.lora_baud, "auto_connected": False, "ack_data": {}}

    @staticmethod
    def _format_unavailable_msg(
        mode: str, target_host: str, http_port: int, local_eth: Dict[str, Any],
    ) -> str:
        if mode in ("wired_only", "wired_custom"):
            if not local_eth.get("nic_ready"):
                return f"本机有线网卡尚未配置为 192.168.123.x 网段，无法连接有线目标 {target_host}"
            return f"无法连接有线目标 {target_host}:{http_port}，请确认网线连接正常且机器人 HTTP 服务 (:8090) 已启动"
        if mode == "wifi_only":
            if not target_host:
                return "请输入目标单机 IP 地址，或切换为「自动单机」模式"
            return (
                f"无法连接无线目标 {target_host}:{http_port}；"
                f"若要通过网线配置未添加的新机器人，请在顶部切换运维目标为「自动单机 (有线 > 串口 > 无线)」"
            )
        if mode == "ops_fleet":
            return f"目标 {target_host or '未知IP'} 有线/LoRa串口/无线均不可达，请检查网线或开机状态"
        if mode == "lora_only":
            return "未探测到在线 LoRa 串口下位机，请检查 USB-CH341 串口连接"
        if not local_eth.get("nic_ready"):
            return "请设本机有线 IP、接 LoRa 串口或绑定机器人 Wi-Fi IP"
        return "未探测到在线下位机，请确认设备已开机且在同网段"

    def _probe_wired_http(
        self,
        ifname: str = DEFAULT_WIFI_IFNAME,
        wired_candidates: Optional[Sequence[str]] = None,
        target_host: str = "",
        allow_fleet_fallback: bool = True,
        fetch_wifi_status: bool = True,
        expected_robot_id: str = "",
        exact_custom: bool = False,
    ) -> Dict[str, Any]:
        eps: List[Tuple[str, int]] = []
        clean_target = (target_host or "").strip()
        exp_rid = (expected_robot_id or "").strip().upper()
        if exact_custom and clean_target:
            if not is_wired_mgmt_ip(clean_target):
                return self._empty_http_probe()
            eps.append((clean_target, self.http_port))
        elif exp_rid or (not allow_fleet_fallback and not clean_target):
            for ip in (wired_candidates or self.wired_candidates):
                eps.append((str(ip or "").strip(), self.http_port))
        elif not allow_fleet_fallback and clean_target:
            if not is_wired_mgmt_ip(clean_target):
                return self._empty_http_probe()
            eps.append((clean_target, self.http_port))
            if clean_target == WIRED_DEFAULT_ROBOT_IP:
                for ip in (wired_candidates or self.wired_candidates):
                    eps.append((str(ip or "").strip(), self.http_port))
        else:
            if clean_target and is_wired_mgmt_ip(clean_target):
                eps.append((clean_target, self.http_port))
            with self._state_lock:
                cached_host = self._cached_wired_host
                cached_port = self._cached_wired_port
            if cached_host:
                eps.append((cached_host, cached_port))
            for ip in (wired_candidates or self.wired_candidates):
                eps.append((str(ip or "").strip(), self.http_port))
        hit = self._probe_http_endpoints(
            eps, ifname=ifname, timeout_s=1.5, fetch_wifi_status=fetch_wifi_status, wifi_status_timeout_s=6.0,
        )
        if hit["available"] and exp_rid:
            hit_rid = str(hit.get("robot_id") or "").strip().upper()
            if not ((hit_rid == exp_rid) or (not hit_rid and hit["host"] == clean_target)):
                res = self._empty_http_probe()
                res["conflict_robot_id"] = hit_rid or "未命名"
                res["conflict_host"] = hit["host"]
                return res
        if hit["available"] and allow_fleet_fallback:
            with self._state_lock:
                self._cached_wired_host = hit["host"]
                self._cached_wired_port = hit["port"]
        return hit

    def _wifi_http_candidates(self, target_host: str = "", allow_fleet_fallback: bool = True) -> List[Tuple[str, int]]:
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

        clean_target = (target_host or "").strip()
        if not allow_fleet_fallback:
            if clean_target and not is_wired_mgmt_ip(clean_target):
                port_hint = None
                try:
                    port_hint = get_fleet_registry().resolve_port_for_ip(clean_target)
                except Exception:
                    pass
                _add(clean_target, port_hint or self.http_port)
            return eps

        if clean_target:
            _add(clean_target, self.http_port)
        with self._state_lock:
            cached_wifi_host = self._cached_wifi_host
            cached_wifi_port = self._cached_wifi_port
        if cached_wifi_host:
            _add(cached_wifi_host, cached_wifi_port)
        try:
            reg = get_fleet_registry()
            if hasattr(reg, "reload"):
                reg.reload()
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
        except Exception as e:
            logger.debug(f"读取编队注册表 Wi-Fi 候选地址失败: {e}")
        try:
            from backend.http_lower_bridge import http_lower_bridge
            for row in (http_lower_bridge.get_fleet().get("robots") or []):
                if isinstance(row, dict):
                    _add(str(row.get("ip", "")), row.get("port"))
            for ip in (getattr(http_lower_bridge, "robot_ip_map", {}) or {}).values():
                _add(str(ip), self.http_port)
            if getattr(http_lower_bridge, "active_robot_ip", ""):
                _add(str(http_lower_bridge.active_robot_ip), self.http_port)
        except Exception as e:
            logger.debug(f"读取 http_lower_bridge Wi-Fi 候选地址失败: {e}")
        return eps

    def _probe_wifi_http(
        self,
        ifname: str = DEFAULT_WIFI_IFNAME,
        target_host: str = "",
        allow_fleet_fallback: bool = True,
        fetch_wifi_status: bool = True,
    ) -> Dict[str, Any]:
        eps = self._wifi_http_candidates(target_host=target_host, allow_fleet_fallback=allow_fleet_fallback)
        if not eps:
            return {
                "available": False, "wifi_ok": False, "wifi_error": "",
                "host": "", "port": self.http_port, "latency_ms": -1.0, "data": {},
            }
        hit = self._probe_http_endpoints(
            eps, ifname=ifname, timeout_s=1.8, fetch_wifi_status=fetch_wifi_status, wifi_status_timeout_s=6.0,
        )
        if hit["available"] and allow_fleet_fallback:
            with self._state_lock:
                self._cached_wifi_host = hit["host"]
                self._cached_wifi_port = hit["port"]
        return hit

    def probe_lora_channel(
        self,
        ifname: str = DEFAULT_WIFI_IFNAME,
        target_id: str = "ALL",
        usb_only: bool = True,
        use_cache: bool = True,
    ) -> Dict[str, Any]:
        """探测物理 CH340 LoRa 串口并通过 CH32 TCP Proxy -> 192.168.123.164:8090 请求 /api/v1/health（0 SSH，无串口 0ms 返回）。"""
        ports = probe_ch340_ports()
        candidates = [p for p in ports if (p.get("is_ch340") or p.get("is_usb_uart"))] if usb_only else ports
        if not candidates:
            return {"available": False, "port": "", "baudrate": self.lora_baud, "auto_connected": False, "ack_data": {}}

        clean_tid = (target_id or "ALL").strip().upper() or "ALL"
        pref_port = (self.lora_port or "").strip().upper()
        ordered: List[str] = []
        for p in candidates:
            dev = str(p.get("port") or "").strip()
            if dev and dev.upper() == pref_port:
                ordered.insert(0, dev)
            elif dev and dev not in ordered:
                ordered.append(dev)

        if use_cache:
            with self._state_lock:
                c = dict(self._lora_cache)
            if c and (time.monotonic() - float(c.get("ts", 0.0))) < 8.0 and c.get("port") in ordered:
                c_rid = str(c.get("robot_id") or "").upper()
                if clean_tid == "ALL" or not c_rid or c_rid == clean_tid:
                    return {
                        "available": True, "port": c["port"], "baudrate": self.lora_baud,
                        "auto_connected": True, "robot_id": c_rid,
                        "ack_data": {"ifname": ifname, "connected": False, "robot_id": c_rid, "ip_address": ""},
                    }

        last_err = ""
        for active_port in ordered:
            ok_h, _, data, err_h = request_lora_http_json(
                "GET",
                "/api/v1/health",
                serial_port=active_port,
                target_ip=WIRED_DEFAULT_ROBOT_IP,
                target_port=self.http_port,
                timeout_s=22.0,
            )
            if not ok_h or not isinstance(data, dict):
                last_err = err_h
                continue
            actual_rid = str(data.get("robot_id") or "").strip().upper()
            with self._state_lock:
                self._lora_cache = {"ts": time.monotonic(), "port": active_port, "robot_id": actual_rid}
            if clean_tid != "ALL" and actual_rid and actual_rid != clean_tid:
                return {
                    "available": False, "port": active_port, "baudrate": self.lora_baud,
                    "auto_connected": False, "conflict_robot_id": actual_rid, "ack_data": {},
                    "message": f"LoRa 目标机实为 {actual_rid}，与选定 {clean_tid} 不符",
                }
            return {
                "available": True, "port": active_port, "baudrate": self.lora_baud,
                "auto_connected": True, "robot_id": actual_rid,
                "ack_data": {"ifname": ifname, "connected": False, "robot_id": actual_rid, "ip_address": ""},
            }
        return {"available": False, "port": ordered[0], "baudrate": self.lora_baud, "auto_connected": False, "ack_data": {}, "message": last_err}

    def _probe_lora_serial(
        self,
        ifname: str = DEFAULT_WIFI_IFNAME,
        target_id: str = "ALL",
        usb_only: bool = True,
    ) -> Dict[str, Any]:
        return self.probe_lora_channel(ifname=ifname, target_id=target_id, usb_only=usb_only)

    def detect_transport(
        self,
        ifname: str = DEFAULT_WIFI_IFNAME,
        wired_candidates: Optional[Sequence[str]] = None,
        target_host: str = "",
        allow_fleet_fallback: bool = True,
        expected_robot_id: str = "",
        transport_mode: str = "",
    ) -> Dict[str, Any]:
        """无感自动探测有线 HTTP、物理串口 LoRa 与无线局域网 HTTP，严格按 有线 > 串口 > Wi-Fi 优先级且防串机。"""
        guard = self._validate_ifname(ifname)
        if guard is not None:
            return guard

        clean_target = (target_host or "").strip()
        exp_rid = (expected_robot_id or "").strip().upper()
        mode = self._resolve_strict_mode(clean_target, allow_fleet_fallback, transport_mode, exp_rid)
        if mode in ("wired_only", "wired_custom"):
            wired = self._probe_wired_http(
                ifname, wired_candidates, clean_target, False, exact_custom=(mode == "wired_custom"),
            )
            lora, wifi_lan = self._empty_lora_probe(), self._empty_http_probe()
        elif mode == "wifi_only":
            wifi_lan = self._probe_wifi_http(ifname, clean_target, False)
            wired, lora = self._empty_http_probe(), self._empty_lora_probe()
        elif mode == "lora_only":
            lora = self._probe_lora_serial(ifname, target_id=exp_rid or "ALL", usb_only=True)
            wired, wifi_lan = self._empty_http_probe(), self._empty_http_probe()
        elif mode == "ops_fleet":
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_wired = pool.submit(self._probe_wired_http, ifname, wired_candidates, clean_target, False, True, exp_rid)
                f_wifi = pool.submit(self._probe_wifi_http, ifname, clean_target, False)
                wired, wifi_lan = f_wired.result(), f_wifi.result()
            lora = self._empty_lora_probe() if (wired["available"] or wifi_lan["available"]) else self._probe_lora_serial(ifname, exp_rid or "ALL", True)
        elif mode == "ops_auto":
            wired = self._probe_wired_http(ifname, wired_candidates, clean_target, False)
            if wired["available"]:
                lora, wifi_lan = self._empty_lora_probe(), self._empty_http_probe()
            else:
                lora = self._probe_lora_serial(ifname, "ALL", True)
                wifi_lan = self._probe_wifi_http(ifname, clean_target, False) if (not lora["available"] and clean_target) else self._empty_http_probe()
        else:
            wired = self._probe_wired_http(ifname, wired_candidates, target_host, allow_fleet_fallback)
            if wired["available"]:
                lora, wifi_lan = self._empty_lora_probe(), self._empty_http_probe()
            else:
                lora = self._probe_lora_serial(ifname, "ALL", True)
                wifi_lan = self._probe_wifi_http(ifname, target_host, allow_fleet_fallback) if not lora["available"] else self._empty_http_probe()

        local_eth = self._local_eth_status()
        avail: List[str] = []
        if wired["available"]:
            avail.append("wired_http")
        if lora["available"]:
            avail.append("lora_serial")
        if wifi_lan["available"]:
            avail.append("wifi_http")

        conflict_id = str(wired.get("conflict_robot_id") or "")
        conflict_ip = str(wired.get("conflict_host") or "")
        wifi_state: Dict[str, Any] = {}
        saved_profiles: Dict[str, Any] = {}
        wired_interfaces: List[Dict[str, Any]] = []
        wifi_ok = True
        wifi_error = ""
        detected_ifname = ""

        if wired["available"]:
            active = "wired_http"
            wdata = wired["data"]
            wifi_state = dict(wdata.get("state") or {})
            saved_profiles = dict(wdata.get("saved_profiles") or {})
            wired_interfaces = list(wdata.get("wired_interfaces") or [])
            wifi_ok = bool(wired.get("wifi_ok", True))
            wifi_error = str(wired.get("wifi_error") or "")
            detected_ifname = str(wdata.get("ifname") or "")
            extra_ch = []
            if lora["available"]:
                extra_ch.append(f"LoRa ({lora['port']})")
            if wifi_lan["available"]:
                extra_ch.append(f"Wi-Fi ({wifi_lan['host']})")
            if not wifi_ok and wifi_error:
                msg = f"已通过有线连接下位机 ({wired['host']})，但无线状态查询异常: {wifi_error}"
            elif extra_ch:
                msg = f"已优先使用有线（另在线: {'、'.join(extra_ch)}）"
            else:
                msg = "已通过有线连接下位机"
        elif mode == "ops_fleet" and wifi_lan["available"]:
            active = "wifi_http"
            wdata = wifi_lan["data"]
            wifi_state = dict(wdata.get("state") or {})
            saved_profiles = dict(wdata.get("saved_profiles") or {})
            wired_interfaces = list(wdata.get("wired_interfaces") or [])
            wifi_ok = bool(wifi_lan.get("wifi_ok", True))
            wifi_error = str(wifi_lan.get("wifi_error") or "")
            detected_ifname = str(wdata.get("ifname") or "")
            if not wifi_ok and wifi_error:
                msg = f"已通过无线连接下位机 ({wifi_lan['host']})，但无线状态查询异常: {wifi_error}"
            elif conflict_id:
                msg = f"有线口为 Robot {conflict_id} ({conflict_ip})，已按目标走无线连接 ({wifi_lan['host']})"
            else:
                msg = "可直接切换 Wi-Fi 热点或修改无线 IP"
        elif lora["available"]:
            active = "lora_serial"
            ok_st, _, st_data, err_st = request_lora_http_json(
                "GET", f"/api/v1/wifi/status?ifname={quote(ifname or 'wlan0')}",
                serial_port=lora["port"], target_ip=WIRED_DEFAULT_ROBOT_IP, target_port=self.http_port, timeout_s=30.0,
            )
            if ok_st and isinstance(st_data, dict):
                detected_ifname = str(st_data.get("ifname") or "")
                wifi_state = dict(st_data.get("state") or {})
                saved_profiles = dict(st_data.get("saved_profiles") or {})
                wired_interfaces = list(st_data.get("wired_interfaces") or [])
                wifi_ok = bool(st_data.get("ok", True))
                wifi_error = "" if wifi_ok else str(st_data.get("message") or "")
            else:
                wifi_ok, wifi_error = False, err_st
            msg = f"已通过 CH32 LoRa HTTP (:8090) 连接下位机 ({lora['port']})"
        elif wifi_lan["available"]:
            active = "wifi_http"
            wdata = wifi_lan["data"]
            wifi_state = dict(wdata.get("state") or {})
            saved_profiles = dict(wdata.get("saved_profiles") or {})
            wired_interfaces = list(wdata.get("wired_interfaces") or [])
            wifi_ok = bool(wifi_lan.get("wifi_ok", True))
            wifi_error = str(wifi_lan.get("wifi_error") or "")
            detected_ifname = str(wdata.get("ifname") or "")
            if not wifi_ok and wifi_error:
                msg = f"已通过无线连接下位机 ({wifi_lan['host']})，但无线状态查询异常: {wifi_error}"
            elif conflict_id:
                msg = f"有线口为 Robot {conflict_id} ({conflict_ip})，已按目标走无线连接 ({wifi_lan['host']})"
            else:
                msg = "可直接切换 Wi-Fi 热点或修改无线 IP"
        else:
            active = "none"
            wifi_ok = False
            msg = self._format_unavailable_msg(mode, clean_target, self.http_port, local_eth)
            if conflict_id:
                msg = f"{msg}（有线口检测到 Robot {conflict_id} @ {conflict_ip}）"

        res = {
            "ok": active != "none",
            "active_transport": active,
            "available_transports": avail,
            "wifi_ok": wifi_ok,
            "wifi_error": wifi_error,
            "ifname": detected_ifname or ifname,
            "wired": {k: v for k, v in wired.items() if k != "data"},
            "wifi_http": {k: v for k, v in wifi_lan.items() if k != "data"},
            "lora": {k: v for k, v in lora.items() if k != "ack_data"},
            "wired_conflict_id": conflict_id,
            "wired_conflict_ip": conflict_ip,
            "wifi_state": wifi_state,
            "saved_profiles": saved_profiles,
            "wired_interfaces": wired_interfaces,
            "local_eth_status": local_eth,
            "message": msg,
        }
        with self._state_lock:
            self._last_transport_info = dict(res)
        return res

    def get_last_transport_info(self) -> Dict[str, Any]:
        """线程安全地获取最近一次三通道探测结果快照。"""
        with self._state_lock:
            return dict(self._last_transport_info)

    def _pick_active_transport(
        self,
        ifname: str,
        target_host: str = "",
        allow_fleet_fallback: bool = True,
        fetch_wifi_status: bool = True,
        expected_robot_id: str = "",
        transport_mode: str = "",
    ) -> Dict[str, Any]:
        """选择可用通道；严格按 有线(校对实机ID) > 物理USB串口(按ID) > 无线 选择，绝不串机。"""
        clean_target = (target_host or "").strip()
        exp_rid = (expected_robot_id or "").strip().upper()
        mode = self._resolve_strict_mode(clean_target, allow_fleet_fallback, transport_mode, exp_rid)
        if mode in ("wired_only", "wired_custom"):
            wired = self._probe_wired_http(
                ifname, target_host=clean_target, allow_fleet_fallback=False,
                fetch_wifi_status=fetch_wifi_status, exact_custom=(mode == "wired_custom"),
            )
            if wired["available"]:
                return {"mode": "wired_http", **wired}
            return {"mode": "none", "target_mode": mode, "target_host": clean_target, "local_eth_status": self._local_eth_status()}
        if mode == "wifi_only":
            wifi_lan = self._probe_wifi_http(ifname, target_host=clean_target, allow_fleet_fallback=False, fetch_wifi_status=fetch_wifi_status)
            if wifi_lan["available"]:
                return {"mode": "wifi_http", **wifi_lan}
            return {"mode": "none", "target_mode": mode, "target_host": clean_target, "local_eth_status": self._local_eth_status()}
        if mode == "lora_only":
            lora = self._probe_lora_serial(ifname, target_id=exp_rid or "ALL", usb_only=True)
            if lora["available"]:
                return {"mode": "lora_serial", **lora}
            return {"mode": "none", "target_mode": mode, "target_host": clean_target, "local_eth_status": self._local_eth_status()}
        if mode == "ops_fleet":
            wired = self._probe_wired_http(
                ifname, target_host=clean_target, allow_fleet_fallback=False,
                fetch_wifi_status=fetch_wifi_status, expected_robot_id=exp_rid,
            )
            if wired["available"]:
                return {"mode": "wired_http", **wired}
            if clean_target:
                wifi_lan = self._probe_wifi_http(ifname, target_host=clean_target, allow_fleet_fallback=False, fetch_wifi_status=fetch_wifi_status)
                if wifi_lan["available"]:
                    return {"mode": "wifi_http", **wifi_lan}
            lora = self._probe_lora_serial(ifname, target_id=exp_rid or "ALL", usb_only=True)
            if lora["available"]:
                return {"mode": "lora_serial", **lora}
            return {"mode": "none", "target_mode": mode, "target_host": clean_target, "local_eth_status": self._local_eth_status()}
        if mode == "ops_auto":
            wired = self._probe_wired_http(
                ifname, target_host=clean_target, allow_fleet_fallback=False,
                fetch_wifi_status=fetch_wifi_status,
            )
            if wired["available"]:
                return {"mode": "wired_http", **wired}
            lora = self._probe_lora_serial(ifname, target_id="ALL", usb_only=True)
            if lora["available"]:
                return {"mode": "lora_serial", **lora}
            if clean_target:
                wifi_lan = self._probe_wifi_http(ifname, target_host=clean_target, allow_fleet_fallback=False, fetch_wifi_status=fetch_wifi_status)
                if wifi_lan["available"]:
                    return {"mode": "wifi_http", **wifi_lan}
            return {"mode": "none", "target_mode": mode, "target_host": clean_target, "local_eth_status": self._local_eth_status()}
        wired = self._probe_wired_http(
            ifname, target_host=target_host, allow_fleet_fallback=allow_fleet_fallback, fetch_wifi_status=fetch_wifi_status,
        )
        if wired["available"]:
            return {"mode": "wired_http", **wired}
        lora = self._probe_lora_serial(ifname, target_id="ALL", usb_only=True)
        if lora["available"]:
            return {"mode": "lora_serial", **lora}
        wifi_lan = self._probe_wifi_http(
            ifname, target_host=target_host, allow_fleet_fallback=allow_fleet_fallback, fetch_wifi_status=fetch_wifi_status,
        )
        if wifi_lan["available"]:
            return {"mode": "wifi_http", **wifi_lan}
        return {"mode": "none", "target_mode": mode, "target_host": clean_target, "local_eth_status": self._local_eth_status()}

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

    def probe_network(
        self,
        ifname: str = DEFAULT_WIFI_IFNAME,
        target_host: str = "",
        allow_fleet_fallback: bool = True,
        expected_robot_id: str = "",
        transport_mode: str = "",
    ) -> Dict[str, Any]:
        guard = self._validate_ifname(ifname)
        if guard is not None:
            return guard
        pick = self._pick_active_transport(
            ifname, target_host=target_host, allow_fleet_fallback=allow_fleet_fallback,
            fetch_wifi_status=True, expected_robot_id=expected_robot_id, transport_mode=transport_mode,
        )
        if pick["mode"] in ("wired_http", "wifi_http"):
            d = pick["data"]
            ch_label = "有线通道" if pick["mode"] == "wired_http" else "无线局域网通道"
            ok_val = bool(pick.get("wifi_ok", d.get("ok")))
            return {
                "ok": ok_val, **self._http_host_meta(pick), "ifname": str(d.get("ifname") or ifname),
                "state": d.get("state") or {},
                "saved_profiles": d.get("saved_profiles") or {},
                "wired_interfaces": d.get("wired_interfaces") or [],
                "message": d.get("message") or pick.get("wifi_error") or (
                    f"{ch_label}探测成功 ({pick['host']})" if ok_val else f"{ch_label}无线状态查询失败 ({pick['host']})"
                ),
            }
        if pick["mode"] == "lora_serial":
            ok_s, _, ad, err_s = request_lora_http_json(
                "GET",
                f"/api/v1/wifi/status?ifname={quote(ifname or 'wlan0')}",
                serial_port=pick["port"],
                target_ip=WIRED_DEFAULT_ROBOT_IP,
                target_port=self.http_port,
                timeout_s=30.0,
            )
            if ok_s and isinstance(ad, dict):
                return {
                    "ok": bool(ad.get("ok")), "transport": "lora_serial",
                    "lora_port": pick["port"], "ifname": str(ad.get("ifname") or ifname),
                    "state": ad.get("state") or {}, "saved_profiles": ad.get("saved_profiles") or {},
                    "wired_interfaces": ad.get("wired_interfaces") or [],
                    "message": ad.get("message", "CH32 LoRa HTTP (:8090) 探测完成"),
                }
            return {"ok": False, "transport": "lora_serial", "message": err_s or "CH32 LoRa HTTP 状态查询超时"}
        return {"ok": False, "transport": "none", "message": self._no_channel_msg(pick)}

    def scan_wifi(
        self,
        ifname: str = DEFAULT_WIFI_IFNAME,
        rescan: str = "yes",
        target_host: str = "",
        allow_fleet_fallback: bool = True,
        expected_robot_id: str = "",
        transport_mode: str = "",
    ) -> Dict[str, Any]:
        guard = self._validate_ifname(ifname)
        if guard is not None:
            return guard
        pick = self._pick_active_transport(
            ifname, target_host=target_host, allow_fleet_fallback=allow_fleet_fallback,
            fetch_wifi_status=False, expected_robot_id=expected_robot_id, transport_mode=transport_mode,
        )
        if pick["mode"] in ("wired_http", "wifi_http"):
            meta = self._http_host_meta(pick)
            ch_label = "有线通道" if pick["mode"] == "wired_http" else "无线局域网通道"
            client = self._get_http(timeout_s=32.0)
            resp = client.wifi_scan(pick["host"], ifname=ifname, rescan=rescan, port=pick["port"])
            d = resp.data if isinstance(resp.data, dict) else {}
            use_ifname = str(d.get("ifname") or ifname)
            if not resp.ok:
                return {"ok": False, **meta, "ifname": use_ifname, "networks": [], "ap_count": 0, "message": d.get("message") or resp.message}
            nets = d.get("networks") if isinstance(d.get("networks"), list) else []
            return {
                "ok": bool(d.get("ok")), **meta,
                "ifname": use_ifname, "networks": nets, "ap_count": int(d.get("ap_count", len(nets))),
                "message": d.get("message") or f"通过{ch_label}扫描到 {len(nets)} 个 Wi-Fi 网络",
            }
        if pick["mode"] == "lora_serial":
            scan_mode = rescan if rescan in ("auto", "no", "yes") else "auto"
            ok_sc, _, ad, err_sc = request_lora_http_json(
                "GET",
                f"/api/v1/wifi/scan?ifname={quote(ifname or 'wlan0')}&rescan={scan_mode}&limit=12&compact=1",
                serial_port=pick["port"],
                target_ip=WIRED_DEFAULT_ROBOT_IP,
                target_port=self.http_port,
                timeout_s=75.0,
            )
            if ok_sc and isinstance(ad, dict):
                nets = ad.get("networks") if isinstance(ad.get("networks"), list) else parse_scan_output(ad.get("raw_scan", ""), ifname=ifname).get("networks", [])
                return {
                    "ok": bool(ad.get("ok")), "transport": "lora_serial", "lora_port": pick["port"],
                    "ifname": str(ad.get("ifname") or ifname), "networks": nets, "ap_count": int(ad.get("ap_count", len(nets))),
                    "message": ad.get("message") or f"通过 CH32 LoRa HTTP 扫描到 {len(nets)} 个 Wi-Fi 网络",
                }
            return {"ok": False, "transport": "lora_serial", "networks": [], "ap_count": 0, "message": err_sc or "CH32 LoRa Wi-Fi 扫描超时"}
        return {"ok": False, "transport": "none", "networks": [], "ap_count": 0, "message": self._no_channel_msg(pick)}

    def _handoff_over_wifi_disconnect(
        self,
        pick: Dict[str, Any],
        ifname: str,
        target_ssid: str = "",
        manual_target_ip: str = "",
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Handle expected connection drop when mutating Wi-Fi/IPv4 via the active wifi_http link."""
        with self._state_lock:
            self._cached_wifi_host = ""
        meta = self._http_host_meta(pick)
        probe_client = self._get_http(timeout_s=2.0)
        port = int(pick["port"] or self.http_port)

        if manual_target_ip and is_usable_wifi_lan_ip(manual_target_ip) and not is_wired_mgmt_ip(manual_target_ip):
            for _ in range(5):
                time.sleep(2.0)
                st_resp = probe_client.wifi_status(manual_target_ip, ifname=ifname, port=port)
                sd = st_resp.data if isinstance(st_resp.data, dict) else {}
                if st_resp.ok and sd.get("ok"):
                    live_state = dict(sd.get("state") or {})
                    with self._state_lock:
                        self._cached_wifi_host, self._cached_wifi_port = manual_target_ip, port
                    return {
                        "ok": True, **meta, "http_host": manual_target_ip, "wifi_host": manual_target_ip,
                        "ifname": ifname, "state": live_state, **(extra or {}),
                        "message": f"无线连接已切换并验证新地址 ({manual_target_ip})",
                    }

        time.sleep(1.5)
        old_resp = probe_client.wifi_status(pick["host"], ifname=ifname, port=port)
        od = old_resp.data if isinstance(old_resp.data, dict) else {}
        if old_resp.ok and od.get("ok"):
            live_state = dict(od.get("state") or {})
            live_ssid = str(live_state.get("ssid") or live_state.get("connection") or "").strip()
            with self._state_lock:
                self._cached_wifi_host, self._cached_wifi_port = pick["host"], port
            if target_ssid and live_ssid and live_ssid != target_ssid:
                return {
                    "ok": False, **meta, "ifname": ifname, "state": live_state, **(extra or {}),
                    "message": f"Wi-Fi 切换未生效，当前仍停留在 '{live_ssid}'，请检查目标密码或信号",
                }
            return {
                "ok": True, **meta, "ifname": ifname, "state": live_state, **(extra or {}),
                "message": f"无线配置已生效 ({live_state.get('ip_address') or pick['host']})",
            }

        return {
            "ok": True, **meta, "ifname": ifname, "switching_over_wifi": True,
            "state": {"ip_address": manual_target_ip} if manual_target_ip else {}, **(extra or {}),
            "message": "已通过当前 Wi-Fi 下发切换指令，机器人正在切换热点/无线 IP（旧连接已断开）；请将电脑切换至目标 Wi-Fi 后点击「重新检测」",
        }

    def connect_wifi(
        self,
        ssid: str,
        password: str = "",
        ifname: str = DEFAULT_WIFI_IFNAME,
        ipv4: Optional[Dict[str, Any]] = None,
        target_host: str = "",
        allow_fleet_fallback: bool = True,
        expected_robot_id: str = "",
        transport_mode: str = "",
    ) -> Dict[str, Any]:
        guard = self._validate_ifname(ifname)
        if guard is not None:
            return guard
        clean_ssid = (ssid or "").strip()
        if not clean_ssid or any(c in clean_ssid for c in "\r\n\x00"):
            return {"ok": False, "message": "SSID 不能为空且不能包含换行符"}
        if password and any(c in password for c in "\r\n\x00"):
            return {"ok": False, "message": "Wi-Fi 密码不能包含换行符"}
        manual_target_ip = ""
        norm_ipv4 = dict(ipv4) if isinstance(ipv4, dict) else ipv4
        if isinstance(norm_ipv4, dict) and str(norm_ipv4.get("method", "")).lower() == "manual":
            try:
                raw_addr = str(norm_ipv4.get("address", "")).strip()
                dns_toks = [p.strip() for p in str(norm_ipv4.get("dns", "")).replace(";", ",").split(",") if p.strip()]
                parsed_cfg = parse_static_ipv4(raw_addr, netmask="" if "/" in raw_addr else str(norm_ipv4.get("netmask", "")), gateway=str(norm_ipv4.get("gateway", "")), dns=dns_toks)
                iface_v4 = ipaddress.IPv4Interface(parsed_cfg.address)
                manual_target_ip = str(iface_v4.ip)
                norm_ipv4["address"] = str(iface_v4.ip)
                norm_ipv4["netmask"] = str(iface_v4.netmask)
            except ValueError as exc:
                return {"ok": False, "message": str(exc)}

        pick = self._pick_active_transport(
            ifname, target_host=target_host, allow_fleet_fallback=allow_fleet_fallback,
            fetch_wifi_status=False, expected_robot_id=expected_robot_id, transport_mode=transport_mode,
        )
        if pick["mode"] in ("wired_http", "wifi_http"):
            client = self._get_http(timeout_s=15.0 if pick["mode"] == "wifi_http" else 70.0)
            resp = client.wifi_connect(pick["host"], clean_ssid, password=password, ifname=ifname, ipv4=norm_ipv4, port=pick["port"])
            if pick["mode"] == "wifi_http" and resp.status_code == 0:
                return self._handoff_over_wifi_disconnect(
                    pick, ifname, target_ssid=clean_ssid, manual_target_ip=manual_target_ip, extra={"ssid": clean_ssid},
                )
            d = resp.data if isinstance(resp.data, dict) else {}
            state = dict(d.get("state") or {})
            ok = resp.ok and bool(d.get("ok"))
            if allow_fleet_fallback and pick["mode"] == "wifi_http" and ok and state.get("ip_address"):
                new_ip = str(state["ip_address"]).strip()
                if is_usable_wifi_lan_ip(new_ip) and not is_wired_mgmt_ip(new_ip):
                    with self._state_lock:
                        self._cached_wifi_host = new_ip
            return {
                "ok": ok, **self._http_host_meta(pick),
                "ssid": clean_ssid, "ifname": ifname,
                "state": state, "message": d.get("message") or resp.message,
            }
        if pick["mode"] == "lora_serial":
            body: Dict[str, Any] = {"ssid": clean_ssid, "password": password, "ifname": ifname}
            if norm_ipv4:
                body["ipv4"] = norm_ipv4
            ok_c, _, ad, err_c = request_lora_http_json(
                "POST",
                "/api/v1/wifi/connect",
                payload=body,
                serial_port=pick["port"],
                target_ip=WIRED_DEFAULT_ROBOT_IP,
                target_port=self.http_port,
                timeout_s=90.0,
            )
            if isinstance(ad, dict) and ad:
                state = dict(ad.get("state") or {})
                if ad.get("ip_address") and not state.get("ip_address"):
                    state["ip_address"] = ad["ip_address"]
                return {
                    "ok": ok_c and bool(ad.get("ok", False)), "transport": "lora_serial", "lora_port": pick["port"],
                    "ssid": clean_ssid, "ifname": ifname, "state": state,
                    "error_code": ad.get("error_code", ""),
                    "message": ad.get("message") or err_c or "CH32 LoRa 配网请求已完成",
                }
            return {"ok": False, "transport": "lora_serial", "message": err_c or "CH32 LoRa 连接 Wi-Fi 超时"}
        return {"ok": False, "transport": "none", "message": self._no_channel_msg(pick)}

    def configure_ipv4(
        self,
        ifname: str = DEFAULT_WIFI_IFNAME,
        method: str = "manual",
        address: str = "",
        netmask: str = "",
        gateway: str = "",
        dns: str = "",
        target_host: str = "",
        allow_fleet_fallback: bool = True,
        expected_robot_id: str = "",
        transport_mode: str = "",
    ) -> Dict[str, Any]:
        guard = self._validate_ifname(ifname)
        if guard is not None:
            return guard
        m = (method or "manual").strip().lower()
        if m not in ("manual", "auto"):
            return {"ok": False, "message": "ipv4 method 仅支持 manual 或 auto (DHCP)"}
        try:
            if m == "manual":
                raw_addr = (address or "").strip()
                dns_tokens: List[str] = [p.strip() for p in (dns or "").replace(";", ",").split(",") if p.strip()]
                cfg = parse_static_ipv4(raw_addr, netmask="" if "/" in raw_addr else netmask, gateway=gateway, dns=dns_tokens)
                iface_v4 = ipaddress.IPv4Interface(cfg.address)
                canon_ip, canon_mask = str(iface_v4.ip), str(iface_v4.netmask)
            else:
                cfg = IPv4Config("auto")
                canon_ip, canon_mask = "", netmask or "255.255.255.0"
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}

        pick = self._pick_active_transport(
            ifname, target_host=target_host, allow_fleet_fallback=allow_fleet_fallback,
            fetch_wifi_status=False, expected_robot_id=expected_robot_id, transport_mode=transport_mode,
        )
        if pick["mode"] in ("wired_http", "wifi_http"):
            client = self._get_http(timeout_s=15.0 if pick["mode"] == "wifi_http" else 35.0)
            target_ip_only = canon_ip if cfg.method == "manual" else ""
            resp = client.wifi_set_ipv4(
                pick["host"], method=cfg.method,
                address=canon_ip,
                netmask=canon_mask, gateway=gateway, dns=dns, ifname=ifname, port=pick["port"],
            )
            if pick["mode"] == "wifi_http" and resp.status_code == 0:
                return self._handoff_over_wifi_disconnect(
                    pick, ifname, manual_target_ip=target_ip_only,
                    extra={"method": cfg.method, "configured_address": cfg.address},
                )
            d = resp.data if isinstance(resp.data, dict) else {}
            ok = resp.ok and bool(d.get("ok"))
            state = dict(d.get("state") or {})
            if allow_fleet_fallback and pick["mode"] == "wifi_http" and ok and state.get("ip_address"):
                new_ip = str(state["ip_address"]).strip()
                if is_usable_wifi_lan_ip(new_ip) and not is_wired_mgmt_ip(new_ip):
                    with self._state_lock:
                        self._cached_wifi_host = new_ip
            return {
                "ok": ok, **self._http_host_meta(pick),
                "ifname": ifname, "method": cfg.method,
                "configured_address": cfg.address, "state": state,
                "message": d.get("message") or resp.message,
            }
        if pick["mode"] == "lora_serial":
            addr_send = cfg.address if cfg.method == "manual" else ""
            ok_ip, _, ad, err_ip = request_lora_http_json(
                "POST",
                "/api/v1/wifi/ipv4",
                payload={
                    "ifname": ifname,
                    "method": cfg.method,
                    "address": canon_ip,
                    "netmask": canon_mask,
                    "gateway": gateway,
                    "dns": dns,
                },
                serial_port=pick["port"],
                target_ip=WIRED_DEFAULT_ROBOT_IP,
                target_port=self.http_port,
                timeout_s=50.0,
            )
            if isinstance(ad, dict) and ad:
                state = dict(ad.get("state") or {})
                if ad.get("ip_address") and not state.get("ip_address"):
                    state["ip_address"] = ad["ip_address"]
                return {
                    "ok": ok_ip and bool(ad.get("ok", False)), "transport": "lora_serial",
                    "lora_port": pick["port"], "ifname": ifname, "method": cfg.method,
                    "configured_address": addr_send, "state": state,
                    "error_code": ad.get("error_code", ""),
                    "message": ad.get("message") or err_ip or "",
                }
            return {"ok": False, "transport": "lora_serial", "message": err_ip or "CH32 LoRa 配置 IPv4 超时"}
        return {"ok": False, "transport": "none", "message": self._no_channel_msg(pick)}

    def _no_channel_msg(self, pick: Dict[str, Any]) -> str:
        return self._format_unavailable_msg(
            str(pick.get("target_mode") or "auto"),
            str(pick.get("target_host") or ""),
            self.http_port,
            pick.get("local_eth_status") or {},
        )


g1_wifi_service = G1WifiService()
