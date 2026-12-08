# @file: src/protocol/robot_http_system_mixin.py
# @brief: System, container, license, dance ZIP, and PCD transfer HTTP methods mixed into RobotHttpClient.
# @exports: RobotHttpResponse, RobotHttpSystemMixin

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import hashlib
import http.client
import json
from pathlib import Path
from typing import Any, Dict
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import quote, urlparse

_PCD_CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class RobotHttpResponse:
    """Standardized HTTP response envelope from a lower computer endpoint."""

    ok: bool
    status_code: int
    endpoint: str
    data: Dict[str, Any] = field(default_factory=dict)
    message: str = ""
    raw_bytes: bytes = b""


class RobotHttpSystemMixin:
    """System ops, license, dance bundle, and PCD transfer methods for RobotHttpClient."""

    def system_precheck(self, robot_ip: str, port: int | None = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/system/precheck", port=port)

    def fetch_machine_id(self, robot_ip: str, port: int | None = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/system/machine_id", port=port)

    def get_processes(self, robot_ip: str, port: int | None = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/system/processes", port=port)

    def control_processes(self, robot_ip: str, action: str, port: int | None = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/system/processes", payload={"action": action}, port=port)

    def set_robot_id(self, robot_ip: str, robot_id: str, port: int | None = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/system/robot_id", payload={"robot_id": robot_id}, port=port)

    def get_docker_status(self, robot_ip: str, port: int | None = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/system/docker", port=port)

    def control_container(
        self, robot_ip: str, action: str, container_name: str = "vsis_g1", port: int | None = None,
    ) -> RobotHttpResponse:
        return self._request_json(
            "POST", robot_ip, "/api/v1/system/container",
            payload={"action": action, "container_name": container_name}, port=port,
        )

    def fetch_logs(
        self, robot_ip: str, log_type: str = "sec_run", lines: int = 200,
        container: str = "vsis_g1", port: int | None = None,
    ) -> RobotHttpResponse:
        return self._request_json(
            "GET", robot_ip, f"/api/v1/system/logs?type={log_type}&lines={lines}&container={container}", port=port,
        )

    def fetch_license_status(self, robot_ip: str, port: int | None = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, "/api/v1/license/status", port=port)

    def deploy_license(self, robot_ip: str, content: str | Dict[str, Any], port: int | None = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/license/deploy", payload={"content": content}, port=port)

    def deploy_dance_zip(self, robot_ip: str, zip_bytes: bytes, port: int | None = None) -> RobotHttpResponse:
        b64 = base64.b64encode(zip_bytes).decode("ascii")
        return self._request_json("POST", robot_ip, "/api/v1/dance/deploy", payload={"zip_base64": b64}, port=port)

    def download_slam_pcd(
        self, robot_ip: str, save_path: Path, remote_path: str = "", port: int | None = None, max_points: int = 0,
    ) -> RobotHttpResponse:
        params: list[str] = []
        if remote_path:
            params.append(f"path={quote(remote_path)}")
        if max_points and int(max_points) > 0:
            params.append(f"max_points={int(max_points)}")
        qs = ("?" + "&".join(params)) if params else ""
        url = f"{self._base(robot_ip, port)}/api/v1/slam/map.pcd{qs}"
        save_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = save_path.with_name(f".{save_path.name}.downloading")
        try:
            with self._opener.open(urlrequest.Request(url, method="GET"), timeout=max(60.0, self._timeout())) as resp:
                exp_len = resp.headers.get("Content-Length")
                expected_bytes = int(exp_len) if (exp_len and exp_len.isdigit()) else None
                orig_pts_hdr = resp.headers.get("X-Original-Points") or ""
                orig_sz_hdr = resp.headers.get("X-Original-Size-Bytes") or ""
                sampled_hdr = resp.headers.get("X-Sampled-Preview") or ""
                digest, total_bytes = hashlib.sha256(), 0
                with tmp_path.open("wb") as fp:
                    while chunk := resp.read(_PCD_CHUNK_BYTES):
                        fp.write(chunk)
                        digest.update(chunk)
                        total_bytes += len(chunk)
                if expected_bytes is not None and total_bytes != expected_bytes:
                    raise IOError(f"PCD 下载不完整 ({total_bytes}/{expected_bytes} 字节)")
                tmp_path.replace(save_path)
                data_out: Dict[str, Any] = {
                    "saved_path": str(save_path), "size_bytes": total_bytes, "sha256": digest.hexdigest(),
                    "is_preview": sampled_hdr.strip() == "1",
                }
                if orig_pts_hdr.isdigit():
                    data_out["original_point_count"] = int(orig_pts_hdr)
                if orig_sz_hdr.isdigit():
                    data_out["original_size_bytes"] = int(orig_sz_hdr)
                return RobotHttpResponse(True, int(resp.status), url, data_out, "PCD 下载成功", b"")
        except urlerror.HTTPError as ex:
            tmp_path.unlink(missing_ok=True)
            return RobotHttpResponse(False, int(ex.code), url, {}, f"HTTP {ex.code}: {ex.read().decode('utf-8', errors='ignore')}")
        except Exception as ex:
            tmp_path.unlink(missing_ok=True)
            return RobotHttpResponse(False, 0, url, {}, f"PCD 下载失败: {ex}")

    def upload_slam_pcd(
        self, robot_ip: str, pcd_path: Path, restart_localization: bool = False, activate: bool = False, port: int | None = None,
    ) -> RobotHttpResponse:
        if not pcd_path.exists():
            return RobotHttpResponse(False, 0, "", {}, f"本地 PCD 不存在: {pcd_path}")
        url = (
            f"{self._base(robot_ip, port)}/api/v1/slam/map/upload?filename={quote(pcd_path.name)}"
            f"&restart_localization={'1' if restart_localization else '0'}"
            f"&activate={'1' if activate else '0'}"
        )
        parsed = urlparse(url)
        file_size = pcd_path.stat().st_size
        conn = http.client.HTTPConnection(parsed.hostname or robot_ip.strip(), int(parsed.port or 8090), timeout=120.0)
        try:
            conn.putrequest("POST", f"{parsed.path}?{parsed.query}")
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(file_size))
            conn.endheaders()
            with pcd_path.open("rb") as fp:
                while chunk := fp.read(_PCD_CHUNK_BYTES):
                    conn.send(chunk)
            resp = conn.getresponse()
            raw_resp = resp.read().decode("utf-8", errors="ignore")
            try:
                parsed_json = json.loads(raw_resp or "{}")
            except Exception:
                parsed_json = {"raw": raw_resp}
            ok = 200 <= int(resp.status) < 300
            msg = str(parsed_json.get("message") or ("PCD 上传成功" if ok else f"HTTP {resp.status}"))
            return RobotHttpResponse(ok, int(resp.status), url, parsed_json, msg)
        except Exception as ex:
            return RobotHttpResponse(False, 0, url, {}, f"PCD 上传失败: {ex}")
        finally:
            conn.close()

    def activate_slam_map(
        self, robot_ip: str, map_name: str = "", remote_path: str = "",
        restart_localization: bool | None = None, port: int | None = None,
    ) -> RobotHttpResponse:
        payload: Dict[str, Any] = {"map_name": map_name, "path": remote_path}
        if restart_localization is not None:
            payload["restart_localization"] = bool(restart_localization)
        return self._request_json("POST", robot_ip, "/api/v1/slam/map/activate", payload=payload, port=port)

    def delete_slam_map(
        self, robot_ip: str, map_name: str = "", remote_path: str = "", port: int | None = None,
    ) -> RobotHttpResponse:
        return self._request_json(
            "POST", robot_ip, "/api/v1/slam/map/delete",
            payload={"map_name": map_name, "path": remote_path}, port=port,
        )

    def wifi_status(self, robot_ip: str, ifname: str = "wlan0", port: int | None = None) -> RobotHttpResponse:
        return self._request_json("GET", robot_ip, f"/api/v1/wifi/status?ifname={quote(ifname or 'wlan0')}", port=port)

    def wifi_scan(
        self, robot_ip: str, ifname: str = "wlan0", rescan: str = "yes", port: int | None = None,
    ) -> RobotHttpResponse:
        return self._request_json(
            "GET", robot_ip,
            f"/api/v1/wifi/scan?ifname={quote(ifname or 'wlan0')}&rescan={quote(rescan or 'yes')}",
            port=port,
        )

    def wifi_connect(
        self, robot_ip: str, ssid: str, password: str = "", ifname: str = "wlan0",
        ipv4: Dict[str, Any] | None = None, port: int | None = None,
    ) -> RobotHttpResponse:
        payload: Dict[str, Any] = {"ssid": ssid, "password": password, "ifname": ifname or "wlan0"}
        if ipv4:
            payload["ipv4"] = ipv4
        return self._request_json("POST", robot_ip, "/api/v1/wifi/connect", payload=payload, port=port)

    def wifi_set_ipv4(
        self, robot_ip: str, method: str = "manual", address: str = "",
        netmask: str = "255.255.255.0", gateway: str = "", dns: str = "",
        ifname: str = "wlan0", port: int | None = None,
    ) -> RobotHttpResponse:
        return self._request_json(
            "POST", robot_ip, "/api/v1/wifi/ipv4",
            payload={
                "ifname": ifname or "wlan0",
                "method": method,
                "address": address,
                "netmask": netmask,
                "gateway": gateway,
                "dns": dns,
            },
            port=port,
        )

    def clear_estop(self, robot_ip: str, port: int | None = None) -> RobotHttpResponse:
        return self._request_json("POST", robot_ip, "/api/v1/control/clear_estop", payload={}, port=port)

    def time_sync(self, robot_ip: str, t1_ms: int, port: int | None = None) -> RobotHttpResponse:
        return self._request_json(
            "POST", robot_ip, "/api/v1/time/sync", payload={"t1_ms": int(t1_ms)}, port=port, timeout_override=1.2,
        )

    def prepare_scheduled_action(
        self, robot_ip: str, batch_id: str, alias: str, expected_version: str = "", port: int | None = None,
    ) -> RobotHttpResponse:
        return self._request_json(
            "POST", robot_ip, "/api/v1/control/action/prepare",
            payload={"batch_id": batch_id, "alias": alias, "expected_version": expected_version},
            port=port, timeout_override=12.0,
        )

    def commit_scheduled_action(
        self, robot_ip: str, batch_id: str, alias: str, local_target_ms: int,
        exec_at_ms: int, max_late_tolerance_ms: int = 80, port: int | None = None,
    ) -> RobotHttpResponse:
        return self._request_json(
            "POST", robot_ip, "/api/v1/control/action/commit",
            payload={
                "batch_id": batch_id,
                "alias": alias,
                "local_target_ms": int(local_target_ms),
                "exec_at_ms": int(exec_at_ms),
                "max_late_tolerance_ms": int(max_late_tolerance_ms),
            },
            port=port, timeout_override=3.0,
        )

    def abort_scheduled_action(
        self, robot_ip: str, batch_id: str = "", reason: str = "ABORT", port: int | None = None,
    ) -> RobotHttpResponse:
        return self._request_json(
            "POST", robot_ip, "/api/v1/control/action/abort",
            payload={"batch_id": batch_id, "reason": reason}, port=port, timeout_override=2.0,
        )

    def get_log_digest(
        self, robot_ip: str, since_seq: int = 0, port: int | None = None,
    ) -> RobotHttpResponse:
        return self._request_json(
            "GET", robot_ip, f"/api/v1/system/log_digest?since_seq={int(since_seq)}",
            port=port, timeout_override=2.5,
        )

    def push_log_upload_config(
        self, robot_ip: str, payload: Dict[str, Any], port: int | None = None,
    ) -> RobotHttpResponse:
        return self._request_json(
            "POST", robot_ip, "/api/v1/system/log_upload_config",
            payload=dict(payload or {}), port=port, timeout_override=3.0,
        )
