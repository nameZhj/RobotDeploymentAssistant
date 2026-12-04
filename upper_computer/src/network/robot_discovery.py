# @file: src/network/robot_discovery.py
# @brief: Unified LAN HTTP :8090 robot discovery, wired-port Wi-Fi hint probing, and stale IP auto-rebind engine.
# @exports: probe_wired_wifi_hint, scan_lan_http_robots, auto_rebind_stale_robots

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import socket
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from src.network.local_lan import detect_wifi_lan_prefixes
from src.network.network_constants import (
    WIRED_DEFAULT_ROBOT_IP,
    get_default_http_port,
    is_wired_mgmt_ip,
)
from src.network.robot_fleet_registry import RobotFleetRegistry
from src.protocol.robot_http_client import RobotHttpClient

_REBIND_LOCK = threading.Lock()
_LAST_REBIND_BY_STORE: Dict[str, float] = {}


def probe_wired_wifi_hint(
    port: Optional[int] = None,
    client_factory: Optional[Callable[[float], RobotHttpClient]] = None,
) -> Optional[str]:
    """Query the wired G1 management port (192.168.123.164) for the robot's active wlan0 Wi-Fi IP."""
    use_port = int(port or get_default_http_port())
    mk_client = client_factory or (lambda t: RobotHttpClient(timeout_s=t))
    try:
        fast = mk_client(0.45)
        resp = fast.wifi_status(WIRED_DEFAULT_ROBOT_IP, ifname="wlan0", port=use_port)
        if resp.ok and isinstance(resp.data, dict):
            ip = str((resp.data.get("state") or {}).get("ip_address", "")).strip()
            if ip and not ip.startswith("127.") and not is_wired_mgmt_ip(ip):
                return ip
    except Exception:
        pass
    return None


def scan_lan_http_robots(
    registry: Optional[RobotFleetRegistry] = None,
    subnet: str = "",
    port: Optional[int] = None,
    auto_sync_fleet: bool = False,
    prefixes_fn: Optional[Callable[[], List[str]]] = None,
    wired_hint_fn: Optional[Callable[[int], Optional[str]]] = None,
    client_factory: Optional[Callable[[float], RobotHttpClient]] = None,
) -> Dict[str, Any]:
    """Concurrently scan Wi-Fi LAN subnets (and optional wired hint) for responsive lower-computer HTTP servers."""
    use_port = int(port or (registry.default_port if registry else get_default_http_port()))
    mk_client = client_factory or (lambda t: RobotHttpClient(timeout_s=t))
    raw_sub = (subnet or "").strip()
    if raw_sub:
        prefixes = [raw_sub if raw_sub.endswith(".") else f"{raw_sub}."]
    else:
        prefixes = (prefixes_fn or detect_wifi_lan_prefixes)()

    candidates: List[str] = []
    seen = set()
    for pref in prefixes:
        for i in range(1, 255):
            ip = f"{pref}{i}"
            if ip not in seen:
                seen.add(ip)
                candidates.append(ip)

    hint_ip = (wired_hint_fn or (lambda p: probe_wired_wifi_hint(p, client_factory=mk_client)))(use_port)
    if hint_ip and hint_ip not in seen:
        seen.add(hint_ip)
        candidates.insert(0, hint_ip)

    fast = mk_client(0.45)

    def _probe_ip(ip: str) -> Optional[Dict[str, Any]]:
        try:
            with socket.create_connection((ip, use_port), timeout=0.18):
                pass
        except OSError:
            return None
        resp = fast.health(ip, port=use_port)
        if not resp.ok:
            return None
        return {
            "ip": ip,
            "port": use_port,
            "robot_id": str(resp.data.get("robot_id") or "A").upper(),
            "authority": str(resp.data.get("authority", "FREE")),
            "ros_master_reachable": bool(resp.data.get("ros_master_reachable", False)),
        }

    found: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=64) as pool:
        for hit in pool.map(_probe_ip, candidates):
            if hit is not None:
                found.append(hit)

    if auto_sync_fleet and registry is not None and found:
        existing_robots = registry.get_robots()
        existing_ids = {r["id"] for r in existing_robots}
        ip_owner = {str(r.get("ip") or "").strip(): r["id"] for r in existing_robots if str(r.get("ip") or "").strip()}
        for dev in found:
            owner = ip_owner.get(dev["ip"])
            if owner and owner != dev["robot_id"]:
                continue
            if dev["robot_id"] in existing_ids or not existing_ids:
                registry.upsert_endpoint(dev["robot_id"], dev["ip"], dev["port"])
                existing_ids.add(dev["robot_id"])
                ip_owner[dev["ip"]] = dev["robot_id"]

    return {
        "success": True,
        "subnet": ", ".join(prefixes),
        "prefixes": prefixes,
        "port": use_port,
        "devices": found,
        "count": len(found),
    }


def auto_rebind_stale_robots(
    registry: RobotFleetRegistry,
    missing_ids: Optional[List[str]] = None,
    force: bool = False,
    wired_hint_fn: Optional[Callable[[int], Optional[str]]] = None,
    scan_fn: Optional[Callable[[int], Dict[str, Any]]] = None,
    rebind_lock: Optional[threading.Lock] = None,
    client_factory: Optional[Callable[[float], RobotHttpClient]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Auto-discover updated Wi-Fi IPs when cached robot endpoints time out, updating registry in place."""
    mk_client = client_factory or (lambda t: RobotHttpClient(timeout_s=t))
    lock = rebind_lock or _REBIND_LOCK
    try:
        store_key = str(registry.storage_file.resolve())
    except OSError:
        store_key = str(registry.storage_file)
    with lock:
        now = time.monotonic()
        last_ts = _LAST_REBIND_BY_STORE.get(store_key, 0.0)
        if not force and last_ts > 0.0 and (now - last_ts) < 8.0:
            return {}
        _LAST_REBIND_BY_STORE[store_key] = now

        wanted = {str(x).strip().upper() for x in (missing_ids or []) if str(x).strip()}
        old_map = registry.get_ip_map()
        ip_owner = {ip: rid for rid, ip in old_map.items() if ip}
        rebound: Dict[str, Dict[str, Any]] = {}
        probe_ports = registry.candidate_ports(wanted)

        for p in probe_ports:
            hint_ip = (wired_hint_fn or (lambda prt: probe_wired_wifi_hint(prt, client_factory=mk_client)))(p)
            if hint_ip:
                resp = mk_client(0.6).health(hint_ip, port=p)
                if resp.ok and isinstance(resp.data, dict):
                    rid = str(resp.data.get("robot_id") or "A").strip().upper()
                    owner = ip_owner.get(hint_ip)
                    if (not wanted or rid in wanted) and old_map.get(rid) != hint_ip and (not owner or owner == rid):
                        registry.upsert_endpoint(rid, hint_ip, p)
                        ip_owner[hint_ip] = rid
                        rebound[rid] = {"old_ip": old_map.get(rid, ""), "ip": hint_ip, "port": p}

        unresolved = [w for w in wanted if w not in rebound] if wanted else ([] if rebound else ["*"])
        if unresolved:
            for p in probe_ports:
                scan_res = (
                    scan_fn(p)
                    if scan_fn
                    else scan_lan_http_robots(
                        registry=registry,
                        port=p,
                        auto_sync_fleet=False,
                        wired_hint_fn=lambda _p: None,
                        client_factory=mk_client,
                    )
                )
                for dev in scan_res.get("devices") or []:
                    rid = str(dev.get("robot_id") or "A").strip().upper()
                    new_ip = str(dev.get("ip") or "").strip()
                    new_port = int(dev.get("port") or p)
                    owner = ip_owner.get(new_ip)
                    if not new_ip or (wanted and rid not in wanted) or (owner and owner != rid):
                        continue
                    if old_map.get(rid) != new_ip:
                        registry.upsert_endpoint(rid, new_ip, new_port)
                        ip_owner[new_ip] = rid
                        rebound[rid] = {"old_ip": old_map.get(rid, ""), "ip": new_ip, "port": new_port}
                if rebound and (not wanted or all(w in rebound for w in wanted)):
                    break
        return rebound
