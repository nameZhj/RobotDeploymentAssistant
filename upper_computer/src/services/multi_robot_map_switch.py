# @file: src/services/multi_robot_map_switch.py
# @brief: Self-healing AB->AC multi-robot map switch coordinator with backfill, atomic switch, and formation relocalization.
# @exports: build_formation_preset_poses, MultiRobotMapSwitchCoordinator, get_map_switch_coordinator

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import math
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from src.network.fleet_selection_store import get_fleet_selection_store
from src.protocol.receipt_bus import get_receipt_bus
from src.services.cas_hmd_dispatcher import CasHmdDispatcher, _http_json, get_cas_hmd_dispatcher
from src.services.host_cas_map_store import sanitize_map_id


def build_formation_preset_poses(
    target_ids: List[str],
    tracks: Optional[List[Any]] = None,
    min_sep_m: float = 0.8,
) -> Dict[str, Dict[str, float]]:
    """Build collision-free per-robot preset initial poses guaranteeing pairwise distance >= min_sep_m."""
    clean_ids = [str(x or "").strip().upper() for x in target_ids if str(x or "").strip()]
    tr_by_id = {str(getattr(t, "target_id", "") or "").strip().upper(): t for t in (tracks or ())}
    min_sep = max(0.8, float(min_sep_m))
    placed: List[Tuple[str, float, float, float]] = []
    for idx, rid in enumerate(clean_ids):
        tr = tr_by_id.get(rid)
        x = float(getattr(tr, "init_x", idx * min_sep) if tr is not None else idx * min_sep)
        y = float(getattr(tr, "init_y", 0.0) if tr is not None else 0.0)
        yaw = float(getattr(tr, "init_yaw", 1.5708) if tr is not None else 1.5708)
        while any(math.hypot(x - px, y - py) < min_sep - 1e-6 for _, px, py, _ in placed):
            x = round(x + min_sep * 1.25, 3)
        placed.append((rid, round(x, 3), round(y, 3), round(yaw, 4)))
    return {rid: {"x": x, "y": y, "yaw": yaw} for rid, x, y, yaw in placed}


class MultiRobotMapSwitchCoordinator:
    """Coordinates 4-stage multi-robot map switch: preflight probe, missing backfill, atomic switch, and reloc."""

    def __init__(self, dispatcher: Optional[CasHmdDispatcher] = None) -> None:
        self.dispatcher = dispatcher or get_cas_hmd_dispatcher()

    @staticmethod
    def _fleet_map(robots_override: Optional[List[Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
        rows = robots_override if robots_override is not None else get_fleet_selection_store().get_robots()
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows or []:
            rid = str(r.get("id") or "").strip().upper()
            ip = str(r.get("ip") or "").strip()
            if rid and ip:
                out[rid] = {"id": rid, "ip": ip, "port": int(r.get("port") or 8090)}
        return out

    def preflight_switch(
        self,
        map_id: str,
        selected_ids: Optional[List[str]] = None,
        *,
        display_name: str = "",
        local_pcd_path: Optional[Path] = None,
        robots_override: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Stage 1: Verify online health/state and silently probe target robots for missing/stale maps."""
        cid = sanitize_map_id(map_id)
        bus = get_receipt_bus()
        fleet = self._fleet_map(robots_override)
        raw_sel = selected_ids if selected_ids is not None else get_fleet_selection_store().get_selected_ids()
        targets_id = [str(s or "").strip().upper() for s in raw_sel if str(s or "").strip() and str(s).upper() != "ALL"]
        if not targets_id:
            targets_id = list(fleet.keys())
        targets = [fleet[r] for r in targets_id if r in fleet]

        blockers: List[str] = []
        conflicts = get_fleet_selection_store().get_all_identity_conflicts()
        for r in targets_id:
            if r not in fleet:
                blockers.append(f"[{r}] 未配置有效无线 IP")
            if r in conflicts:
                blockers.append(f"[{r}] 存在身份冲突(IP漂移)，请先在首页确认重绑")

        if local_pcd_path is not None and local_pcd_path.is_file() and not self.dispatcher.store.has_bundle(cid):
            self.dispatcher.store.index_local_pcd(cid, local_pcd_path, display_name=display_name or cid)
        hmf = self.dispatcher.store.get_manifest(cid) or {}
        exp_hash = str(hmf.get("logical_hash") or hmf.get("content_hash") or "")
        if not exp_hash:
            wire_h, seeders = self.dispatcher.discover_online_seeders(cid, fleet)
            exp_hash = str((seeders[0].get("logical_hash") or wire_h) if seeders else wire_h)

        def _check_health(tg: Dict[str, Any]) -> Tuple[str, int, Dict[str, Any]]:
            c, d = _http_json("GET", f"http://{tg['ip']}:{tg['port']}/api/v1/health", timeout_s=3.0)
            return tg["id"], c, d

        if targets:
            with ThreadPoolExecutor(max_workers=min(32, len(targets))) as pool:
                for rid, code, hd in pool.map(_check_health, targets):
                    if code != 200 or not hd.get("ok"):
                        blockers.append(f"[{rid}] 离线或无法连通")
                        continue
                    op = str(hd.get("operational_state") or "").upper()
                    if hd.get("estop_locked") or hd.get("safety_locked") or op in ("ESTOP_LOCKED", "MAPPING", "DANCING", "TASK_CHAIN"):
                        blockers.append(f"[{rid}] 当前状态 [{op or 'LOCKED'}] 不允许切换地图")

        matched_ids: List[str] = []
        missing_ids: List[str] = []
        probe_status: Dict[str, str] = {}
        if targets and exp_hash:
            matched_ids, need_rows, probe_status, _, _ = self.dispatcher._probe_targets(cid, exp_hash, targets)
            missing_ids = [r["id"] for r in need_rows]
            if missing_ids:
                bus.emit(
                    robot_id="FLEET", category="MAP", level="WARN", code="MAP_MISSING_DETECTED",
                    message=f"检测到已选机器人 [{','.join(missing_ids)}] 缺少地图「{display_name or cid}」或版本不一致，需自动补发后同步切换",
                )
        elif not exp_hash:
            blockers.append(f"全网均未发现可用地图 [{cid}] 归档或源码")

        return {
            "ok": len(blockers) == 0,
            "blockers": blockers,
            "map_id": cid,
            "display_name": display_name or cid,
            "expected_hash": exp_hash,
            "selected_ids": targets_id,
            "matched_ids": matched_ids,
            "missing_ids": missing_ids,
            "probe_status": probe_status,
        }

    def execute_self_healing_switch(
        self,
        preflight: Dict[str, Any],
        *,
        auto_backfill: bool = True,
        local_pcd_path: Optional[Path] = None,
        robots_override: Optional[List[Dict[str, Any]]] = None,
        allow_partial_switch: bool = False,
    ) -> Dict[str, Any]:
        """Stages 2-3: Backfill missing subset only via CAS-HMD, then atomically switch all ready robots."""
        cid = sanitize_map_id(str(preflight.get("map_id") or ""))
        display_name = str(preflight.get("display_name") or cid)
        exp_hash = str(preflight.get("expected_hash") or "")
        fleet = self._fleet_map(robots_override)
        matched = list(preflight.get("matched_ids") or [])
        missing = list(preflight.get("missing_ids") or [])
        bus = get_receipt_bus()

        if preflight.get("blockers"):
            return {"ok": False, "code": "PREFLIGHT_BLOCKED", "switched_ids": [], "failed_ids": list(preflight.get("selected_ids") or []), "needs_relocalization_ids": [], "message": "; ".join(preflight["blockers"])}

        backfill_res: Optional[Dict[str, Any]] = None
        ready_ids = list(matched)
        if missing:
            if not auto_backfill:
                return {"ok": False, "code": "MISSING_MAPS", "switched_ids": [], "failed_ids": missing, "needs_relocalization_ids": [], "message": f"[{','.join(missing)}] 缺少目标地图，已取消切图"}
            backfill_res = self.dispatcher.distribute(
                cid, missing, expected_hash=exp_hash, display_name=display_name,
                local_pcd_path=local_pcd_path, robots_override=robots_override,
            )
            send_hash = str(backfill_res.get("logical_hash") or backfill_res.get("expected_hash") or exp_hash)
            missing_targets = [fleet[r] for r in missing if r in fleet]
            re_matched, _, _, _, _ = self.dispatcher._probe_targets(cid, send_hash, missing_targets, emit_skip=False)
            exp_hash = send_hash
            ready_ids = [r for r in (matched + re_matched) if r in fleet]
            still_bad = [r for r in missing if r not in set(re_matched)]
            if still_bad and not allow_partial_switch:
                msg = f"自动补发失败 [{','.join(still_bad)}]，为防编队地图割裂已中止整组切换"
                bus.emit(robot_id="FLEET", category="MAP", level="ERROR", code="BACKFILL_FAILED", message=msg)
                return {"ok": False, "code": "BACKFILL_FAILED", "switched_ids": [], "failed_ids": still_bad, "partial_ready_ids": ready_ids, "needs_relocalization_ids": [], "backfill_result": backfill_res, "message": msg}

        req_id = f"sw_{int(time.time() * 1000)}"

        def _switch_one(rid: str) -> Tuple[str, bool, str]:
            tg = fleet[rid]
            c, d = _http_json(
                "POST", f"http://{tg['ip']}:{tg['port']}/api/v1/maps/switch",
                {"map_id": cid, "expected_content_hash": exp_hash, "request_id": req_id},
                timeout_s=20.0,
            )
            if c == 404:
                c, d = _http_json(
                    "POST", f"http://{tg['ip']}:{tg['port']}/api/v1/slam/map/activate",
                    {"map_name": cid, "restart_localization": True}, timeout_s=20.0,
                )
            ok_s = c == 200 and bool(d.get("ok"))
            bus.emit(
                robot_id=rid, robot_ip=tg["ip"], category="MAP",
                level="SUCCESS" if ok_s else "ERROR",
                code="MAP_SWITCHED_NEEDS_RELOCALIZATION" if ok_s else "MAP_SWITCH_FAILED",
                message=str(d.get("message") or (f"[{rid}] 已切换至 {cid}" if ok_s else f"[{rid}] 切图失败 ({c})")),
            )
            return rid, ok_s, str(d.get("message") or "")

        switched, failed = [], []
        if ready_ids:
            with ThreadPoolExecutor(max_workers=min(32, len(ready_ids))) as pool:
                for rid, ok_s, _msg in pool.map(_switch_one, ready_ids):
                    (switched if ok_s else failed).append(rid)
        msg = f"多机切图完成：成功 {len(switched)} 台 [{','.join(switched)}]" + (f"，失败 {len(failed)} 台" if failed else "，请完成重定位")
        return {
            "ok": len(failed) == 0 and len(switched) > 0, "code": "SWITCH_DONE" if not failed else "SWITCH_PARTIAL_FAIL",
            "map_id": cid, "expected_hash": exp_hash, "switched_ids": switched, "failed_ids": failed,
            "needs_relocalization_ids": switched, "backfill_result": backfill_res, "message": msg,
        }

    def apply_formation_initial_poses(
        self,
        map_id: str,
        expected_hash: str,
        poses_by_id: Dict[str, Dict[str, float]],
        robots_override: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Stage 4: Validate distinct robot initial poses (>= 0.8m) and trigger fleet relocalization convergence."""
        cid = sanitize_map_id(map_id) if map_id else ""
        pts = [(rid.upper(), float(p["x"]), float(p["y"])) for rid, p in poses_by_id.items()]
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                if math.hypot(pts[i][1] - pts[j][1], pts[i][2] - pts[j][2]) < 0.8 - 1e-6:
                    return {"ok": False, "code": "DUPLICATE_RELOC_POSE", "converged_ids": [], "failed_ids": list(poses_by_id.keys()), "message": f"[{pts[i][0]}] 与 [{pts[j][0]}] 预设重定位站位间距 < 0.8m，禁止重复下发"}

        fleet = self._fleet_map(robots_override)
        bus = get_receipt_bus()
        targets = [(rid.upper(), poses_by_id[rid], fleet[rid.upper()]) for rid in poses_by_id if rid.upper() in fleet]

        def _reloc_one(item: Tuple[str, Dict[str, float], Dict[str, Any]]) -> Tuple[str, bool, str]:
            rid, pose, tg = item
            c, d = _http_json(
                "POST", f"http://{tg['ip']}:{tg['port']}/api/v1/localization/set_initial_pose",
                {"map_id": cid, "expected_content_hash": expected_hash, "pose": pose, "allow_offline_accept": False},
                timeout_s=18.0,
            )
            if c == 404:
                c, d = _http_json(
                    "POST", f"http://{tg['ip']}:{tg['port']}/api/v1/navigation/initialpose",
                    pose, timeout_s=10.0,
                )
            ok_r = c == 200 and bool(d.get("ok"))
            bus.emit(
                robot_id=rid, robot_ip=tg["ip"], category="NAV",
                level="SUCCESS" if ok_r else "ERROR",
                code="RELOCALIZATION_CONVERGED" if ok_r else "RELOCALIZATION_FAILED",
                message=str(d.get("message") or (f"[{rid}] 重定位已收敛" if ok_r else f"[{rid}] 重定位失败 ({c})")),
            )
            return rid, ok_r, str(d.get("message") or "")

        converged, failed = [], []
        if targets:
            with ThreadPoolExecutor(max_workers=min(32, len(targets))) as pool:
                for rid, ok_r, _m in pool.map(_reloc_one, targets):
                    (converged if ok_r else failed).append(rid)
        return {"ok": len(failed) == 0 and len(converged) > 0, "converged_ids": converged, "failed_ids": failed, "message": f"编队重定位完成：{len(converged)}/{len(targets)} 台已就绪"}


_COORD_LOCK = threading.Lock()
_COORD: Optional[MultiRobotMapSwitchCoordinator] = None


def get_map_switch_coordinator() -> MultiRobotMapSwitchCoordinator:
    """Return process-wide MultiRobotMapSwitchCoordinator singleton."""
    global _COORD
    with _COORD_LOCK:
        if _COORD is None:
            _COORD = MultiRobotMapSwitchCoordinator()
        return _COORD
