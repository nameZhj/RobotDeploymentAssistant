# @file: src/commands/host_bridge_client.py
# @brief: Loopback HTTP client allowing containerized lower_computer to delegate host nmcli/docker operations.
# @exports: HostBridgeClient

from __future__ import annotations

import json
from typing import Any, Dict, Optional
from urllib import error as urlerror
from urllib import parse as urlparse_lib
from urllib import request as urlrequest


class HostBridgeClient:
    """Forwards privileged host Wi-Fi (nmcli) and Docker daemon calls over http://127.0.0.1:<port>."""

    def __init__(self, base_url: str, timeout_s: float = 12.0) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.timeout_s = timeout_s
        self._opener = urlrequest.build_opener(urlrequest.ProxyHandler({}))

    def _call(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        timeout_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        if not self.base_url:
            return {"ok": False, "message": "宿主机桥接地址未配置"}
        url = f"{self.base_url}{path}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        req = urlrequest.Request(url, data=body, headers=headers, method=method.upper())
        try:
            with self._opener.open(req, timeout=timeout_s or self.timeout_s) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else {"ok": True}
        except urlerror.HTTPError as ex:
            raw = ex.read()
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else {}
                if isinstance(parsed, dict):
                    parsed.setdefault("ok", False)
                    parsed.setdefault("message", f"宿主机桥接返回 HTTP {ex.code}")
                    return parsed
            except Exception:
                pass
            return {"ok": False, "message": f"宿主机桥接 HTTP {ex.code}: {raw.decode('utf-8', errors='ignore')}"}
        except Exception as ex:
            return {"ok": False, "error_code": "HOST_BRIDGE_UNAVAILABLE", "message": f"宿主机桥接不可达 ({url}): {ex}"}

    def is_reachable(self, timeout_s: float = 1.5) -> bool:
        res = self._call("GET", "/internal/health", timeout_s=timeout_s)
        return bool(res.get("ok"))

    def wifi_status(self, ifname: str = "wlan0") -> Dict[str, Any]:
        q = urlparse_lib.urlencode({"ifname": ifname})
        return self._call("GET", f"/api/v1/wifi/status?{q}", timeout_s=12.0)

    def wifi_scan(self, ifname: str = "wlan0", rescan: str = "yes", max_items: int = 30) -> Dict[str, Any]:
        q = urlparse_lib.urlencode({"ifname": ifname, "rescan": rescan, "max_items": int(max_items)})
        return self._call("GET", f"/api/v1/wifi/scan?{q}", timeout_s=32.0)

    def wifi_connect(
        self, ssid: str, password: str = "", ifname: str = "wlan0", ipv4: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"ssid": ssid, "password": password, "ifname": ifname}
        if isinstance(ipv4, dict):
            payload["ipv4"] = ipv4
        return self._call("POST", "/api/v1/wifi/connect", payload=payload, timeout_s=110.0)

    def wifi_configure_ipv4(
        self, ifname: str, method: str, address: str, netmask: str, gateway: str, dns: str,
    ) -> Dict[str, Any]:
        return self._call(
            "POST",
            "/api/v1/wifi/ipv4",
            payload={
                "ifname": ifname,
                "method": method,
                "address": address,
                "netmask": netmask,
                "gateway": gateway,
                "dns": dns,
            },
            timeout_s=35.0,
        )

    def docker_status(self) -> Dict[str, Any]:
        return self._call("GET", "/internal/docker/status", timeout_s=6.0)

    def docker_control(self, action: str, container_name: str = "vsis_g1") -> Dict[str, Any]:
        return self._call(
            "POST",
            "/internal/docker/control",
            payload={"action": action, "container_name": container_name},
            timeout_s=18.0,
        )

    def docker_logs(self, container_name: str = "vsis_g1", lines: int = 200) -> Dict[str, Any]:
        q = urlparse_lib.urlencode({"container": container_name or "vsis_g1", "lines": int(lines)})
        return self._call("GET", f"/internal/docker/logs?{q}", timeout_s=12.0)
