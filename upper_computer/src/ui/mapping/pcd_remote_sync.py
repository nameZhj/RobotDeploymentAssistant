# @file: src/ui/mapping/pcd_remote_sync.py
# @brief: Wi-Fi HTTP PCD helpers: discovery, download/push, unique map naming, rotation save, stage sync, and dense 2D grid build.
# @exports: list_remote_pcds, download_remote_pcd, push_pcd_to_robot, import_pcd_entity, find_linked_local_map, load_pcd_with_grid, sync_robot_active_map, save_map_rotation_calibration, generate_map_ts_uuid, suggest_unique_map_name, resolve_unique_map_name, sync_and_activate_stage_map

from __future__ import annotations

from pathlib import Path
import re
import shutil
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.core.paths import get_paths
from src.domain.map_entities import PcdMapEntity
from src.math.map_stage_transform import build_rotation_calib_matrix, compute_cloud_xy_center, resolve_pcd_floor_leveling
from src.persistence.pcd_grid_generator import generate_occupancy_grid_png
from src.persistence.pcd_parser import PcdPointCloud, load_pcd
from src.protocol.robot_http_client import RobotHttpClient, RobotHttpResponse

_GRID_SUFFIX = "_grid_v3.png"
_ONBOARD_META_KEYS = ("onboard_map_name", "onboard_remote_path", "onboard_preview_only", "onboard_sha256", "onboard_robot_ip")
_B36_CHARS = "0123456789abcdefghijklmnopqrstuvwxyz"
_B36_MOD = 36 ** 6
_TS_UID_RE = re.compile(r"_[0-9a-z]{6}$")
_MAX_MAP_BASE_LEN = 57


def generate_map_ts_uuid(ts_sec: Optional[int] = None) -> str:
    """Encode Unix seconds modulo 36^6 into a fixed 6-char lowercase Base36 UUID."""
    val = (int(time.time()) if ts_sec is None else int(ts_sec)) % _B36_MOD
    chars = []
    for _ in range(6):
        val, rem = divmod(val, 36); chars.append(_B36_CHARS[rem])
    return "".join(reversed(chars))


def _has_recent_ts_uid(stem: str) -> bool:
    if not _TS_UID_RE.search(stem): return False
    diff = abs(int(stem[-6:], 36) - (int(time.time()) % _B36_MOD))
    return min(diff, _B36_MOD - diff) <= 30 * 86400


def _sanitize_cas_base(raw: str, default: str = "slam_scan") -> str:
    cleaned = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_-]", "_", (raw or "").replace(".pcd", "").strip())).strip("_")
    return cleaned or default


def _collect_existing_map_names(state, extra_names: Iterable[str] = ()) -> set[str]:
    names = {m.name.strip().lower() for m in state.map_repo.list_maps() if m.name}
    try:
        for p in get_paths().maps_dir.glob("*.pcd"):
            names.add(p.stem.strip().lower())
    except OSError:
        pass
    for ex in extra_names:
        if str(ex or "").strip():
            names.add(str(ex).strip().lower())
    return names


def suggest_unique_map_name(state, prefix: str = "slam_scan", extra_names: Iterable[str] = ()) -> str:
    """Return an unused CAS-safe map stem with a <=6-char second-level Base36 timestamp UUID."""
    taken = _collect_existing_map_names(state, extra_names)
    base = _sanitize_cas_base(prefix)
    if _has_recent_ts_uid(base):
        base = base[:-7] or "slam_scan"
    else:
        base = re.sub(r"_\d{1,3}$", "", base) or base
    base = base[:_MAX_MAP_BASE_LEN].rstrip("_") or "slam_scan"
    ts = int(time.time())
    while f"{base}_{generate_map_ts_uuid(ts)}".lower() in taken:
        ts += 1
    return f"{base}_{generate_map_ts_uuid(ts)}"


def resolve_unique_map_name(state, requested: str, extra_names: Iterable[str] = ()) -> Tuple[str, bool]:
    """Sanitize requested map name and ensure a unique <=6-char timestamp UUID suffix without double-appending."""
    raw = _sanitize_cas_base(requested, default="")
    if not raw:
        return suggest_unique_map_name(state, extra_names=extra_names), True
    taken = _collect_existing_map_names(state, extra_names)
    if _has_recent_ts_uid(raw) and len(raw) <= 64 and raw.lower() not in taken:
        return raw, False
    return suggest_unique_map_name(state, prefix=raw, extra_names=extra_names), True


def list_remote_pcds(client: RobotHttpClient, robot_ip: str) -> Tuple[RobotHttpResponse, List[Dict[str, Any]]]:
    """Discover onboard .pcd maps over Wi-Fi HTTP; returns the raw response and the parsed map list."""
    res = client.list_remote_maps(robot_ip)
    maps = list((res.data.get("maps") or [])) if res.ok else []
    return res, maps


def find_linked_local_map(
    state, remote_path: str, remote_name: str = "", robot_ip: str = "",
) -> Optional[PcdMapEntity]:
    """Find the existing local PcdMapEntity linked to an onboard map so pulls overwrite in place."""
    rp = str(remote_path or "").strip()
    rname = str(remote_name or "").strip().lower()
    rstem = Path(rp).stem.lower() if rp else rname
    ip = str(robot_ip or "").strip()
    names = {x for x in (rname, rstem) if x}
    generic = {"scans", "map"}
    best_score, best_map = 0, None
    for m in state.map_repo.list_maps():
        cm = m.calib_matrix if isinstance(m.calib_matrix, dict) else {}
        ob_path = str(cm.get("onboard_remote_path") or "").strip()
        ob_name = str(cm.get("onboard_map_name") or "").strip().lower()
        ob_ip = str(cm.get("onboard_robot_ip") or "").strip()
        stem = Path(m.file_path).stem.lower() if m.file_path else ""
        disp = (m.name or "").strip().lower()
        score = 0
        if rp and ob_path and ob_path == rp:
            score = 100
        elif ob_name and ob_name in names:
            score = 80
        elif rstem and rstem not in generic and stem == rstem:
            score = 60
        elif names and not (names <= generic) and disp in names:
            score = 40
        if score > 0 and ip and ob_ip == ip:
            score += 10
        if score > best_score:
            best_score, best_map = score, m
    return best_map


def download_remote_pcd(
    client: RobotHttpClient, robot_ip: str, remote_path: str, max_points: int = 180000, dest_path: Optional[Path] = None,
) -> Tuple[RobotHttpResponse, Path]:
    """Download a compact preview (or full small) onboard .pcd into dest_path or maps_dir."""
    dst = Path(dest_path) if dest_path is not None else (get_paths().maps_dir / Path(remote_path).name)
    res = client.download_slam_pcd(robot_ip, dst, remote_path=remote_path, max_points=max_points)
    return res, dst


def push_pcd_to_robot(client: RobotHttpClient, robot_ip: str, pcd_path: Path, restart_localization: bool) -> RobotHttpResponse:
    """Push a local .pcd to the robot (always run off the GUI thread)."""
    return client.upload_slam_pcd(robot_ip, pcd_path, restart_localization=bool(restart_localization))


def import_pcd_entity(
    state, src: Path, remote_meta: Optional[Dict[str, Any]] = None, existing_entity: Optional[PcdMapEntity] = None,
) -> Tuple[PcdMapEntity, PcdPointCloud]:
    """Import/overwrite .pcd into workspace maps dir, regenerate 2D grid, and upsert linked metadata."""
    dst = Path(existing_entity.file_path) if (existing_entity is not None and existing_entity.file_path) else (get_paths().maps_dir / src.name)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dst.resolve():
        tmp = dst.with_name(f".{dst.name}.tmp")
        shutil.copy2(src, tmp)
        tmp.replace(dst)
    if existing_entity is None:
        resolved_dst = dst.resolve()
        existing_entity = next(
            (m for m in state.map_repo.list_maps() if m.file_path and Path(m.file_path).resolve() == resolved_dst),
            None,
        )
    state.map_repo.unmark_deleted_map_path(str(dst))
    cloud = load_pcd(dst, max_points=250000)
    png = get_paths().pcd_cache_dir / f"{dst.stem}{_GRID_SUFFIX}"
    lvl = resolve_pcd_floor_leveling(dst)
    grid = generate_occupancy_grid_png(cloud, png, level_tf=lvl)
    meta = dict(remote_meta or {})
    calib: Dict[str, Any] = {}
    if meta:
        calib = {
            "onboard_map_name": str(meta.get("map_name") or dst.stem),
            "onboard_remote_path": str(meta.get("remote_path") or meta.get("saved_path") or ""),
            "onboard_preview_only": bool(meta.get("is_preview", False)),
            "onboard_sha256": str(meta.get("onboard_sha256") or meta.get("sha256") or ""),
            "onboard_robot_ip": str(meta.get("robot_ip") or ""),
        }
    if existing_entity is not None and existing_entity.grid_png_path and existing_entity.grid_png_path != grid.png_path:
        try: Path(existing_entity.grid_png_path).unlink(missing_ok=True)
        except OSError: pass
    ent = PcdMapEntity(
        id=(existing_entity.id if existing_entity is not None else None),
        name=((existing_entity.name or dst.stem) if existing_entity is not None else dst.stem),
        file_path=str(dst), file_size=int(meta.get("original_size_bytes") or dst.stat().st_size),
        point_count=int(meta.get("original_point_count") or cloud.header.points),
        grid_png_path=grid.png_path, resolution=grid.resolution, origin_x=grid.origin_x, origin_y=grid.origin_y, calib_matrix=calib,
    )
    return state.map_repo.upsert_map(ent), cloud


def load_pcd_with_grid(state, map_id: int | None, fallback: PcdMapEntity) -> Tuple[PcdMapEntity, PcdPointCloud]:
    """Load PCD cloud and generate/refresh dense v2 occupancy PNG off the GUI thread."""
    cur = (state.map_repo.get_map(map_id) if map_id is not None else None) or fallback
    cloud = load_pcd(Path(cur.file_path), max_points=250000)
    needs_regen = not cur.grid_png_path or not Path(cur.grid_png_path).exists() or not str(cur.grid_png_path).endswith(_GRID_SUFFIX)
    if needs_regen:
        png = get_paths().pcd_cache_dir / f"{Path(cur.file_path).stem}{_GRID_SUFFIX}"
        lvl = resolve_pcd_floor_leveling(cur.file_path)
        grid = generate_occupancy_grid_png(cloud, png, calib_matrix=cur.calib_matrix, level_tf=lvl)
        cur.grid_png_path = grid.png_path
        cur.origin_x, cur.origin_y, cur.resolution = grid.origin_x, grid.origin_y, grid.resolution
        cur = state.map_repo.upsert_map(cur)
    return cur, cloud


def sync_robot_active_map(
    state, cur: PcdMapEntity, robot_ip: str = "", restart_localization: Optional[bool] = True,
) -> Tuple[str, str]:
    """Synchronize robot's onboard navigation map with cur via HTTP without blocking stage preview."""
    ip = (robot_ip or "").strip()
    if not ip:
        return f"已加载地图「{cur.name}」到 2D/3D 舞台（未连接机器人，仅本地预览）", "ok"

    cm = cur.calib_matrix if isinstance(cur.calib_matrix, dict) else {}
    onboard_name = str(cm.get("onboard_map_name") or "").strip()
    onboard_path = str(cm.get("onboard_remote_path") or "").strip()
    is_preview = bool(cm.get("onboard_preview_only", False))
    stem = Path(cur.file_path).stem if cur.file_path else ""
    candidates: List[Tuple[str, str]] = []
    for nm, rp in ((onboard_name, onboard_path), (stem, ""), (cur.name, "")):
        if (nm or rp) and (nm, rp) not in candidates:
            candidates.append((nm, rp))

    act = RobotHttpResponse(False, 404, "", {"code": "MAP_NOT_FOUND"}, "未匹配地图")
    for nm, rp in candidates:
        act = state.http_rpc.activate_slam_map(ip, map_name=nm, remote_path=rp, restart_localization=restart_localization)
        if not (act.status_code == 404 and isinstance(act.data, dict) and act.data.get("code") == "MAP_NOT_FOUND"):
            break

    if act.status_code == 404 and isinstance(act.data, dict) and act.data.get("code") == "MAP_NOT_FOUND":
        if is_preview:
            return f"已加载地图「{cur.name}」到舞台，但机器人端未找到对应完整地图（未上传预览文件）", "warn"
        up = state.http_rpc.upload_slam_pcd(
            ip, Path(cur.file_path), restart_localization=bool(restart_localization), activate=True,
        )
        if not up.ok:
            return f"已加载地图「{cur.name}」到舞台，同步至机器人失败", "warn"
        act2 = state.http_rpc.activate_slam_map(ip, map_name=(stem or cur.name), restart_localization=restart_localization)
        if not act2.ok and act2.status_code != 404:
            return f"已上传地图「{cur.name}」至机器人，切换失败", "warn"
        return f"已加载地图「{cur.name}」至舞台，并同步切换机器人地图", "ok"
    if act.ok:
        if act.data.get("already_active"):
            return f"已切换至地图「{cur.name}」（机器人已在使用此地图）", "ok"
        suffix = "并重启定位" if act.data.get("restarted") else ""
        return f"已切换上位机与机器人地图为「{cur.name}」{suffix}", "ok"
    if act.status_code == 409:
        return str(act.data.get("message") or act.message or "当前状态不允许切换地图"), "warn"
    if act.status_code == 404:
        return f"已加载地图「{cur.name}」至舞台", "info"
    return f"已加载地图「{cur.name}」至舞台（机器人切换未成功）", "warn"


def sync_and_activate_stage_map(
    state, map_id: int | None, fallback: PcdMapEntity, robot_ip: str = "", restart_localization: Optional[bool] = True,
) -> Tuple[PcdMapEntity, PcdPointCloud, str, str]:
    """Load selected map cleanly and ensure the robot's active navigation map matches it."""
    cur, cloud = load_pcd_with_grid(state, map_id, fallback)
    msg, tone = sync_robot_active_map(state, cur, robot_ip=robot_ip, restart_localization=restart_localization)
    return cur, cloud, msg, tone


def save_map_rotation_calibration(
    state,
    map_id: int,
    angle_deg: float,
    pivot_xy: Optional[Tuple[float, float]] = None,
    calib_matrix: Optional[Dict[str, Any]] = None,
) -> PcdMapEntity:
    """Persist stage map SE(2) rotation/translation calibration, rebuild 2D occupancy PNG, and store metadata."""
    ent = state.map_repo.get_map(int(map_id))
    if ent is None or not ent.file_path or not Path(ent.file_path).exists():
        raise FileNotFoundError("当前未加载有效的场地地图文件")
    pcd_path = Path(ent.file_path)
    cloud = load_pcd(pcd_path, max_points=250000)
    lvl = resolve_pcd_floor_leveling(pcd_path)
    if isinstance(calib_matrix, dict) and "rot_2x2" in calib_matrix and "trans_2" in calib_matrix:
        calib = {
            "rot_2x2": [[float(calib_matrix["rot_2x2"][0][0]), float(calib_matrix["rot_2x2"][0][1])], [float(calib_matrix["rot_2x2"][1][0]), float(calib_matrix["rot_2x2"][1][1])]],
            "trans_2": [float(calib_matrix["trans_2"][0]), float(calib_matrix["trans_2"][1])],
            "yaw_deg": float(calib_matrix.get("yaw_deg", angle_deg)),
            "pivot_2": list(calib_matrix.get("pivot_2", pivot_xy or [0.0, 0.0]))[:2],
        }
    else:
        leveled_pts = lvl.transform_points(cloud.points_xyz)
        existing_piv = ent.calib_matrix.get("pivot_2") if isinstance(ent.calib_matrix, dict) else None
        if pivot_xy is not None:
            use_pivot = (float(pivot_xy[0]), float(pivot_xy[1]))
        elif isinstance(existing_piv, (list, tuple)) and len(existing_piv) >= 2:
            use_pivot = (float(existing_piv[0]), float(existing_piv[1]))
        else:
            use_pivot = compute_cloud_xy_center(leveled_pts)
        calib = build_rotation_calib_matrix(angle_deg, use_pivot)
    png = get_paths().pcd_cache_dir / f"{pcd_path.stem}{_GRID_SUFFIX}"
    grid = generate_occupancy_grid_png(cloud, png, calib_matrix=calib, level_tf=lvl)
    if isinstance(ent.calib_matrix, dict):
        for k in _ONBOARD_META_KEYS:
            if k in ent.calib_matrix:
                calib[k] = ent.calib_matrix[k]
    ent.calib_matrix = calib
    ent.grid_png_path = grid.png_path
    ent.origin_x, ent.origin_y, ent.resolution = grid.origin_x, grid.origin_y, grid.resolution
    return state.map_repo.upsert_map(ent)
