# @file: backend/network_manager.py
# @brief: 局域网主机发现、自动回连守护与网段扫描管理
# @exports: NetworkManager, network_manager

import json
import sys
import socket
import subprocess
import threading
import concurrent.futures
import time
import logging
from typing import List, Dict, Any, Optional, Tuple

from src.network.local_lan import list_local_interfaces
from src.network.network_constants import (
    WIRED_DEFAULT_ROBOT_IP,
    WIRED_MGMT_PREFIX,
    WIRED_PC_GATEWAY,
    WIRED_PC_NETMASK,
    WIRED_PC_STATIC_IP,
    WIRED_ROBOT_CANDIDATES,
    WIRED_SCAN_PRIORITY_IPS,
)

logger = logging.getLogger("NetworkManager")


class NetworkManager:
    """局域网扫描与 Windows 本机网卡直连配置、断网自动检测自愈连接管理"""

    def __init__(self):
        self._state_lock = threading.RLock()
        self.scanning = False
        self.scan_progress = 0
        self.scan_results: List[Dict[str, Any]] = []

        # 断网自动检测控制（纯 HTTP 模式：不再启动后台 SSH 22 端口探测线程）
        self.auto_connect_enabled = False
        self.auto_detecting = False
        self.last_auto_check_time = 0.0
        self._last_attempt_time = 0.0
        self.last_auto_status_msg = "纯 HTTP 模式（已禁用 SSH 探测）"
        self._daemon_thread: Optional[threading.Thread] = None
        self._stop_daemon_event = threading.Event()
        self._manual_disconnect_pause_until = 0.0
        self._warned_missing_creds_ip = ""

    def get_local_interfaces(self) -> List[Dict[str, Any]]:
        """获取 Windows 本地网卡列表与当前 IP"""
        return list_local_interfaces()

    @staticmethod
    def _decode_win_output(raw: bytes) -> str:
        """安全解码 Windows 命令行字节输出（兼容 UTF-8 与 GBK，绝不抛出 UnicodeDecodeError）。"""
        if not raw:
            return ""
        for enc in ("utf-8", "gbk"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                pass
        return raw.decode("utf-8", errors="replace")

    @classmethod
    def _run_win_cmd(cls, argv: List[str], timeout_s: float = 10.0) -> Tuple[int, str, str]:
        """以二进制管道执行 Windows 命令并安全解码，避免 subprocess._readerthread gbk 崩溃。"""
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(argv, capture_output=True, timeout=timeout_s, check=False, creationflags=creationflags)
        return res.returncode, cls._decode_win_output(res.stdout or b""), cls._decode_win_output(res.stderr or b"")

    def configure_nic_static(
        self,
        nic_name: str,
        ip: str = WIRED_PC_STATIC_IP,
        netmask: str = WIRED_PC_NETMASK,
        gateway: str = WIRED_PC_GATEWAY,
    ) -> Dict[str, Any]:
        """
        Windows: 调用 netsh 命令将指定网卡设为同网段静态 IP
        """
        if sys.platform != "win32":
            return {"success": False, "msg": "网卡配置功能仅支持 Windows 系统"}

        try:
            argv = ["netsh", "interface", "ip", "set", "address", f"name={nic_name}", "static", ip, netmask, gateway]
            cmd = subprocess.list2cmdline(argv)
            logger.info(f"正在配置网卡静态IP: {cmd}")
            rc, out, err = self._run_win_cmd(argv, timeout_s=10.0)
            if rc == 0:
                return {
                    "success": True,
                    "msg": f"网卡 [{nic_name}] 已成功配置为静态 IP: {ip} (子网掩码: {netmask})",
                    "cmd": cmd
                }
            else:
                return {
                    "success": False,
                    "msg": f"配置网卡需要管理员权限或网卡名称不正确: {(err or out).strip()}",
                    "cmd": cmd
                }
        except Exception as e:
            return {"success": False, "msg": f"配置失败: {str(e)}"}

    def configure_nic_dhcp(self, nic_name: str) -> Dict[str, Any]:
        """
        Windows: 调用 netsh 命令恢复为 DHCP 自动获取
        """
        if sys.platform != "win32":
            return {"success": False, "msg": "网卡配置功能仅支持 Windows 系统"}

        try:
            argv1 = ["netsh", "interface", "ip", "set", "address", f"name={nic_name}", "dhcp"]
            argv2 = ["netsh", "interface", "ip", "set", "dns", f"name={nic_name}", "dhcp"]
            logger.info(f"正在恢复网卡为DHCP: {subprocess.list2cmdline(argv1)}")
            rc1, out1, err1 = self._run_win_cmd(argv1, timeout_s=10.0)
            self._run_win_cmd(argv2, timeout_s=10.0)
            if rc1 != 0:
                return {"success": False, "msg": f"恢复 DHCP 失败（可能需要管理员权限）: {(err1 or out1).strip()}"}
            return {
                "success": True,
                "msg": f"网卡 [{nic_name}] 已恢复为自动获取 IP (DHCP)"
            }
        except Exception as e:
            return {"success": False, "msg": f"恢复 DHCP 失败: {str(e)}"}

    def auto_heal_nic(self, target_ip: str = WIRED_PC_STATIC_IP) -> Dict[str, Any]:
        """
        自愈网卡配置：
        检查本机是否有网卡已配置在 192.168.123.x 网段；
        若无，自动寻找已连通物理网卡（如以太网直连），将其配置为 192.168.123.200。
        """
        nics = self.get_local_interfaces()
        # 1. 已处于 192.168.123.x 的网卡
        for nic in nics:
            if nic.get("is_robot_subnet") and nic.get("is_up"):
                return {
                    "healed": False,
                    "already_ready": True,
                    "nic_name": nic["name"],
                    "ip": nic["ip"],
                    "msg": f"网卡 [{nic['name']}] 处于 192.168.123.x 网段 ({nic['ip']})，无需调整"
                }

        # 2. 寻找物理以太网卡 / 活跃网卡
        candidate = None
        for nic in nics:
            name_lower = nic["name"].lower()
            # 排除虚拟和回环
            if nic.get("is_loopback") or "vethernet" in name_lower or "wsl" in name_lower or "tun" in name_lower:
                continue
            if ("以太网" in nic["name"] or "ethernet" in name_lower) and nic.get("is_up"):
                candidate = nic
                break

        # 如果没有已连通以太网，找任意非虚拟非无线网卡
        if not candidate:
            for nic in nics:
                name_lower = nic["name"].lower()
                if nic.get("is_loopback") or "vethernet" in name_lower or "wsl" in name_lower or "tun" in name_lower or "wlan" in name_lower or "wi-fi" in name_lower:
                    continue
                if "以太网" in nic["name"] or "ethernet" in name_lower:
                    candidate = nic
                    break

        if candidate:
            nic_name = candidate["name"]
            res = self.configure_nic_static(nic_name, ip=target_ip)
            return {
                "healed": res.get("success", False),
                "already_ready": False,
                "nic_name": nic_name,
                "ip": target_ip,
                "msg": res.get("msg", "")
            }

        return {
            "healed": False,
            "already_ready": False,
            "nic_name": "",
            "ip": "",
            "msg": "未发现可配置的物理以太网卡"
        }

    @staticmethod
    def probe_ssh_banner(ip: str, port: int = 22, timeout_s: float = 1.2) -> bool:
        """真实探测目标 IP:22 是否返回有效 SSH- 协议横幅。"""
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout_s)
            if sock.connect_ex((ip, int(port))) != 0:
                return False
            banner = sock.recv(64)
            return banner.startswith(b"SSH-")
        except Exception:
            return False
        finally:
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass

    @staticmethod
    def probe_robot_http(ip: str, port: int = 8090, timeout_s: float = 0.6) -> Optional[Dict[str, Any]]:
        """真实探测目标 IP:port 的 /api/v1/health，仅当返回有效下位机 JSON 时才判定在线（拦截 TUN/代理假阳性）。"""
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout_s)
            if sock.connect_ex((ip, int(port))) != 0:
                return None
            req = f"GET /api/v1/health HTTP/1.1\r\nHost: {ip}:{int(port)}\r\nConnection: close\r\n\r\n"
            sock.sendall(req.encode("ascii"))
            raw = bytearray()
            content_len: Optional[int] = None
            header_end = -1
            while len(raw) < 8192:
                chunk = sock.recv(2048)
                if not chunk:
                    break
                raw.extend(chunk)
                if header_end < 0:
                    header_end = raw.find(b"\r\n\r\n")
                    if header_end >= 0:
                        hdr_txt = raw[:header_end].decode("latin-1", errors="ignore")
                        first_line = hdr_txt.splitlines()[0] if hdr_txt else ""
                        if " 200 " not in first_line:
                            return None
                        for ln in hdr_txt.splitlines()[1:]:
                            if ln.lower().startswith("content-length:"):
                                try:
                                    content_len = int(ln.split(":", 1)[1].strip())
                                except ValueError:
                                    content_len = None
                if header_end >= 0 and content_len is not None and len(raw) - (header_end + 4) >= content_len:
                    break
            if header_end < 0:
                return None
            body = bytes(raw[header_end + 4 :])
            if content_len is not None:
                body = body[:content_len]
            data = json.loads(body.decode("utf-8"))
            if isinstance(data, dict) and data.get("ok") is True and ("robot_id" in data or "robot_uuid" in data):
                return data
            return None
        except Exception:
            return None
        finally:
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass

    @staticmethod
    def _classify_scan_node(has_http: bool, has_ssh: bool, robot_id: str = "") -> Tuple[str, str]:
        """Classify scanned endpoint honestly: only HTTP-verified nodes are labeled as robots."""
        rid = str(robot_id or "").strip()
        if has_http and has_ssh:
            dtype = "已部署机器人"
        elif has_http:
            dtype = "机器人节点"
        else:
            dtype = "SSH 主机"
        return dtype, (f"Robot {rid}" if rid else "")

    def _check_ip_port(self, ip: str, port: int = 8090, timeout: float = 0.35, check_ssh: bool = False) -> Optional[Dict[str, Any]]:
        """探测单个 IP 的下位机 HTTP(:8090) 真实健康接口及可选 SSH(:22) 横幅连通性。"""
        health = self.probe_robot_http(ip, port, timeout_s=max(timeout, 0.55))
        has_http = health is not None
        has_ssh = self.probe_ssh_banner(ip, 22, timeout_s=max(timeout, 0.7)) if check_ssh else False

        if has_http or has_ssh:
            is_robot_default = ip in WIRED_ROBOT_CANDIDATES
            rid = str((health or {}).get("robot_id") or "").strip()
            dtype, hint = self._classify_scan_node(has_http, has_ssh, rid)
            return {
                "ip": ip,
                "port": port if has_http else 22,
                "has_http": has_http,
                "has_ssh": has_ssh,
                "robot_id": rid,
                "status": "online",
                "banner": "SSH" if has_ssh else "",
                "is_robot_default": is_robot_default,
                "device_type": dtype,
                "default_hint": hint,
            }
        return None

    def auto_detect_and_connect(
        self,
        force_configure_nic: bool = False,
        timeout: float = 2.0,
        update_global_active: bool = True,
        preferred_host: str = "",
    ) -> Dict[str, Any]:
        """
        纯 HTTP 自动探测与直连自愈：
        1. 当 update_global_active=True 时优先通过 http_lower_bridge 探测编队内在线机器人；
        2. 隔离模式下（update_global_active=False）仅探测 preferred_host 与有线直连候选 IP，不漫游主页编队、不改写全局 active_robot_ip。
        """
        from backend.http_lower_bridge import http_lower_bridge

        now = time.time()
        with self._state_lock:
            if now - self._last_attempt_time < 2.0:
                return {
                    "success": False,
                    "connected": False,
                    "msg": f"正在等待探测冷却 ({int(2.0 - (now - self._last_attempt_time))}s)...",
                }
            self._last_attempt_time = now
            self.auto_detecting = True
            self.last_auto_check_time = now
            self.last_auto_status_msg = "正在通过 HTTP 探测机器人..."

        try:
            if update_global_active:
                online_ip, online_port, health = http_lower_bridge.find_online_http_endpoint(preferred_ip=preferred_host)
                if health.get("online"):
                    with self._state_lock:
                        self.last_auto_status_msg = f"HTTP 已连接 ({online_ip}:{online_port})"
                    return {
                        "success": True,
                        "connected": True,
                        "transport": "WIFI_HTTP",
                        "target_ip": online_ip,
                        "port": online_port,
                        "msg": f"HTTP 探测成功！已连接机器人 [{online_ip}:{online_port}]",
                    }

            if force_configure_nic:
                heal_res = self.auto_heal_nic()
                if heal_res.get("healed"):
                    time.sleep(0.8)

            candidates: List[str] = []
            for cand in (preferred_host, WIRED_DEFAULT_ROBOT_IP, *WIRED_SCAN_PRIORITY_IPS):
                clean = str(cand or "").strip()
                if clean and clean not in candidates:
                    candidates.append(clean)

            http_port = http_lower_bridge.default_port
            for ip in candidates:
                h = http_lower_bridge.check_health(ip, port=http_port)
                if h.get("online"):
                    if update_global_active:
                        http_lower_bridge.active_robot_ip = ip
                    with self._state_lock:
                        self.last_auto_status_msg = f"HTTP 已连接 ({ip}:{http_port})"
                    return {
                        "success": True,
                        "connected": True,
                        "transport": "WIFI_HTTP",
                        "target_ip": ip,
                        "port": http_port,
                        "msg": f"HTTP 探测成功！已连接机器人 [{ip}:{http_port}]",
                    }

            with self._state_lock:
                self.last_auto_status_msg = "未探测到在线 HTTP 机器人"
            return {
                "success": False,
                "connected": False,
                "transport": "WIFI_HTTP",
                "msg": f"未探测到下位机 HTTP (:{http_port}) 在线，请检查网络连接或下位机服务",
            }
        finally:
            with self._state_lock:
                self.auto_detecting = False

    def scan_network(self, target_subnet: str = WIRED_MGMT_PREFIX, port: int = 8090, include_ssh: bool = False) -> List[Dict[str, Any]]:
        """
        多线程并发扫描局域网网段 HTTP 端口 (默认 8090；向导扫描可同时检测 SSH :22)
        """
        clean_sub = (target_subnet or WIRED_MGMT_PREFIX).strip()
        if clean_sub and not clean_sub.endswith("."):
            clean_sub += "."
        target_subnet = clean_sub
        with self._state_lock:
            if self.scanning:
                return list(self.scan_results)
            self.scanning = True
            self.scan_progress = 0
            self.scan_results = []

        priority_ips = [
            f"{target_subnet}164",
            f"{target_subnet}161",
            f"{target_subnet}162",
            f"{target_subnet}163",
            f"{target_subnet}10",
            f"{target_subnet}1",
        ]

        local_ips = {str(n.get("ip") or "").strip() for n in self.get_local_interfaces() if n.get("ip")}
        all_ips = [ip for ip in priority_ips if ip not in local_ips]
        for i in range(1, 255):
            ip = f"{target_subnet}{i}"
            if ip not in all_ips and ip not in local_ips:
                all_ips.append(ip)

        found_devices = []
        total = len(all_ips)
        completed = 0

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=60) as executor:
                future_to_ip = {executor.submit(self._check_ip_port, ip, port, 0.35, include_ssh): ip for ip in all_ips}
                for future in concurrent.futures.as_completed(future_to_ip):
                    completed += 1
                    with self._state_lock:
                        self.scan_progress = int((completed / total) * 100)
                    try:
                        res = future.result()
                        if res:
                            found_devices.append(res)
                    except Exception as e:
                        logger.debug(f"网段扫描单节点任务异常: {e}")

            found_devices.sort(
                key=lambda x: (
                    not x.get("is_robot_default", False),
                    not (x.get("has_http") and x.get("has_ssh")),
                    not x.get("has_http", False),
                    x.get("ip") != WIRED_DEFAULT_ROBOT_IP,
                    tuple(int(p) for p in str(x.get("ip") or "0.0.0.0").split(".") if p.isdigit()),
                )
            )
            with self._state_lock:
                self.scan_results = found_devices
                self.scan_progress = 100
            return found_devices
        finally:
            with self._state_lock:
                self.scanning = False

    def get_scan_snapshot(self) -> Dict[str, Any]:
        """线程安全地读取当前网段扫描与自动探测状态快照。"""
        with self._state_lock:
            return {
                "scanning": self.scanning,
                "scan_progress": self.scan_progress,
                "scan_results": list(self.scan_results),
                "auto_detecting": self.auto_detecting,
                "last_auto_status_msg": self.last_auto_status_msg,
            }

    def pause_auto_reconnect(self, seconds: float = 12.0):
        """用户主动断开时，暂停后台自动重连指定的秒数"""
        with self._state_lock:
            self._manual_disconnect_pause_until = time.time() + seconds

    def start_background_daemon(self):
        """纯 HTTP 模式下不再启动后台 SSH 探测守护线程，保留方法以兼容旧调用。"""
        with self._state_lock:
            self.auto_connect_enabled = False
        return

    def stop_background_daemon(self):
        self._stop_daemon_event.set()


network_manager = NetworkManager()
