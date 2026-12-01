# @file: src/ros_bridge/map_registry.py
# @brief: Onboard multi-map active-map metadata, >2GB fast hashing, hardlink zero-copy archival, and flush-stability checks.
# @exports: ensure_unique_map_stem, get_active_map_meta, record_active_map_meta, activate_onboard_map, enrich_maps_payload, link_or_copy_pcd, unlink_shared_primary_pcds, snapshot_primary_pcds, wait_fresh_pcd_stable

from __future__ import annotations

import hashlib
import json
import os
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
    size = path.stat().st_size
    h = hashlib.sha256()
    if size <= 64 * 1024 * 1024:
        with path.open("rb") as fp:
            while chunk := fp.read(65536):
                h.update(chunk)
        return h.hexdigest()
    win = 4 * 1024 * 1024
    h.update(str(size).encode("ascii"))
    with path.open("rb") as fp:
        for pos in (0, max(0, (size - win) // 2), max(0, size - win)):
            fp.seek(pos)
            h.update(fp.read(win))
    return f"fast:{h.hexdigest()}"


def link_or_copy_pcd(src: Path, dst: Path) -> None:
    """Zero-copy atomic hardlink on the same filesystem, falling back to shutil.copy2 across filesystems."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and dst.resolve() == src.resolve():
        return
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    if tmp.exists():
        tmp.unlink()
    try:
        os.link(src, tmp)
    except OSError:
        shutil.copy2(src, tmp)
    tmp.replace(dst)


def _iter_primary_pcds(dirs: Sequence[Path]):
    for d in dirs:
        for nm in ("scans.pcd", "map.pcd"):
            yield d / nm


def unlink_shared_primary_pcds(dirs: Sequence[Path]) -> None:
    """Break hardlink sharing on scans.pcd/map.pcd before mapping so new writes cannot overwrite archived maps."""
    for p in _iter_primary_pcds(dirs):
        try:
            if p.is_file() and p.stat().st_nlink > 1:
                p.unlink()
        except OSError:
            pass


def snapshot_primary_pcds(dirs: Sequence[Path]) -> Dict[str, Tuple[int, int]]:
    snap: Dict[str, Tuple[int, int]] = {}
    for p in _iter_primary_pcds(dirs):
        try:
            if p.is_file():
                st = p.stat()
                snap[str(p)] = (st.st_size, st.st_mtime_ns)
        except OSError:
            pass
    return snap


def _is_valid_pcd_header(path: Path) -> bool:
    try:
        with path.open("rb") as fp:
            head = fp.read(1024).decode("ascii", errors="ignore").upper()
        return ("FIELDS" in head and "POINTS" in head and "DATA" in head)
    except OSError:
        return False


def wait_fresh_pcd_stable(
    dirs: Sequence[Path], before_snap: Dict[str, Tuple[int, int]], started_wall: float, max_wait_s: float = 45.0,
) -> Optional[Path]:
    """Wait for a freshly written >0B scans.pcd/map.pcd to stabilize in size after finish-mapping."""
    deadline = time.monotonic() + max(1.0, float(max_wait_s))
    prev_sizes: Dict[str, int] = {}
    while True:
        best: Optional[Tuple[int, int, Path]] = None
        for p in _iter_primary_pcds(dirs):
            try:
                if not p.is_file():
                    continue
                st = p.stat()
                prev = before_snap.get(str(p))
                fresh = prev is None or (st.st_size, st.st_mtime_ns) != prev or (st.st_mtime >= started_wall - 2.0)
                if st.st_size > 0 and fresh and (best is None or (st.st_mtime_ns, st.st_size) > (best[0], best[1])):
                    best = (st.st_mtime_ns, st.st_size, p)
            except OSError:
                continue
        if best is not None:
            key, sz, cand = str(best[2]), best[1], best[2]
            if prev_sizes.get(key) == sz and _is_valid_pcd_header(cand):
                return cand
            prev_sizes[key] = sz
        if time.monotonic() >= deadline:
            return best[2] if (best is not None and _is_valid_pcd_header(best[2])) else None
        time.sleep(1.2)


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
    """Switch active navigation .pcd (scans.pcd) to an onboard map and restart localization when needed."""
    if ctx.navctl.active_mode == "mapping":
        return 409, {"ok": False, "code": "MAPPING_ACTIVE", "message": "遥控建图进行中，请先保存或取消建图后再切换地图"}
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
    ros_up = ctx.ros_bridge.is_ros_master_reachable()
    should_restart = bool(restart_localization) if restart_localization is not None else (ctx.navctl.active_mode == "localization" or ros_up)

    cur = get_active_map_meta(ctx, discovered=discovered)
    same_map = (
        cur and str(cur.get("name") or "").lower() == src.stem.lower()
        and str(cur.get("sha256") or "") == digest and scans_path.is_file() and _file_sha256(scans_path) == digest
    )
    if same_map and (not should_restart or (ros_up and ctx.navctl.active_mode == "localization")):
        return 200, {
            "ok": True, "switched": False, "already_active": True,
            "active_map": cur, "restarted": False, "message": f"导航已在使用地图 {src.stem}",
        }

    if src.resolve() != scans_path.resolve():
        link_or_copy_pcd(src, scans_path)
    meta = record_active_map_meta(ctx, src.stem, src, active_target=scans_path, sha256=digest)
    navctl_res, restarted = None, False
    if should_restart:
        ctx.slam_tap.stop(clear_pose=True)
        res = ctx.navctl.execute("restart localization")
        navctl_res, restarted = res.to_dict(), bool(res.ok)
        if res.ok:
            ctx.safety.set_nav_mode("localization")
            ctx.discovery.discover_topics(force=True)
            ctx.slam_tap.start(mapping_mode=False)
    return 200, {
        "ok": True, "switched": True, "already_active": bool(same_map), "active_map": meta,
        "restarted": restarted, "navctl_result": navctl_res,
        "message": f"已切换导航地图为 {src.stem}" + ("（已重启定位）" if restarted else ""),
    }
