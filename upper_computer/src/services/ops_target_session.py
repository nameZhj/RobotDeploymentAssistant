# @file: src/services/ops_target_session.py
# @brief: Unified single-robot target & transport resolver (Wired > Serial > Wireless) with strict ID anti-spoofing.
# @exports: OPS_MODE_AUTO, OPS_MODE_FLEET, OPS_MODE_CUSTOM, is_http_ready_context, format_target_badge, resolve_ops_target_op

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Optional, Sequence, Tuple

from backend.g1_wifi_service import g1_wifi_service
from backend.http_lower_bridge import http_lower_bridge
from backend.ssh_client import ssh_manager
from src.network.network_constants import (
    WIRED_DEFAULT_ROBOT_IP,
    WIRED_ROBOT_CANDIDATES,
    get_default_http_port,
    is_wired_mgmt_ip,
)

OPS_MODE_AUTO = "auto"
OPS_MODE_FLEET = "fleet"
OPS_MODE_CUSTOM = "custom"


def is_http_ready_context(ctx: Optional[Dict[str, Any]]) -> bool:
    """Return True when the resolved target supports IP-based HTTP or SSH operations (not serial-only)."""
    if not isinstance(ctx, dict):
        return True
    transport = str(ctx.get("transport") or "").strip().lower()
    if transport == "lora_serial":
        return False
    return bool(str(ctx.get("active_ip") or ctx.get("configured_ip") or ctx.get("host") or "").strip())


def format_target_badge(res: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """Format (state_key, badge_text) from resolve_ops_target_op result for OpsTargetBar & Wizard."""
    if not isinstance(res, dict) or not res.get("online"):
        return "offline", "单控未连接"
    transport = str(res.get("transport") or "none")
    rid = str(res.get("robot_id") or "").strip().upper()
    host = str(res.get("host") or "").strip()
    ms = int(round(float(res.get("latency_ms") or 0.0)))
    if transport == "wired_http":
        id_seg = f"{rid} · " if rid else ""
        return "online", f"有线 · {id_seg}{host} · {ms}ms"
    if transport == "wired_ssh":
        return "online", f"有线SSH · {host}"
    if transport == "lora_serial":
        port_s = str(res.get("lora_port") or "LingBridge").strip()
        id_seg = f"{rid} · " if rid else ""
        return "lora", f"LingBridge · {id_seg}{port_s}"
    if transport == "wifi_http":
        id_seg = f"{rid} · " if rid else ""
        return "online", f"无线 · {id_seg}{host} · {ms}ms"
    return "offline", "单控未连接"


def _base_result(
    mode: str,
    expected_robot_id: str,
    *,
    online: bool = False,
    transport: str = "none",
    host: str = "",
    port: int = 0,
    robot_id: str = "",
    latency_ms: float = -1.0,
    ssh_connected: bool = False,
    lora_port: str = "",
    wired_conflict_id: str = "",
    wired_conflict_ip: str = "",
    message: str = "",
) -> Dict[str, Any]:
    return {
        "online": online,
        "mode": mode,
        "transport": transport,
        "host": host,
        "port": port,
        "robot_id": robot_id,
        "expected_robot_id": expected_robot_id,
        "latency_ms": latency_ms,
        "ssh_connected": ssh_connected,
        "lora_port": lora_port,
        "wired_conflict_id": wired_conflict_id,
        "wired_conflict_ip": wired_conflict_ip,
        "message": message,
    }


def _probe_http_single(ip: str, port: int) -> Optional[Dict[str, Any]]:
    clean_ip = (ip or "").strip()
    if not clean_ip:
        return None
    h = http_lower_bridge.check_health(clean_ip, port=port)
    if not h.get("online"):
        return None
    return {
        "host": clean_ip,
        "port": int(h.get("port") or port),
        "robot_id": str(h.get("robot_id") or "").strip().upper(),
        "latency_ms": float(h.get("latency_ms") or 0.0),
    }


def _probe_wired_http_health(candidates: Sequence[str], port: int) -> Optional[Dict[str, Any]]:
    cands = [str(ip or "").strip() for ip in candidates if str(ip or "").strip()]
    if not cands:
        return None
    with ThreadPoolExecutor(max_workers=min(4, len(cands))) as pool:
        results = list(pool.map(lambda ip: _probe_http_single(ip, port), cands))
    for hit in results:
        if hit is not None:
            return hit
    return None


def _try_ssh_connect(host: str) -> Tuple[bool, int, str]:
    clean_host = (host or "").strip()
    if not clean_host:
        return False, 22, "未指定 SSH 目标 IP"
    if not (ssh_manager.username and ssh_manager.password):
        return False, int(ssh_manager.port or 22), "未填写 SSH 凭据"
    if ssh_manager.host != clean_host or ssh_manager.transport_mode != "tcp":
        ssh_manager.set_credentials(host=clean_host, port=int(ssh_manager.port or 22), username=ssh_manager.username, password=ssh_manager.password, transport_mode="tcp", serial_port="")
    ok, msg = ssh_manager.connect(timeout=3.0)
    return bool(ok), int(ssh_manager.port or 22), msg


def _resolve_auto(
    expected_rid: str,
    target_ip: str,
    use_port: int,
    allow_ssh: bool,
    ifname: str,
) -> Dict[str, Any]:
    wired = _probe_wired_http_health(WIRED_ROBOT_CANDIDATES, use_port)
    if wired is not None:
        rid = wired["robot_id"]
        return _base_result(
            OPS_MODE_AUTO, expected_rid,
            online=True, transport="wired_http", host=wired["host"], port=wired["port"],
            robot_id=rid, latency_ms=wired["latency_ms"],
            message=f"已优先通过有线直连实机 {rid or wired['host']} ({wired['host']})",
        )

    if allow_ssh and ssh_manager.username and ssh_manager.password:
        ssh_host = (target_ip if target_ip and is_wired_mgmt_ip(target_ip) else (ssh_manager.host or WIRED_DEFAULT_ROBOT_IP)).strip()
        if is_wired_mgmt_ip(ssh_host):
            ok_ssh, ssh_port, _ = _try_ssh_connect(ssh_host)
            if ok_ssh:
                return _base_result(
                    OPS_MODE_AUTO, expected_rid,
                    online=True, transport="wired_ssh", host=ssh_host, port=ssh_port,
                    ssh_connected=True,
                    message=f"有线 HTTP 未上线，已通过有线 SSH ({ssh_host}:{ssh_port}) 连接裸机",
                )

    lora = g1_wifi_service.probe_lora_channel(ifname=ifname, target_id="ALL", usb_only=True)
    if lora.get("available"):
        lport = str(lora.get("port") or "")
        return _base_result(
            OPS_MODE_AUTO, expected_rid,
            online=True, transport="lora_serial", host="", port=0,
            robot_id=str(lora.get("robot_id") or ""),
            lora_port=lport,
            message=f"已通过 LingBridge ({lport}) 连接单机，仅支持网络管理配网",
        )

    clean_ip = (target_ip or "").strip()
    if clean_ip and not is_wired_mgmt_ip(clean_ip):
        wifi = _probe_http_single(clean_ip, use_port)
        if wifi is not None:
            return _base_result(
                OPS_MODE_AUTO, expected_rid,
                online=True, transport="wifi_http", host=wifi["host"], port=wifi["port"],
                robot_id=wifi["robot_id"], latency_ms=wifi["latency_ms"],
                message=f"已通过无线 Wi-Fi 连接 ({wifi['host']})",
            )

    return _base_result(
        OPS_MODE_AUTO, expected_rid,
        online=False, transport="none", host="", port=use_port,
        message="有线(192.168.123.x)、LingBridge 与无线通道均未检测到在线单机",
    )


def _resolve_fleet(
    expected_rid: str,
    target_ip: str,
    use_port: int,
    ifname: str,
) -> Dict[str, Any]:
    conflict_id, conflict_ip = "", ""
    wired = _probe_wired_http_health(WIRED_ROBOT_CANDIDATES, use_port)
    if wired is not None:
        w_rid = wired["robot_id"]
        if (expected_rid and w_rid == expected_rid) or (not w_rid and wired["host"] == target_ip):
            return _base_result(
                OPS_MODE_FLEET, expected_rid,
                online=True, transport="wired_http", host=wired["host"], port=wired["port"],
                robot_id=w_rid or expected_rid, latency_ms=wired["latency_ms"],
                message=f"Robot {expected_rid} 已自动切换至有线高速直连 ({wired['host']})",
            )
        conflict_id = w_rid or "未命名"
        conflict_ip = wired["host"]

    clean_ip = (target_ip or "").strip()
    if clean_ip:
        hit = _probe_http_single(clean_ip, use_port)
        if hit is not None:
            tr = "wired_http" if is_wired_mgmt_ip(clean_ip) else "wifi_http"
            msg = f"已通过{'有线' if tr == 'wired_http' else '无线'}连接 Robot {expected_rid} ({clean_ip})"
            if conflict_id:
                msg = f"有线口检测到 Robot {conflict_id} ({conflict_ip})，已按目标走无线连接 Robot {expected_rid}"
            return _base_result(
                OPS_MODE_FLEET, expected_rid,
                online=True, transport=tr, host=hit["host"], port=hit["port"],
                robot_id=hit["robot_id"] or expected_rid, latency_ms=hit["latency_ms"],
                wired_conflict_id=conflict_id, wired_conflict_ip=conflict_ip,
                message=msg,
            )

    lora = g1_wifi_service.probe_lora_channel(ifname=ifname, target_id=expected_rid or "ALL", usb_only=True)
    if lora.get("available"):
        lport = str(lora.get("port") or "")
        return _base_result(
            OPS_MODE_FLEET, expected_rid,
            online=True, transport="lora_serial", host="", port=0,
            robot_id=str(lora.get("robot_id") or expected_rid), lora_port=lport,
            wired_conflict_id=conflict_id, wired_conflict_ip=conflict_ip,
            message=f"已通过 LingBridge 定向连接 Robot {expected_rid} ({lport})",
        )

    fail_msg = f"Robot {expected_rid} 有线/串口/无线 ({clean_ip or '无IP'}) 均不可达"
    if conflict_id:
        fail_msg = f"Robot {expected_rid} 无线不可达，且有线口为 Robot {conflict_id} ({conflict_ip})"
    return _base_result(
        OPS_MODE_FLEET, expected_rid,
        online=False, transport="none", host="", port=use_port,
        wired_conflict_id=conflict_id, wired_conflict_ip=conflict_ip,
        message=fail_msg,
    )


def _resolve_custom(expected_rid: str, target_ip: str, use_port: int, allow_ssh: bool) -> Dict[str, Any]:
    clean_ip = (target_ip or "").strip()
    if not clean_ip:
        return _base_result(OPS_MODE_CUSTOM, expected_rid, message="请输入目标单机 IP")
    hit = _probe_http_single(clean_ip, use_port)
    if hit is not None:
        tr = "wired_http" if is_wired_mgmt_ip(clean_ip) else "wifi_http"
        return _base_result(
            OPS_MODE_CUSTOM, expected_rid,
            online=True, transport=tr, host=hit["host"], port=hit["port"],
            robot_id=hit["robot_id"], latency_ms=hit["latency_ms"],
            message=f"已直连单机 {hit['host']}:{hit['port']}",
        )
    if allow_ssh and ssh_manager.username and ssh_manager.password:
        ok_ssh, ssh_port, ssh_msg = _try_ssh_connect(clean_ip)
        if ok_ssh:
            return _base_result(
                OPS_MODE_CUSTOM, expected_rid,
                online=True, transport="wired_ssh", host=clean_ip, port=ssh_port,
                ssh_connected=True,
                message=f"HTTP 未上线，已通过 SSH ({clean_ip}:{ssh_port}) 连接",
            )
        return _base_result(OPS_MODE_CUSTOM, expected_rid, message=f"目标 {clean_ip} HTTP 与 SSH 均不可达 ({ssh_msg})")
    return _base_result(
        OPS_MODE_CUSTOM, expected_rid,
        message=f"无法连接单机 {clean_ip}:{use_port}，请检查 IP、网线或供电",
    )


def resolve_ops_target_op(
    mode: str = OPS_MODE_AUTO,
    expected_robot_id: str = "",
    target_ip: str = "",
    target_port: int = 0,
    allow_ssh: bool = False,
    ifname: str = "wlan0",
) -> Dict[str, Any]:
    """Resolve one Ops/Wizard target following Wired > Physical USB Serial > Wireless with ID anti-spoofing."""
    clean_mode = (mode or OPS_MODE_AUTO).strip().lower()
    expected_rid = (expected_robot_id or "").strip().upper()
    clean_ip = (target_ip or "").strip()
    raw_port = int(target_port or 0)
    use_port = get_default_http_port() if raw_port in (0, 22) else raw_port

    if clean_mode == OPS_MODE_FLEET:
        return _resolve_fleet(expected_rid, clean_ip, use_port, ifname)
    if clean_mode == OPS_MODE_CUSTOM:
        return _resolve_custom(expected_rid, clean_ip, use_port, allow_ssh)
    return _resolve_auto(expected_rid, clean_ip, use_port, allow_ssh, ifname)
