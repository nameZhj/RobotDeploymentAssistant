# @file: src/protocol/teleop_bridge.py
# @brief: Shared Homepage-baseline teleop target resolver and HTTP dispatcher bridging Qt Studio to http_lower_bridge.
# @exports: get_shared_http_bridge, resolve_teleop_targets, dispatch_teleop_command, dispatch_teleop_stop, dispatch_global_estop_all, dispatch_clear_estop_all

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.robot_fleet_registry import get_fleet_registry
from src.protocol.teleop_control import parse_teleop_command


def get_shared_http_bridge() -> Any:
    """Return the singleton HttpLowerBridge shared with Homepage Flask endpoints."""
    from backend.http_lower_bridge import http_lower_bridge

    return http_lower_bridge


def _track_entry_for(tid: str, tracks: Any, default_port: int) -> Optional[Tuple[str, int]]:
    for tr in tracks or ():
        if str(getattr(tr, "target_id", "") or "").strip().upper() == tid:
            ip = str(getattr(tr, "robot_ip", "") or "").strip()
            if ip:
                return ip, default_port
    return None


def resolve_teleop_targets(
    preferred_tid: str = "",
    preferred_ip: str = "",
    mapping_active: bool = False,
    mapping_tid: str = "",
    mapping_ip: str = "",
    tracks: Any = None,
    mapping_exclusive: bool = False,
    single_exclusive: bool = False,
) -> Tuple[str, str, Dict[str, Dict[str, Any]]]:
    """Resolve effective teleop targets and targets_map using Homepage's RobotFleetRegistry as source of truth."""
    reg = get_fleet_registry()
    if not reg.get_robots():
        reg.reload()
    robots = [r for r in reg.get_robots() if str(r.get("ip") or "").strip()]
    reg_by_id: Dict[str, Dict[str, Any]] = {str(r["id"]).strip().upper(): r for r in robots}
    def_port = reg.default_port

    if mapping_active or mapping_exclusive:
        mtid = (
            (mapping_tid if mapping_active else "")
            or preferred_tid
            or get_fleet_selection_store().get_mapping_robot_id()
            or next(iter(reg_by_id.keys()), "A")
        ).strip().upper()
        reg_entry = reg_by_id.get(mtid)
        tr_ep = _track_entry_for(mtid, tracks, def_port)
        ip = str((reg_entry or {}).get("ip") or (tr_ep[0] if tr_ep else "") or (mapping_ip if mapping_active else "") or preferred_ip or "").strip()
        if ip:
            port = int((reg_entry or {}).get("port") or (tr_ep[1] if tr_ep else def_port))
            return mtid, ip, {mtid: {"ip": ip, "port": port}}
        for r in robots:
            rid, rip = str(r["id"]).strip().upper(), str(r["ip"]).strip()
            return rid, rip, {rid: {"ip": rip, "port": int(r.get("port") or def_port)}}
        for tr in tracks or ():
            rip = str(getattr(tr, "robot_ip", "") or "").strip()
            if rip:
                rid = str(getattr(tr, "target_id", "A") or "A").strip().upper()
                return rid, rip, {rid: {"ip": rip, "port": def_port}}
        return "", "", {}

    if preferred_tid or single_exclusive:
        raw_ptid = str(preferred_tid or "").strip().upper()
        ptid = raw_ptid.split(",", 1)[0].strip() if "," in raw_ptid else raw_ptid
        if ptid and ptid != "ALL":
            reg_entry = reg_by_id.get(ptid)
            if reg_entry is not None:
                ip = str(reg_entry.get("ip") or "").strip()
                if ip:
                    return ptid, ip, {ptid: {"ip": ip, "port": int(reg_entry.get("port") or def_port)}}
            tr_ep = _track_entry_for(ptid, tracks, def_port)
            ip = tr_ep[0] if tr_ep else (preferred_ip or "").strip()
            if ip:
                return ptid, ip, {ptid: {"ip": ip, "port": tr_ep[1] if tr_ep else def_port}}
        if single_exclusive:
            return "", "", {}

    selected = reg.get_selected()
    if "NONE" in selected:
        return "", "", {}
    if not selected or "ALL" in selected:
        chosen = list(reg_by_id.values())
    else:
        chosen = [reg_by_id[sid] for sid in selected if sid in reg_by_id]
        if robots and not chosen:
            return "", "", {}

    if chosen:
        tmap = {
            str(r["id"]).strip().upper(): {"ip": str(r["ip"]).strip(), "port": int(r.get("port") or def_port)}
            for r in chosen
        }
        tids = list(tmap.keys())
        return ",".join(tids), tmap[tids[0]]["ip"], tmap

    for tr in tracks or ():
        ip = str(getattr(tr, "robot_ip", "") or "").strip()
        if ip:
            tid = str(getattr(tr, "target_id", "A") or "A").strip().upper()
            return tid, ip, {tid: {"ip": ip, "port": def_port}}
    return "", "", {}


def dispatch_teleop_command(
    target_str: str,
    command_str: str,
    robot_ip: str = "",
    targets_map: Optional[Dict[str, Any]] = None,
    exit_nav: Optional[bool] = None,
    teleop_meta: Optional[Dict[str, Any]] = None,
    mapping_active: bool = False,
    timeout_override: Optional[float] = None,
    direct_http: Any = None,
) -> Dict[str, Any]:
    """Dispatch teleop command via Homepage's HttpLowerBridge.send_command_multi (or explicit client)."""
    command = (command_str or "").strip().upper()
    head = command.split(",", 1)[0]
    should_exit_nav = False if mapping_active else (bool(exit_nav) if exit_nav is not None else (head in ("STAND", "GAIT")))
    if direct_http is not None:
        cmd, params = parse_teleop_command(command)
        resp = direct_http.send_command(
            robot_ip, target_str, cmd, params, exit_nav=should_exit_nav,
            timeout_override=timeout_override, teleop_meta=teleop_meta,
        )
        return {"ok": resp.ok, "status_code": resp.status_code, "msg": resp.message}
    return get_shared_http_bridge().send_command_multi(
        target_str,
        command,
        robot_ip=robot_ip,
        targets_map=targets_map,
        exit_nav=should_exit_nav,
        teleop_meta=teleop_meta,
        timeout_override=timeout_override,
    )


def dispatch_teleop_stop(
    target_str: str,
    emergency: bool = False,
    robot_ip: str = "",
    targets_map: Optional[Dict[str, Any]] = None,
    teleop_meta: Optional[Dict[str, Any]] = None,
    direct_http: Any = None,
) -> Dict[str, Any]:
    """Dispatch Homepage-identical soft stop or two-step E-stop (STOP -> STAND for reachable targets)."""
    if direct_http is not None:
        sres = direct_http.send_stop(robot_ip, emergency=emergency, timeout_override=2.5, teleop_meta=teleop_meta)
        if not emergency or (not sres.ok and sres.status_code == 0):
            return {"ok": False if emergency else sres.ok, "status_code": sres.status_code, "msg": sres.message}
        stand = direct_http.send_command(robot_ip, target_str, "STAND", [], exit_nav=False, timeout_override=None)
        return {"ok": bool(sres.ok and stand.ok), "status_code": stand.status_code, "msg": stand.message or sres.message}
    bridge = get_shared_http_bridge()
    stop_res = bridge.send_stop(
        target=target_str,
        emergency=emergency,
        robot_ip=robot_ip,
        targets_map=targets_map,
        teleop_meta=teleop_meta,
        timeout_override=2.5,
    )
    if not emergency:
        return stop_res

    rows = stop_res.get("results") if isinstance(stop_res.get("results"), list) else []
    if rows:
        reachable: List[str] = [
            str(r.get("target") or "").strip().upper()
            for r in rows
            if r.get("ok") or int(r.get("status_code") or 0) > 0
        ]
    else:
        single_ok = bool(stop_res.get("ok") or int(stop_res.get("status_code") or 0) > 0)
        reachable = [t.strip().upper() for t in (target_str or "").split(",") if t.strip()] if single_ok else []

    if not reachable:
        return stop_res

    stand_res = bridge.send_command_multi(
        ",".join(reachable),
        "STAND",
        robot_ip=robot_ip,
        targets_map=targets_map,
        exit_nav=False,
        timeout_override=None,
    )
    ok = bool(stop_res.get("ok") and stand_res.get("ok"))
    return {
        **stand_res,
        "ok": ok,
        "success": ok,
        "stop_result": stop_res,
        "msg": stand_res.get("msg") or stop_res.get("msg") or ("急停 STOP->STAND 已下发" if ok else "急停失败"),
    }


def dispatch_global_estop_all() -> Dict[str, Any]:
    """Unconditionally dispatch emergency stop to ALL configured robots regardless of selection."""
    return get_shared_http_bridge().send_global_estop_all()


def dispatch_clear_estop_all() -> Dict[str, Any]:
    """Clear latched ESTOP_LOCKED across all configured robots."""
    return get_shared_http_bridge().clear_estop("")
