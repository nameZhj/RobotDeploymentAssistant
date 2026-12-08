# @file: src/network/clock_sync_service.py
# @brief: Application-layer 4-timestamp LAN clock offset estimator using min-RTT filtering for multi-robot sync.
# @exports: ClockSyncSample, ClockSyncService, get_clock_sync_service

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from src.protocol.robot_http_client import RobotHttpClient


@dataclass(frozen=True)
class ClockSyncSample:
    """Cached application-layer host-to-robot clock offset estimate (offset_ms = robot_now - host_now)."""

    robot_id: str
    robot_ip: str
    offset_ms: float = 0.0
    min_rtt_ms: float = 999.0
    max_skew_ms: float = 500.0
    health: str = "UNSYNCED"  # "SYNCED" | "DEGRADED" | "UNSYNCED"
    synced_at: float = 0.0
    supported: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _classify_health(max_skew_ms: float, supported: bool) -> str:
    if not supported:
        return "UNSYNCED"
    if max_skew_ms <= 15.0:
        return "SYNCED"
    if max_skew_ms <= 50.0:
        return "DEGRADED"
    return "UNSYNCED"


class ClockSyncService:
    """Estimates per-robot clock offset via 4-timestamp min-RTT sampling without OS time privileges."""

    def __init__(self, client: Optional[RobotHttpClient] = None) -> None:
        self._client = client or RobotHttpClient(timeout_s=1.2)
        self._lock = threading.RLock()
        self._cache: Dict[str, ClockSyncSample] = {}

    def sync_robot(
        self, robot_id: str, robot_ip: str, port: Optional[int] = None, samples: int = 7,
    ) -> ClockSyncSample:
        rid = str(robot_id or "A").strip().upper()
        ip = str(robot_ip or "").strip()
        if not ip:
            return ClockSyncSample(robot_id=rid, robot_ip="", health="UNSYNCED", supported=False)

        best: Optional[Tuple[float, float]] = None  # (rtt_ms, offset_ms)
        supported = True
        warm = self._client.time_sync(ip, int(time.time_ns() // 1_000_000), port=port)
        if warm.status_code == 404:
            supported = False
        if supported:
            for _ in range(max(1, int(samples))):
                t1_ms = time.time_ns() / 1_000_000.0
                p1_ns = time.perf_counter_ns()
                resp = self._client.time_sync(ip, int(round(t1_ms)), port=port)
                elapsed_ms = (time.perf_counter_ns() - p1_ns) / 1_000_000.0
                t4_ms = t1_ms + elapsed_ms
                if resp.status_code == 404:
                    supported = False
                    break
                if not resp.ok:
                    continue
                try:
                    t2 = float(resp.data.get("t2_ms") or t1_ms)
                    t3 = float(resp.data.get("t3_ms") or t2)
                except (ValueError, TypeError):
                    continue
                rtt = max(0.0, elapsed_ms - max(0.0, t3 - t2))
                offset = ((t2 - t1_ms) + (t3 - t4_ms)) / 2.0
                if best is None or rtt < best[0]:
                    best = (rtt, offset)

        now_mono = time.monotonic()
        if not supported:
            sample = ClockSyncSample(
                robot_id=rid, robot_ip=ip, offset_ms=0.0, min_rtt_ms=0.0, max_skew_ms=0.0,
                health="UNSYNCED", synced_at=now_mono, supported=False,
            )
        elif best is None:
            sample = ClockSyncSample(
                robot_id=rid, robot_ip=ip, offset_ms=0.0, min_rtt_ms=999.0, max_skew_ms=500.0,
                health="UNSYNCED", synced_at=now_mono, supported=True,
            )
        else:
            min_rtt, offset_ms = best
            skew = round(min_rtt / 2.0, 2)
            sample = ClockSyncSample(
                robot_id=rid,
                robot_ip=ip,
                offset_ms=round(offset_ms, 2),
                min_rtt_ms=round(min_rtt, 2),
                max_skew_ms=skew,
                health=_classify_health(skew, True),
                synced_at=now_mono,
                supported=True,
            )
        with self._lock:
            self._cache[rid] = sample
        return sample

    def ensure_synced_multi(
        self, targets: List[Tuple[str, str, int]], max_age_s: float = 30.0, force: bool = False,
    ) -> Dict[str, ClockSyncSample]:
        now_mono = time.monotonic()
        out: Dict[str, ClockSyncSample] = {}
        stale: List[Tuple[str, str, int]] = []
        with self._lock:
            for tid, ip, port in targets:
                rid = str(tid or "A").strip().upper()
                cached = self._cache.get(rid)
                if (
                    not force
                    and cached is not None
                    and cached.robot_ip == ip
                    and (now_mono - cached.synced_at) <= max_age_s
                ):
                    out[rid] = cached
                else:
                    stale.append((rid, ip, port))
        if stale:
            with ThreadPoolExecutor(max_workers=min(32, len(stale))) as pool:
                for res in pool.map(lambda t: self.sync_robot(t[0], t[1], port=t[2]), stale):
                    out[res.robot_id] = res
        return out

    def get_cached(self, robot_id: str) -> Optional[ClockSyncSample]:
        with self._lock:
            return self._cache.get(str(robot_id or "").strip().upper())

    def get_snapshot(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {k: v.to_dict() for k, v in self._cache.items()}


_SYNC_LOCK = threading.Lock()
_SYNC_SVC: Optional[ClockSyncService] = None


def get_clock_sync_service() -> ClockSyncService:
    """Return process-wide ClockSyncService singleton."""
    global _SYNC_SVC
    with _SYNC_LOCK:
        if _SYNC_SVC is None:
            _SYNC_SVC = ClockSyncService()
        return _SYNC_SVC
