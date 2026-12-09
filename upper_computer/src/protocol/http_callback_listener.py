# @file: src/protocol/http_callback_listener.py
# @brief: Upper computer HTTP webhook listener receiving authentic lower computer task-chain and telemetry callbacks.
# @exports: HttpCallbackListener

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any, Dict, List, Optional

from src.core.event_bus import StudioEvent, StudioEventBus
from src.network.local_lan import resolve_local_ip_for_peer


def _resolve_local_ip_for(peer_ip: str) -> str:
    return resolve_local_ip_for_peer(peer_ip)


class _ThreadedCallbackServer(ThreadingHTTPServer):
    request_queue_size = 64
    daemon_threads = True
    allow_reuse_address = True


class HttpCallbackListener:
    """Receives lower-computer HTTP callbacks and publishes live events onto StudioEventBus."""

    def __init__(self, bus: Optional[StudioEventBus] = None, host: str = "0.0.0.0", port: int = 0) -> None:
        self.bus = bus
        self.host = host
        self.port = port
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.events: List[Dict[str, Any]] = []
        self.latest_by_target: Dict[str, Dict[str, Any]] = {}

    @property
    def is_running(self) -> bool:
        return self._httpd is not None

    @property
    def bound_port(self) -> int:
        return int(self._httpd.server_address[1]) if self._httpd else self.port

    def callback_url_for(self, robot_ip: str) -> str:
        if not self.is_running:
            self.start()
        local_ip = "127.0.0.1" if robot_ip in ("127.0.0.1", "localhost") else _resolve_local_ip_for(robot_ip)
        return f"http://{local_ip}:{self.bound_port}/api/v1/callbacks/robot"

    def start(self) -> int:
        if self._httpd is not None:
            return self.bound_port
        with self._lock:
            if self._httpd is not None:
                return self.bound_port
            owner = self

            class _Handler(BaseHTTPRequestHandler):
                def log_message(self, format: str, *args) -> None:  # noqa: A002
                    return

                def do_POST(self) -> None:  # noqa: N802
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    raw = self.rfile.read(ln) if ln > 0 else b"{}"
                    try:
                        payload = json.loads(raw.decode("utf-8"))
                    except Exception:
                        self.send_response(400)
                        self.end_headers()
                        self.wfile.write(b'{"ok":false}')
                        return
                    owner._handle_event(payload)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"ok":true}')

            self._httpd = _ThreadedCallbackServer((self.host, self.port), _Handler)
            self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="UpperCallbackHTTP")
            self._thread.start()
            return self.bound_port

    def reconcile_live_state(self, target_id: str, live_state: Dict[str, Any]) -> None:
        """Clear or sync stale webhook lock/fault fields when fresh health or SSE state arrives."""
        if not isinstance(live_state, dict) or not live_state:
            return
        tgt = str(target_id or "A").strip().upper()
        sync_keys = (
            "motion_state", "active_dance", "safety_locked", "estop_locked", "active_faults",
            "lock_reason", "operational_state", "nav_status", "nav_reason", "relocalize_status",
        )
        with self._lock:
            existing = self.latest_by_target.get(tgt)
            if existing is None and not any(k in live_state for k in sync_keys):
                return
            merged = dict(existing or {})
            for key in sync_keys:
                if key in live_state and live_state[key] is not None:
                    merged[key] = list(live_state[key]) if key == "active_faults" else live_state[key]
            if any(k in live_state for k in ("safety_locked", "estop_locked", "operational_state", "motion_state")):
                ms_up = str(live_state.get("motion_state") or "").strip().upper()
                op_up = str(live_state.get("operational_state") or "").strip().upper()
                is_locked = (
                    bool(live_state.get("safety_locked"))
                    or bool(live_state.get("estop_locked"))
                    or ms_up in ("ESTOP", "FAULT", "MANUAL_OVERRIDE")
                    or op_up == "ESTOP_LOCKED"
                )
                merged["safety_locked"] = bool(live_state.get("safety_locked")) if "safety_locked" in live_state else is_locked
                merged["estop_locked"] = bool(live_state.get("estop_locked", False))
                if not is_locked:
                    merged["safety_locked"] = False
                    merged["estop_locked"] = False
                    merged["lock_reason"] = ""
                    merged["active_faults"] = list(live_state.get("active_faults") or []) if "active_faults" in live_state else []
                    if merged.get("last_event") == "ROBOT_FAULT":
                        merged["error"] = ""
            self.latest_by_target[tgt] = merged

    def _handle_event(self, payload: Dict[str, Any]) -> None:
        state_obj = payload.get("state") if isinstance(payload.get("state"), dict) else {}
        rstate_obj = payload.get("robot_state") if isinstance(payload.get("robot_state"), dict) else {}
        tgt = str(payload.get("target_id") or rstate_obj.get("target_id") or state_obj.get("target_id") or "A").upper()
        ev_name = str(payload.get("event") or "")
        with self._lock:
            self.events.append(payload)
            if len(self.events) > 300:
                self.events = self.events[-150:]
            merged = dict(self.latest_by_target.get(tgt, {}))
            merged.update(rstate_obj)
            merged.update(state_obj)
            merged["last_event"] = ev_name
            for key in (
                "pose", "remaining_distance_m", "localization_confidence", "localization_delay_ms",
                "local_nav_status", "error", "motion_state", "active_dance", "nav_input", "nav_status", "nav_reason",
                "active_faults", "safety_locked", "estop_locked", "lock_reason", "relocalize_status",
            ):
                if key in payload:
                    merged[key] = payload[key]
            if ev_name == "ROBOT_FAULT_CLEARED" or (
                isinstance(rstate_obj, dict) and rstate_obj.get("safety_locked") is False and not rstate_obj.get("estop_locked")
            ):
                merged["safety_locked"] = bool(payload.get("safety_locked", False))
                merged["estop_locked"] = bool(rstate_obj.get("estop_locked", False))
                if not merged["safety_locked"] and not merged["estop_locked"]:
                    merged["lock_reason"] = ""
                    merged["error"] = ""
                    if "active_faults" not in payload and "active_faults" not in rstate_obj:
                        merged["active_faults"] = []
            if "title" in payload:
                merged["current_node_title"] = payload["title"]
            self.latest_by_target[tgt] = merged
        if self.bus is not None:
            self.bus.publish(StudioEvent.ROBOT_TELEMETRY_UPDATED, {"target_id": tgt, "payload": payload})

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
            self._thread = None
