# @file: src/ui/mapping/teleop_dock_helper.py
# @brief: Thin SLAM teleop bridge delegating to UnifiedQtTeleopController, off-GUI cloud frame builder, and PCD persistence.
# @exports: TeleopQtBridge, MappingKeyEventFilter, AsyncCloudFrameBuilder, persist_slam_pcd_map

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import numpy as np
from PySide6.QtCore import QObject, Signal

from src.core.paths import get_paths
from src.domain.map_entities import PcdMapEntity
from src.math.map_stage_transform import resolve_pcd_floor_leveling
from src.persistence.pcd_grid_generator import generate_occupancy_grid_png, rasterize_cloud_to_qimage
from src.persistence.pcd_parser import PcdPointCloud, load_pcd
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
