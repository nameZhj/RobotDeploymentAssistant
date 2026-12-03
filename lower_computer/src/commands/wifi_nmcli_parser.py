# @file: src/commands/wifi_nmcli_parser.py
# @brief: Pure nmcli/ip parsers, saved-profile extractors, and wired-protection validators for onboard Wi-Fi management.
# @exports: WIRED_DEFAULT_SUBNET, is_forbidden_iface_name, parse_device_state, parse_wired_interfaces, parse_saved_wifi_profiles, parse_scan_networks, validate_wifi_static_ipv4

from __future__ import annotations

import ipaddress
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

WIRED_DEFAULT_SUBNET = ipaddress.IPv4Network("192.168.123.0/24")
_FORBIDDEN_IFACE_PREFIXES = ("eth", "en", "docker", "br-", "br0", "l4tbr", "rndis", "usb", "veth", "virbr", "tun", "tap", "dummy", "p2p")


def is_forbidden_iface_name(ifname: str) -> bool:
    """Block wired Ethernet, bridge, loopback, USB/RNDIS, and P2P interfaces from Wi-Fi mutations."""
    clean = (ifname or "").strip().lower()
    if not clean or clean in ("lo", "docker0"):
        return True
    if any(clean.startswith(pref) for pref in _FORBIDDEN_IFACE_PREFIXES):
        return True
    if not re.match(r"^[a-zA-Z0-9_.-]+$", clean):
        return True
    return False


def _prefix_to_netmask(prefix_len: str) -> str:
    try:
        net = ipaddress.IPv4Network(f"0.0.0.0/{int(prefix_len)}")
        return str(net.netmask)
    except Exception:
        return ""


_MIN_5GHZ_HEALTHY_SIGNAL = 35


def _classify_band(freq_str: str, chan_str: str = "") -> Tuple[str, int]:
    """Classify AP frequency/channel into ('5GHz'|'2.4GHz'|'', mhz_int)."""
    m = re.search(r"(\d+)", str(freq_str or ""))
    mhz = int(m.group(1)) if m else 0
    mc = re.search(r"(\d+)", str(chan_str or ""))
    chan = int(mc.group(1)) if mc else 0
    if mhz >= 4900 or chan >= 36:
        return "5GHz", mhz
    if mhz >= 2400 or (1 <= chan <= 14):
        return "2.4GHz", mhz
    return "", mhz


def parse_device_state(stdout: str) -> Dict[str, Any]:
    """Parse `nmcli device show <wlan_ifname>` + active band lines into UI-friendly status metadata."""
    info: Dict[str, Any] = {
        "connected": False, "state": "", "connection": "", "ssid": "",
        "ip_cidr": "", "ip_address": "", "netmask": "", "gateway": "", "dns": "",
        "frequency": "", "band": "", "is_5ghz": False, "band_strategy": "",
    }
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        if ":" not in line:
            continue
        key, val = [p.strip() for p in line.split(":", 1)]
        if val in ("--", ""):
            continue
        if key == "GENERAL.CONNECTION":
            info["connection"], info["ssid"] = val, val
        elif key == "GENERAL.STATE":
            info["state"] = val
            info["connected"] = val.startswith("100") or ("connected" in val.lower() and "disconnected" not in val.lower())
        elif key.startswith("IP4.ADDRESS") and not info["ip_cidr"]:
            info["ip_cidr"] = val
            if "/" in val:
                ip_part, pref = val.split("/", 1)
                info["ip_address"], info["netmask"] = ip_part, _prefix_to_netmask(pref)
            else:
                info["ip_address"] = val
        elif key.startswith("IP4.GATEWAY") and not info["gateway"]:
            info["gateway"] = val
        elif key.startswith("IP4.DNS"):
            info["dns"] = f"{info['dns']},{val}".strip(",")
        elif key == "WIFI.ACTIVE_FREQ":
            info["frequency"] = val
            band, _ = _classify_band(val)
            info["band"] = band
            info["is_5ghz"] = band == "5GHz"
            if band:
                info["band_strategy"] = "PRIMARY_5GHZ" if band == "5GHz" else "FALLBACK_24GHZ"
        elif key == "WIFI.ACTIVE_SIGNAL":
            try:
                info["signal"] = int(val)
            except ValueError:
                pass
    if info["ip_address"] and not info["state"]:
        info["connected"] = True
    return info


def parse_wired_interfaces(ip_addr_out: str) -> Tuple[List[Dict[str, Any]], List[ipaddress.IPv4Network]]:
    """Parse read-only wired/bridge IPv4 summary and active wired subnets from `ip -4 -o addr show`."""
    items: List[Dict[str, Any]] = []
    subnets: List[ipaddress.IPv4Network] = []
    for raw in (ip_addr_out or "").splitlines():
        m = re.match(r"^\d+:\s+([^\s:]+)\s+inet\s+(\d+\.\d+\.\d+\.\d+(?:/\d+)?)", raw.strip())
        if not m:
            continue
        dev, cidr = m.group(1), m.group(2)
        if dev == "lo" or dev.startswith("wl"):
            continue
        try:
            iface = ipaddress.IPv4Interface(cidr)
        except ValueError:
            continue
        if dev.startswith(("eth", "en")):
            items.append({"device": dev, "ip": str(iface.ip), "ip_cidr": str(iface), "netmask": str(iface.netmask), "subnet": str(iface.network), "readonly": True})
            if iface.network not in subnets:
                subnets.append(iface.network)
    return items, subnets


def parse_saved_wifi_profiles(raw_text: str) -> Dict[str, Dict[str, Any]]:
    """Extract saved IPv4 settings keyed by connection/SSID name from nmcli batch output."""
    profiles: Dict[str, Dict[str, Any]] = {}
    cur: Dict[str, Any] = {}

    def _flush() -> None:
        if not cur:
            return
        key = str(cur.get("ssid") or cur.get("name") or "").strip()
        ctype = str(cur.get("type") or "").lower()
        if key and ("wireless" in ctype or "wifi" in ctype):
            addr_raw = str(cur.get("addresses") or "").split(",")[0].strip()
            ip_only, mask = "", "255.255.255.0"
            if "/" in addr_raw:
                ip_only, pref = addr_raw.split("/", 1)
                mask = _prefix_to_netmask(pref) or mask
            elif addr_raw:
                ip_only = addr_raw
            profiles[key] = {
                "name": cur.get("name", key), "ssid": key, "method": cur.get("method") or "auto",
                "ip_address": ip_only, "netmask": mask, "gateway": cur.get("gateway") or "", "dns": cur.get("dns") or "",
            }

    key_map = {
        "connection.id": "name", "connection.type": "type", "802-11-wireless.ssid": "ssid",
        "ipv4.method": "method", "ipv4.addresses": "addresses", "ipv4.gateway": "gateway", "ipv4.dns": "dns",
    }
    for raw in (raw_text or "").splitlines():
        line = raw.strip()
        if line == "---":
            _flush(); cur = {}; continue
        if ":" not in line: continue
        k, v = [p.strip() for p in line.split(":", 1)]
        if k in key_map:
            cur[key_map[k]] = "" if v in ("--", "") else v
    _flush()
    return profiles


def _split_nmcli_terse(line: str) -> List[str]:
    fields: List[str] = []
    buf: List[str] = []
    escaped = False
    for ch in line:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == ":":
            fields.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if escaped:
        buf.append("\\")
    fields.append("".join(buf))
    return fields


def _rep_score(cand: Dict[str, Any]) -> Tuple[int, int, int]:
    sig = int(cand.get("signal", 0))
    healthy_5g = 1 if (cand.get("is_5ghz") and sig >= _MIN_5GHZ_HEALTHY_SIGNAL) else 0
    return (1 if cand.get("in_use") else 0, healthy_5g, sig)


def parse_scan_networks(
    stdout: str, ifname: str = "wlan0", saved_profiles: Optional[Dict[str, Dict[str, Any]]] = None, max_items: int = 30,
) -> Dict[str, Any]:
    """Deduplicate, merge dual-band APs (5 GHz primary when healthy), and attach saved IPv4 info."""
    grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}
    ap_count = 0
    for raw in (stdout or "").splitlines():
        line = raw.strip("\r")
        if not line:
            continue
        parts = _split_nmcli_terse(line)
        if len(parts) < 7:
            continue
        in_use_s, ssid, bssid, chan, freq, sig_s, sec = parts[:7]
        if not ssid or "\ufffd" in ssid or set(ssid) == {"?"}:
            continue
        ap_count += 1
        in_use = in_use_s.strip() == "*"
        try:
            signal = int(sig_s)
        except ValueError:
            signal = 0
        sec_clean = " ".join((sec or "").split()) or "OPEN"
        band, freq_mhz = _classify_band(freq, chan)
        is_5g = band == "5GHz"
        cand = {
            "ifname": ifname, "in_use": in_use, "ssid": ssid, "bssid": bssid,
            "channel": chan, "frequency": freq, "freq_mhz": freq_mhz, "band": band, "is_5ghz": is_5g,
            "signal": signal, "security": sec_clean, "ap_count": 1,
            "_has_5g": is_5g, "_has_24g": band == "2.4GHz",
        }
        key = (ssid, sec_clean)
        prev = grouped.get(key)
        if prev is None:
            grouped[key] = cand
        else:
            prev["ap_count"] += 1
            prev["_has_5g"] = prev["_has_5g"] or is_5g
            prev["_has_24g"] = prev["_has_24g"] or (band == "2.4GHz")
            if _rep_score(cand) > _rep_score(prev):
                cand["ap_count"] = prev["ap_count"]
                cand["_has_5g"], cand["_has_24g"] = prev["_has_5g"], prev["_has_24g"]
                grouped[key] = cand

    prof_map = saved_profiles or {}
    networks: List[Dict[str, Any]] = []
    for item in grouped.values():
        h5, h24 = bool(item.pop("_has_5g", False)), bool(item.pop("_has_24g", False))
        item["dual_band"] = h5 and h24
        item["bands"] = [b for b, ok in (("5GHz", h5), ("2.4GHz", h24)) if ok]
        prof = prof_map.get(item["ssid"])
        item["saved"], item["saved_ipv4"] = prof is not None, prof
        networks.append(item)
    networks.sort(key=lambda r: (
        not r["in_use"],
        -(int(r["signal"]) + (15 if (r["is_5ghz"] and int(r["signal"]) >= _MIN_5GHZ_HEALTHY_SIGNAL) else 0)),
        r["ssid"].casefold(),
    ))
    return {"networks": networks[: max(1, max_items)], "ap_count": ap_count, "total_unique": len(networks)}


def validate_wifi_static_ipv4(
    address: str,
    netmask: str = "",
    gateway: str = "",
    dns: Sequence[str] = (),
    wired_subnets: Iterable[ipaddress.IPv4Network] = (),
) -> Dict[str, Any]:
    """Validate unicast Wi-Fi IPv4 and reject overlap with wired static management subnets."""
    addr = (address or "").strip()
    mask_in = (netmask or "").strip()
    if not addr:
        raise ValueError("静态 Wi-Fi IP 不能为空")
    if "/" not in addr:
        addr = f"{addr}/{mask_in or '255.255.255.0'}"
    iface = ipaddress.IPv4Interface(addr)
    net, ip = iface.network, iface.ip
    if ip.is_multicast or ip.is_loopback or ip.is_unspecified or ip.is_reserved:
        raise ValueError("静态 Wi-Fi IP 必须是有效的单播局域网地址")
    if net.prefixlen < 31 and ip in (net.network_address, net.broadcast_address):
        raise ValueError("静态 Wi-Fi IP 不能为网络地址或广播地址")

    protected = [WIRED_DEFAULT_SUBNET, *list(wired_subnets)]
    for w_net in protected:
        if net.overlaps(w_net):
            raise ValueError(f"Wi-Fi 网段不可与有线静态网段 {w_net} 重叠（禁止影响有线宽带）")

    gw_str = (gateway or "").strip()
    if gw_str:
        gw = ipaddress.IPv4Address(gw_str)
        if gw not in net or gw == ip or (net.prefixlen < 31 and gw in (net.network_address, net.broadcast_address)):
            raise ValueError("默认网关必须位于同一 Wi-Fi 子网且不同于本机无线 IP")

    dns_list = [str(ipaddress.IPv4Address(d.strip())) for d in dns if d and d.strip()]
    return {
        "method": "manual",
        "address": str(iface),
        "ip": str(ip),
        "gateway": gw_str,
        "dns": tuple(dict.fromkeys(dns_list)),
    }
