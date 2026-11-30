# @file: src/ui/mapping/pcd_remote_sync.py
# @brief: Wi-Fi HTTP PCD helpers: discovery, download/push, unique map naming, rotation save, stage sync, and dense 2D grid build.
# @exports: list_remote_pcds, download_remote_pcd, push_pcd_to_robot, import_pcd_entity, load_pcd_with_grid, save_map_rotation_calibration, suggest_unique_map_name, resolve_unique_map_name, sync_and_activate_stage_map

from __future__ import annotations

from pathlib import Path
import re
import shutil
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.core.paths import get_paths
from src.domain.map_entities import PcdMapEntity
from src.math.map_stage_transform import build_rotation_calib_matrix, compute_cloud_xy_center, resolve_pcd_floor_leveling
from src.persistence.pcd_grid_generator import generate_occupancy_grid_png
from src.persistence.pcd_parser import PcdPointCloud, load_pcd
from src.protocol.robot_http_client import RobotHttpClient, RobotHttpResponse

_GRID_SUFFIX = "_grid_v2.png"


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
    """Return the next unused map stem like slam_scan_01, slam_scan_02, ..."""
    taken = _collect_existing_map_names(state, extra_names)
    clean_prefix = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]", "_", prefix).strip("_") or "slam_scan"
    base = re.sub(r"_\d+$", "", clean_prefix) or clean_prefix
    idx = 1
    while f"{base}_{idx:02d}".lower() in taken:
        idx += 1
    return f"{base}_{idx:02d}"


def resolve_unique_map_name(state, requested: str, extra_names: Iterable[str] = ()) -> Tuple[str, bool]:
    """Sanitize a requested map name and deduplicate it against existing maps if needed."""
    clean = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]", "_", (requested or "").replace(".pcd", "").strip()).strip("_")
    if not clean:
        return suggest_unique_map_name(state, extra_names=extra_names), True
    taken = _collect_existing_map_names(state, extra_names)
    if clean.lower() not in taken:
        return clean, False
    return suggest_unique_map_name(state, prefix=clean, extra_names=extra_names), True


def list_remote_pcds(client: RobotHttpClient, robot_ip: str) -> Tuple[RobotHttpResponse, List[Dict[str, Any]]]:
    """Discover onboard .pcd maps over Wi-Fi HTTP; returns the raw response and the parsed map list."""
    res = client.list_remote_maps(robot_ip)
    maps = list((res.data.get("maps") or [])) if res.ok else []
    return res, maps


def download_remote_pcd(client: RobotHttpClient, robot_ip: str, remote_path: str) -> Tuple[RobotHttpResponse, Path]:
    """Download one onboard .pcd into the workspace maps directory."""
    dst = get_paths().maps_dir / Path(remote_path).name
    res = client.download_slam_pcd(robot_ip, dst, remote_path=remote_path)
    return res, dst


def push_pcd_to_robot(client: RobotHttpClient, robot_ip: str, pcd_path: Path, restart_localization: bool) -> RobotHttpResponse:
    """Push a local .pcd to the robot (always run off the GUI thread)."""
    return client.upload_slam_pcd(robot_ip, pcd_path, restart_localization=bool(restart_localization))


def import_pcd_entity(state, src: Path) -> Tuple[PcdMapEntity, PcdPointCloud]:
    """Copy a local .pcd into the maps dir, parse it, generate the dense occupancy grid and persist the entity."""
    dst = get_paths().maps_dir / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dst.resolve():
        shutil.copy2(src, dst)
    state.map_repo.unmark_deleted_map_path(str(dst))
    cloud = load_pcd(dst, max_points=250000)
    png = get_paths().pcd_cache_dir / f"{dst.stem}{_GRID_SUFFIX}"
    lvl = resolve_pcd_floor_leveling(dst)
    grid = generate_occupancy_grid_png(cloud, png, level_tf=lvl)
    ent = PcdMapEntity(
        name=dst.stem,
        file_path=str(dst),
        file_size=dst.stat().st_size,
        point_count=cloud.header.points,
        grid_png_path=grid.png_path,
        resolution=grid.resolution,
        origin_x=grid.origin_x,
        origin_y=grid.origin_y,
    )
    saved = state.map_repo.upsert_map(ent)
    return saved, cloud


def load_pcd_with_grid(state, map_id: int | None, fallback: PcdMapEntity) -> Tuple[PcdMapEntity, PcdPointCloud]:
    """Load PCD cloud and generate/refresh dense v2 occupancy PNG off the GUI thread."""
    cur = (state.map_repo.get_map(map_id) if map_id is not None else None) or fallback
    cloud = load_pcd(Path(cur.file_path), max_points=250000)
    needs_regen = (
        not cur.grid_png_path
        or not Path(cur.grid_png_path).exists()
        or not str(cur.grid_png_path).endswith(_GRID_SUFFIX)
    )
    if needs_regen:
        png = get_paths().pcd_cache_dir / f"{Path(cur.file_path).stem}{_GRID_SUFFIX}"
        lvl = resolve_pcd_floor_leveling(cur.file_path)
        grid = generate_occupancy_grid_png(cloud, png, calib_matrix=cur.calib_matrix, level_tf=lvl)
        cur.grid_png_path = grid.png_path
        cur.origin_x, cur.origin_y, cur.resolution = grid.origin_x, grid.origin_y, grid.resolution
        cur = state.map_repo.upsert_map(cur)
    return cur, cloud


def sync_and_activate_stage_map(
    state, map_id: int | None, fallback: PcdMapEntity, robot_ip: str = "",
) -> Tuple[PcdMapEntity, PcdPointCloud, str, str]:
    """Load selected map cleanly and ensure the robot's active navigation map matches it."""
    cur, cloud = load_pcd_with_grid(state, map_id, fallback)
    ip = (robot_ip or "").strip()
    if not ip:
        return cur, cloud, f"已加载地图 {cur.name} 到 2D/3D 舞台（未连接机器人，仅本地预览）", "ok"

    act = state.http_rpc.activate_slam_map(ip, map_name=cur.name)
    if act.status_code == 404 and isinstance(act.data, dict) and act.data.get("code") == "MAP_NOT_FOUND":
        up = state.http_rpc.upload_slam_pcd(ip, Path(cur.file_path), restart_localization=False, activate=True)
        if not up.ok:
            return cur, cloud, f"已加载地图「{cur.name}」到舞台，同步至机器人失败", "warn"
        act2 = state.http_rpc.activate_slam_map(ip, map_name=cur.name)
        if not act2.ok and act2.status_code != 404:
            return cur, cloud, f"已上传地图「{cur.name}」至机器人，切换失败", "warn"
        return cur, cloud, f"已加载地图「{cur.name}」至舞台，并同步切换机器人地图", "ok"
    if act.ok:
        if act.data.get("already_active"):
            return cur, cloud, f"已加载地图「{cur.name}」（机器人已在使用此地图）", "ok"
        suffix = "并重新定位" if act.data.get("restarted") else ""
        return cur, cloud, f"已加载地图「{cur.name}」并切换机器人地图{suffix}", "ok"
    if act.status_code == 404:
        return cur, cloud, f"已加载地图「{cur.name}」至舞台", "info"
    return cur, cloud, f"已加载地图「{cur.name}」至舞台（切换未成功）", "warn"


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
    ent.calib_matrix = calib
    ent.grid_png_path = grid.png_path
    ent.origin_x, ent.origin_y, ent.resolution = grid.origin_x, grid.origin_y, grid.resolution
    return state.map_repo.upsert_map(ent)
