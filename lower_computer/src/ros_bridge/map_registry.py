# @file: src/ros_bridge/map_registry.py
# @brief: Onboard multi-map active-map metadata tracking, safe unique naming, and active map switching for localization.
# @exports: ensure_unique_map_stem, get_active_map_meta, record_active_map_meta, activate_onboard_map, enrich_maps_payload

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

if TYPE_CHECKING:
    from src.api.routes import LowerComputerContext

_ACTIVE_META_NAME = "active_map.json"


def sanitize_map_stem(raw_name: str, default: str = "slam_scan") -> str:
    stem = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]", "_", Path(raw_name or default).name.replace(".pcd", "")).strip("_")
    return stem or default


def ensure_unique_map_stem(
    raw_name: str, search_dirs: Sequence[Path], reserved: Sequence[str] = (),
) -> str:
    """Return a filesystem-safe stem guaranteed not to collide with existing .pcd maps."""
    stem = sanitize_map_stem(raw_name)
    taken = {sanitize_map_stem(str(r)).lower() for r in reserved if str(r).strip()}
    for d in search_dirs:
        try:
            if d.exists() and d.is_dir():
                for fp in d.rglob("*.pcd"):
                    taken.add(fp.stem.lower())
        except OSError:
            continue
    if stem.lower() not in taken:
        return stem
    base = re.sub(r"_\d+$", "", stem) or stem
    idx = 2
    while f"{base}_{idx:02d}".lower() in taken:
        idx += 1
    return f"{base}_{idx:02d}"


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        while True:
            chunk = fp.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _meta_file(ctx: LowerComputerContext) -> Path:
    return ctx.cfg.cache_dir / _ACTIVE_META_NAME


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
        "sha256": sha256 or (_file_sha256(path) if path.is_file() else ""),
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
    """Return active onboard map metadata from cache, falling back to primary scans.pcd/map.pcd."""
    mf = _meta_file(ctx)
    if mf.is_file():
        try:
            raw = json.loads(mf.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                p = Path(str(raw.get("path") or ""))
                tgt = Path(str(raw.get("active_target") or p))
                if p.is_file() or tgt.is_file():
                    return raw
        except (OSError, ValueError):
            pass
    disc = discovered if discovered is not None else ctx.discovery.discover_pcd_maps()
    maps = disc.get("maps") or []
    preferred = next((m for m in maps if Path(str(m.get("path", ""))).name in ("scans.pcd", "map.pcd")), None)
    pick = preferred or (maps[0] if maps else None)
    if not pick:
        return None
    p = Path(str(pick["path"]))
    return {"name": str(pick.get("name") or p.stem), "path": str(p), "active_target": str(p), "sha256": ""}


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
    """Switch the active navigation .pcd (scans.pcd) to an onboard map and restart localization if active."""
    discovered = ctx.discovery.discover_pcd_maps()
    src = _locate_requested_map(ctx, discovered, map_name, remote_path)
    if src is None:
        label = map_name or remote_path or "未指定"
        return 404, {"ok": False, "code": "MAP_NOT_FOUND", "message": f"机载未找到地图 {label}"}

    digest = _file_sha256(src)
    search_dirs = discovered.get("search_dirs") or []
    primary_dir = Path(search_dirs[0]) if search_dirs else ctx.cfg.maps_dir
    primary_dir.mkdir(parents=True, exist_ok=True)
    scans_path = primary_dir / "scans.pcd"

    cur = get_active_map_meta(ctx, discovered=discovered)
    if (
        cur
        and str(cur.get("name") or "").lower() == src.stem.lower()
        and str(cur.get("sha256") or "") == digest
        and scans_path.is_file()
        and _file_sha256(scans_path) == digest
    ):
        return 200, {
            "ok": True,
            "switched": False,
            "already_active": True,
            "active_map": cur,
            "restarted": False,
            "message": f"导航已在使用地图 {src.stem}",
        }

    if src.resolve() != scans_path.resolve():
        tmp = scans_path.with_name(f".{scans_path.name}.switching")
        shutil.copy2(src, tmp)
        tmp.replace(scans_path)

    meta = record_active_map_meta(ctx, src.stem, src, active_target=scans_path, sha256=digest)
    should_restart = bool(restart_localization) if restart_localization is not None else (ctx.navctl.active_mode == "localization")
    navctl_res = None
    restarted = False
    if should_restart:
        res = ctx.navctl.execute("restart localization")
        navctl_res = res.to_dict()
        restarted = bool(res.ok)
        if res.ok:
            ctx.safety.set_nav_mode("localization")
            ctx.discovery.discover_topics(force=True)
            ctx.slam_tap.start(mapping_mode=False)
    return 200, {
        "ok": True,
        "switched": True,
        "already_active": False,
        "active_map": meta,
        "restarted": restarted,
        "navctl_result": navctl_res,
        "message": f"已切换导航地图为 {src.stem}" + ("（已重启定位）" if restarted else ""),
    }
