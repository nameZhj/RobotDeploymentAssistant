# @file: src/commands/teleop_watchdog.py
# @brief: Independent onboard cmd_vel dead-man watchdog stopping robot motion cleanly if teleop stream drops.
# @exports: TeleopDeadmanWatchdog

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, Optional

from src.config.agent_logger import log_agent_event


class TeleopDeadmanWatchdog:
    """Monitors active velocity teleop stream and triggers local stop when frames cease arriving."""

    def __init__(self, on_timeout: Callable[[], None], timeout_s: float = 0.80) -> None:
        self._on_timeout = on_timeout
        self._timeout_s = max(0.30, min(2.0, float(timeout_s)))
        self._lock = threading.Lock()
        self._armed = False
        self._last_move_ts = 0.0
        self._robot_id = "A"
        self._last_timeout_event: Optional[Dict[str, Any]] = None
        self._stop_ev = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="TeleopWatchdog")
        self._thread.start()

    def arm_move(self, robot_id: str = "A") -> None:
        """Record a valid teleop velocity frame and (re)arm the watchdog timer."""
        with self._lock:
            self._armed = True
            self._last_move_ts = time.monotonic()
            if robot_id:
                self._robot_id = str(robot_id).strip().upper()

    def disarm(self) -> None:
        """Disarm watchdog cleanly when stop, stand, passive, or release arrives."""
        with self._lock:
            self._armed = False

    def last_timeout_event(self) -> Optional[Dict[str, Any]]:
        """Return the latest watchdog timeout telemetry snapshot, if any."""
        with self._lock:
            return dict(self._last_timeout_event) if self._last_timeout_event else None

    def stop(self) -> None:
        self._stop_ev.set()
        self.disarm()

    def _run(self) -> None:
        while not self._stop_ev.is_set():
            self._stop_ev.wait(0.05)
            if self._stop_ev.is_set():
                break
            fire = False
            rid = "A"
            with self._lock:
                if self._armed and (time.monotonic() - self._last_move_ts) >= self._timeout_s:
                    self._armed = False
                    rid = self._robot_id
                    self._last_timeout_event = {
                        "code": "WATCHDOG_TIMEOUT_STOP",
                        "robot_id": rid,
                        "ts": time.time(),
                        "timeout_s": self._timeout_s,
                    }
                    fire = True
            if fire:
                log_agent_event(
                    "WATCHDOG_TIMEOUT_STOP",
                    f"teleop dead-man timeout ({self._timeout_s:.2f}s) triggered auto-stop",
                    ok=True,
                    robot_id=rid,
                )
                try:
                    self._on_timeout()
                except Exception as ex:
                    log_agent_event("WATCHDOG_ERR", f"watchdog stop callback error: {ex}", ok=False)
