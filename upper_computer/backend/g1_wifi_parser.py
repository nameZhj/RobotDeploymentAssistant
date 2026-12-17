"""
@file: backend/g1_wifi_parser.py
@brief: 适配 docs/g1_wifi_setup(1).py 的 G1 Wi-Fi nmcli 解析、IPv4 网段冲突校验与远端命令构建器
@exports: IPv4Config, WifiRecord, PROBE_SCRIPT, parse_static_ipv4, validate_acquired_wifi_ipv4, split_nmcli_terse, parse_wifi_record, wifi_network_rows, parse_scan_output, parse_device_state, build_scan_cmd, build_connect_cmd, build_ipv4_cmd
"""
import ipaddress
import re
import shlex
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from src.network.network_constants import WIRED_MGMT_SUBNET

DEFAULT_WIFI_IFNAME = "wlan0"

PROBE_SCRIPT = r"""#!/bin/sh
export LC_ALL=C TERM=dumb PAGER=
section() { printf '\n===== %s =====\n' "$1"; }
run_probe() {
    printf '\n$'
    printf ' %s' "$@"
    printf '\n'
    "$@" 2>&1
    rc=$?
    [ "$rc" -eq 0 ] || printf '[probe] unavailable or failed (status=%s)\n' "$rc"
}
section "Identity"
run_probe id
run_probe uname -a
section "NetworkManager and Wi-Fi"
if command -v nmcli >/dev/null 2>&1; then
    run_probe nmcli general status
    run_probe nmcli device status
    run_probe nmcli radio wifi
    run_probe nmcli device wifi list --rescan no
    run_probe nmcli connection show
else
    printf 'nmcli: not found\n'
fi
section "IP addresses and routes"
if command -v ip >/dev/null 2>&1; then
    run_probe ip address show
    run_probe ip route show
else
    printf 'ip: not found\n'
fi
exit 0
"""

_STATE_SNIPPET = r"""
printf '\n===== Post-connection state =====\n'
nmcli -t -f IN-USE,SSID,BSSID device wifi list ifname "$ifname" --rescan no | sed -n '/^\*:/p'
nmcli -f GENERAL.STATE,GENERAL.REASON,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show "$ifname" 2>&1
"""


@dataclass(frozen=True)
class IPv4Config:
    method: str
    address: str = ""
    gateway: str = ""
    dns: Tuple[str, ...] = ()


@dataclass(frozen=True)
class WifiRecord:
    ifname: str
    in_use: bool
    ssid: str
    bssid: str
    channel: str
    signal: str
    security: str
    frequency: str = ""

    @property
    def key(self) -> Tuple[str, str]:
        return self.ifname, self.bssid


def parse_static_ipv4(
    address: str,
    netmask: str = "",
    gateway: str = "",
    dns: Sequence[str] = (),
    wired_subnets: Sequence[ipaddress.IPv4Network] = (),
) -> IPv4Config:
    """校验静态 IPv4 配置并阻断与有线管理网段 192.168.123.0/24 及所有活跃有线网段的重叠"""
    addr = (address or "").strip()
    mask_in = (netmask or "").strip()
    if not addr:
        raise ValueError("静态 IP 地址不能为空")
    if "/" in addr and mask_in:
        raise ValueError("请勿同时填写 CIDR 前缀（如 /24）与子网掩码")
    if "/" not in addr:
        if not mask_in:
            raise ValueError("未包含 /前缀 时必须填写子网掩码（如 255.255.255.0）")
        addr += "/" + mask_in
    mask = addr.split("/", 1)[1]
    if "." in mask:
        bits = format(int(ipaddress.IPv4Address(mask)), "032b")
        if "01" in bits:
            raise ValueError("子网掩码必须是连续的高位 1")
    iface = ipaddress.IPv4Interface(addr)
    network, ip = iface.network, iface.ip
    if ip.is_multicast or ip.is_loopback or ip.is_unspecified or ip.is_reserved:
        raise ValueError("静态 IP 必须是有效的单播局域网地址")
    if network.prefixlen < 31 and ip in (network.network_address, network.broadcast_address):
        raise ValueError("静态 IP 不能为网络地址或广播地址")
    if network.overlaps(ipaddress.IPv4Network(WIRED_MGMT_SUBNET)):
        raise ValueError("Wi-Fi 网段不可与 G1 有线管理网段 192.168.123.0/24 重叠")
    for wnet in wired_subnets or ():
        if network.overlaps(wnet):
            raise ValueError(f"Wi-Fi 网段 {network} 与活跃有线网段 {wnet} 重叠，已拦截以防破坏雷达/运控路由")
    gw_str = (gateway or "").strip()
    if gw_str:
        gw = ipaddress.IPv4Address(gw_str)
        if gw not in network or gw == ip or (network.prefixlen < 31 and gw in (network.network_address, network.broadcast_address)):
            raise ValueError("默认网关必须位于同一 Wi-Fi 子网且不同于本机 IP")
    dns_list = [d.strip() for d in dns if d and d.strip()]
    servers = tuple(dict.fromkeys(str(ipaddress.IPv4Address(v)) for v in dns_list))
    return IPv4Config("manual", str(iface), gw_str, servers)


def validate_acquired_wifi_ipv4(
    ip_cidr_or_addr: str,
    wired_subnets: Sequence[ipaddress.IPv4Network] = (),
) -> Optional[str]:
    """校验已获取（含 DHCP）的 Wi-Fi IPv4 地址，若与有线管理段或活跃有线子网重叠则返回错误描述。"""
    raw = (ip_cidr_or_addr or "").strip()
    if not raw:
        return None
    try:
        candidate = raw if "/" in raw else f"{raw}/24"
        iface = ipaddress.IPv4Interface(candidate)
    except ValueError:
        return None
    mgmt_net = ipaddress.IPv4Network(WIRED_MGMT_SUBNET)
    if iface.ip in mgmt_net or iface.network.overlaps(mgmt_net):
        return f"Wi-Fi 获取到的 IP ({raw}) 落入有线管理网段 192.168.123.0/24，已自动断开以保护雷达/运控路由"
    for wnet in wired_subnets or ():
        if iface.ip in wnet or iface.network.overlaps(wnet):
            return f"Wi-Fi 获取到的 IP ({raw}) 与有线网卡子网 {wnet} 重叠，已自动断开以防路由冲突"
    return None


def split_nmcli_terse(line: str) -> List[str]:
    """按 nmcli --terse 转义规则拆分字段"""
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


def parse_wifi_record(line: str, ifname: Optional[str] = DEFAULT_WIFI_IFNAME) -> WifiRecord:
    fields = split_nmcli_terse(line)
    if len(fields) != 7:
        raise ValueError("nmcli Wi-Fi 记录应包含 7 个字段")
    frequency = ""
    if ifname is None:
        ifname, in_use, ssid, bssid, channel, signal, security = fields
    else:
        in_use, ssid, bssid, channel, frequency, signal, security = fields
    return WifiRecord(
        ifname=ifname, in_use=in_use.strip() == "*", ssid=ssid, bssid=bssid,
        channel=channel, signal=signal, security=security, frequency=frequency,
    )


_MIN_5GHZ_HEALTHY_SIGNAL = 35


def _classify_band(freq_str: str, chan_str: str = "") -> Tuple[str, int]:
    m = re.search(r"(\d+)", str(freq_str or ""))
    mhz = int(m.group(1)) if m else 0
    mc = re.search(r"(\d+)", str(chan_str or ""))
    chan = int(mc.group(1)) if mc else 0
    if mhz >= 4900 or chan >= 36:
        return "5GHz", mhz
    if mhz >= 2400 or (1 <= chan <= 14):
        return "2.4GHz", mhz
    return "", mhz


def _sort_key(r: WifiRecord) -> tuple:
    try:
        sig = int(r.signal)
    except ValueError:
        sig = -1
    band, _ = _classify_band(r.frequency, r.channel)
    boost = 15 if (band == "5GHz" and sig >= _MIN_5GHZ_HEALTHY_SIGNAL) else 0
    return (-(sig + boost), r.ssid.casefold(), r.ifname, r.bssid)


def wifi_network_rows(records: Iterable[WifiRecord], grouped: bool = True) -> Tuple[List[Tuple[WifiRecord, int, bool, str]], int]:
    """按 (ifname, ssid, security) 聚合双频 AP 热点，信号可用时优先 5 GHz 代表项"""
    unique = {r.key: r for r in records}
    groups: Dict[tuple, List[WifiRecord]] = {}
    for rec in unique.values():
        sec = " ".join(rec.security.split()) or "OPEN"
        anon = not rec.ssid or "\ufffd" in rec.ssid or set(rec.ssid) == {"?"}
        key = (rec.ifname, rec.ssid, sec) if (grouped and not anon) else (rec.ifname, rec.bssid)
        groups.setdefault(key, []).append(rec)

    def _pick_key(r: WifiRecord) -> tuple:
        try:
            sig = int(r.signal)
        except ValueError:
            sig = -1
        band, _ = _classify_band(r.frequency, r.channel)
        healthy_5g = band == "5GHz" and sig >= _MIN_5GHZ_HEALTHY_SIGNAL
        return (not r.in_use, not healthy_5g, -sig, r.ssid.casefold())

    rows: List[Tuple[WifiRecord, int, bool, str]] = []
    for cands in groups.values():
        bands_seen = {_classify_band(r.frequency, r.channel)[0] for r in cands} - {""}
        dual_band = "5GHz" in bands_seen and "2.4GHz" in bands_seen
        rep = min(cands, key=_pick_key)
        rep_band, _ = _classify_band(rep.frequency, rep.channel)
        rows.append((rep, len(cands), dual_band, rep_band))
    return sorted(rows, key=lambda row: _sort_key(row[0])), len(unique)


def parse_scan_output(stdout: str, ifname: str = DEFAULT_WIFI_IFNAME) -> Dict[str, Any]:
    records: List[WifiRecord] = []
    malformed = 0
    for raw in (stdout or "").splitlines():
        line = raw.strip("\r")
        if not line:
            continue
        try:
            records.append(parse_wifi_record(line, ifname=ifname))
        except ValueError:
            malformed += 1
    rows, ap_count = wifi_network_rows(records, grouped=True)
    networks = [{
        "ifname": rec.ifname,
        "in_use": rec.in_use,
        "ssid": rec.ssid,
        "bssid": rec.bssid,
        "channel": rec.channel,
        "frequency": rec.frequency,
        "band": band,
        "is_5ghz": band == "5GHz",
        "dual_band": dual_band,
        "signal": rec.signal,
        "security": rec.security or "OPEN",
        "ap_count": count,
    } for rec, count, dual_band, band in rows if rec.ssid and "\ufffd" not in rec.ssid]
    return {"networks": networks, "ap_count": ap_count, "malformed": malformed}


def parse_device_state(stdout: str) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "connection": "", "state": "", "ip_cidr": "", "ip_address": "", "gateway": "", "dns": "",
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
            info["connection"] = val
        elif key == "GENERAL.STATE":
            info["state"] = val
        elif key.startswith("IP4.ADDRESS") and not info["ip_cidr"]:
            info["ip_cidr"] = val
            info["ip_address"] = val.split("/", 1)[0]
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
    return info


def build_scan_cmd(ifname: str = DEFAULT_WIFI_IFNAME, rescan: str = "auto") -> str:
    mode = rescan if rescan in ("auto", "no", "yes") else "auto"
    q_if = shlex.quote(ifname or DEFAULT_WIFI_IFNAME)
    cols = (
        "--mode tabular --colors no --terse --escape yes "
        "--fields IN-USE,SSID,BSSID,CHAN,FREQ,SIGNAL,SECURITY"
    )
    prefix = "export LC_ALL=C TERM=dumb PAGER= && (nmcli radio wifi on >/dev/null 2>&1 || true) && "
    if mode != "yes":
        return f"{prefix}nmcli {cols} device wifi list ifname {q_if} --rescan {mode}"
    return (
        f"{prefix}"
        f"CACHED=$(nmcli {cols} device wifi list ifname {q_if} --rescan no 2>/dev/null || true); "
        f"(nmcli device wifi rescan ifname {q_if} >/dev/null 2>&1 || true); "
        "sleep 2; "
        f"OUT=$(nmcli {cols} device wifi list ifname {q_if} --rescan no 2>/dev/null || true); "
        "CNT=$(printf '%s\\n' \"$OUT\" | awk 'NF{c++} END{print c+0}'); "
        "if [ \"$CNT\" -le 1 ]; then "
        "sleep 1.5; "
        f"OUT2=$(nmcli {cols} device wifi list ifname {q_if} --rescan auto 2>/dev/null || true); "
        "CNT2=$(printf '%s\\n' \"$OUT2\" | awk 'NF{c++} END{print c+0}'); "
        "if [ \"$CNT2\" -gt \"$CNT\" ]; then OUT=\"$OUT2\"; CNT=\"$CNT2\"; fi; "
        "fi; "
        "CCNT=$(printf '%s\\n' \"$CACHED\" | awk 'NF{c++} END{print c+0}'); "
        "if [ \"$CNT\" -le 1 ] && [ \"$CCNT\" -gt \"$CNT\" ]; then OUT=\"$CACHED\"; fi; "
        "if [ -n \"$OUT\" ]; then printf '%s\\n' \"$OUT\"; "
        f"else nmcli {cols} device wifi list ifname {q_if} --rescan auto; fi"
    )


def build_connect_cmd(ssid: str, password: str = "", ifname: str = DEFAULT_WIFI_IFNAME) -> str:
    q_if = shlex.quote(ifname or DEFAULT_WIFI_IFNAME)
    q_ssid = shlex.quote(ssid)
    pwd_part = f" password {shlex.quote(password)}" if password else ""
    saved_lookup = (
        'SAVED_UUID=""\n'
        'for u in $(nmcli -t -f UUID,TYPE connection show 2>/dev/null | awk -F: \'$2 ~ /wireless|wifi/{print $1}\'); do\n'
        '  cur_s=$(nmcli -g 802-11-wireless.ssid connection show uuid "$u" 2>/dev/null || true)\n'
        '  if [ "$cur_s" = "$TARGET_SSID" ]; then SAVED_UUID="$u"; break; fi\n'
        'done\n'
    )
    if password:
        connect_body = (
            'nmcli_rc=1\n'
            'if [ -n "$BEST_5G_BSSID" ]; then\n'
            f'  nmcli --colors no --wait 25 device wifi connect {q_ssid} bssid "$BEST_5G_BSSID"{pwd_part} ifname {q_if}\n'
            '  nmcli_rc=$?\n'
            'fi\n'
            'if [ "$nmcli_rc" -ne 0 ]; then\n'
            f'  nmcli --colors no --wait 35 device wifi connect {q_ssid}{pwd_part} ifname {q_if}\n'
            '  nmcli_rc=$?\n'
            'fi\n'
        )
    else:
        connect_body = (
            saved_lookup
            + 'if [ -n "$SAVED_UUID" ]; then nmcli connection modify uuid "$SAVED_UUID" ipv4.route-metric 600 >/dev/null 2>&1 || true; fi\n'
            + 'nmcli_rc=1\n'
            + 'if [ -n "$BEST_5G_BSSID" ]; then\n'
            + '  if [ -n "$SAVED_UUID" ]; then\n'
            + '    nmcli connection modify uuid "$SAVED_UUID" 802-11-wireless.bssid "$BEST_5G_BSSID" >/dev/null 2>&1 || true\n'
            + f'    nmcli --colors no --wait 25 connection up uuid "$SAVED_UUID" ifname {q_if}\n'
            + '    nmcli_rc=$?\n'
            + '    nmcli connection modify uuid "$SAVED_UUID" 802-11-wireless.bssid "" 802-11-wireless.band "" >/dev/null 2>&1 || true\n'
            + '  else\n'
            + f'    nmcli --colors no --wait 25 device wifi connect {q_ssid} bssid "$BEST_5G_BSSID" ifname {q_if}\n'
            + '    nmcli_rc=$?\n'
            + '  fi\n'
            + 'fi\n'
            + 'if [ "$nmcli_rc" -ne 0 ]; then\n'
            + '  if [ -n "$SAVED_UUID" ]; then\n'
            + f'    nmcli --colors no --wait 30 connection up uuid "$SAVED_UUID" ifname {q_if} || nmcli --colors no --wait 35 device wifi connect {q_ssid} ifname {q_if}\n'
            + '  else\n'
            + f'    nmcli --colors no --wait 35 device wifi connect {q_ssid} ifname {q_if}\n'
            + '  fi\n'
            + '  nmcli_rc=$?\n'
            + 'fi\n'
        )
    return (
        "export LC_ALL=C TERM=dumb PAGER=\n"
        f"ifname={q_if}\n"
        'kind=$(nmcli -g GENERAL.TYPE device show "$ifname" 2>/dev/null || true)\n'
        'case "$kind" in wifi|802-11-wireless) ;; *) echo "Refusing Wi-Fi connect: target device ($kind) is not wireless." >&2; exit 2;; esac\n'
        f"TARGET_SSID={q_ssid}\n"
        "nmcli radio wifi on >/dev/null 2>&1 || true\n"
        f"nmcli -t -f SSID device wifi list ifname {q_if} --rescan yes >/dev/null 2>&1 || true\n"
        f'BEST_5G_BSSID=$(nmcli --mode tabular --colors no -t --escape yes -f FREQ,SIGNAL,BSSID,SSID device wifi list ifname {q_if} --rescan no 2>/dev/null | '
        'awk -v target="$TARGET_SSID" -v min_sig=35 \'{ gsub(/\\\\:/, "\\037"); n=split($0,a,":"); if(n>=4){ fq=a[1]+0; sg=a[2]+0; b=a[3]; s=a[4]; '
        'for(k=5;k<=n;k++) s=s ":" a[k]; gsub(/\\037/, ":", b); gsub(/\\037/, ":", s); '
        'if(s==target && fq>=4900 && sg>=min_sig && sg>best_sig){ best_sig=sg; best=b; } } } END{ print best }\' || true)\n'
        + connect_body
        + 'if [ "$nmcli_rc" -eq 0 ]; then\n'
        + '  for _i in 1 2 3 4 5 6; do\n'
        + f'    _st=$(nmcli -g GENERAL.STATE device show {q_if} 2>/dev/null || true)\n'
        + f'    _ip4=$(nmcli -g IP4.ADDRESS device show {q_if} 2>/dev/null | head -n 1 || true)\n'
        + '    case "$_st" in 100*) [ -n "$_ip4" ] && [ "$_ip4" != "--" ] && break ;; esac\n'
        + '    sleep 0.5\n'
        + '  done\n'
        + f'  _act_uuid=$(nmcli -t -f UUID,DEVICE connection show --active 2>/dev/null | awk -F: -v d={q_if} \'$2==d{{print $1; exit}}\')\n'
        + '  if [ -n "$_act_uuid" ]; then\n'
        + '    nmcli connection modify uuid "$_act_uuid" 802-11-wireless.bssid "" 802-11-wireless.band "" ipv4.route-metric 600 >/dev/null 2>&1 || true\n'
        + f'    nmcli device reapply {q_if} >/dev/null 2>&1 || true\n'
        + '  fi\n'
        + 'fi\n'
        + _STATE_SNIPPET
        + f'nmcli --mode tabular --colors no -t --escape yes -f IN-USE,FREQ,SIGNAL device wifi list ifname {q_if} --rescan no 2>/dev/null | awk -F: \'$1=="*"{{print "WIFI.ACTIVE_FREQ:" $2; print "WIFI.ACTIVE_SIGNAL:" $3; exit}}\' || true\n'
        + 'printf "\\nWi-Fi connection command status: %s\\n" "$nmcli_rc"\n'
        + 'exit "$nmcli_rc"\n'
    )


def build_ipv4_cmd(ifname: str, config: IPv4Config) -> str:
    q_if = shlex.quote(ifname or DEFAULT_WIFI_IFNAME)
    props = [
        "ipv4.method", config.method,
        "ipv4.addresses", config.address,
        "ipv4.gateway", config.gateway,
        "ipv4.dns", ",".join(config.dns),
        "ipv4.ignore-auto-dns", "yes" if config.method == "manual" else "no",
        "ipv4.route-metric", "600",
        "ipv4.never-default", "no",
    ]
    mod_args = " ".join(shlex.quote(v) for v in props)
    verify = (
        f"ip -4 -o address show dev {q_if} | awk '{{print $4}}' | grep -Fxq {shlex.quote(config.address)} || ipv4_rc=1"
        if config.method == "manual"
        else f"ip -4 -o address show dev {q_if} | grep -q ' inet ' || ipv4_rc=1"
    )
    return (
        "export LC_ALL=C TERM=dumb PAGER=\n"
        f"ifname={q_if}\n"
        'kind=$(nmcli -g GENERAL.TYPE device show "$ifname") || exit $?\n'
        'case "$kind" in wifi|802-11-wireless) ;; *) echo "Refusing IPv4 change: target device is not Wi-Fi." >&2; exit 2;; esac\n'
        'uuid=$(nmcli -t -f UUID,DEVICE connection show --active | awk -F: -v dev="$ifname" \'$2 == dev {print $1}\')\n'
        'case "$uuid" in ""|*[!0-9a-fA-F-]*) echo "No unique active Wi-Fi profile; connect the target Wi-Fi first." >&2; exit 2;; esac\n'
        'kind=$(nmcli -g connection.type connection show uuid "$uuid") || exit $?\n'
        '[ "$kind" = "802-11-wireless" ] || { echo "Refusing to modify a non-Wi-Fi profile." >&2; exit 2; }\n'
        f'nmcli connection modify uuid "$uuid" {mod_args} || exit $?\n'
        'nmcli connection up uuid "$uuid" ifname "$ifname"\n'
        'ipv4_rc=$?\n'
        f'if [ "$ipv4_rc" -eq 0 ]; then {verify}; fi\n'
        'nmcli -f GENERAL.DEVICE,GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show "$ifname"\n'
        'exit "$ipv4_rc"\n'
    )
