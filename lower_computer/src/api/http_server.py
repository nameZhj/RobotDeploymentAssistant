# @file: src/api/http_server.py
# @brief: Standard HTTP/1.1 multi-threaded REST server hosting lower computer routes.
# @exports: LowerComputerHttpServer

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
from pathlib import Path
import socket
import threading
import time
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from src.api.routes import LowerComputerContext, dispatch_http_request
from src.api.slam_routes import _sync_tap_from_cli_if_idle, ensure_live_tap_async

_STREAM_CHUNK = 1024 * 1024


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def get_request(self):  # type: ignore[override]
        conn, addr = super().get_request()
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        return conn, addr


class LowerComputerHttpServer:
    """Embeds a standard ThreadingHTTPServer exposing LowerComputerContext REST endpoints."""

    def __init__(self, ctx: LowerComputerContext, host: str = "0.0.0.0", port: int = 8090) -> None:
        self.ctx = ctx
        self.host = host
        self.port = port
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_flag = threading.Event()

    @property
    def bound_port(self) -> int:
        return int(self._httpd.server_address[1]) if self._httpd else self.port

    def start(self, blocking: bool = False) -> int:
        ctx = self.ctx
        stop_flag = self._stop_flag
        stop_flag.clear()

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

            def _stream_upload_to_file(self, length: int) -> Dict[str, Any]:
                up_dir = ctx.cfg.maps_dir if ctx.cfg.maps_dir.exists() else ctx.cfg.cache_dir
                up_dir.mkdir(parents=True, exist_ok=True)
                tmp_path = up_dir / f".upload_{threading.get_ident()}_{time.monotonic_ns()}.tmp"
                head, digest, rem = bytearray(), hashlib.sha256(), length
                try:
                    with tmp_path.open("wb") as fp:
                        while rem > 0:
                            chunk = self.rfile.read(min(_STREAM_CHUNK, rem))
                            if not chunk:
                                raise ConnectionError(f"上传连接提前中断 (剩余 {rem} 字节)")
                            if len(head) < 1024:
                                head.extend(chunk[: 1024 - len(head)])
                            digest.update(chunk)
                            fp.write(chunk)
                            rem -= len(chunk)
                except Exception:
                    tmp_path.unlink(missing_ok=True)
                    raise
                return {
                    "_uploaded_tmp_path": str(tmp_path), "_uploaded_head": bytes(head),
                    "_uploaded_size": length, "_uploaded_sha256": digest.hexdigest(),
                }

            def _handle(self, method: str) -> None:
                try:
                    length = int(self.headers.get("Content-Length", "0") or "0")
                except ValueError:
                    self._send(400, {"ok": False, "message": "无效的 Content-Length"}, "application/json")
                    return
                clean_path = urlparse(self.path).path.rstrip("/")
                ctype_req = (self.headers.get("Content-Type") or "").lower()
                parsed_json = None
                if length > 0:
                    if clean_path == "/api/v1/slam/map/upload" and "json" not in ctype_req:
                        try:
                            parsed_json = self._stream_upload_to_file(length)
                        except Exception as ex:
                            self._send(400, {"ok": False, "message": f"流式接收上传失败: {ex}"}, "application/json")
                            return
                    elif clean_path == "/api/v1/maps/upload_chunk" and "json" not in ctype_req:
                        parsed_json = {"_raw_bytes": self.rfile.read(length)}
                    else:
                        raw_body = self.rfile.read(length)
                        try:
                            parsed_json = json.loads(raw_body.decode("utf-8"))
                        except Exception:
                            self._send(400, {"ok": False, "message": "无效的 JSON 请求体"}, "application/json")
                            return
                elif method.upper() == "GET" and clean_path.startswith("/api/v1/maps/") and clean_path.endswith("/bundle"):
                    parsed_json = {"_range_header": self.headers.get("Range", "")}
                try:
                    code, payload, ctype = dispatch_http_request(ctx, method, self.path, parsed_json)
                    extra: Dict[str, str] = {}
                    if clean_path == "/api/v1/slam/live_cloud" and code == 200:
                        st = ctx.slam_tap.get_live_state()
                        extra["X-Cloud-Seq"] = str(st.get("cloud_seq", 0))
                        extra["X-Cloud-Count"] = str(len(payload) // 12 if isinstance(payload, (bytes, bytearray)) else st.get("point_count", 0))
                    self._send(code, payload, ctype, extra=extra)
                except Exception as ex:
                    tmp_left = parsed_json.get("_uploaded_tmp_path") if isinstance(parsed_json, dict) else None
                    if tmp_left:
                        Path(str(tmp_left)).unlink(missing_ok=True)
                    self._send(500, {"ok": False, "message": f"服务器内部异常: {ex}"}, "application/json")

            def _send(self, code: int, payload: object, ctype: str, extra: Optional[Dict[str, str]] = None) -> None:
                is_file = isinstance(payload, Path)
                hdrs = dict(extra or {})
                if not is_file and hasattr(payload, "body") and hasattr(payload, "headers"):
                    hdrs.update(getattr(payload, "headers") or {})
                    body = bytes(getattr(payload, "body") or b"")
                else:
                    body = b"" if is_file else (payload if isinstance(payload, (bytes, bytearray)) else json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                total_len = payload.stat().st_size if is_file else len(body)
                self.send_response(code)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-LRMP-Target, Range")
                if is_file:
                    self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Type", f"{ctype}; charset=utf-8" if ctype == "application/json" else ctype)
                self.send_header("Content-Length", str(total_len))
                for k, v in hdrs.items():
                    self.send_header(k, v)
                self.end_headers()
                if is_file:
                    try:
                        with payload.open("rb") as fp:
                            while chunk := fp.read(_STREAM_CHUNK):
                                self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                elif body:
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass

            def _serve_slam_sse_stream(self) -> None:
                self.close_connection = True
                self.send_response(200)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                ensure_live_tap_async(ctx)
                init_state = ctx.slam_tap.get_live_state()
                last_seq = int(init_state.get("state_seq", 0))
                if not ctx.slam_tap.is_streaming() and last_seq == 0:
                    threading.Thread(target=_sync_tap_from_cli_if_idle, args=(ctx,), daemon=True, name="SseInitSync").start()
                try:
                    self.wfile.write(f"data: {json.dumps(init_state, ensure_ascii=False)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    while not stop_flag.is_set():
                        cur_seq, state = ctx.slam_tap.wait_for_update(last_seq, timeout_s=1.0)
                        if stop_flag.is_set():
                            break
                        if cur_seq > last_seq:
                            last_seq = cur_seq
                            self.wfile.write(f"data: {json.dumps(state, ensure_ascii=False)}\n\n".encode("utf-8"))
                        else:
                            if (not ctx.slam_tap.is_streaming() or ctx.slam_tap.is_stale()) and ctx.ros_bridge.is_ros_master_reachable():
                                ensure_live_tap_async(ctx)
                                threading.Thread(target=_sync_tap_from_cli_if_idle, args=(ctx,), daemon=True, name="SseIdleSync").start()
                            self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

            def do_OPTIONS(self) -> None:  # noqa: N802
                self._send(204, b"", "text/plain")

            def do_GET(self) -> None:  # noqa: N802
                if urlparse(self.path).path.rstrip("/") == "/api/v1/slam/stream":
                    self._serve_slam_sse_stream()
                    return
                self._handle("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._handle("POST")

            def do_PUT(self) -> None:  # noqa: N802
                self._send(405, {"ok": False, "message": "Method Not Allowed"}, "application/json")

            def do_DELETE(self) -> None:  # noqa: N802
                self._handle("DELETE")

        self._httpd = _ReusableThreadingHTTPServer((self.host, self.port), _Handler)
        if blocking:
            self._httpd.serve_forever()
            return self.bound_port
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="LowerComputerHTTP")
        self._thread.start()
        return self.bound_port

    def stop(self) -> None:
        self._stop_flag.set()
        if getattr(self.ctx, "watchdog", None) is not None:
            self.ctx.watchdog.stop()
        self.ctx.scheduled_actions.abort_all("SHUTDOWN")
        if getattr(self.ctx, "log_reporter", None) is not None:
            self.ctx.log_reporter.stop()
        self.ctx.slam_tap.stop()
        if self.ctx.motion_udp is not None:
            self.ctx.motion_udp.close()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
            self._thread = None
