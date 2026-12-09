# @file: src/ui/shell/fleet_live_pose_coordinator.py
# @brief: App-wide multi-robot SSE live pose coordinator streaming real robot positions to all studio maps & modals.
# @exports: FleetLivePoseCoordinator

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QObject, Qt, Signal

from src.core.event_bus import StudioEvent
from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.robot_fleet_registry import get_fleet_registry
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import run_in_background
from src.ui.mapping.nav_live_poller import NavLiveStreamWorker


class FleetLivePoseCoordinator(QObject):
    """Maintains persistent NavLiveStreamWorker streams per robot IP so every map view stays synced."""

    _fleetChangedSignal = Signal()

    def __init__(self, state: StudioStateService, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._running: bool = False
        self._workers: Dict[str, NavLiveStreamWorker] = {}
        self._retired_workers: List[NavLiveStreamWorker] = []
        self._last_ensure_mono: Dict[str, float] = {}
        self._ensure_in_flight: set[str] = set()
        self._last_synced_fleet_sig: Optional[Set[Tuple[str, str]]] = None
        self._fleetChangedSignal.connect(self._on_fleet_store_changed, Qt.ConnectionType.QueuedConnection)
        self._store_cb = lambda _s: self._emit_fleet_changed()
        get_fleet_selection_store().subscribe(self._store_cb)
        self._tracks_sub = state.bus.subscribe(StudioEvent.TRACKS_UPDATED, lambda _p: self.sync_fleet() if self._running else None)
        self.destroyed.connect(self._cleanup_subs)

    def _cleanup_subs(self) -> None:
        get_fleet_selection_store().unsubscribe(self._store_cb)
        sub = getattr(self, "_tracks_sub", None)
        if sub is not None:
            self.state.bus.unsubscribe(sub.topic, sub.callback)
            self._tracks_sub = None

    def _retire_worker(self, w: NavLiveStreamWorker) -> None:
        w.shutdown()
        if w.has_active_threads():
            self._retired_workers.append(w)
        else:
            w.deleteLater()

    def _prune_retired_workers(self) -> None:
        still_running: List[NavLiveStreamWorker] = []
        for w in self._retired_workers:
            if w.has_active_threads():
                still_running.append(w)
            else:
                try:
                    w.deleteLater()
                except RuntimeError:
                    pass
        self._retired_workers = still_running

    def _emit_fleet_changed(self) -> None:
        try:
            self._fleetChangedSignal.emit()
        except RuntimeError:
            pass

    @staticmethod
    def _selected_target_set() -> Optional[Set[str]]:
        store = get_fleet_selection_store()
        return set(store.get_selected_ids()) if store.get_robots() else None

    @staticmethod
    def _active_loc_target_set() -> Optional[Set[str]]:
        store = get_fleet_selection_store()
        if not store.get_robots():
            return None
        targets = set(store.get_selected_ids())
        mid = store.get_mapping_robot_id()
        if mid:
            targets.add(mid)
        return targets

    @staticmethod
    def _current_fleet_sig() -> Set[Tuple[str, str]]:
        return {
            (str(r.get("id") or "").strip().upper(), str(r.get("ip") or "").strip())
            for r in get_fleet_registry().get_robots() if r.get("id")
        }

    def _on_fleet_store_changed(self) -> None:
        if not self._running:
            return
        fleet_sig = self._current_fleet_sig()
        track_sig = {(tr.target_id.strip().upper(), tr.robot_ip.strip()) for tr in self.state.tracks}
        is_mapping = bool(getattr(self.state.slam_client.state, "active", False))
        is_choreo = any(self.state.arbiter.get_state(tr.target_id).value == "CHOREO" for tr in self.state.tracks)
        if not is_mapping and not is_choreo:
            if self._last_synced_fleet_sig is not None and fleet_sig != self._last_synced_fleet_sig and fleet_sig != track_sig:
                self.state.reload_all()
                self.state.bus.publish(StudioEvent.TRACKS_UPDATED, None)
            self._last_synced_fleet_sig = fleet_sig
        self.sync_fleet()
        self.state.bus.publish(StudioEvent.LIVE_POSE_UPDATED, None)
        sel = self._active_loc_target_set()
        live = self.state.live_poses.get_all_stage_poses(selected_only=False)
        for ip, tids in self._ip_targets().items():
            if sel is not None and not any(t in sel for t in tids):
                continue
            if any(t not in live for t in tids):
                self.request_ensure_localization(ip, force=False)

    def start(self) -> None:
        self._running = True
        self._last_synced_fleet_sig = self._current_fleet_sig()
        get_fleet_selection_store().subscribe(self._store_cb)
        self.sync_fleet()

    def stop(self) -> None:
        self._running = False
        get_fleet_selection_store().unsubscribe(self._store_cb)
        for w in list(self._workers.values()):
            self._retire_worker(w)
        self._workers.clear()
        self._prune_retired_workers()

    def _ip_targets(self) -> Dict[str, List[str]]:
        grouped: Dict[str, List[str]] = {}
        seen_tids: set[str] = set()
        for r in get_fleet_registry().get_robots():
            rid = str(r.get("id") or "").strip().upper()
            ip = str(r.get("ip") or "").strip()
            if not rid or not ip:
                continue
            seen_tids.add(rid)
            bucket = grouped.setdefault(ip, [])
            if rid not in bucket:
                bucket.append(rid)
        for tr in self.state.tracks:
            tid = str(getattr(tr, "target_id", "") or "A").strip().upper()
            ip = str(getattr(tr, "robot_ip", "") or "").strip()
            if not ip or (tid and tid in seen_tids):
                continue
            bucket = grouped.setdefault(ip, [])
            if tid not in bucket:
                bucket.append(tid)
        return grouped

    def sync_fleet(self) -> None:
        if not self._running:
            return
        self._prune_retired_workers()
        targets = self._ip_targets()
        self.state.live_poses.prune_missing_targets({tid for tids in targets.values() for tid in tids})
        for dead_ip in [ip for ip in self._workers if ip not in targets]:
            self._retire_worker(self._workers.pop(dead_ip))
        for ip in targets:
            w = self._workers.get(ip)
            if w is None:
                w = NavLiveStreamWorker(self.state.http_rpc, self)
                w.set_cloud_enabled(False)
                w.liveStateReceived.connect(lambda st, r_ip=ip: self._on_live_state(r_ip, st))
                w.streamStatusChanged.connect(lambda ok, _m, r_ip=ip: self._on_stream_status(r_ip, ok))
                self._workers[ip] = w
            w.start_stream(ip)

    def _is_mapping_ip(self, ip: str) -> bool:
        sc = self.state.slam_client.state
        return bool(sc.active and (sc.robot_ip or "").strip() == ip)

    def _on_stream_status(self, ip: str, ok: bool) -> None:
        tids = self._ip_targets().get(ip)
        if not tids:
            return
        if not ok:
            for tid in tids:
                self.state.live_poses.mark_offline(tid)
        has_pose = bool(ok and self.state.live_poses.get_stage_pose(tids[0]) is not None)
        self.state.bus.publish(StudioEvent.GLOBAL_STATUS_UPDATED, {
            "ip": ip, "online": bool(ok), "has_pose": has_pose, "locating": bool(ok and not has_pose),
        })

    def _on_live_state(self, ip: str, state_dict: Dict[str, Any]) -> None:
        if self._is_mapping_ip(ip) or not isinstance(state_dict, dict):
            return
        tids = self._ip_targets().get(ip)
        if not tids:
            return
        for idx, tid in enumerate(tids):
            self.state.live_poses.update_from_sse(tid, ip, state_dict, publish_global_status=(idx == 0))
        p = state_dict.get("pose")
        has_pose = isinstance(p, dict) and "x" in p and "y" in p
        sel = self._active_loc_target_set()
        if (not has_pose or not bool(state_dict.get("ros_available", False))) and (sel is None or any(t in sel for t in tids)):
            self.request_ensure_localization(ip, force=False)

    def request_ensure_localization(self, ip: str = "", force: bool = False) -> None:
        """Ask lower computer to start localization cleanly if needed, throttled per IP."""
        if ip and ip.strip():
            ips = [ip.strip()]
        else:
            sel = self._active_loc_target_set()
            ips = [r_ip for r_ip, tids in self._ip_targets().items() if sel is None or any(t in sel for t in tids)]
        now = time.monotonic()
        for cur_ip in ips:
            if not cur_ip or self._is_mapping_ip(cur_ip) or cur_ip in self._ensure_in_flight:
                continue
            if not force and (now - self._last_ensure_mono.get(cur_ip, 0.0)) < 25.0:
                continue
            self._last_ensure_mono[cur_ip] = now
            self._ensure_in_flight.add(cur_ip)

            def _done(_r=None, tgt_ip: str = cur_ip) -> None:
                self._ensure_in_flight.discard(tgt_ip)

            run_in_background(
                lambda tgt_ip=cur_ip: self.state.http_rpc.ensure_localization(
                    tgt_ip, prepare_posture=False, allow_interrupt_mapping=False, wait_timeout_s=4.0, wait_for_planner=False,
                ),
                on_done=_done,
                on_error=_done,
                busy_text=None,
            )
