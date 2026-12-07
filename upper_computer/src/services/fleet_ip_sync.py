# @file: src/services/fleet_ip_sync.py
# @brief: Bidirectional fleet-to-studio track & IP sync facade backed by canonical RobotFleetRegistry.
# @exports: load_http_fleet_ip_map, sync_studio_tracks_from_fleet, sync_db_path_from_fleet_map, sync_fleet_from_studio_track, upsert_missing_fleet_tracks, sync_fleet_track_deletion, delete_studio_tracks_for_robot

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.domain.track_entities import TRACK_COLOR_PALETTE
from src.network.robot_fleet_registry import (
    RobotFleetRegistry,
    get_fleet_registry,
    sync_db_path_from_fleet_map,
)


def _registry_for(fleet_file: Optional[Path] = None) -> RobotFleetRegistry:
    return get_fleet_registry() if fleet_file is None else RobotFleetRegistry(storage_file=fleet_file)


def _next_non_colliding_xy(occupied: List[Tuple[float, float]]) -> Tuple[float, float]:
    for idx in range(64):
        cx = round(-2.0 + (idx % 6) * 1.2, 2)
        cy = round((idx // 6) * 1.2, 2)
        if all(math.hypot(cx - ox, cy - oy) >= 0.75 for ox, oy in occupied):
            return cx, cy
    return (0.0, 0.0)


def upsert_missing_fleet_tracks(conn: Any, ip_map: Dict[str, str], insert_when_nonempty: bool = False) -> int:
    """Update existing Studio track IPs from `{TARGET_ID: ip}` and insert missing homepage fleet tracks when appropriate."""
    if not ip_map:
        return 0
    changed = 0
    for raw_tid, raw_ip in ip_map.items():
        tid, ip = str(raw_tid or "").strip().upper(), str(raw_ip or "").strip()
        if not tid or tid == "ALL":
            continue
        cur = conn.execute("UPDATE tracks SET robot_ip = ? WHERE UPPER(target_id) = ? AND robot_ip != ?", (ip, tid, ip))
        changed += max(0, int(cur.rowcount or 0))

    if not insert_when_nonempty and conn.execute("SELECT 1 FROM tracks LIMIT 1").fetchone() is not None:
        return changed

    task_row = conn.execute("SELECT id FROM tasks WHERE is_active = 1 ORDER BY id LIMIT 1").fetchone() or conn.execute("SELECT id FROM tasks ORDER BY id LIMIT 1").fetchone()
    if task_row is None:
        return changed
    task_id = int(task_row[0])
    rows = conn.execute("SELECT track_no, UPPER(target_id), init_x, init_y FROM tracks WHERE task_id = ?", (task_id,)).fetchall()
    existing_tids = {str(r[1] or "").upper() for r in rows}
    max_no = max((int(r[0] or 0) for r in rows), default=0)
    occupied: List[Tuple[float, float]] = [(float(r[2] or 0.0), float(r[3] or 0.0)) for r in rows]

    for raw_tid, raw_ip in ip_map.items():
        tid, ip = str(raw_tid or "").strip().upper(), str(raw_ip or "").strip()
        if not tid or tid == "ALL" or tid in existing_tids:
            continue
        max_no += 1
        ix, iy = _next_non_colliding_xy(occupied)
        occupied.append((ix, iy))
        existing_tids.add(tid)
        color = TRACK_COLOR_PALETTE[(max_no - 1) % len(TRACK_COLOR_PALETTE)]
        conn.execute(
            "INSERT INTO tracks (task_id, track_no, name, target_id, robot_id, robot_ip, init_x, init_y, init_yaw, color_hex) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?)",
            (task_id, max_no, f"G1-{tid}", tid, tid, ip, ix, iy, color),
        )
        changed += 1
    return changed


def load_http_fleet_ip_map(fleet_file: Optional[Path] = None) -> Dict[str, str]:
    """Load `{TARGET_ID: ip}` mapping from canonical or specified fleet JSON."""
    reg = _registry_for(fleet_file)
    if fleet_file is None:
        reg.reload()
    return reg.get_ip_map()


def sync_studio_tracks_from_fleet(db: Any, fleet_file: Optional[Path] = None) -> int:
    """Synchronize Stage Studio SQLite `tracks` and `robot_ip` from the unified fleet registry."""
    if fleet_file is not None:
        return sync_db_path_from_fleet_map(load_http_fleet_ip_map(fleet_file), db_path=db.db_path)
    return get_fleet_registry().sync_studio_tracks(db)


def sync_fleet_from_studio_track(target_id: str, robot_ip: str, fleet_file: Optional[Path] = None) -> None:
    """Persist an added or edited Studio track endpoint back into the shared fleet registry."""
    _registry_for(fleet_file).upsert_endpoint(target_id, robot_ip, sync_studio_db=False)


def delete_studio_tracks_for_robot(svc: Any, target_id: str) -> int:
    """Delete Studio tracks matching target_id when a robot is removed from the fleet."""
    tid = str(target_id or "").strip().upper()
    if not tid:
        return 0
    deleted = 0
    for tr in list(getattr(svc, "tracks", ()) or ()):
        if str(getattr(tr, "target_id", "") or "").strip().upper() == tid and tr.id is not None:
            svc.scene_repo.delete_track(tr.id)
            deleted += 1
    return deleted


def sync_fleet_track_deletion(svc: Any, snap_track: Any, restore: bool) -> None:
    """Track deletions stay scoped to Studio timeline; undo only backfills missing endpoint."""
    from src.core.paths import get_paths
    if not restore:
        return
    try:
        if svc.db.db_path.resolve() != get_paths().db_path.resolve():
            return
        reg = get_fleet_registry()
        tid = str(snap_track.target_id or "").strip().upper()
        if tid and snap_track.robot_ip and tid not in reg.get_ip_map():
            reg.upsert_endpoint(tid, snap_track.robot_ip, sync_studio_db=False)
    except OSError:
        pass
