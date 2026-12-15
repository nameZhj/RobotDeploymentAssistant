# @file: src/api/wifi_routes.py
# @brief: Sub-router exposing dual-channel onboard Wi-Fi status, scan, connect, and IPv4 endpoints over HTTP :8090.
# @exports: dispatch_wifi_route

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Union

if TYPE_CHECKING:
    from src.api.routes import LowerComputerContext


def _http_status_for_wifi(res: Dict[str, Any]) -> int:
    if res.get("ok"):
        return 200
    code = str(res.get("error_code", ""))
    if code == "WIRED_INTERFACE_PROTECTED":
        return 403
    if code in ("INVALID_PARAM", "SUBNET_CONFLICT"):
        return 400
    return 503


def dispatch_wifi_route(
    ctx: LowerComputerContext,
    method: str,
    path: str,
    query: Dict[str, List[str]],
    data: Dict[str, Any],
) -> Optional[Tuple[int, Union[Dict[str, Any], bytes], str]]:
    """Handle /api/v1/wifi/* REST endpoints with strict wired-interface read-only protection."""
    m = method.upper()

    if m == "GET" and path == "/api/v1/wifi/status":
        ifname = str(query.get("ifname", ["wlan0"])[0] or "wlan0").strip()
        res = ctx.lora_wifi.get_status(ifname=ifname)
        return _http_status_for_wifi(res), res, "application/json"

    if m == "GET" and path == "/api/v1/wifi/scan":
        ifname = str(query.get("ifname", ["wlan0"])[0] or "wlan0").strip()
        rescan = str(query.get("rescan", ["yes"])[0] or "yes").strip()
        limit_raw = str(query.get("limit", ["0"])[0] or "0").strip()
        compact = str(query.get("compact", ["0"])[0] or "0").strip().lower() in ("1", "true", "yes")
        try:
            limit = max(0, min(50, int(limit_raw)))
        except ValueError:
            limit = 0
        res = ctx.lora_wifi.scan_networks(ifname=ifname, rescan=rescan)
        if res.get("ok") and isinstance(res.get("networks"), list):
            nets = list(res["networks"])
            if limit > 0 and len(nets) > limit:
                res = dict(res)
                res["total_count"] = len(nets)
                res["truncated"] = True
                nets = nets[:limit]
            if compact:
                res = dict(res)
                res.pop("raw_scan", None)
                nets = [
                    {
                        k: item[k]
                        for k in ("ssid", "signal", "security", "in_use", "band", "is_5ghz", "dual_band", "saved")
                        if k in item
                    }
                    for item in nets
                    if isinstance(item, dict)
                ]
            if limit > 0 or compact:
                res["networks"] = nets
        return _http_status_for_wifi(res), res, "application/json"

    if m == "POST" and path == "/api/v1/wifi/connect":
        ifname = str(data.get("ifname", "wlan0") or "wlan0").strip()
        ssid = str(data.get("ssid", "") or "")
        password = str(data.get("password", "") or "")
        ipv4 = data.get("ipv4") if isinstance(data.get("ipv4"), dict) else None
        if not ssid.strip():
            return 400, {"ok": False, "error_code": "INVALID_PARAM", "message": "缺少目标 Wi-Fi SSID"}, "application/json"
        res = ctx.lora_wifi.connect(ssid=ssid, password=password, ifname=ifname, ipv4=ipv4)
        return _http_status_for_wifi(res), res, "application/json"

    if m == "POST" and path == "/api/v1/wifi/ipv4":
        ifname = str(data.get("ifname", "wlan0") or "wlan0").strip()
        method_mode = str(data.get("method", "manual") or "manual").strip()
        res = ctx.lora_wifi.configure_ipv4(
            ifname=ifname,
            method=method_mode,
            address=str(data.get("address", "") or ""),
            netmask=str(data.get("netmask", "255.255.255.0") or "255.255.255.0"),
            gateway=str(data.get("gateway", "") or ""),
            dns=str(data.get("dns", "") or ""),
        )
        return _http_status_for_wifi(res), res, "application/json"

    return None
