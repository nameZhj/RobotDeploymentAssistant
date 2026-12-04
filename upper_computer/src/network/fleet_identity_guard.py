# @file: src/network/fleet_identity_guard.py
# @brief: IPv4 duplicate-IP validator and immutable robot_uuid anti-drift verifier for multi-robot fleets.
# @exports: validate_unique_fleet_ips, verify_robot_identity

from __future__ import annotations

import ipaddress
from typing import Any, Dict, List, Tuple

from src.network.robot_fleet_registry import get_fleet_registry
from src.protocol.receipt_bus import get_receipt_bus


def validate_unique_fleet_ips(robots: List[Dict[str, Any]]) -> Tuple[bool, str]:
    """Validate that configured non-empty robot IPs are valid IPv4 addresses and distinct across robots."""
    seen_ips: Dict[str, str] = {}
    for item in robots or []:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("id") or "").strip().upper()
        ip = str(item.get("ip") or "").strip()
        if not rid or not ip:
            continue
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            return False, f"机器人 [{rid}] 的 IP 地址格式无效: {ip}"
        owner = seen_ips.get(ip)
        if owner and owner != rid:
            return False, f"IP {ip} 已被机器人 [{owner}] 占用，禁止重复录入同端口同 IP"
        seen_ips[ip] = rid
    return True, ""


def verify_robot_identity(store: Any, target_id: str, reported_uuid: str, robot_ip: str) -> Tuple[bool, str]:
    """Verify immutable robot_uuid binding against DHCP IP drift or duplicate physical robot mapping."""
    rid = str(target_id or "").strip().upper()
    rep = str(reported_uuid or "").strip().lower()
    ip = str(robot_ip or "").strip()
    if not rid or not rep:
        return True, ""

    reg = get_fleet_registry()
    robots = reg.get_robots()
    bound_entry = next((r for r in robots if str(r.get("id") or "").strip().upper() == rid), None)
    bound_uuid = str((bound_entry or {}).get("uuid") or "").strip().lower()

    dup_owner = next(
        (
            str(r.get("id") or "").strip().upper()
            for r in robots
            if str(r.get("id") or "").strip().upper() != rid
            and str(r.get("uuid") or "").strip().lower() == rep
        ),
        "",
    )
    if dup_owner:
        reason = f"设备身份冲突：IP {ip} 返回的设备指纹与机器人 [{dup_owner}] 重复"
        if store is not None:
            store.set_identity_conflict(rid, {"expected_uuid": bound_uuid, "actual_uuid": rep, "robot_ip": ip, "peer_id": dup_owner, "reason": reason})
        get_receipt_bus().emit(
            robot_id=rid, robot_uuid=rep, robot_ip=ip, category="SAFETY", level="ERROR",
            code="IDENTITY_CONFLICT", message=reason,
        )
        return False, reason

    if bound_entry is not None and not bound_uuid:
        reg.set_robot_uuid(rid, rep)
        if store is not None:
            store.set_identity_conflict(rid, None)
        return True, ""

    if bound_uuid and bound_uuid != rep:
        reason = f"IP 漂移拦截：机器人 [{rid}] 预期指纹 {bound_uuid[:8]}，实测 {rep[:8]}（疑似 DHCP 换 IP）"
        if store is not None:
            store.set_identity_conflict(rid, {"expected_uuid": bound_uuid, "actual_uuid": rep, "robot_ip": ip, "reason": reason})
        get_receipt_bus().emit(
            robot_id=rid, robot_uuid=rep, robot_ip=ip, category="SAFETY", level="ERROR",
            code="IDENTITY_CONFLICT", message=reason,
        )
        return False, reason

    if store is not None:
        store.set_identity_conflict(rid, None)
    return True, ""
