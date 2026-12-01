# @file: src/commands/teleop_order_guard.py
# @brief: Monotonic session sequence guard preventing stale delayed teleop HTTP requests from overriding STOP.
# @exports: extract_teleop_meta, TeleopOrderGuard

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Optional, Tuple

from src.config.agent_logger import log_agent_event

_MAX_SESSIONS = 32
_ROTATION_CMDS = ("TURN_LEFT", "TURN_RIGHT")


def extract_teleop_meta(data: Optional[Dict[str, Any]] = None) -> Tuple[str, int]:
    """Parse optional (teleop_session, teleop_seq) from HTTP request JSON body safely."""
    if not isinstance(data, dict):
        return "", 0
    sess = str(data.get("teleop_session") or "").strip()[:48]
    raw_seq = data.get("teleop_seq", 0)
    try:
        seq = int(raw_seq or 0)
    except (ValueError, TypeError):
        seq = 0
    return (sess, seq) if (sess and seq > 0) else ("", 0)


class TeleopOrderGuard:
    """Serializes teleop move/stop UDP dispatches and drops out-of-order delayed requests per session."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._order = []  # type: ignore[var-annotated]

    @staticmethod
    def _track_for(cmd: str) -> str:
        return "rotation" if cmd.strip().upper() in _ROTATION_CMDS else "translation"

    def _ensure_session(self, session: str) -> Dict[str, Any]:
        st = self._sessions.get(session)
        if st is None:
            st = {"last_stop_seq": 0, "track_seq": {"translation": 0, "rotation": 0}}
            self._sessions[session] = st
            self._order.append(session)
            while len(self._order) > _MAX_SESSIONS:
                evict = self._order.pop(0)
                self._sessions.pop(evict, None)
        return st

    def dispatch_move(
        self, session: str, seq: int, cmd: str, dispatch_fn: Callable[[], Any],
    ) -> Tuple[bool, Any]:
        """Serialize move UDP send; drop delayed move if superseded by STOP or newer same-track seq."""
        track = self._track_for(cmd)
        with self._lock:
            if session and seq > 0:
                st = self._ensure_session(session)
                last_stop = int(st["last_stop_seq"])
                last_trk = int(st["track_seq"][track])
                if seq <= last_stop or seq <= last_trk:
                    reason = (
                        f"已忽略乱序过期运动指令 {cmd} (seq={seq}, last_stop={last_stop}, last_{track}={last_trk})"
                    )
                    log_agent_event(
                        "TELEOP_STALE_DROP", reason,
                        session=session, seq=seq, cmd=cmd, track=track, last_stop=last_stop, last_track=last_trk,
                    )
                    return True, reason
                st["track_seq"][track] = seq
            return False, dispatch_fn()

    def dispatch_stop(
        self, session: str, seq: int, emergency: bool, dispatch_fn: Callable[[], Any],
    ) -> Tuple[bool, Any]:
        """Serialize STOP/EMERGENCY UDP send; always advance stop barrier and drop stale non-emergency stops."""
        with self._lock:
            if session and seq > 0:
                st = self._ensure_session(session)
                if seq > int(st["last_stop_seq"]):
                    st["last_stop_seq"] = seq
                max_trk = max(int(st["track_seq"]["translation"]), int(st["track_seq"]["rotation"]))
                if (not emergency) and seq < max_trk:
                    reason = f"已忽略过期软停 STOP (seq={seq}, newer_move={max_trk})"
                    log_agent_event("TELEOP_STALE_STOP_DROP", reason, session=session, seq=seq, newer_move=max_trk)
                    return True, reason
            return False, dispatch_fn()
