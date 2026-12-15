# @file: host_wifi_bridge.py
# @brief: Loopback-only host HTTP bridge exposing nmcli Wi-Fi and docker status/control to the vsis_g1 container.
# @exports: ALLOWED_LOOPBACK_HOSTS, create_bridge_server, main

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.commands.lora_wifi_agent import LoraWifiAgent

ALLOWED_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
ShellArgvFn = Callable[[List[str], float], Tuple[int, str, str]]


def _run_argv(argv: List[str], timeout_s: float) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s, check=False)
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"命令超时 ({timeout_s:.1f}s)"
    except OSError as ex:
        return 127, "", f"命令调用失败: {ex}"


def _http_status_for_wifi(res: Dict[str, Any]) -> int:
    if res.get("ok"):
        return 200
    code = str(res.get("error_code", ""))
    if code == "WIRED_INTERFACE_PROTECTED":
        return 403
    if code in ("INVALID_PARAM", "SUBNET_CONFLICT"):
        return 400
    return 503


def _docker_status_summary(runner: ShellArgvFn) -> Dict[str, Any]:
    rc_c, out_c, err_c = runner(["docker", "ps", "-a", "--format", "{{.Names}}|{{.Image}}|{{.Status}}"], 5.0)
    containers: List[Dict[str, str]] = []
    if rc_c == 0 and out_c:
        for ln in out_c.splitlines():
            parts = ln.split("|")
            if len(parts) >= 3:
                containers.append({"name": parts[0].strip(), "image": parts[1].strip(), "status": parts[2].strip()})
    rc_i, out_i, _ = runner(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}|{{.ID}}|{{.Size}}"], 5.0)
    images: List[Dict[str, str]] = []
    if rc_i == 0 and out_i:
        for ln in out_i.splitlines():
            parts = ln.split("|")
            if len(parts) >= 3:
                images.append({"name": parts[0].strip(), "id": parts[1].strip(), "size": parts[2].strip()})
    running = [c for c in containers if c["status"].lower().startswith("up")]
    return {
        "ok": rc_c == 0 or rc_i == 0,
        "containers": containers,
        "running_containers": running,
        "images": images,
        "is_container_running": bool(running),
        "running": bool(running),
        "container_exists": any(c["name"] == "vsis_g1" for c in containers),
        "message": "" if (rc_c == 0 or rc_i == 0) else (err_c or "docker 查询失败"),
    }


def _docker_control_exec(runner: ShellArgvFn, action: str, container_name: str) -> Dict[str, Any]:
    act = (action or "").strip().lower()
    name = (container_name or "vsis_g1").strip()
    if act not in ("start", "stop", "restart"):
        return {"ok": False, "message": f"不支持的容器操作: {action}"}
    if not re.match(r"^[A-Za-z0-9_.-]+$", name):
        return {"ok": False, "message": f"非法容器名: {container_name}"}
    rc, out, err_s = runner(["docker", act, name], 15.0)
    return {
        "ok": rc == 0,
        "action": act,
        "container": name,
        "stdout": out,
        "stderr": err_s,
        "message": f"容器 {name} 执行 {act} 成功" if rc == 0 else (err_s or f"容器 {act} 失败"),
    }


def _docker_logs_exec(runner: ShellArgvFn, container_name: str, lines: int) -> Dict[str, Any]:
    name = (container_name or "vsis_g1").strip()
    if not re.match(r"^[A-Za-z0-9_.-]+$", name):
        return {"ok": False, "log_type": "container", "target_container": name, "lines": [], "raw_text": "", "message": f"非法容器名: {container_name}"}
    n = max(10, min(2000, int(lines)))
    rc, out, err_s = runner(["docker", "logs", "--timestamps", "--tail", str(n), name], 10.0)
    text = out or err_s
    return {
        "ok": rc == 0,
        "log_type": "container",
        "target_container": name,
        "lines": text.splitlines(),
        "raw_text": text,
        "message": "" if rc == 0 else (err_s or "docker logs 失败"),
    }


def dispatch_bridge_request(
    agent: LoraWifiAgent,
    runner: ShellArgvFn,
    method: str,
    raw_path: str,
    data: Optional[Dict[str, Any]] = None,
) -> Tuple[int, Dict[str, Any]]:
    parsed = urlparse(raw_path)
    path = parsed.path.rstrip("/") or "/"
    query = parse_qs(parsed.query)
    body = data or {}
    m = method.upper()

    if m == "GET" and path == "/internal/health":
        return 200, {"ok": True, "role": "host_wifi_bridge"}
    if m == "GET" and path == "/api/v1/wifi/status":
        res = agent.get_status(ifname=str(query.get("ifname", ["wlan0"])[0] or "wlan0").strip())
        return _http_status_for_wifi(res), res
    if m == "GET" and path == "/api/v1/wifi/scan":
        ifname = str(query.get("ifname", ["wlan0"])[0] or "wlan0").strip()
        rescan = str(query.get("rescan", ["yes"])[0] or "yes").strip()
        try:
            max_items = int(query.get("max_items", ["30"])[0] or 30)
        except ValueError:
            max_items = 30
        res = agent.scan_networks(ifname=ifname, rescan=rescan, max_items=max_items)
        return _http_status_for_wifi(res), res
    if m == "POST" and path == "/api/v1/wifi/connect":
        ssid = str(body.get("ssid", "") or "")
        if not ssid.strip():
            return 400, {"ok": False, "error_code": "INVALID_PARAM", "message": "缺少目标 Wi-Fi SSID"}
        res = agent.connect(
            ssid=ssid,
            password=str(body.get("password", "") or ""),
            ifname=str(body.get("ifname", "wlan0") or "wlan0").strip(),
            ipv4=body.get("ipv4") if isinstance(body.get("ipv4"), dict) else None,
        )
        return _http_status_for_wifi(res), res
    if m == "POST" and path == "/api/v1/wifi/ipv4":
        res = agent.configure_ipv4(
            ifname=str(body.get("ifname", "wlan0") or "wlan0").strip(),
            method=str(body.get("method", "manual") or "manual").strip(),
            address=str(body.get("address", "") or ""),
            netmask=str(body.get("netmask", "255.255.255.0") or "255.255.255.0"),
            gateway=str(body.get("gateway", "") or ""),
            dns=str(body.get("dns", "") or ""),
        )
        return _http_status_for_wifi(res), res
    if m == "GET" and path == "/internal/docker/status":
        res = _docker_status_summary(runner)
        return (200 if res.get("ok") else 503), res
    if m == "GET" and path == "/internal/docker/logs":
        cname = str(query.get("container", ["vsis_g1"])[0] or "vsis_g1").strip()
        try:
            lines = int(query.get("lines", ["200"])[0] or 200)
        except ValueError:
            lines = 200
        res = _docker_logs_exec(runner, cname, lines)
        return (200 if res.get("ok") else 404), res
    if m == "POST" and path == "/internal/docker/control":
        res = _docker_control_exec(runner, str(body.get("action", "")), str(body.get("container_name", "vsis_g1")))
        return (200 if res.get("ok") else 400), res
    return 404, {"ok": False, "message": f"未知桥接路径: {m} {path}"}


class _LoopbackHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_bridge_server(
    host: str = "127.0.0.1",
    port: int = 8091,
    agent: Optional[LoraWifiAgent] = None,
    runner: Optional[ShellArgvFn] = None,
) -> ThreadingHTTPServer:
    clean_host = (host or "").strip().lower()
    if clean_host not in ALLOWED_LOOPBACK_HOSTS:
        raise ValueError(f"安全拦截：宿主机桥接仅允许绑定回环地址 {ALLOWED_LOOPBACK_HOSTS}，禁止绑定 '{host}'")
    wifi_agent = agent or LoraWifiAgent()
    cmd_runner = runner or _run_argv

    class _BridgeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _handle(self, method: str) -> None:
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                self._send(400, {"ok": False, "message": "无效 Content-Length"})
                return
            raw_body = self.rfile.read(max(0, length)) if length > 0 else b""
            data: Dict[str, Any] = {}
            if raw_body:
                try:
                    parsed_body = json.loads(raw_body.decode("utf-8"))
                    if not isinstance(parsed_body, dict):
                        self._send(400, {"ok": False, "message": "请求体必须为 JSON 对象"})
                        return
                    data = parsed_body
                except Exception:
                    self._send(400, {"ok": False, "message": "无效 JSON 请求体"})
                    return
            code, payload = dispatch_bridge_request(wifi_agent, cmd_runner, method, self.path, data)
            self._send(code, payload)

        def _send(self, code: int, payload: Dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    return _LoopbackHTTPServer((clean_host, int(port)), _BridgeHandler)


def main(argv: Optional[List[str]] = None) -> int:
    if os.name == "posix":
        os.closerange(3, 1024)
    parser = argparse.ArgumentParser(description="G1 Host Loopback Wi-Fi & Docker Bridge")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (must be 127.0.0.1/localhost/::1)")
    parser.add_argument("--port", type=int, default=8091, help="Loopback bind port (default: 8091)")
    args = parser.parse_args(argv)
    httpd = create_bridge_server(host=args.host, port=args.port)
    print(f"[HostWifiBridge] Listening strictly on http://{args.host}:{httpd.server_address[1]}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
