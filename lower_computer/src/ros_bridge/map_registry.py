# @file: src/ros_bridge/map_registry.py
# @brief: Onboard multi-map active-map metadata, map.pcd self-healing, activation/switching, and physical deletion.
# @exports: sanitize_map_stem, ensure_unique_map_stem, file_sha256, link_or_copy_pcd, resolve_loc_data_dir, unlink_shared_primary_pcds, snapshot_primary_pcds, is_primary_pcd_fresh, wait_fresh_pcd_stable, get_active_map_meta, record_active_map_meta, ensure_loc_map_present, activate_onboard_map, delete_onboard_map, enrich_maps_payload, hydrate_active_map_ctx

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from src.config.agent_logger import log_agent_event
from src.ros_bridge.cas_bundle_codec import sanitize_map_id
from src.ros_bridge.ros_inproc_helper import reset_inproc_publishers
from src.ros_bridge.pcd_file_ops import (
    ensure_unique_map_stem,
    file_sha256,
    is_primary_pcd_fresh,
    link_or_copy_pcd,
    resolve_loc_data_dir,
    sanitize_map_stem,
    snapshot_primary_pcds,
    unlink_shared_primary_pcds,
    wait_fresh_pcd_stable,
)

if TYPE_CHECKING:
    from src.api.routes import LowerComputerContext

_ACTIVE_META_NAME = "active_map.json"


def _meta_file(ctx: LowerComputerContext) -> Path:
    return ctx.cfg.cache_dir / _ACTIVE_META_NAME


def _read_raw_meta(ctx: LowerComputerContext) -> Optional[Dict[str, Any]]:
    mf = _meta_file(ctx)
    if not mf.is_file():
        return None
    try:
        raw = json.loads(mf.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError):
        return None


def record_active_map_meta(
    ctx: LowerComputerContext,
    name: str,
    path: Path,
    active_target: Optional[Path] = None,
    sha256: str = "",
) -> Dict[str, Any]:
    """Atomically record the currently active onboard navigation map metadata."""
    meta = {
        "name": sanitize_map_stem(name),
        "path": str(path),
        "active_target": str(active_target or path),
        "sha256": sha256 or (file_sha256(path) if path.is_file() else ""),
        "updated_at": time.time(),
    }
    mf = _meta_file(ctx)
    mf.parent.mkdir(parents=True, exist_ok=True)
    tmp = mf.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(mf)
    return meta


def get_active_map_meta(
    ctx: LowerComputerContext, discovered: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return active onboard map metadata from cache, falling back to primary map.pcd/scans.pcd."""
    raw = _read_raw_meta(ctx)
    if raw is not None:
        p = Path(str(raw.get("path") or ""))
        tgt = Path(str(raw.get("active_target") or p))
        if p.is_file() or tgt.is_file():
            return raw
    disc = discovered if discovered is not None else ctx.discovery.discover_pcd_maps()
    maps = disc.get("maps") or []
    preferred = next((m for m in maps if Path(str(m.get("path", ""))).name == "map.pcd"), None)
    if preferred is None:
        preferred = next((m for m in maps if Path(str(m.get("path", ""))).name == "scans.pcd"), None)
    pick = preferred or (maps[0] if maps else None)
    if not pick:
        return None
    p = Path(str(pick["path"]))
    return {"name": str(pick.get("name") or p.stem), "path": str(p), "active_target": str(p), "sha256": ""}


def ensure_loc_map_present(
    ctx: LowerComputerContext, discovered: Optional[Dict[str, Any]] = None,
) -> Optional[Path]:
    """Ensure Open3D localization data/map.pcd exists and is non-empty, restoring from active/scans/latest map if missing."""
    disc = discovered if discovered is not None else ctx.discovery.discover_pcd_maps()
    search_dirs = [Path(d) for d in (disc.get("search_dirs") or [])]
    loc_data_dir = resolve_loc_data_dir(search_dirs, ctx.cfg.maps_dir)
    loc_map = loc_data_dir / "map.pcd"
    try:
        if loc_map.is_file() and loc_map.stat().st_size > 0:
            return loc_map
    except OSError:
        pass

    candidates: List[Path] = []
    raw_meta = _read_raw_meta(ctx)
    if raw_meta:
        for key in ("path", "active_target"):
            val = str(raw_meta.get(key) or "").strip()
            if val:
                candidates.append(Path(val))
    candidates.append(loc_data_dir / "scans.pcd")
    for item in disc.get("maps") or []:
        p_str = str(item.get("path") or "").strip()
        if p_str:
            candidates.append(Path(p_str))

    for cand in candidates:
        try:
            if not cand.is_file() or cand.stat().st_size <= 0:
                continue
            if loc_map.exists() and cand.resolve() == loc_map.resolve():
                continue
            link_or_copy_pcd(cand, loc_map)
            log_agent_event("LOC_MAP_RESTORED", f"restored missing {loc_map} from {cand}", src=str(cand), dst=str(loc_map))
            return loc_map
        except OSError:
            continue
    return None


def enrich_maps_payload(ctx: LowerComputerContext, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Attach active_map metadata and per-map is_active flag to discovered maps payload."""
    active = get_active_map_meta(ctx, discovered=payload)
    active_path = str((active or {}).get("path") or "")
    active_name = str((active or {}).get("name") or "").lower()
    maps: List[Dict[str, Any]] = []
    for item in payload.get("maps") or []:
        rec = dict(item)
        p = str(rec.get("path") or "")
        nm = str(rec.get("name") or "").lower()
        is_act = bool(active and ((active_path and p == active_path) or (active_name and nm == active_name)))
        rec["is_active"] = is_act
        maps.append(rec)
    out = dict(payload)
    out["maps"] = maps
    out["active_map"] = active
    return out


def _locate_requested_map(
    ctx: LowerComputerContext, discovered: Dict[str, Any], map_name: str, remote_path: str,
) -> Optional[Path]:
    maps = discovered.get("maps") or []
    search_dirs = [Path(d).resolve() for d in (discovered.get("search_dirs") or [])]
    if ctx.cfg.maps_dir.exists():
        search_dirs.append(ctx.cfg.maps_dir.resolve())
    if remote_path:
        req = Path(remote_path)
        if ".." in req.parts or req.suffix.lower() != ".pcd" or not req.is_file():
            return None
        rres = req.resolve()
        known = {Path(str(m["path"])).resolve() for m in maps if m.get("path")}
        if rres in known or any(sd == rres.parent or sd in rres.parents for sd in search_dirs):
            return req
        return None
    clean = sanitize_map_stem(map_name).lower() if map_name else ""
    if not clean:
        return None
    for m in maps:
        p = Path(str(m.get("path") or ""))
        if (str(m.get("name") or p.stem)).lower() == clean and p.is_file():
            return p
    return None


def activate_onboard_map(
    ctx: LowerComputerContext,
    map_name: str = "",
    remote_path: str = "",
    restart_localization: Optional[bool] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Switch active navigation .pcd (data/map.pcd + scans.pcd) to an onboard map and restart localization when needed."""
    if ctx.navctl.active_mode == "mapping":
        return 409, {"ok": False, "code": "MAPPING_ACTIVE", "message": "遥控建图进行中，请先保存或取消建图后再切换地图"}
    if ctx.arbiter.is_estop_locked: return 409, {"ok": False, "code": "ESTOP_LOCKED", "message": "急停锁定生效，禁止切换地图"}
    if ctx.arbiter.is_safety_locked: return 409, {"ok": False, "code": "SAFETY_LOCKED", "message": f"安全联锁生效: {ctx.arbiter.safety_lock_reason}"}
    if ctx.task_chain.state.status in ("PREPARING", "READY", "RUNNING", "PAUSED", "WAITING_BARRIER"): return 409, {"ok": False, "code": "STATE_CONFLICT", "message": "任务链执行中，禁止切换地图"}
    if bool((ctx.motion_exec.get_state().get("motion") or {}).get("active_dance")): return 409, {"ok": False, "code": "STATE_CONFLICT", "message": "舞蹈动作执行中，禁止切换地图"}
    discovered = ctx.discovery.discover_pcd_maps()
    src = _locate_requested_map(ctx, discovered, map_name, remote_path)
    if src is None:
        return 404, {"ok": False, "code": "MAP_NOT_FOUND", "message": f"机载未找到地图 {map_name or remote_path or '未指定'}"}
    digest, search_dirs = file_sha256(src), [Path(d) for d in (discovered.get("search_dirs") or [])]
    loc_data_dir = resolve_loc_data_dir(search_dirs, ctx.cfg.maps_dir); loc_data_dir.mkdir(parents=True, exist_ok=True)
    map_path, scans_path, ros_up = loc_data_dir / "map.pcd", loc_data_dir / "scans.pcd", ctx.ros_bridge.is_ros_master_reachable()
    should_restart = bool(restart_localization) if restart_localization is not None else (ctx.navctl.active_mode == "localization" or ros_up)
    cur = get_active_map_meta(ctx, discovered=discovered)
    same_map = cur and str(cur.get("name") or "").lower() == src.stem.lower() and str(cur.get("sha256") or "") == digest and map_path.is_file() and file_sha256(map_path) == digest
    if same_map and (not should_restart or (ros_up and ctx.navctl.active_mode == "localization")):
        return 200, {"ok": True, "switched": False, "already_active": True, "active_map": cur, "restarted": False, "message": f"导航已在使用地图 {src.stem}"}
    src_resolved = src.resolve()
    if src_resolved != map_path.resolve(): link_or_copy_pcd(src, map_path)
    if scans_path.is_file() and src_resolved != scans_path.resolve(): link_or_copy_pcd(src, scans_path)
    meta = record_active_map_meta(ctx, src.stem, src, active_target=map_path, sha256=digest)
    _sync_ctx_map_hashes(ctx, src.stem, digest)
    ctx.needs_relocalization, ctx.mapping_mgr._last_ros_pose = True, None
    ctx.slam_tap.set_needs_relocalization(True, clear_pose=True)
    navctl_res, restarted = None, False
    if should_restart:
        ctx.slam_tap.stop(clear_pose=True); res = ctx.navctl.execute("restart localization"); reset_inproc_publishers()
        navctl_res, restarted = res.to_dict(), bool(res.ok)
        if not res.ok:
            ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
            return (503 if not res.available else 400), {"ok": False, "code": "RESTART_LOCALIZATION_FAILED", "switched": True, "active_map": meta, "restarted": False, "navctl_result": navctl_res, "message": res.reason or "切换地图后重启定位失败"}
        ctx.safety.set_nav_mode("localization"); ctx.discovery.discover_topics(force=True); ctx.slam_tap.start(mapping_mode=False)
    ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
    return 200, {"ok": True, "switched": True, "already_active": bool(same_map), "active_map": meta, "restarted": restarted, "navctl_result": navctl_res, "message": f"已切换导航地图为 {src.stem}" + ("（已重启定位）" if restarted else "")}


def _sync_ctx_map_hashes(ctx: LowerComputerContext, name: str, raw_sha: str) -> None:
    ctx.active_map_id = name
    mf = ctx.cas_maps._read_manifest(sanitize_map_id(name)) if (name and getattr(ctx, "cas_maps", None)) else None
    ctx.active_map_hash = str((mf or {}).get("content_hash") or raw_sha)
    ctx.active_map_logical_hash = str((mf or {}).get("logical_hash") or raw_sha)


def hydrate_active_map_ctx(ctx: LowerComputerContext) -> None:
    try:
        meta = get_active_map_meta(ctx) or {}
        if meta.get("name") or meta.get("sha256"):
            _sync_ctx_map_hashes(ctx, str(meta.get("name") or ""), str(meta.get("sha256") or ""))
    except Exception:
        pass


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.is_file() and b.is_file() and (a.resolve() == b.resolve() or os.path.samefile(a, b))
    except OSError:
        return False


def delete_onboard_map(
    ctx: LowerComputerContext,
    map_name: str = "",
    remote_path: str = "",
) -> Tuple[int, Dict[str, Any]]:
    """Permanently delete an onboard .pcd map from disk, refusing if active in navigation or mapping."""
    if ctx.navctl.active_mode == "mapping":
        return 409, {"ok": False, "code": "MAPPING_ACTIVE", "message": "遥控建图进行中，请先保存或取消建图后再删除地图"}
    discovered = ctx.discovery.discover_pcd_maps()
    src = _locate_requested_map(ctx, discovered, map_name, remote_path)
    if src is None:
        label = map_name or remote_path or "未指定"
        return 404, {"ok": False, "code": "MAP_NOT_FOUND", "message": f"机载未找到地图 {label}"}

    search_dirs = [Path(d) for d in (discovered.get("search_dirs") or [])]
    loc_data_dir = resolve_loc_data_dir(search_dirs, ctx.cfg.maps_dir)
    loc_map, scans_path = loc_data_dir / "map.pcd", loc_data_dir / "scans.pcd"
    raw_meta = _read_raw_meta(ctx)
    cur_active = get_active_map_meta(ctx, discovered=discovered)

    in_use = src.name.lower() in ("map.pcd", "scans.pcd") or _same_file(src, loc_map) or _same_file(src, scans_path)
    if not in_use and cur_active:
        act_name = str(cur_active.get("name") or "").strip().lower()
        in_use = bool(
            (act_name and act_name == src.stem.lower())
            or (cur_active.get("path") and _same_file(src, Path(str(cur_active["path"]))))
            or (cur_active.get("active_target") and _same_file(src, Path(str(cur_active["active_target"]))))
        )
    if not in_use and raw_meta is None and loc_map.is_file():
        in_use = file_sha256(src) == file_sha256(loc_map)
    if in_use:
        return 409, {"ok": False, "code": "MAP_IN_USE", "message": f"当前导航正在使用的地图「{src.stem}」无法删除"}

    try:
        src.unlink()
    except OSError as ex:
        return 500, {"ok": False, "code": "DELETE_FAILED", "message": f"删除机载地图失败: {ex}"}
    shutil.rmtree(ctx.cfg.maps_dir / ".cas" / sanitize_map_id(src.stem), ignore_errors=True)
    log_agent_event("MAP_DELETED", f"physically deleted onboard map {src}", ok=True, path=str(src))
    return 200, {"ok": True, "deleted": True, "deleted_path": str(src), "map_name": src.stem, "message": f"已永久删除机载地图 {src.stem}"}
