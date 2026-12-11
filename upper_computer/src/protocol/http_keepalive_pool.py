# @file: src/protocol/http_keepalive_pool.py
# @brief: Thread-safe HTTP/1.1 Keep-Alive connection pool with TCP_NODELAY eliminating 5Hz TCP handshake latency.
# @exports: HttpKeepAlivePool, get_http_keepalive_pool, pooled_http_request

from __future__ import annotations

import http.client
import socket
import threading
import time
from typing import Dict, List, Optional, Tuple


class _NoDelayHTTPConnection(http.client.HTTPConnection):
    """HTTP/1.1 connection that disables Nagle's algorithm immediately after TCP connect."""

    def connect(self) -> None:
        super().connect()
        if self.sock is not None:
            try:
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass


class HttpKeepAlivePool:
    """Thread-safe per-(host, port) HTTP/1.1 Keep-Alive connection pool."""

    def __init__(self, max_per_host: int = 4, idle_ttl_s: float = 25.0) -> None:
        self._max_per_host = max(1, int(max_per_host))
        self._idle_ttl_s = max(5.0, float(idle_ttl_s))
        self._lock = threading.Lock()
        self._idle: Dict[Tuple[str, int], List[Tuple[_NoDelayHTTPConnection, float]]] = {}

    def _acquire(self, host: str, port: int, timeout_s: float) -> Tuple[_NoDelayHTTPConnection, bool]:
        key = (host, int(port))
        now = time.monotonic()
        stale: List[_NoDelayHTTPConnection] = []
        chosen: Optional[_NoDelayHTTPConnection] = None
        with self._lock:
            bucket = self._idle.get(key)
            while bucket:
                conn, ts = bucket.pop()
                if (now - ts) > self._idle_ttl_s or conn.sock is None:
                    stale.append(conn)
                    continue
                chosen = conn
                break
        for s_conn in stale:
            try:
                s_conn.close()
            except Exception:
                pass
        if chosen is not None:
            chosen.timeout = float(timeout_s)
            if chosen.sock is not None:
                try:
                    chosen.sock.settimeout(float(timeout_s))
                except OSError:
                    pass
            return chosen, True
        return _NoDelayHTTPConnection(host, int(port), timeout=float(timeout_s)), False

    def _release(self, host: str, port: int, conn: _NoDelayHTTPConnection) -> None:
        if conn.sock is None:
            try:
                conn.close()
            except Exception:
                pass
            return
        key = (host, int(port))
        now = time.monotonic()
        evicted: Optional[_NoDelayHTTPConnection] = None
        with self._lock:
            bucket = self._idle.setdefault(key, [])
            if len(bucket) >= self._max_per_host:
                evicted, _ = bucket.pop(0)
            bucket.append((conn, now))
        if evicted is not None:
            try:
                evicted.close()
            except Exception:
                pass

    def close_all(self) -> None:
        """Close and discard all idle pooled connections (e.g. after NIC IP change)."""
        conns: List[_NoDelayHTTPConnection] = []
        with self._lock:
            for bucket in self._idle.values():
                for conn, _ts in bucket:
                    conns.append(conn)
            self._idle.clear()
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass

    def request(
        self,
        method: str,
        host: str,
        port: int,
        path: str,
        body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout_s: float = 5.0,
    ) -> Tuple[int, Dict[str, str], bytes]:
        clean_host = (host or "").strip()
        use_port = int(port)
        req_headers = {"Connection": "keep-alive"}
        if headers:
            req_headers.update(headers)

        for attempt in range(2):
            conn, reused = self._acquire(clean_host, use_port, timeout_s)
            try:
                conn.request(method.upper(), path, body=body, headers=req_headers)
                resp = conn.getresponse()
                resp_body = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                status = int(resp.status)
                conn_hdr = resp_headers.get("connection", "").lower()
                if resp.will_close or "close" in conn_hdr:
                    conn.close()
                else:
                    self._release(clean_host, use_port, conn)
                return status, resp_headers, resp_body
            except (http.client.HTTPException, BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                try:
                    conn.close()
                except Exception:
                    pass
                if reused and attempt == 0:
                    continue
                raise
        raise ConnectionError(f"HTTP keep-alive request failed ({clean_host}:{use_port}{path})")


_POOL_LOCK = threading.Lock()
_POOL: Optional[HttpKeepAlivePool] = None


def get_http_keepalive_pool() -> HttpKeepAlivePool:
    """Return process-wide shared HTTP/1.1 Keep-Alive connection pool."""
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = HttpKeepAlivePool()
        return _POOL


def pooled_http_request(
    method: str,
    host: str,
    port: int,
    path: str,
    body: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout_s: float = 5.0,
) -> Tuple[int, Dict[str, str], bytes]:
    """Convenience helper executing an HTTP/1.1 Keep-Alive request through the shared pool."""
    return get_http_keepalive_pool().request(method, host, port, path, body=body, headers=headers, timeout_s=timeout_s)
