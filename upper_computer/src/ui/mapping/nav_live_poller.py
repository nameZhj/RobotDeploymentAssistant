# @file: src/ui/mapping/nav_live_poller.py
# @brief: Persistent HTTP/1.1 SSE client with non-blocking cloud fetch, generation-guarded non-blocking stop, and UI frame coalescing.
# @exports: NavLiveStreamWorker

from __future__ import annotations

import json
import socket
import threading
from typing import Any, Dict, Optional
from urllib.parse import urlparse
import warnings
import numpy as np
from PySide6.QtCore import QObject, Signal

from src.network.network_constants import get_default_http_port
from src.network.robot_fleet_registry import get_fleet_registry
from src.protocol.robot_http_client import RobotHttpClient


class NavLiveStreamWorker(QObject):
    """Connects to lower_computer GET /api/v1/slam/stream (SSE) with coalesced latest-frame UI delivery.

    Threading contract
    ------------------
    * ``start_stream`` / ``stop_stream`` are called from the GUI thread and never block: stopping
      only flips a generation counter + stop event and closes the active socket; daemon threads
      notice the generation change and exit on their own (no ``join`` on the GUI thread).
    * Worker threads never touch widgets; they only emit Qt signals (queued to the GUI thread).
    """

    liveStateReceived = Signal(dict)
    liveCloudReceived = Signal(object, int)  # (np.ndarray [N,3], cloud_seq)
    streamStatusChanged = Signal(bool, str)
    _wakeDrain = Signal()

    def __init__(self, http_client: Optional[RobotHttpClient] = None, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._http = http_client or RobotHttpClient(timeout_s=2.5)
        self._stop_ev = threading.Event()
        self._cloud_wake = threading.Event()
        self._sse_thread: Optional[threading.Thread] = None
        self._cloud_thread: Optional[threading.Thread] = None
        self._active_sock: Optional[socket.socket] = None
        self._robot_ip: str = ""
        self._robot_port: int = 0
        self._gen: int = 0
        self._alive: bool = True
        self._emit_lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._last_cloud_seq: int = 0
        self._target_cloud_seq: int = 0
        self._force_cloud_fetch: bool = False
        self._cloud_enabled: bool = False
        self._cloud_gen: int = 0

        # Coalescing mailbox so 20-30Hz ROS bursts never flood the Qt event queue or leak memory
        self._mail_lock = threading.Lock()
        self._pending_state: Optional[Dict[str, Any]] = None
        self._pending_cloud: Optional[tuple[np.ndarray, int]] = None
        self._drain_scheduled: bool = False
        self._wakeDrain.connect(self._flush_to_ui)

    @property
    def robot_ip(self) -> str:
        return self._robot_ip

    def _is_current(self, gen: int) -> bool:
        return self._alive and gen == self._gen and not self._stop_ev.is_set()

    def _safe_emit(self, sig, *args) -> None:
        with self._emit_lock:
            if not self._alive:
                return
            try:
                sig.emit(*args)
            except (RuntimeError, ReferenceError):
                pass

    def has_active_threads(self) -> bool:
        self._threads = [t for t in self._threads if t.is_alive()]
        return bool(self._threads)

    def shutdown(self) -> None:
        """Permanently silence Qt signal emissions before retiring/deleting worker."""
        with self._emit_lock:
            self._alive = False
        self.stop_stream()
        self.blockSignals(True)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            for sig in (self.liveStateReceived, self.liveCloudReceived, self.streamStatusChanged, self._wakeDrain):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass

    def start_stream(self, robot_ip: str) -> None:
        if not self._alive:
            return
        ip = (robot_ip or "").strip()
        cur_port = (get_fleet_registry().resolve_port_for_ip(ip) or get_default_http_port()) if ip else 0
        if ip == self._robot_ip and cur_port == self._robot_port and self._sse_thread is not None and self._sse_thread.is_alive():
            return
        self.stop_stream()
        self._robot_ip = ip
        self._robot_port = cur_port
        self._last_cloud_seq = self._target_cloud_seq = 0
        if not ip:
            self._safe_emit(self.streamStatusChanged, False, "尚未选择机器人")
            return
        self._gen += 1
        gen = self._gen
        self._stop_ev.clear()
        self._cloud_wake.clear()
        self._sse_thread = threading.Thread(target=self._run_sse_loop, args=(gen,), daemon=True, name=f"NavSSE-{ip}")
        self._threads = [t for t in self._threads if t.is_alive()] + [self._sse_thread]
        self._sse_thread.start()
        if self._cloud_enabled:
            self._ensure_cloud_thread(gen)

    def _ensure_cloud_thread(self, gen: int) -> None:
        if not self._cloud_enabled or not self._is_current(gen):
            return
        if self._cloud_thread is not None and self._cloud_thread.is_alive():
            return
        self._cloud_thread = threading.Thread(target=self._run_cloud_loop, args=(gen,), daemon=True, name=f"NavCloud-{self._robot_ip}")
        self._threads = [t for t in self._threads if t.is_alive()] + [self._cloud_thread]
        self._cloud_thread.start()

    def stop_stream(self) -> None:
        """Signal worker loops to exit and close the socket immediately; never blocks the caller."""
        self._gen += 1  # invalidate any running loop regardless of the shared stop event
        self._robot_port = 0
        self._stop_ev.set()
        self._cloud_wake.set()
        sock = self._active_sock
        self._active_sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        self._sse_thread = self._cloud_thread = None
        with self._mail_lock:
            self._pending_state = None
            self._pending_cloud = None
            self._drain_scheduled = False

    def _enqueue_ui(self, state: Optional[Dict[str, Any]] = None, cloud: Optional[tuple[np.ndarray, int]] = None) -> None:
        trigger = False
        with self._mail_lock:
            if state is not None:
                self._pending_state = state
            if cloud is not None:
                self._pending_cloud = cloud
            if not self._drain_scheduled:
                self._drain_scheduled = True
                trigger = True
        if trigger and self._alive:
            self._safe_emit(self._wakeDrain)

    def _flush_to_ui(self) -> None:
        if not self._alive:
            return
        with self._mail_lock:
            st, cl = self._pending_state, self._pending_cloud
            self._pending_state = self._pending_cloud = None
            self._drain_scheduled = False
        if st is not None:
            self._safe_emit(self.liveStateReceived, st)
        if cl is not None and self._cloud_enabled:
            self._safe_emit(self.liveCloudReceived, cl[0], cl[1])

    def _run_sse_loop(self, gen: int) -> None:
        ip = self._robot_ip
        while self._is_current(gen) and ip:
            reg_port = get_fleet_registry().resolve_port_for_ip(ip) or get_default_http_port()
            parsed = urlparse(self._http.slam_stream_url(ip, port=reg_port))
            host, port = parsed.hostname or ip, parsed.port or reg_port or get_default_http_port()
            sock: Optional[socket.socket] = None
            try:
                sock = socket.create_connection((host, port), timeout=6.0)
                if not self._is_current(gen):
                    break
                self._active_sock = sock
                req = (
                    f"GET {parsed.path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                    "Accept: text/event-stream\r\nConnection: close\r\n\r\n"
                ).encode("ascii")
                sock.sendall(req)
                buf = b""
                while b"\r\n\r\n" not in buf and self._is_current(gen):
                    chunk = sock.recv(4096)
                    if not chunk:
                        raise ConnectionError("连接已断开")
                    buf += chunk
                if not self._is_current(gen):
                    break
                hdr_bytes, rest = buf.split(b"\r\n\r\n", 1)
                status_line = hdr_bytes.split(b"\r\n", 1)[0].decode("ascii", errors="ignore")
                if " 200 " not in status_line:
                    raise RuntimeError(status_line)
                self._safe_emit(self.streamStatusChanged, True, "已连接")
                buf = rest
                while self._is_current(gen):
                    while b"\n" in buf and self._is_current(gen):
                        raw_line, buf = buf.split(b"\n", 1)
                        line = raw_line.decode("utf-8", errors="ignore").strip()
                        if not line.startswith("data:"):
                            continue
                        try:
                            state = json.loads(line[5:].strip())
                        except ValueError:
                            continue
                        self._enqueue_ui(state=state)
                        if self._cloud_enabled:
                            cseq = int(state.get("cloud_seq", 0) or 0)
                            if cseq > 0 and cseq < self._last_cloud_seq:
                                self._last_cloud_seq = 0
                                self._target_cloud_seq = 0
                            if cseq > self._last_cloud_seq and cseq > self._target_cloud_seq:
                                self._target_cloud_seq = cseq
                                self._cloud_wake.set()
                    if not self._is_current(gen):
                        break
                    chunk = sock.recv(8192)
                    if not chunk:
                        break
                    buf += chunk
            except Exception:
                if not self._is_current(gen):
                    break
                fb = self._http.fetch_slam_live_state(ip, port=reg_port)
                if self._is_current(gen) and fb.ok and isinstance(fb.data, dict):
                    self._safe_emit(self.streamStatusChanged, True, "已连接")
                    self._enqueue_ui(state=fb.data)
                else:
                    self._safe_emit(self.streamStatusChanged, False, "未连接到机器人")
                self._stop_ev.wait(0.5)
            finally:
                if self._active_sock is sock:
                    self._active_sock = None
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

    def set_cloud_enabled(self, enabled: bool) -> None:
        """Enable live point cloud polling strictly during active mapping sessions."""
        self._cloud_enabled = bool(enabled)
        self._cloud_gen += 1
        if self._cloud_enabled:
            self.reset_cloud_cursor()
            if self._sse_thread is not None and self._sse_thread.is_alive():
                self._ensure_cloud_thread(self._gen)
        else:
            self._last_cloud_seq = 0
            self._target_cloud_seq = 0
            self._force_cloud_fetch = False
            with self._mail_lock:
                self._pending_cloud = None

    def reset_cloud_cursor(self) -> None:
        """Reset cloud sequence tracking when starting a fresh mapping or localization session."""
        self._cloud_gen += 1
        self._last_cloud_seq = 0
        self._target_cloud_seq = 0
        self._force_cloud_fetch = True
        self._cloud_wake.set()

    def _run_cloud_loop(self, gen: int) -> None:
        while self._is_current(gen):
            self._cloud_wake.wait(timeout=1.0)
            self._cloud_wake.clear()
            if not self._is_current(gen) or not self._robot_ip:
                break
            if not self._cloud_enabled:
                continue
            if not self._force_cloud_fetch and self._target_cloud_seq <= self._last_cloud_seq:
                continue
            self._force_cloud_fetch = False
            cgen = self._cloud_gen
            reg_port = get_fleet_registry().resolve_port_for_ip(self._robot_ip) or get_default_http_port()
            resp = self._http.fetch_slam_live_cloud(self._robot_ip, since_seq=self._last_cloud_seq, port=reg_port)
            if cgen == self._cloud_gen and self._is_current(gen) and resp.status_code == 200 and resp.raw_bytes and len(resp.raw_bytes) >= 12 and self._cloud_enabled:
                usable = len(resp.raw_bytes) - (len(resp.raw_bytes) % 12)
                pts = np.frombuffer(resp.raw_bytes[:usable], dtype=np.float32).reshape(-1, 3).copy()
                seq = int(resp.data.get("cloud_seq", self._target_cloud_seq))
                self._last_cloud_seq = seq
                self._enqueue_ui(cloud=(pts, seq))
