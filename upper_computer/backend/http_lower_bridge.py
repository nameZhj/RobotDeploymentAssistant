"""
@file: backend/http_lower_bridge.py
@brief: Upper-computer Flask backend adapter routing all non-Wi-Fi-provisioning operations to lower computers over Wi-Fi LAN HTTP.
@exports: HttpLowerBridge, http_lower_bridge
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Tuple

from src.network.clock_sync_service import get_clock_sync_service
from src.network.fleet_identity_guard import validate_unique_fleet_ips, verify_robot_identity
from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.local_lan import detect_wifi_lan_prefixes
from src.network.network_constants import is_usable_wifi_lan_ip, is_wired_mgmt_ip
from src.network.robot_discovery import (
    auto_rebind_stale_robots as _shared_auto_rebind,
    probe_wired_wifi_hint as _shared_probe_hint,
    scan_lan_http_robots as _shared_scan_lan,
)
from src.network.robot_fleet_registry import RobotFleetRegistry, get_fleet_registry
from src.protocol.receipt_bus import get_receipt_bus
from src.protocol.robot_http_client import RobotHttpClient
from src.protocol.sync_action_scheduler import get_sync_action_scheduler
from src.services.common_action_pool import get_common_action_pool

logger = logging.getLogger("HttpLowerBridge")


class HttpLowerBridge:
    """Bridges Flask Web Console APIs exclusively to lower-computer HTTP REST services over Wi-Fi LAN."""

    def __init__(self, default_port: Optional[int] = None, storage_file: Optional[Path] = None) -> None:
        self.client = RobotHttpClient(timeout_s=5.0)
        self._cmd_pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix="HttpCmd")
        self._estop_pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix="HttpEstop")
        self._custom_registry: Optional[RobotFleetRegistry] = (
            None
            if (storage_file is None and default_port is None)
            else RobotFleetRegistry(storage_file=storage_file, default_port_override=default_port)
        )

    @property
    def registry(self) -> RobotFleetRegistry:
        return self._custom_registry if self._custom_registry is not None else get_fleet_registry()

    @registry.setter
    def registry(self, val: Optional[RobotFleetRegistry]) -> None:
        self._custom_registry = None if (val is None or val is get_fleet_registry()) else val

    @registry.deleter
    def registry(self) -> None:
        self._custom_registry = None

    @property
    def default_port(self) -> int:
        """统一从 src.network / StudioSettings YAML 读取下位机 HTTP 默认端口，显式构造参数优先。"""
        return self.registry.default_port

    @property
    def _storage_file(self) -> Path:
        return self.registry.storage_file

    @property
    def robot_ip_map(self) -> Dict[str, str]:
        return self.registry._ip_map

    @property
    def robot_port_map(self) -> Dict[str, int]:
        return self.registry._port_map

    @property
    def _fleet_robots(self) -> List[Dict[str, Any]]:
        return self.registry._robots

    @property
    def _fleet_selected(self) -> List[str]:
        return self.registry._selected

    @property
    def active_robot_ip(self) -> str:
        return self.registry.active_robot_ip

    @active_robot_ip.setter
    def active_robot_ip(self, value: str) -> None:
        self.registry.active_robot_ip = value

    def get_fleet(self) -> Dict[str, Any]:
        return {
            "success": True,
            "robots": self.registry.get_robots(),
            "selected": self.registry.get_selected(),
            "default_port": self.default_port,
        }

    def save_fleet(self, robots: List[Any], selected: Optional[List[str]] = None) -> Dict[str, Any]:
        norm_check = [r for r in (robots or []) if isinstance(r, dict)]
        ok_ip, err_ip = validate_unique_fleet_ips(norm_check)
        if not ok_ip:
            return {"success": False, "ok": False, "msg": err_ip}
        return self.registry.save_fleet(robots, selected, sync_studio_db=True)

    def set_robot_endpoint(self, target_id: str, robot_ip: str, port: Optional[int] = None, auto_select: bool = False) -> Dict[str, Any]:
        return self.registry.upsert_endpoint(target_id, robot_ip, port, sync_studio_db=True, auto_select=auto_select)

    def resolve_endpoint(
        self, target_id: str = "", explicit_ip: str = "", explicit_port: Optional[int] = None, allow_active_fallback: bool = True,
    ) -> tuple[str, int]:
        return self.registry.resolve_endpoint(target_id, explicit_ip, explicit_port, allow_active_fallback=allow_active_fallback)

    def resolve_ip(self, target_id: str = "") -> str:
        ip, _ = self.resolve_endpoint(target_id)
        return ip

    def _reg_robots_map(self) -> Dict[str, tuple[str, Optional[int]]]:
        return {r["id"]: (str(r.get("ip", "") or "").strip(), r.get("port")) for r in self.registry.get_robots()}

    def _resolve_target_from_map(
        self,
        tgt: str,
        tmap: Optional[Dict[str, Any]] = None,
        fallback_ip: str = "",
        fallback_port: Optional[int] = None,
        reg_robots: Optional[Dict[str, tuple[str, Optional[int]]]] = None,
    ) -> tuple[str, int]:
        reg_map = reg_robots if reg_robots is not None else self._reg_robots_map()
        norm = (tgt or "").strip().upper()
        if norm in reg_map:
            reg_ip, reg_port = reg_map[norm]
            return self.resolve_endpoint(norm, reg_ip, reg_port, allow_active_fallback=False)
        meta = (tmap or {}).get(norm) or {}
        m_ip = str(meta.get("ip", "")).strip() if isinstance(meta, dict) else ""
        m_port = meta.get("port") if isinstance(meta, dict) else None
        return self.resolve_endpoint(norm, m_ip or fallback_ip, m_port or fallback_port)

    def check_health(self, robot_ip: str, port: Optional[int] = None) -> Dict[str, Any]:
        ip = (robot_ip or "").strip()
        use_port = int(port or self.default_port)
        if not ip:
            return {"ok": False, "online": False, "ip": "", "port": use_port, "msg": "未配置无线 Wi-Fi IP"}
        fast = RobotHttpClient(timeout_s=2.5)
        t0 = time.monotonic()
        resp = fast.health(ip, port=use_port)
        ms = round((time.monotonic() - t0) * 1000.0, 1)
        return {
            "ok": resp.ok, "online": resp.ok, "ip": ip, "port": use_port, "latency_ms": ms,
            "robot_id": str(resp.data.get("robot_id", "")),
            "robot_uuid": str(resp.data.get("robot_uuid", "")),
            "protocol_version": str(resp.data.get("protocol_version", "1.0")),
            "operational_state": str(resp.data.get("operational_state", "")),
            "mapping_active": bool(resp.data.get("mapping_active", False)),
            "estop_locked": bool(resp.data.get("estop_locked", False)),
            "watchdog_timeout_event": resp.data.get("watchdog_timeout_event"),
            "authority": str(resp.data.get("authority", "")),
            "motion_state": str(resp.data.get("motion_state", "")),
            "active_dance": str(resp.data.get("active_dance", "")),
            "nav_input": str(resp.data.get("nav_input", "")),
            "nav_status": str(resp.data.get("nav_status", "")),
            "nav_reason": str(resp.data.get("nav_reason", "")),
            "active_faults": list(resp.data.get("active_faults") or []),
            "safety_locked": bool(resp.data.get("safety_locked", False)),
            "lock_reason": str(resp.data.get("lock_reason", "")),
            "relocalize_status": resp.data.get("relocalize_status") if isinstance(resp.data.get("relocalize_status"), dict) else {},
            "ros_master_reachable": bool(resp.data.get("ros_master_reachable", False)),
            "motion_udp_enabled": bool(resp.data.get("motion_udp_enabled", False)),
            "motion_udp": resp.data.get("motion_udp") if isinstance(resp.data.get("motion_udp"), dict) else {},
            "msg": resp.message,
        }

    def probe_motion(
        self, target: str = "", robot_ip: str = "", port: Optional[int] = None,
        targets_map: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        tmap = targets_map or {}
        targets = [t.strip().upper() for t in (target or "").split(",") if t.strip()]
        if targets == ["ALL"]:
            targets = [r["id"] for r in self._fleet_robots] or ["A"]
        if len(targets) <= 1 and not tmap:
            tgt = targets[0] if targets else ""
            ip, use_port = self._resolve_target_from_map(tgt, None, robot_ip, port)
            if not ip:
                return {"ok": False, "success": False, "reachable": False, "http_used": True, "msg": "未配置设备地址"}
            resp = self.client.probe_motion(ip, target_id=tgt, port=use_port)
            return {
                "ok": resp.ok, "success": resp.ok, "reachable": bool(resp.data.get("reachable", False)),
                "status_code": resp.status_code, "http_used": True, "msg": resp.message, "data": resp.data,
            }
        if not targets:
            targets = [r["id"] for r in self._fleet_robots]
        if not targets:
            return {"ok": False, "success": False, "reachable": False, "http_used": True, "msg": "尚未添加或选择任何机器人"}

        reg_map = self._reg_robots_map()

        def _probe_one(tgt: str, use_backend_only: bool = False) -> Dict[str, Any]:
            use_ip, use_port = (
                self.resolve_endpoint(tgt, robot_ip, port, allow_active_fallback=False)
                if use_backend_only
                else self._resolve_target_from_map(tgt, tmap, robot_ip, port, reg_map)
            )
            if not use_ip:
                return {"target": tgt, "ok": False, "reachable": False, "msg": f"{tgt} 未配置 IP", "data": {}}
            resp = self.client.probe_motion(use_ip, target_id=tgt, port=use_port)
            return {
                "target": tgt, "robot_ip": use_ip, "port": use_port, "ok": resp.ok,
                "reachable": bool(resp.data.get("reachable", False)), "status_code": resp.status_code,
                "msg": resp.message, "data": resp.data,
            }

        with ThreadPoolExecutor(max_workers=min(32, max(1, len(targets)))) as pool:
            results = list(pool.map(_probe_one, targets))
        failed = [r["target"] for r in results if not r.get("ok") and r.get("status_code", 0) == 0]
        rebound = self.auto_rebind_stale_robots(missing_ids=failed) if failed else {}
        if rebound:
            results = [_probe_one(r["target"], True) if r["target"] in rebound else r for r in results]
        ok_cnt = sum(1 for r in results if r.get("ok"))
        summary = "; ".join(f"{r['target']}: {r['msg']}" for r in results)
        return {
            "ok": ok_cnt > 0, "success": ok_cnt > 0, "all_ok": ok_cnt == len(results),
            "reachable": any(r.get("reachable") for r in results), "http_used": True,
            "ok_count": ok_cnt, "total_count": len(results), "results": results,
            "data": results[0].get("data", {}) if len(results) == 1 else {}, "msg": summary,
            "fleet": list(self._fleet_robots), "rebound": rebound,
        }

    def check_fleet_health(self, robots: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        reg_map = self._reg_robots_map()
        if robots is not None:
            if not self._fleet_robots:
                return {"success": True, "online_count": 0, "total_count": 0, "robots": {}, "fleet": [], "selected": [], "rebound": {}}
            items = [r for r in robots if str(r.get("id", "")).strip().upper() in reg_map]
        else:
            items = list(self._fleet_robots)
        if not items:
            return {"success": True, "online_count": 0, "total_count": 0, "robots": {}, "fleet": list(self._fleet_robots), "selected": list(self.registry.get_selected()), "rebound": {}}

        def _pick_ip_port(item: Dict[str, Any]) -> tuple[str, str, int]:
            rid = str(item.get("id", "")).strip().upper()
            req_ip = str(item.get("ip", "")).strip()
            ip, port = self._resolve_target_from_map(rid, None, req_ip, item.get("port"), reg_map)
            return rid, ip, port

        def _probe(item: Dict[str, Any]) -> tuple[str, Dict[str, Any], str]:
            rid, ip, port = _pick_ip_port(item)
            return rid, self.check_health(ip, port), str(item.get("ip", "")).strip()

        results: Dict[str, Dict[str, Any]] = {}
        rebound: Dict[str, Dict[str, Any]] = {}
        offline_ids: List[str] = []
        with ThreadPoolExecutor(max_workers=min(32, max(1, len(items)))) as pool:
            for rid, info, req_ip in pool.map(_probe, items):
                results[rid] = info
                if not info.get("online"):
                    offline_ids.append(rid)
                elif req_ip and info.get("ip") and info["ip"] != req_ip:
                    rebound[rid] = {"old_ip": req_ip, "ip": info["ip"], "port": info.get("port", self.default_port)}

        if offline_ids:
            new_binds = self.auto_rebind_stale_robots(missing_ids=offline_ids)
            if new_binds:
                rebound.update(new_binds)
                for rid, meta in new_binds.items():
                    results[rid] = self.check_health(meta["ip"], meta.get("port"))

        store = get_fleet_selection_store()
        for rid, info in results.items():
            if info.get("online"):
                id_ok, id_msg = verify_robot_identity(store, rid, str(info.get("robot_uuid") or ""), str(info.get("ip") or ""))
                info["identity_conflict"] = not id_ok
                info["conflict_reason"] = id_msg
                if not id_ok:
                    info["msg"] = id_msg
            else:
                conflict = store.get_identity_conflict(rid)
                info["identity_conflict"] = bool(conflict)
                info["conflict_reason"] = str((conflict or {}).get("reason") or "")

        online = sum(1 for v in results.values() if v.get("online"))
        return {
            "success": True, "online_count": online, "total_count": len(items),
            "robots": results, "fleet": list(self._fleet_robots), "selected": list(self.registry.get_selected()), "rebound": rebound,
        }

    def _seed_registry_from_targets_map(
        self, targets_map: Optional[Dict[str, Any]], target_str: str = "",
    ) -> None:
        if not targets_map or self.registry.get_robots():
            return
        robots: List[Dict[str, Any]] = []
        for raw_id, meta in targets_map.items():
            rid = str(raw_id or "").strip().upper()
            if not rid or rid == "ALL" or not isinstance(meta, dict):
                continue
            ip = str(meta.get("ip", "") or "").strip()
            if not ip:
                continue
            port = int(meta.get("port") or self.default_port)
            robots.append({"id": rid, "ip": ip, "port": port})
        if not robots:
            return
        raw_sel = [t.strip().upper() for t in (target_str or "").split(",") if t.strip() and t.strip().upper() != "ALL"]
        valid_ids = {r["id"] for r in robots}
        selected = [s for s in raw_sel if s in valid_ids] or [r["id"] for r in robots]
        self.registry.save_fleet(robots, selected, sync_studio_db=True)

    @staticmethod
    def _check_identity_conflict(target: str, cmd_head: str = "") -> Optional[Dict[str, Any]]:
        if (cmd_head or "").strip().upper() in ("STOP", "EMERGENCY", "PASSIVE", "RELEASE", "CLEAR_ESTOP", "STATUS"):
            return None
        clean = str(target or "").strip().upper()
        if not clean:
            return None
        msg = get_fleet_selection_store().is_identity_conflicted(clean)
        if msg:
            return {"ok": False, "success": False, "http_used": True, "code": "IDENTITY_CONFLICT", "msg": msg}
        return None

    def send_command(
        self, target: str, raw_command: str, robot_ip: str = "", port: Optional[int] = None, exit_nav: bool = False,
        teleop_meta: Optional[Dict[str, Any]] = None, timeout_override: Optional[float] = None,
    ) -> Dict[str, Any]:
        parts = [p.strip() for p in (raw_command or "").split(",") if p.strip()]
        cmd = parts[0] if parts else raw_command
        params = parts[1:] if len(parts) > 1 else []
        blocked = self._check_identity_conflict(target, cmd)
        if blocked is not None:
            return blocked
        ip, use_port = self.resolve_endpoint(target, robot_ip, port)
        if not ip:
            return {"ok": False, "success": False, "http_used": True, "target": target, "msg": f"机器人 [{target}] 未配置设备地址"}
        resp = self.client.send_command(
            ip, target, cmd, params, port=use_port, exit_nav=bool(exit_nav),
            timeout_override=timeout_override, teleop_meta=teleop_meta,
        )
        return {
            "ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code,
            "endpoint": resp.endpoint, "target": target, "robot_ip": ip, "port": use_port,
            "command": raw_command, "msg": resp.message, "data": resp.data,
        }

    def send_command_multi(
        self,
        target_str: str,
        raw_command: str,
        robot_ip: str = "",
        port: Optional[int] = None,
        targets_map: Optional[Dict[str, Any]] = None,
        exit_nav: bool = False,
        teleop_meta: Optional[Dict[str, Any]] = None,
        timeout_override: Optional[float] = None,
    ) -> Dict[str, Any]:
        tmap = targets_map or {}
        self._seed_registry_from_targets_map(tmap, target_str)
        targets = [t.strip().upper() for t in (target_str or "").split(",") if t.strip()]
        if "NONE" in targets:
            return {"ok": False, "success": False, "http_used": True, "msg": "请先勾选至少一台目标机器人"}
        if not targets or targets == ["ALL"]:
            targets = [r["id"] for r in self._fleet_robots] or (["A"] if robot_ip or self.active_robot_ip else [])
        if not targets:
            return {"ok": False, "success": False, "http_used": True, "msg": "尚未添加或选择任何机器人"}

        cmd_head = (raw_command or "").strip().upper().split(",", 1)[0]
        if cmd_head not in ("STOP", "EMERGENCY", "PASSIVE", "RELEASE", "CLEAR_ESTOP", "STATUS"):
            conflict_msg = get_fleet_selection_store().is_identity_conflicted(",".join(targets))
            if conflict_msg:
                return {"ok": False, "success": False, "http_used": True, "code": "IDENTITY_CONFLICT", "msg": conflict_msg}

        reg_map = self._reg_robots_map()
        eff_timeout = timeout_override if timeout_override is not None else (1.2 if teleop_meta else None)

        def _send_one(tgt: str, use_backend_only: bool = False) -> Dict[str, Any]:
            ip, p = (
                self.resolve_endpoint(tgt, robot_ip, port, allow_active_fallback=False)
                if use_backend_only
                else self._resolve_target_from_map(tgt, tmap, robot_ip, port, reg_map)
            )
            if not ip:
                return {"ok": False, "success": False, "http_used": True, "target": tgt, "robot_ip": "", "port": p, "msg": f"机器人 [{tgt}] 未配置设备地址"}
            return self.send_command(
                tgt, raw_command, robot_ip=ip, port=p, exit_nav=bool(exit_nav),
                teleop_meta=teleop_meta, timeout_override=eff_timeout,
            )

        def _direct_send() -> Dict[str, Any]:
            if len(targets) == 1:
                receipts = [_send_one(targets[0], False)]
            else:
                receipts = list(self._cmd_pool.map(lambda t: _send_one(t, False), targets))
            failed = [
                r["target"] for r in receipts
                if not r.get("ok") and r.get("status_code", 0) == 0 and "timed out" not in str(r.get("msg", "")).lower()
            ]
            rebound = {} if teleop_meta else (self.auto_rebind_stale_robots(missing_ids=failed) if failed else {})
            if rebound:
                receipts = [_send_one(r["target"], True) if r["target"] in rebound else r for r in receipts]
            ok_cnt = sum(1 for r in receipts if r.get("ok"))
            summary = "; ".join(f"{r['target']}@{r.get('robot_ip') or '?'}:{r['msg']}" for r in receipts)
            return {
                "ok": ok_cnt > 0, "success": ok_cnt > 0, "all_ok": ok_cnt == len(receipts),
                "http_used": True, "target": ",".join(targets), "command": raw_command,
                "ok_count": ok_cnt, "total_count": len(receipts), "results": receipts, "msg": summary,
                "fleet": list(self._fleet_robots), "rebound": rebound,
            }

        cmd_parts = [p.strip() for p in (raw_command or "").split(",") if p.strip()]
        if cmd_head == "DANCE" and len(targets) >= 2 and len(cmd_parts) >= 2:
            ep_list: List[tuple[str, str, int]] = []
            for tgt in targets:
                ep_ip, ep_port = self._resolve_target_from_map(tgt, tmap, robot_ip, port, reg_map)
                if not ep_ip:
                    return _direct_send()
                ep_list.append((tgt, ep_ip, ep_port))
            sync_res = get_sync_action_scheduler().dispatch_sync_dance(
                ep_list, cmd_parts[1], client=self.client, fallback_fn=_direct_send,
            )
            sync_res.setdefault("fleet", list(self._fleet_robots))
            sync_res.setdefault("rebound", {})
            return sync_res

        return _direct_send()

    def fetch_dance_list(self, robot_ip: str = "", port: Optional[int] = None) -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint("", robot_ip, port)
        if not ip:
            return {"ok": False, "success": False, "http_used": True, "groups": [], "total_count": 0, "msg": "未配置设备地址"}
        resp = self.client.fetch_actions(ip, port=use_port)
        groups = list(resp.data.get("groups") or [])
        total = int(resp.data.get("total_count", sum(len(g.get("items", [])) for g in groups)))
        return {
            "ok": resp.ok, "success": resp.ok, "http_used": True, "groups": groups,
            "total_count": total, "raw": str(resp.data.get("raw", "")), "msg": resp.message,
        }

    def fetch_dance_list_multi(
        self, target_str: str = "", robot_ip: str = "", targets_map: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        targets = [t.strip().upper() for t in (target_str or "").split(",") if t.strip() and t.strip().upper() != "ALL"]
        if not targets:
            return self.fetch_dance_list(robot_ip=robot_ip)
        tmap = targets_map or {}
        reg_map = self._reg_robots_map()
        per_groups: Dict[str, List[Dict[str, Any]]] = {}
        per_counts: Dict[str, int] = {}
        errors: Dict[str, str] = {}
        failed_targets: List[str] = []
        rebound: Dict[str, Dict[str, Any]] = {}

        def _try_target(tgt: str, prefer_backend: bool = False) -> Tuple[str, Optional[List[Dict[str, Any]]], Optional[int], Optional[Dict[str, Any]], str]:
            meta = {} if prefer_backend else (tmap.get(tgt) or {})
            tmap_ip = str(meta.get("ip", "")).strip() if isinstance(meta, dict) else ""
            if prefer_backend:
                use_ip, use_port = self.resolve_endpoint(tgt, robot_ip, allow_active_fallback=False)
            else:
                use_ip, use_port = self._resolve_target_from_map(tgt, tmap, robot_ip, None, reg_map)
            if not use_ip:
                return tgt, None, None, None, f"{tgt} 未配置 IP"
            res = self.fetch_dance_list(use_ip, port=use_port)
            if res.get("ok"):
                rb = {"old_ip": tmap_ip, "ip": use_ip, "port": use_port} if (not prefer_backend and tgt in reg_map and tmap_ip and use_ip != tmap_ip) else None
                return tgt, res["groups"], res["total_count"], rb, ""
            return tgt, None, None, None, f"{tgt}@{use_ip}: {res.get('msg')}"

        with ThreadPoolExecutor(max_workers=min(32, max(1, len(targets)))) as pool:
            probe_out = list(pool.map(lambda t: _try_target(t, False), targets))
        for tgt, groups, total_cnt, rb, err_msg in probe_out:
            if groups is not None and total_cnt is not None:
                per_groups[tgt] = groups
                per_counts[tgt] = total_cnt
                if rb is not None:
                    rebound[tgt] = rb
            else:
                errors[tgt] = err_msg
                failed_targets.append(tgt)

        if failed_targets:
            new_binds = self.auto_rebind_stale_robots(missing_ids=failed_targets)
            if new_binds:
                rebound.update(new_binds)
                retry_ids = [tgt for tgt in failed_targets if tgt in new_binds]
                if retry_ids:
                    with ThreadPoolExecutor(max_workers=min(32, len(retry_ids))) as pool:
                        retry_out = list(pool.map(lambda t: _try_target(t, True), retry_ids))
                    for tgt, groups, total_cnt, _rb, err_msg in retry_out:
                        if groups is not None and total_cnt is not None:
                            per_groups[tgt] = groups
                            per_counts[tgt] = total_cnt
                            errors.pop(tgt, None)
                        else:
                            errors[tgt] = err_msg

        pool_engine = get_common_action_pool()
        for tgt, gs in per_groups.items():
            pool_engine.update_robot_actions(tgt, gs)

        if not per_groups:
            pool_res = pool_engine.compute_common_pool(targets, online_ids=set())
            if pool_res["groups"]:
                return {
                    "ok": True, "success": True, "http_used": True, "groups": pool_res["groups"],
                    "total_count": pool_res["total_count"], "per_robot_counts": pool_res["per_robot_counts"],
                    "offline_cached_robots": pool_res["offline_cached_robots"],
                    "offline_uncached_robots": pool_res["offline_uncached_robots"],
                    "compatibility_warnings_count": pool_res["compatibility_warnings_count"],
                    "msg": f"使用离线缓存动作 ({pool_res['total_count']} 项)",
                    "fleet": list(self._fleet_robots), "rebound": rebound,
                }
            return {
                "ok": False, "success": False, "http_used": True, "groups": [],
                "total_count": 0, "per_robot_counts": per_counts,
                "offline_cached_robots": [], "offline_uncached_robots": targets,
                "msg": "; ".join(errors.values()) or "未获取到任何在线机器人动作列表",
                "fleet": list(self._fleet_robots), "rebound": rebound,
            }

        pool_res = pool_engine.compute_common_pool(targets, online_ids=set(per_groups.keys()), trigger_reason="http_dance_list")
        return {
            "ok": pool_res["total_count"] > 0 or not pool_res["offline_uncached_robots"],
            "success": pool_res["total_count"] > 0 or not pool_res["offline_uncached_robots"],
            "http_used": True,
            "groups": pool_res["groups"],
            "total_count": pool_res["total_count"],
            "per_robot_counts": {**pool_res["per_robot_counts"], **per_counts},
            "offline_cached_robots": pool_res["offline_cached_robots"],
            "offline_uncached_robots": pool_res["offline_uncached_robots"],
            "compatibility_warnings_count": pool_res["compatibility_warnings_count"],
            "msg": pool_res["message"] if len(targets) > 1 else "同步成功",
            "fleet": list(self._fleet_robots),
            "rebound": rebound,
        }

    def get_clock_sync_status(self, target_str: str = "", force: bool = False) -> Dict[str, Any]:
        """Measure/return LAN application-layer clock offset and skew per selected/configured robot."""
        targets = [t.strip().upper() for t in (target_str or "").split(",") if t.strip() and t.strip().upper() != "ALL"]
        reg_map = self._reg_robots_map()
        if not targets:
            targets = [tid for tid, (ip, _) in reg_map.items() if ip]
        ep_list: List[tuple[str, str, int]] = []
        for tid in targets:
            ip, port = self.resolve_endpoint(tid, allow_active_fallback=False)
            if ip:
                ep_list.append((tid, ip, port))
        samples = get_clock_sync_service().ensure_synced_multi(ep_list, force=bool(force)) if ep_list else {}
        return {"success": True, "ok": True, "robots": {k: v.to_dict() for k, v in samples.items()}}

    def sync_robot_wifi_ip(self, robot_id: str = "", wifi_ip: str = "", port: Optional[int] = None, auto_select: bool = False) -> Dict[str, Any]:
        """将探测/配网得到的最新机载无线 IP 动态绑定至对应机器人并持久化。"""
        clean_ip = (wifi_ip or "").strip()
        if not clean_ip or clean_ip.startswith("127.") or is_wired_mgmt_ip(clean_ip):
            return {"ok": False, "skipped": True, "message": "忽略空 IP 或有线管理段 IP"}
        probe_port = int(port or self.registry.resolve_port_for_ip(clean_ip) or self.default_port)
        rid = (robot_id or "").strip().upper()
        if not rid or rid == "ALL":
            try:
                resp = RobotHttpClient(timeout_s=1.0).health(clean_ip, port=probe_port)
                if resp.ok and isinstance(resp.data, dict) and resp.data.get("robot_id"):
                    cand_rid = str(resp.data.get("robot_id", "")).strip().upper()
                    if cand_rid and cand_rid not in ("ALL", "UNCONFIGURED"):
                        rid = cand_rid
            except Exception:
                pass
        if not rid or rid in ("ALL", "UNCONFIGURED"):
            rid = self._fleet_robots[0]["id"] if len(self._fleet_robots) == 1 else "A"
        return self.set_robot_endpoint(rid, clean_ip, port, auto_select=auto_select)

    @staticmethod
    def _is_usable_wifi_lan_ip(ip: str, iface_name: str = "") -> bool:
        return is_usable_wifi_lan_ip(ip, iface_name)

    def _detect_wifi_lan_prefixes(self) -> List[str]:
        try:
            from backend.network_manager import network_manager
            nics = network_manager.get_local_interfaces() or []
        except Exception:
            nics = []
        return detect_wifi_lan_prefixes(nics)

    @classmethod
    def _detect_wifi_lan_prefix(cls) -> str:
        prefixes = cls()._detect_wifi_lan_prefixes()
        return prefixes[0] if prefixes else "192.168.1."

    def _probe_wired_wifi_hint(self, port: int) -> Optional[str]:
        """尝试从有线口获取下位机当前真实 wlan0 Wi-Fi IP。"""
        return _shared_probe_hint(port=port, client_factory=lambda t: RobotHttpClient(timeout_s=t))

    def scan_lan_http_robots(
        self, subnet: str = "", port: Optional[int] = None, auto_sync_fleet: bool = False,
    ) -> Dict[str, Any]:
        return _shared_scan_lan(
            registry=self.registry,
            subnet=subnet,
            port=port,
            auto_sync_fleet=auto_sync_fleet,
            prefixes_fn=self._detect_wifi_lan_prefixes,
            wired_hint_fn=self._probe_wired_wifi_hint,
            client_factory=lambda t: RobotHttpClient(timeout_s=t),
        )

    def _candidate_probe_ports(self, wanted_ids: Optional[set] = None) -> List[int]:
        return self.registry.candidate_ports(wanted_ids)

    def auto_rebind_stale_robots(
        self, missing_ids: Optional[List[str]] = None, force: bool = False,
    ) -> Dict[str, Dict[str, Any]]:
        """当缓存 IP 超时不可达时，自动按有线提示 -> 局域网扫描重绑定机器人最新 Wi-Fi IP。"""
        return _shared_auto_rebind(
            registry=self.registry,
            missing_ids=missing_ids,
            force=force,
            wired_hint_fn=self._probe_wired_wifi_hint,
            scan_fn=lambda p: self.scan_lan_http_robots(port=p, auto_sync_fleet=False),
            client_factory=lambda t: RobotHttpClient(timeout_s=t),
        )

    def deploy_dance_zip(self, zip_path: str, robot_ip: str = "") -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint("", robot_ip)
        if not ip:
            return {"ok": False, "http_used": False, "status_code": 0, "msg": "未配置设备地址"}
        p = Path(zip_path)
        if not p.exists():
            return {"ok": False, "http_used": True, "status_code": 0, "msg": f"本地文件不存在: {zip_path}"}
        resp = self.client.deploy_dance_zip(ip, p.read_bytes(), port=use_port)
        return {"ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code, "msg": resp.message, "data": resp.data}

    def precheck(self, robot_ip: str = "") -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint("", robot_ip)
        if not ip:
            return {"ok": False, "http_used": False, "status_code": 0, "msg": "未配置设备地址"}
        resp = self.client.system_precheck(ip, port=use_port)
        return {"ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code, "data": resp.data, "msg": resp.message}

    def get_machine_id(self, robot_ip: str = "") -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint("", robot_ip)
        if not ip:
            return {"ok": False, "http_used": False, "status_code": 0, "msg": "未配置设备地址"}
        resp = self.client.fetch_machine_id(ip, port=use_port)
        mid = str(resp.data.get("machine_id") or resp.data.get("digest") or "")
        return {"ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code, "machine_id": mid, "data": resp.data, "msg": resp.message}

    def set_robot_id(self, robot_id: str, robot_ip: str = "") -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint("", robot_ip)
        if not ip:
            return {"ok": False, "http_used": False, "status_code": 0, "msg": "未配置设备地址"}
        resp = self.client.set_robot_id(ip, robot_id, port=use_port)
        return {"ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code, "msg": resp.message, "data": resp.data}

    def get_control_state(
        self, target: str = "", robot_ip: str = "", port: Optional[int] = None, sync: bool = False,
    ) -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint(target, robot_ip, port)
        if not ip:
            return {"ok": False, "success": False, "http_used": True, "msg": "未配置设备地址"}
        resp = self.client.get_control_state(ip, sync=sync, port=use_port)
        return {"ok": resp.ok, "success": resp.ok, "http_used": True, "robot_ip": ip, "port": use_port, "data": resp.data, "msg": resp.message}

    def send_posture(
        self, target: str, posture: str, robot_ip: str = "", port: Optional[int] = None, wait_ready: bool = False,
    ) -> Dict[str, Any]:
        blocked = self._check_identity_conflict(target, posture)
        if blocked is not None:
            return blocked
        ip, use_port = self.resolve_endpoint(target, robot_ip, port)
        if not ip:
            return {"ok": False, "success": False, "http_used": True, "msg": f"机器人 [{target or '?'}] 未配置设备地址"}
        resp = self.client.send_posture(ip, posture, wait_ready=wait_ready, port=use_port)
        return {"ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code, "data": resp.data, "msg": resp.message}

    def send_velocity(self, target: str, payload: Dict[str, Any], robot_ip: str = "", port: Optional[int] = None) -> Dict[str, Any]:
        blocked = self._check_identity_conflict(target, "MOVE")
        if blocked is not None:
            return blocked
        ip, use_port = self.resolve_endpoint(target, robot_ip, port)
        if not ip:
            return {"ok": False, "success": False, "http_used": True, "msg": f"机器人 [{target or '?'}] 未配置设备地址"}
        resp = self.client.send_velocity(ip, payload, port=use_port)
        return {"ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code, "data": resp.data, "msg": resp.message}

    def send_dance(self, target: str, alias: str, robot_ip: str = "", port: Optional[int] = None) -> Dict[str, Any]:
        blocked = self._check_identity_conflict(target, "DANCE")
        if blocked is not None:
            return blocked
        ip, use_port = self.resolve_endpoint(target, robot_ip, port)
        if not ip:
            return {"ok": False, "success": False, "http_used": True, "msg": f"机器人 [{target or '?'}] 未配置设备地址"}
        resp = self.client.send_dance(ip, alias, port=use_port)
        return {"ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code, "data": resp.data, "msg": resp.message}

    def send_stop(
        self, target: str = "", emergency: bool = False, robot_ip: str = "", port: Optional[int] = None,
        targets_map: Optional[Dict[str, Any]] = None, teleop_meta: Optional[Dict[str, Any]] = None,
        timeout_override: Optional[float] = None,
    ) -> Dict[str, Any]:
        tmap = targets_map or {}
        self._seed_registry_from_targets_map(tmap, target)
        raw_tgt = (target or "").strip().upper()
        reg_map = self._reg_robots_map()
        if ("," in raw_tgt) or raw_tgt == "ALL" or len(tmap) > 1:
            targets = [t.strip().upper() for t in raw_tgt.split(",") if t.strip() and t.strip().upper() != "ALL"]
            if not targets:
                targets = list(tmap.keys()) or [r["id"] for r in self._fleet_robots] or (["A"] if robot_ip or self.active_robot_ip else [])
            if not targets:
                return {"ok": False, "success": False, "http_used": True, "msg": "尚未添加或选择任何机器人", "fleet": list(self._fleet_robots)}

            eff_stop_timeout = timeout_override if timeout_override is not None else (1.5 if teleop_meta else None)

            def _stop_one(tgt: str) -> Dict[str, Any]:
                ip, use_port = self._resolve_target_from_map(tgt, tmap, robot_ip, port, reg_map)
                if not ip:
                    return {"target": tgt, "ok": False, "success": False, "http_used": True, "msg": f"机器人 [{tgt}] 未配置设备地址"}
                res = self.send_stop(
                    tgt, emergency=emergency, robot_ip=ip, port=use_port,
                    teleop_meta=teleop_meta, timeout_override=eff_stop_timeout,
                )
                return {"target": tgt, **res}

            stop_pool = self._estop_pool if emergency else self._cmd_pool
            results = [_stop_one(targets[0])] if len(targets) == 1 else list(stop_pool.map(_stop_one, targets))
            ok_cnt = sum(1 for r in results if r.get("ok"))
            summary = "; ".join(f"{r['target']}: {r.get('msg', '')}" for r in results)
            return {
                "ok": ok_cnt > 0, "success": ok_cnt > 0, "all_ok": ok_cnt == len(results),
                "http_used": True, "target": ",".join(targets), "ok_count": ok_cnt,
                "total_count": len(results), "results": results, "msg": summary,
                "fleet": list(self._fleet_robots),
            }
        ip, use_port = self._resolve_target_from_map(raw_tgt, tmap, robot_ip, port, reg_map)
        if not ip:
            return {"ok": False, "success": False, "http_used": True, "msg": f"机器人 [{target or '?'}] 未配置设备地址", "fleet": list(self._fleet_robots)}
        resp = self.client.send_stop(
            ip, emergency=emergency, port=use_port, timeout_override=timeout_override, teleop_meta=teleop_meta,
        )
        return {
            "ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code,
            "data": resp.data, "msg": resp.message, "fleet": list(self._fleet_robots),
        }

    def send_global_estop_all(self, frames: int = 3, interval_s: float = 0.03) -> Dict[str, Any]:
        """Unconditionally send multi-frame emergency stop to ALL configured robots regardless of selection."""
        robots = [r for r in self.registry.get_robots() if str(r.get("ip") or "").strip()]
        if not robots:
            return {"ok": False, "success": False, "total_count": 0, "ok_count": 0, "results": [], "msg": "尚未配置任何机器人"}
        bus = get_receipt_bus()

        def _estop_one(item: Dict[str, Any]) -> Dict[str, Any]:
            rid = str(item.get("id") or "A").strip().upper()
            ip = str(item.get("ip") or "").strip()
            port = int(item.get("port") or self.default_port)
            last_resp = None
            any_ok = False
            for idx in range(max(1, int(frames))):
                resp = self.client.send_stop(ip, emergency=True, port=port, timeout_override=1.8, latch_estop=True)
                last_resp = resp
                any_ok = any_ok or bool(resp.ok)
                if idx + 1 < int(frames) and interval_s > 0:
                    time.sleep(interval_s)
            msg = str(last_resp.message if last_resp else "未发送")
            bus.emit(
                robot_id=rid, robot_ip=ip, category="SAFETY",
                level="SUCCESS" if any_ok else "ERROR",
                code="GLOBAL_ESTOP" if any_ok else "GLOBAL_ESTOP_FAIL",
                message=f"全局急停已触达 ({msg})" if any_ok else f"全局急停失败 ({msg})",
            )
            return {
                "target": rid, "robot_ip": ip, "port": port, "ok": any_ok,
                "status_code": int(last_resp.status_code if last_resp else 0), "msg": msg,
            }

        results = list(self._estop_pool.map(_estop_one, robots))
        ok_cnt = sum(1 for r in results if r.get("ok"))
        summary = "; ".join(f"{r['target']}: {'已急停' if r.get('ok') else r.get('msg')}" for r in results)
        return {
            "ok": ok_cnt > 0, "success": ok_cnt > 0, "all_ok": ok_cnt == len(results),
            "ok_count": ok_cnt, "total_count": len(results), "results": results, "msg": summary,
        }

    def clear_estop(self, target_str: str = "", targets_map: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Clear latched ESTOP_LOCKED across specified or all configured robots."""
        tmap = targets_map or {}
        reg_map = self._reg_robots_map()
        targets = [t.strip().upper() for t in (target_str or "").split(",") if t.strip() and t.strip().upper() != "ALL"]
        if not targets:
            targets = list(reg_map.keys()) or list(tmap.keys())
        if not targets:
            return {"ok": False, "success": False, "msg": "尚未配置任何机器人"}
        bus = get_receipt_bus()

        def _clear_one(tgt: str) -> Dict[str, Any]:
            ip, port = self._resolve_target_from_map(tgt, tmap, "", None, reg_map)
            if not ip:
                return {"target": tgt, "ok": False, "msg": f"机器人 [{tgt}] 未配置 IP"}
            resp = self.client.clear_estop(ip, port=port)
            bus.emit(
                robot_id=tgt, robot_ip=ip, category="SAFETY",
                level="INFO" if resp.ok else "WARN",
                code="CLEAR_ESTOP" if resp.ok else "CLEAR_ESTOP_FAIL",
                message=resp.message,
            )
            return {"target": tgt, "robot_ip": ip, "ok": resp.ok, "msg": resp.message}

        with ThreadPoolExecutor(max_workers=min(32, max(1, len(targets)))) as pool:
            results = list(pool.map(_clear_one, targets))
        ok_cnt = sum(1 for r in results if r.get("ok"))
        return {
            "ok": ok_cnt > 0, "success": ok_cnt > 0, "ok_count": ok_cnt,
            "total_count": len(results), "results": results,
            "msg": "; ".join(f"{r['target']}: {r['msg']}" for r in results),
        }

    def get_processes(self, robot_ip: str = "") -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint("", robot_ip)
        if not ip:
            return {"ok": False, "connected": False, "http_used": False, "status_code": 0}
        resp = self.client.get_processes(ip, port=use_port)
        procs = resp.data.get("processes", {})
        g1_on = bool(resp.data.get("g1_ctrl_running", procs.get("g1_ctrl_vsis", False)))
        lora_on = bool(resp.data.get("lora_recv_running", procs.get("lora_recv_group", False)))
        http_on = bool(resp.data.get("http_agent_running", resp.ok))
        return {
            "ok": resp.ok, "success": resp.ok, "connected": resp.ok, "http_used": True, "status_code": resp.status_code,
            "processes": procs, "g1_ctrl_running": g1_on, "lora_recv_running": lora_on,
            "http_agent_running": http_on, "all_running": g1_on, "data": resp.data, "msg": resp.message,
        }

    def control_processes(self, action: str, robot_ip: str = "") -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint("", robot_ip)
        if not ip:
            return {"ok": False, "http_used": False, "status_code": 0, "msg": "未配置设备地址"}
        resp = self.client.control_processes(ip, action, port=use_port)
        return {"ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code, "msg": resp.message, "data": resp.data}

    def get_docker_status(self, robot_ip: str = "") -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint("", robot_ip)
        if not ip:
            return {"ok": False, "http_used": False, "status_code": 0, "msg": "未配置设备地址"}
        resp = self.client.get_docker_status(ip, port=use_port)
        return {"ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code, "data": resp.data, "msg": resp.message}

    def control_container(self, action: str, container_name: str = "vsis_g1", robot_ip: str = "") -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint("", robot_ip)
        if not ip:
            return {"ok": False, "http_used": False, "status_code": 0, "msg": "未配置设备地址"}
        resp = self.client.control_container(ip, action, container_name=container_name, port=use_port)
        return {"ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code, "msg": resp.message, "data": resp.data}

    def find_online_http_endpoint(
        self, preferred_ip: str = "", preferred_port: Optional[int] = None,
    ) -> tuple[str, int, Dict[str, Any]]:
        """Probe preferred, active, selected, and remaining fleet robots in order and return the first online HTTP node."""
        candidates: List[tuple[str, int]] = []
        seen_ips: set[str] = set()
        robots = self.registry.get_robots()
        by_id = {str(r.get("id") or "").strip().upper(): r for r in robots if isinstance(r, dict)}
        by_ip = {str(r.get("ip") or "").strip(): r for r in robots if isinstance(r, dict) and str(r.get("ip") or "").strip()}

        def _add(cand_ip: str, cand_port: Optional[int] = None) -> None:
            cip = str(cand_ip or "").strip()
            if not cip or cip in seen_ips:
                return
            seen_ips.add(cip)
            rec = by_ip.get(cip)
            prt = int(cand_port or (rec.get("port") if rec else None) or self.default_port)
            candidates.append((cip, prt))

        _add(preferred_ip, preferred_port)
        _add(self.active_robot_ip, None)
        for sid in self.registry.get_selected():
            rec = by_id.get(str(sid or "").strip().upper())
            if rec:
                _add(str(rec.get("ip") or ""), rec.get("port"))
        for rec in robots:
            _add(str(rec.get("ip") or ""), rec.get("port"))

        if not candidates:
            return "", self.default_port, {"ok": False, "online": False, "ip": "", "port": self.default_port, "msg": "未配置无线 Wi-Fi IP"}

        if len(candidates) == 1:
            c_ip, c_port = candidates[0]
            h0 = self.check_health(c_ip, c_port)
            if h0.get("online") and self.active_robot_ip != c_ip:
                self.active_robot_ip = c_ip
            return c_ip, c_port, h0

        with ThreadPoolExecutor(max_workers=min(32, max(1, len(candidates)))) as pool:
            health_list = list(pool.map(lambda item: self.check_health(item[0], item[1]), candidates))
        for (cand_ip, cand_port), health in zip(candidates, health_list):
            if health.get("online"):
                if self.active_robot_ip != cand_ip:
                    self.active_robot_ip = cand_ip
                return cand_ip, cand_port, health
        c0_ip, c0_port = candidates[0]
        return c0_ip, c0_port, health_list[0]

    def startup_check(self, robot_ip: str = "", allow_fleet_fallback: bool = True) -> Dict[str, Any]:
        clean_ip = (robot_ip or "").strip()
        if not allow_fleet_fallback:
            if not clean_ip:
                return {"ok": False, "connected": False, "http_used": False, "host": "", "port": self.default_port}
            use_port = int(self.registry.resolve_port_for_ip(clean_ip) or self.default_port)
            ip, health = clean_ip, self.check_health(clean_ip, use_port)
        else:
            ip, use_port, health = self.find_online_http_endpoint(preferred_ip=clean_ip)
        if not ip or not health.get("online"):
            return {"ok": False, "connected": False, "http_used": bool(ip), "host": ip, "port": use_port}
        lic = self.get_license_status(ip)
        proc = self.get_processes(ip)
        docker = self.get_docker_status(ip)
        docker_data = docker.get("data") or {}
        has_lic = bool(lic.get("has_license"))
        lic_valid = bool(lic.get("license_valid"))
        ctrl_on = bool(proc.get("g1_ctrl_running"))
        lora_on = bool(proc.get("lora_recv_running"))
        # HTTP :8090 运行在容器 vsis_g1 内部，只要 HTTP 在线容器即必然运行中（不依赖宿主机 :8091 桥接）
        cont_on = True
        udp_ok = bool((health.get("motion_udp") or {}).get("reachable"))
        deployment_ready = bool(has_lic and lic_valid and cont_on and ctrl_on)
        return {
            "ok": True, "connected": True, "transport": "WIFI_HTTP", "http_used": True,
            "host": ip, "port": use_port, "username": "http", "latency_ms": health.get("latency_ms", 0.0),
            "first_time": not deployment_ready, "deployment_ready": deployment_ready,
            "udp_reachable": udp_ok,
            "has_license": has_lic, "license_valid": lic_valid,
            "machine_id": lic.get("machine_id", ""),
            "license_data": lic.get("license_data", {}),
            "is_container_running": cont_on, "is_ctrl_running": ctrl_on, "is_lora_running": lora_on,
            "autostart_configured": bool(docker_data.get("autostart_configured", False)),
            "lower_autostart_configured": bool(docker_data.get("lower_autostart_configured", False)),
            "auto_detecting": False, "auto_status_msg": "设备在线",
        }

    def get_license_status(self, robot_ip: str = "") -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint("", robot_ip)
        if not ip:
            return {"ok": False, "http_used": False}
        resp = self.client.fetch_license_status(ip, port=use_port)
        license_data = resp.data
        has_license = bool(license_data.get("present"))
        # W-4: license_valid 不再降级为文件存在性——取实机机器码与授权 machine_id / prefix 比对
        license_valid = False
        actual_mid = ""
        msg = resp.message
        if has_license:
            lic_mid = str(license_data.get("machine_id") or license_data.get("machine_id_prefix") or "").strip().lower()
            mid_resp = self.client.fetch_machine_id(ip, port=use_port)
            actual_mid = str(mid_resp.data.get("machine_id") or mid_resp.data.get("digest") or "").strip().lower() if mid_resp.ok else ""
            if actual_mid and lic_mid and (actual_mid == lic_mid or actual_mid.startswith(lic_mid) or lic_mid.startswith(actual_mid)):
                license_valid = True
            elif not actual_mid:
                msg = f"{msg}；机器码不可得，无法核验授权有效性"
            elif not lic_mid:
                msg = f"{msg}；授权文件缺少机器码，无法核验授权有效性"
            else:
                msg = f"{msg}；实机机器码与授权不匹配，授权未生效"
        return {
            "ok": resp.ok, "success": resp.ok, "http_used": True, "connected": resp.status_code > 0,
            "has_license": has_license, "license_valid": license_valid,
            "machine_id": actual_mid,
            "license_data": license_data, "msg": msg,
        }

    def deploy_license(self, content: str | Dict[str, Any], robot_ip: str = "") -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint("", robot_ip)
        if not ip:
            return {"ok": False, "http_used": False, "status_code": 0, "msg": "未配置设备地址"}
        resp = self.client.deploy_license(ip, content, port=use_port)
        return {"ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code, "msg": resp.message, "data": resp.data}

    def fetch_logs(self, log_type: str = "sec_run", lines: int = 200, container: str = "vsis_g1", robot_ip: str = "") -> Dict[str, Any]:
        ip, use_port = self.resolve_endpoint("", robot_ip)
        if not ip:
            return {"ok": False, "http_used": False, "status_code": 0, "msg": "未配置设备地址"}
        resp = self.client.fetch_logs(ip, log_type=log_type, lines=lines, container=container, port=use_port)
        log_lines = list(resp.data.get("lines") or [])
        raw_text = str(resp.data.get("raw_text") or "\n".join(log_lines))
        from backend.log_diagnostics import log_diagnostics
        diags = log_diagnostics.analyze_log(raw_text) if (resp.ok and raw_text) else []
        avail_containers = None
        if log_type == "container" and resp.ok:
            docker = self.get_docker_status(ip)
            raw_c = (docker.get("data") or {}).get("containers") if docker.get("ok") else None
            if isinstance(raw_c, list) and raw_c:
                avail_containers = [
                    {
                        "name": str(c.get("name", "")),
                        "image": str(c.get("image", "")),
                        "is_running": str(c.get("status", "")).lower().startswith("up"),
                        "status": "运行中" if str(c.get("status", "")).lower().startswith("up") else "已停止",
                    }
                    for c in raw_c if isinstance(c, dict) and c.get("name")
                ]
        out: Dict[str, Any] = {
            "ok": resp.ok, "success": resp.ok, "http_used": True, "status_code": resp.status_code,
            "lines": log_lines, "raw_text": raw_text,
            "target_container": str(resp.data.get("target_container") or container),
            "diagnostics": diags, "msg": resp.message,
        }
        if avail_containers is not None:
            out["available_containers"] = avail_containers
        return out


http_lower_bridge = HttpLowerBridge()
