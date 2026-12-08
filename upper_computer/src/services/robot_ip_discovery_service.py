# @file: src/services/robot_ip_discovery_service.py
# @brief: Single-source-of-truth IP connectivity probe, onboard robot_id discovery, dynamic IP replacement, and feedback formatter.
# @exports: discover_robot_by_ip_op, apply_discovered_robot_to_list, upsert_discovered_robot_to_registry, format_robot_upsert_feedback

from __future__ import annotations

import ipaddress
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from backend.http_lower_bridge import http_lower_bridge
from src.network.fleet_selection_store import get_fleet_selection_store
from src.protocol.robot_http_client import RobotHttpClient

_ROBOT_ID_RE = re.compile(r"^[A-Z0-9_-]{1,20}$")
_INVALID_ROBOT_IDS = {"", "UNCONFIGURED", "NONE", "NULL", "UNKNOWN"}


def discover_robot_by_ip_op(
    ip: str,
    port: Optional[int] = None,
    timeout_s: float = 2.5,
    client: Optional[RobotHttpClient] = None,
) -> Dict[str, Any]:
    """Validate IPv4, probe lower-computer HTTP /api/v1/health, and extract onboard robot_id."""
    clean_ip = str(ip or "").strip()
    if not clean_ip:
        return {"ok": False, "stage": "input", "msg": "请输入机器人 IP 地址"}
    try:
        clean_ip = str(ipaddress.IPv4Address(clean_ip))
    except ValueError:
        return {"ok": False, "stage": "input", "msg": "请输入有效的 IPv4 地址，例如 192.168.50.102"}

    try:
        raw_port = int(http_lower_bridge.default_port or 8090) if port is None or port == "" else int(port)
        if not (1 <= raw_port <= 65535):
            raise ValueError
        use_port = raw_port
    except (TypeError, ValueError):
        return {"ok": False, "stage": "input", "msg": "端口需为 1-65535 之间的整数"}

    probe_client = client or RobotHttpClient(timeout_s=timeout_s)
    t0 = time.monotonic()
    resp = probe_client.health(clean_ip, port=use_port)
    ms = round((time.monotonic() - t0) * 1000.0, 1)

    if not resp.ok:
        if int(resp.status_code or 0) == 0:
            return {
                "ok": False,
                "stage": "connect",
                "ip": clean_ip,
                "port": use_port,
                "msg": f"IP {clean_ip}:{use_port} 无法连通，请检查网络、电源或端口配置（{resp.message}）",
            }
        return {
            "ok": False,
            "stage": "connect",
            "ip": clean_ip,
            "port": use_port,
            "msg": f"IP {clean_ip}:{use_port} HTTP 响应异常（状态码 {resp.status_code}），请确认目标为机器人下位机服务",
        }

    if not isinstance(resp.data, dict) or resp.data.get("ok") is False:
        return {
            "ok": False,
            "stage": "connect",
            "ip": clean_ip,
            "port": use_port,
            "msg": f"IP {clean_ip}:{use_port} 返回的数据格式异常，未能识别为有效机器人下位机",
        }

    raw_id = str(resp.data.get("robot_id") or "").strip().upper()
    configured = resp.data.get("robot_id_configured")
    if configured is False or raw_id in _INVALID_ROBOT_IDS:
        return {
            "ok": False,
            "stage": "robot_id",
            "ip": clean_ip,
            "port": use_port,
            "msg": f"IP {clean_ip}:{use_port} 已连通，但未找到有效的机器人 ID（当前返回: {raw_id or '空'}），请先在机器人端配置 ID",
        }
    if raw_id == "ALL" or not _ROBOT_ID_RE.fullmatch(raw_id):
        return {
            "ok": False,
            "stage": "robot_id",
            "ip": clean_ip,
            "port": use_port,
            "msg": f"IP {clean_ip}:{use_port} 已连通，但返回的机器人 ID [{raw_id}] 格式非法",
        }

    robot_uuid = str(resp.data.get("robot_uuid") or "").strip().lower()
    health: Dict[str, Any] = {
        "ok": True,
        "online": True,
        "ip": clean_ip,
        "port": use_port,
        "latency_ms": ms,
        "robot_id": raw_id,
        "robot_uuid": robot_uuid,
        "motion_state": str(resp.data.get("motion_state") or ""),
        "active_dance": str(resp.data.get("active_dance") or ""),
        "safety_locked": bool(resp.data.get("safety_locked", False)),
        "estop_locked": bool(resp.data.get("estop_locked", False)),
        "active_faults": list(resp.data.get("active_faults") or []),
        "ros_master_reachable": bool(resp.data.get("ros_master_reachable", False)),
        "msg": str(resp.message or "OK"),
    }
    return {
        "ok": True,
        "stage": "ok",
        "robot_id": raw_id,
        "ip": clean_ip,
        "port": use_port,
        "robot_uuid": robot_uuid,
        "latency_ms": ms,
        "health": health,
        "msg": f"已识别 Robot {raw_id} ({clean_ip}:{use_port})",
    }


def apply_discovered_robot_to_list(
    robots: List[Dict[str, Any]],
    robot_id: str,
    ip: str,
    port: int,
    robot_uuid: str = "",
) -> Dict[str, Any]:
    """Upsert discovered robot_id in-place, replacing old IP and clearing any peer's stale claim on the same IP."""
    rid = str(robot_id or "").strip().upper()
    clean_ip = str(ip or "").strip()
    use_port = int(port or 8090)
    clean_uuid = str(robot_uuid or "").strip().lower()

    updated = [dict(r) for r in (robots or []) if isinstance(r, dict) and r.get("id")]
    displaced_ids: List[str] = []
    for item in updated:
        item_id = str(item.get("id") or "").strip().upper()
        item["id"] = item_id
        if item_id != rid:
            if clean_ip and str(item.get("ip") or "").strip() == clean_ip:
                item["ip"] = ""
                displaced_ids.append(item_id)
            if clean_uuid and str(item.get("uuid") or "").strip().lower() == clean_uuid:
                item["uuid"] = ""

    existing = next((r for r in updated if r["id"] == rid), None)
    if existing is not None:
        old_ip = str(existing.get("ip") or "").strip()
        old_port = int(existing.get("port") or 8090)
        existing["ip"] = clean_ip
        existing["port"] = use_port
        if clean_uuid:
            existing["uuid"] = clean_uuid
        action = "unchanged" if (old_ip == clean_ip and old_port == use_port) else "replaced"
    else:
        rec: Dict[str, Any] = {"id": rid, "ip": clean_ip, "port": use_port}
        if clean_uuid:
            rec["uuid"] = clean_uuid
        updated.append(rec)
        old_ip = ""
        old_port = use_port
        action = "added"

    return {
        "robots": updated,
        "id": rid,
        "ip": clean_ip,
        "port": use_port,
        "action": action,
        "old_ip": old_ip,
        "old_port": old_port,
        "displaced_ids": displaced_ids,
    }


def format_robot_upsert_feedback(info: Dict[str, Any]) -> Tuple[str, str]:
    """Return concise UI toast message and diagnostic terminal log line for an add/replace result."""
    rid = str(info.get("id") or "").strip().upper()
    ip = str(info.get("ip") or "").strip()
    port = int(info.get("port") or 8090)
    ep = ip if port == 8090 else f"{ip}:{port}"
    old_ip = str(info.get("old_ip") or "").strip()
    old_port = int(info.get("old_port") or 8090)
    old_ep = old_ip if (not old_ip or old_port == 8090) else f"{old_ip}:{old_port}"
    displaced = [str(x) for x in (info.get("displaced_ids") or []) if str(x).strip()]
    disp_s = f"（已清空 Robot {','.join(displaced)} 失效的旧 IP）" if displaced else ""
    action = info.get("action")
    if action == "replaced":
        return (
            f"已将 Robot {rid} 的 IP 从 {old_ep or '未配置'} 替换为 {ep}{disp_s}",
            f"[HTTP FLEET] 已替换机器人 [{rid}] IP: {old_ep or '未配置'} -> http://{ip}:{port}{disp_s}",
        )
    if action == "unchanged":
        return (
            f"Robot {rid} 已在列表中 ({ep})，已刷新状态{disp_s}",
            f"[HTTP FLEET] 机器人 [{rid}] 已在列表中 (http://{ip}:{port})，已刷新状态{disp_s}",
        )
    return (
        f"已添加 Robot {rid} ({ep}){disp_s}",
        f"[HTTP FLEET] 已添加机器人 [{rid}] -> http://{ip}:{port}{disp_s}",
    )


def upsert_discovered_robot_to_registry(discovered: Dict[str, Any]) -> Dict[str, Any]:
    """Persist a discovered robot endpoint into RobotFleetRegistry, replacing old IP if ID already existed."""
    reg = http_lower_bridge.registry
    robots = reg.get_robots()
    prev_sel = reg.get_selected()
    rid = str(discovered.get("robot_id") or "").strip().upper()
    ip = str(discovered.get("ip") or "").strip()
    port = int(discovered.get("port") or reg.default_port or 8090)
    uuid_s = str(discovered.get("robot_uuid") or "").strip().lower()

    res = apply_discovered_robot_to_list(robots, rid, ip, port, uuid_s)
    next_sel = [res["id"]] if not robots else (prev_sel or [res["id"]])
    save_res = http_lower_bridge.save_fleet(res["robots"], next_sel)
    if not save_res.get("success", False):
        return {"ok": False, "msg": save_res.get("msg") or "保存机队配置失败"}

    if uuid_s:
        reg.set_robot_uuid(res["id"], uuid_s, sync_studio_db=False, clear_duplicates=True)
    get_fleet_selection_store().set_identity_conflict(res["id"], None)

    toast_msg, log_msg = format_robot_upsert_feedback(res)
    return {**res, "ok": True, "toast_msg": toast_msg, "log_msg": log_msg}
