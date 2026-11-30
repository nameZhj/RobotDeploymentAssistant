# @file: src/ui/shell/fleet_live_pose_coordinator.py
# @brief: App-wide multi-robot SSE live pose coordinator streaming real robot positions to all studio maps & modals.
# @exports: FleetLivePoseCoordinator

from __future__ import annotations

import time
from typing import Any, Dict, List
from PySide6.QtCore import QObject

from src.core.event_bus import StudioEvent
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import run_in_background
from src.ui.mapping.nav_live_poller import NavLiveStreamWorker


class FleetLivePoseCoordinator(QObject):
    """Maintains persistent NavLiveStreamWorker streams per robot IP so every map view stays synced."""

    def __init__(self, state: StudioStateService, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._running: bool = False
        self._workers: Dict[str, NavLiveStreamWorker] = {}
        self._last_ensure_mono: Dict[str, float] = {}
        self._ensure_in_flight: set[str] = set()
        state.bus.subscribe(StudioEvent.TRACKS_UPDATED, lambda _p: self.sync_fleet() if self._running else None)

    def start(self) -> None:
        self._running = True
        self.sync_fleet()

    def stop(self) -> None:
        self._running = False
        for w in list(self._workers.values()):
            w.stop_stream()
            w.deleteLater()
        self._workers.clear()

    def _ip_targets(self) -> Dict[str, List[str]]:
        grouped: Dict[str, List[str]] = {}
        for tr in self.state.tracks:
            ip = str(getattr(tr, "robot_ip", "") or "").strip()
            if not ip:
                continue
            tid = str(getattr(tr, "target_id", "") or "A").upper()
            bucket = grouped.setdefault(ip, [])
            if tid not in bucket:
                bucket.append(tid)
        return grouped

    def sync_fleet(self) -> None:
        if not self._running:
            return
        targets = self._ip_targets()
        for dead_ip in [ip for ip in self._workers if ip not in targets]:
            w = self._workers.pop(dead_ip)
            w.stop_stream()
            w.deleteLater()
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
        tids = self._ip_targets().get(ip) or ["A"]
        has_pose = bool(ok and self.state.live_poses.get_stage_pose(tids[0]) is not None)
        self.state.bus.publish(StudioEvent.GLOBAL_STATUS_UPDATED, {
            "ip": ip, "online": bool(ok), "has_pose": has_pose, "locating": bool(ok and not has_pose),
        })

    def _on_live_state(self, ip: str, state_dict: Dict[str, Any]) -> None:
        if self._is_mapping_ip(ip) or not isinstance(state_dict, dict):
            return
        tids = self._ip_targets().get(ip) or ["A"]
        for idx, tid in enumerate(tids):
            self.state.live_poses.update_from_sse(tid, ip, state_dict, publish_global_status=(idx == 0))
        p = state_dict.get("pose")
        has_pose = isinstance(p, dict) and "x" in p and "y" in p
        if not has_pose or not bool(state_dict.get("ros_available", False)):
            self.request_ensure_localization(ip, force=False)

    def request_ensure_localization(self, ip: str = "", force: bool = False) -> None:
        """Ask lower computer to start localization cleanly if needed, throttled per IP."""
        ips = [ip.strip()] if ip and ip.strip() else list(self._ip_targets().keys())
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
                    tgt_ip, prepare_posture=False, allow_interrupt_mapping=False,
                ),
                on_done=_done,
                on_error=_done,
                busy_text=None,
            )
