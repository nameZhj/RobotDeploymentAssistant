# @file: src/ui/mapping/teleop_dock_helper.py
# @brief: Thin SLAM teleop bridge delegating to UnifiedQtTeleopController, off-GUI cloud frame builder, and PCD persistence.
# @exports: TeleopQtBridge, MappingKeyEventFilter, AsyncCloudFrameBuilder, persist_slam_pcd_map, record_saved_map_cas_async, bind_fleet_targets_refresh, validate_mapping_start_prereqs, build_mapping_target_entries, sync_mapping_target_combo, pick_sole_online_tid

from __future__ import annotations

from pathlib import Path
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import numpy as np
from PySide6.QtCore import QObject, Signal

from src.core.paths import get_paths
from src.domain.map_entities import PcdMapEntity
from src.math.map_stage_transform import resolve_pcd_floor_leveling
from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.robot_fleet_registry import get_fleet_registry
from src.persistence.pcd_grid_generator import generate_occupancy_grid_png, rasterize_cloud_to_qimage
from src.persistence.pcd_parser import PcdPointCloud, load_pcd
from src.protocol.receipt_bus import get_receipt_bus
from src.services.host_cas_map_store import get_host_cas_map_store, sanitize_map_id
from src.services.studio_state_service import StudioStateService
from src.ui.common.unified_teleop_controller import (
    UnifiedQtTeleopController,
    UnifiedTeleopKeyFilter,
    clear_stray_input_focus,
)
from src.ui.design_system.u_buttons import UButton
from src.ui.mapping.nav_relocalize_helper import MappingCloudAccumulator, colorize_point_cloud_z


class TeleopQtBridge(UnifiedQtTeleopController):
    """SLAM mapping adapter over UnifiedQtTeleopController preserving dock API & homepage parity."""

    def __init__(
        self,
        state: StudioStateService,
        is_mapping_active: Callable[[], bool],
        is_input_focused: Callable[[], bool],
        pad_buttons: Dict[str, UButton],
        parent: QObject | None = None,
    ) -> None:
        self.state = state

        def _target() -> Tuple[str, str]:
            st = state.slam_client.state
            return (str(st.target_id or "A").upper(), str(st.robot_ip or "").strip())

        def _on_sent(frame: str) -> None:
            state.slam_client.state.last_frame_sent = frame

        super().__init__(
            http_client=state.http_rpc,
            target_resolver=_target,
            is_active=is_mapping_active,
            is_input_focused=is_input_focused,
            pad_buttons=pad_buttons,
            active_variant="primary",
            exit_nav_on_posture=False,
            is_mapping_active=is_mapping_active,
            use_shared_bridge=True,
            on_frame_sent=_on_sent,
            parent=parent,
        )
        self.errorOccurred.connect(lambda msg: self.state.notify(msg, "warn"))

    def clear_stray_input_focus(self) -> None:
        clear_stray_input_focus()


class MappingKeyEventFilter(UnifiedTeleopKeyFilter):
    """Application-level key/focus filter bound cleanly to NavigationMapPage & TeleopMappingDock."""

    def __init__(self, page, dock, parent: Optional[QObject] = None) -> None:
        super().__init__(
            host_widget=page,
            teleop=dock.key_bridge,
            is_teleop_active=dock.is_mapping_active,
            modal_owner=None,
            parent=parent or page,
        )


class AsyncCloudFrameBuilder(QObject):
    """Coalescing single-worker pipeline keeping voxel dedup, Z-coloring, and 2D rasterization off the GUI thread."""

    frameReady = Signal(object, object, object, float, float, float)  # (merged_xyz, rgb_xyz, qimage, ox, oy, res)

    def __init__(
        self,
        accumulator: MappingCloudAccumulator,
        min_interval_s: float = 0.35,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._acc = accumulator
        self._min_interval_s = max(0.05, float(min_interval_s))
        self._lock = threading.Lock()
        self._pending_chunks: List[np.ndarray] = []
        self._pending_replace: bool = False
        self._gen: int = 0
        self._last_build_t: float = 0.0
        self._wake = threading.Event()
        self._stop_ev = threading.Event()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="MappingCloudWorker")
        self._thread.start()
        self.destroyed.connect(self.stop)

    def submit(self, pts: Optional[np.ndarray], replace: bool = False) -> None:
        if self._stop_ev.is_set() or pts is None or len(pts) == 0:
            return
        with self._lock:
            if replace:
                self._pending_chunks = [pts]
                self._pending_replace = True
            else:
                self._pending_chunks.append(pts)
        self._wake.set()

    def reset(self) -> None:
        with self._lock:
            self._gen += 1
            self._pending_chunks.clear()
            self._pending_replace = False
            self._last_build_t = 0.0

    def stop(self, _=None) -> None:
        self._stop_ev.set()
        self._wake.set()

    def _run_loop(self) -> None:
        while not self._stop_ev.is_set():
            self._wake.wait(timeout=0.5)
            self._wake.clear()
            if self._stop_ev.is_set():
                break
            wait_s = self._min_interval_s - (time.monotonic() - self._last_build_t)
            if wait_s > 0.01:
                self._stop_ev.wait(wait_s)
                if self._stop_ev.is_set():
                    break
            with self._lock:
                if not self._pending_chunks:
                    continue
                gen = self._gen
                replace = self._pending_replace
                chunks = list(self._pending_chunks)
                self._pending_chunks.clear()
                self._pending_replace = False
            batch = chunks[0] if len(chunks) == 1 else np.vstack(chunks)
            merged = self._acc.set_points(batch) if replace else self._acc.add_points(batch)
            if self._stop_ev.is_set() or gen != self._gen:
                continue
            rgb = colorize_point_cloud_z(merged) if len(merged) > 0 else None
            if len(merged) > 0:
                img, ox, oy, res = rasterize_cloud_to_qimage(merged, resolution=0.05, already_leveled=True)
            else:
                img, ox, oy, res = None, 0.0, 0.0, 0.05
            if self._stop_ev.is_set() or gen != self._gen:
                continue
            self._last_build_t = time.monotonic()
            self.frameReady.emit(merged, rgb, img, float(ox), float(oy), float(res))


def persist_slam_pcd_map(
    state: StudioStateService, name: str, cached_raw_points: Optional[np.ndarray] = None,
) -> tuple[PcdMapEntity, PcdPointCloud]:
    """Finish mapping on lower computer, save local live cloud (0 transfer) with onboard map metadata, and index grid."""
    out_pcd = state.slam_client.save_live_map(name, local_raw_points=cached_raw_points)
    meta = dict(getattr(state.slam_client.state, "last_save_meta", None) or {})
    cloud = load_pcd(out_pcd, max_points=250000)
    png = get_paths().pcd_cache_dir / f"{out_pcd.stem}_grid_v3.png"
    lvl = resolve_pcd_floor_leveling(out_pcd)
    grid = generate_occupancy_grid_png(cloud, png, level_tf=lvl)
    calib: Dict[str, Any] = {
        "onboard_map_name": str(meta.get("map_name") or out_pcd.stem),
        "onboard_remote_path": str(meta.get("saved_path") or ""),
        "onboard_preview_only": bool(meta.get("is_preview", False)),
        "onboard_sha256": str(meta.get("onboard_sha256") or ""),
        "onboard_robot_ip": str(meta.get("robot_ip") or ""),
    }
    ent = PcdMapEntity(
        name=out_pcd.stem, file_path=str(out_pcd),
        file_size=int(meta.get("original_size_bytes") or out_pcd.stat().st_size),
        point_count=int(meta.get("original_point_count") or cloud.header.points),
        grid_png_path=grid.png_path, resolution=grid.resolution,
        origin_x=grid.origin_x, origin_y=grid.origin_y, calib_matrix=calib,
    )
    saved = state.map_repo.upsert_map(ent)
    return saved, cloud


def record_saved_map_cas_async(saved: PcdMapEntity, robot_id: str = "") -> None:
    """Index saved PCD map in HostCasMapStore in background and emit MAP_SAVED_AND_CACHED receipt."""
    if isinstance(saved.calib_matrix, dict) and saved.calib_matrix.get("onboard_preview_only"):
        return
    def _worker() -> None:
        try:
            pcd_p = Path(str(saved.file_path or ""))
            if not pcd_p.is_file():
                return
            cid = sanitize_map_id(pcd_p.stem)
            mf = get_host_cas_map_store().index_local_pcd(cid, pcd_p, display_name=saved.name or cid)
            get_receipt_bus().emit(
                robot_id=robot_id or "HOST", category="MAP", level="SUCCESS",
                code="MAP_SAVED_AND_CACHED",
                message=f"地图「{saved.name}」已保存并缓存至 CAS ({str(mf.get('content_hash') or '')[:16]})",
            )
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True, name="CasSaveIndex").start()


def bind_fleet_targets_refresh(owner: Any, emit_fn: Callable[[], None]) -> None:
    """Subscribe owner safely to GlobalFleetSelectionStore with auto-unsubscribe on Qt destroyed."""
    def _cb(_snap: Dict[str, Any]) -> None:
        try:
            emit_fn()
        except RuntimeError:
            pass

    get_fleet_selection_store().subscribe(_cb)
    owner.destroyed.connect(lambda: get_fleet_selection_store().unsubscribe(_cb))


def validate_mapping_start_prereqs(state: StudioStateService, target_id: str) -> Optional[str]:
    """Reject mapping start if show/task chain is running or target robot has identity conflict."""
    if getattr(state, "is_show_running", False):
        return "编排表演或任务链执行中，禁止启动遥控建图"
    conflict = get_fleet_selection_store().is_identity_conflicted(target_id)
    if conflict:
        return f"目标机器人身份冲突，请先在首页确认重绑: {conflict}"
    return None


def build_mapping_target_entries(state: StudioStateService) -> List[Tuple[str, Tuple[str, str]]]:
    """Collect ordered (label, (tid, ip)) target entries from tracks and fleet registry."""
    reg_ips = get_fleet_registry().get_ip_map()
    seen, entries = set(), []
    for t in state.tracks:
        tid = str(t.target_id or "").strip().upper()
        if tid and tid not in seen:
            seen.add(tid)
            entries.append((f"{t.name} [{tid}]", (tid, reg_ips.get(tid) or str(t.robot_ip or "").strip())))
    for r in get_fleet_registry().get_robots():
        tid, ip = str(r.get("id") or "").strip().upper(), str(r.get("ip") or "").strip()
        if tid and ip and tid not in seen:
            seen.add(tid)
            entries.append((f"G1-{tid} [{tid}]", (tid, ip)))
    return entries


def sync_mapping_target_combo(combo: Any, entries: List[Tuple[str, Any]], preferred_tid: str = "") -> bool:
    """Update target combo only when entries changed, preserving selection by robot ID (tid)."""
    items = entries or [("请先添加机器人轨道", None)]
    existing = [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())]
    if existing == items:
        return False
    cur = combo.current_data()
    cur_tid = str(cur[0]).strip().upper() if isinstance(cur, tuple) and cur else ""
    want_tid = cur_tid or str(preferred_tid or "").strip().upper()
    combo.blockSignals(True)
    try:
        combo.clear()
        for label, data in items:
            combo.addItem(label, data)
        if want_tid:
            for idx in range(combo.count()):
                d = combo.itemData(idx)
                if isinstance(d, tuple) and d and str(d[0]).strip().upper() == want_tid:
                    combo.setCurrentIndex(idx)
                    break
    finally:
        combo.blockSignals(False)
    return True


def pick_sole_online_tid(combo: Any, live_poses: Any, online_by_ip: Dict[str, bool]) -> str:
    """Return the sole online robot ID in combo when exactly one robot is online, else ''."""
    online_store = set(live_poses.get_online_target_ids()) if live_poses is not None else set()
    online_tids: List[str] = []
    for idx in range(combo.count()):
        d = combo.itemData(idx)
        if not (isinstance(d, tuple) and len(d) >= 2 and d[0]):
            continue
        tid, ip = str(d[0]).strip().upper(), str(d[1] or "").strip()
        is_on = bool(online_by_ip[ip]) if (ip and ip in online_by_ip) else (tid in online_store)
        if is_on and tid not in online_tids:
            online_tids.append(tid)
    return online_tids[0] if len(online_tids) == 1 else ""
