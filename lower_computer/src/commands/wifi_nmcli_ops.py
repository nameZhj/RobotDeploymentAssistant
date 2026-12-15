# @file: src/commands/wifi_nmcli_ops.py
# @brief: Resilient nmcli shell command builders and Wi-Fi device discovery for onboard Wi-Fi control.
# @exports: build_connect_script, build_configure_ipv4_script, discover_wifi_ifname, check_and_rollback_conflict

from __future__ import annotations

import ipaddress
import shlex
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

from src.commands.wifi_nmcli_parser import WIRED_DEFAULT_SUBNET, is_forbidden_iface_name


def discover_wifi_ifname(shell_fn: Callable[[str, float], Tuple[int, str, str]]) -> str:
    """Return the first active or available non-forbidden wireless interface name via nmcli."""
    rc, out, _ = shell_fn("export LC_ALL=C TERM=dumb PAGER= && nmcli -t -f DEVICE,TYPE device status 2>/dev/null || true", 4.0)
    if rc != 0 or not out:
        return ""
    for line in out.splitlines():
        dev, sep, kind = line.strip().rpartition(":")
        if not sep:
            continue
        clean_dev = dev.strip().replace("\\:", ":")
        if kind.strip().lower() in ("wifi", "802-11-wireless") and clean_dev and not is_forbidden_iface_name(clean_dev):
            return clean_dev
    return ""


def _ssid_lookup_loop(target_var: str, out_var: str) -> str:
    return (
        f'{out_var}=""\n'
        'for u in $(nmcli -t -f UUID,TYPE connection show 2>/dev/null | '
        'awk -F: \'$2 ~ /wireless|wifi/{print $1}\'); do\n'
        '  cur_s=$(nmcli -g 802-11-wireless.ssid connection show uuid "$u" 2>/dev/null || true)\n'
        f'  if [ "$cur_s" = "${target_var}" ]; then {out_var}="$u"; break; fi\n'
        'done'
    )


def _clear_band_lock_snippet(ifname_quoted: str) -> str:
    return (
        f'act_uuid=$(nmcli -t -f UUID,DEVICE connection show --active 2>/dev/null | awk -F: -v d={ifname_quoted} \'$2==d{{print $1; exit}}\')\n'
        '[ -n "$act_uuid" ] && nmcli connection modify uuid "$act_uuid" 802-11-wireless.bssid "" 802-11-wireless.band "" >/dev/null 2>&1 || true'
    )


def _pick_best_5g_bssid_snippet(ifname_quoted: str, min_signal: int = 35) -> str:
    return (
        f'BEST_5G_BSSID=$(nmcli --mode tabular --colors no -t --escape yes -f FREQ,SIGNAL,BSSID,SSID device wifi list ifname {ifname_quoted} --rescan no 2>/dev/null | '
        f'awk -v target="$TARGET_SSID" -v min_sig={int(min_signal)} \'{{ gsub(/\\\\:/, "\\037"); n=split($0,a,":"); '
        'if(n>=4){ fq=a[1]+0; sg=a[2]+0; b=a[3]; s=a[4]; for(k=5;k<=n;k++) s=s ":" a[k]; '
        'gsub(/\\037/, ":", b); gsub(/\\037/, ":", s); if(s==target && fq>=4900 && sg>=min_sig && sg>best_sig){ best_sig=sg; best=b; } } } END{ print best }\' || true)'
    )


def _active_wifi_freq_snippet(ifname_quoted: str) -> str:
    return (
        f'nmcli --mode tabular --colors no -t --escape yes -f IN-USE,FREQ,SIGNAL device wifi list ifname {ifname_quoted} '
        '--rescan no 2>/dev/null | awk -F: \'$1=="*"{print "WIFI.ACTIVE_FREQ:" $2; print "WIFI.ACTIVE_SIGNAL:" $3; exit}\' || true'
    )


def check_and_rollback_conflict(
    ifname: str,
    acquired_ip: str,
    wired_subnets: Sequence[ipaddress.IPv4Network],
    shell_fn: Callable[[str, float], Tuple[int, str, str]],
) -> Optional[Dict[str, Any]]:
    """Verify acquired/DHCP IPv4 does not overlap wired management or active wired subnets; rollback if conflicting."""
    raw = (acquired_ip or "").strip()
    if not raw:
        return None
    try:
        iface = ipaddress.IPv4Interface(raw if "/" in raw else f"{raw}/24")
    except ValueError:
        return None
    mgmt = WIRED_DEFAULT_SUBNET
    reason = ""
    if iface.ip in mgmt or iface.network.overlaps(mgmt):
        reason = f"安全保护：Wi-Fi 获取到的 IP ({raw}) 落入有线管理网段 {WIRED_DEFAULT_SUBNET}，已自动断开以防止雷达/运控中断"
    else:
        for wnet in wired_subnets or ():
            if iface.ip in wnet or iface.network.overlaps(wnet):
                reason = f"安全保护：Wi-Fi 获取到的 IP ({raw}) 与有线网段 {wnet} 冲突，已自动断开"
                break
    if not reason:
        return None
    q_if = shlex.quote(ifname)
    rollback_cmd = (
        f'_act=$(nmcli -t -f UUID,DEVICE connection show --active 2>/dev/null | awk -F: -v d={q_if} \'$2==d{{print $1; exit}}\')\n'
        '[ -n "$_act" ] && nmcli connection modify uuid "$_act" connection.autoconnect no >/dev/null 2>&1 || true\n'
        f'nmcli device disconnect {q_if} >/dev/null 2>&1 || true'
    )
    shell_fn(rollback_cmd, 8.0)
    return {"ok": False, "error_code": "SUBNET_CONFLICT", "ifname": ifname, "message": reason}


def build_connect_script(ifname: str, ssid: str, password: str) -> str:
    """Build dual-band resilient nmcli connect script: 5 GHz BSSID primary, saved-UUID reuse, 2.4 GHz fallback."""
    q_if, q_ssid = shlex.quote(ifname), shlex.quote(ssid)
    pwd_arg = f" password {shlex.quote(password)}" if password else ""
    lines = [
        "export LC_ALL=C TERM=dumb PAGER=",
        f'kind=$(nmcli -g GENERAL.TYPE device show {q_if} 2>/dev/null || true)',
        'case "$kind" in wifi|802-11-wireless) ;; *) echo "Refusing connect: non-Wi-Fi device ($kind)" >&2; exit 2;; esac',
        "nmcli radio wifi on >/dev/null 2>&1 || true",
        f"nmcli -t -f SSID device wifi list ifname {q_if} --rescan yes >/dev/null 2>&1 || true",
        f"TARGET_SSID={q_ssid}",
        _pick_best_5g_bssid_snippet(q_if, min_signal=35),
        "CONN_OK=0",
    ]
    if password:
        lines.extend([
            'if [ -n "$BEST_5G_BSSID" ]; then',
            f'  if nmcli --colors no --wait 25 device wifi connect {q_ssid} bssid "$BEST_5G_BSSID"{pwd_arg} ifname {q_if}; then',
            "    CONN_OK=1",
            "  fi",
            "fi",
            'if [ "$CONN_OK" -ne 1 ]; then',
            f"  nmcli --colors no --wait 35 device wifi connect {q_ssid}{pwd_arg} ifname {q_if} || exit $?",
            "fi",
        ])
    else:
        lines.extend([
            _ssid_lookup_loop("TARGET_SSID", "SAVED_UUID"),
            'if [ -n "$SAVED_UUID" ]; then nmcli connection modify uuid "$SAVED_UUID" ipv4.route-metric 600 >/dev/null 2>&1 || true; fi',
            'if [ -n "$BEST_5G_BSSID" ]; then',
            '  if [ -n "$SAVED_UUID" ]; then',
            '    nmcli connection modify uuid "$SAVED_UUID" 802-11-wireless.bssid "$BEST_5G_BSSID" >/dev/null 2>&1 || true',
            f'    if nmcli --colors no --wait 25 connection up uuid "$SAVED_UUID" ifname {q_if}; then CONN_OK=1; fi',
            '    nmcli connection modify uuid "$SAVED_UUID" 802-11-wireless.bssid "" 802-11-wireless.band "" >/dev/null 2>&1 || true',
            "  else",
            f'    if nmcli --colors no --wait 25 device wifi connect {q_ssid} bssid "$BEST_5G_BSSID" ifname {q_if}; then',
            "      CONN_OK=1",
            "    fi",
            "  fi",
            "fi",
            'if [ "$CONN_OK" -ne 1 ]; then',
            '  if [ -n "$SAVED_UUID" ]; then',
            f'    nmcli --colors no --wait 30 connection up uuid "$SAVED_UUID" ifname {q_if} || nmcli --colors no --wait 35 device wifi connect {q_ssid} ifname {q_if} || exit $?',
            "  else",
            f"    nmcli --colors no --wait 35 device wifi connect {q_ssid} ifname {q_if} || exit $?",
            "  fi",
            "fi",
        ])
    lines.extend([
        "for _i in 1 2 3 4 5 6; do",
        f'  st=$(nmcli -g GENERAL.STATE device show {q_if} 2>/dev/null || true)',
        f'  ip4=$(nmcli -g IP4.ADDRESS device show {q_if} 2>/dev/null | head -n 1 || true)',
        '  case "$st" in 100*) [ -n "$ip4" ] && [ "$ip4" != "--" ] && break ;; esac',
        "  sleep 0.5",
        "done",
        _clear_band_lock_snippet(q_if),
        f'if [ -n "$act_uuid" ]; then nmcli connection modify uuid "$act_uuid" ipv4.route-metric 600 >/dev/null 2>&1 || true; nmcli device reapply {q_if} >/dev/null 2>&1 || true; fi',
        f"nmcli -f GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show {q_if}",
        _active_wifi_freq_snippet(q_if),
    ])
    return "\n".join(lines)


def build_configure_ipv4_script(
    ifname: str,
    mode: str,
    addr_str: str,
    gw_str: str,
    dns_str: str,
    ign_dns: str,
    target_ssid: str = "",
    skip_if_same_auto: bool = False,
) -> str:
    """Build nmcli IPv4 reconfiguration script with 3-tier UUID lookup and redundant-auto short-circuit."""
    q_if = shlex.quote(ifname)
    mod_args = " ".join([
        "ipv4.method", shlex.quote(mode),
        "ipv4.addresses", shlex.quote(addr_str),
        "ipv4.gateway", shlex.quote(gw_str),
        "ipv4.dns", shlex.quote(dns_str),
        "ipv4.ignore-auto-dns", ign_dns,
        "ipv4.route-metric", "600",
        "ipv4.never-default", "no",
    ])
    lines = [
        "export LC_ALL=C TERM=dumb PAGER=",
        f"TARGET_SSID={shlex.quote(target_ssid)}",
        'uuid=""',
        "for _i in 1 2 3 4 5 6; do",
        f'  uuid=$(nmcli -t -f UUID,DEVICE connection show --active 2>/dev/null | awk -F: -v d={q_if} \'$2==d{{print $1; exit}}\')',
        '  if [ -z "$uuid" ]; then',
        f'    conn_id=$(nmcli -g GENERAL.CONNECTION device show {q_if} 2>/dev/null || true)',
        '    [ -n "$conn_id" ] && [ "$conn_id" != "--" ] && uuid=$(nmcli -g connection.uuid connection show id "$conn_id" 2>/dev/null | head -n 1 || true)',
        "  fi",
        '  if [ -z "$uuid" ] && [ -n "$TARGET_SSID" ]; then',
        "    " + _ssid_lookup_loop("TARGET_SSID", "uuid").replace("\n", "\n    "),
        "  fi",
        '  [ -n "$uuid" ] && break',
        "  sleep 0.5",
        "done",
        '[ -n "$uuid" ] || { echo "请先连接一个 Wi-Fi 热点后再修改无线 IP" >&2; exit 2; }',
        'ctype=$(nmcli -g connection.type connection show uuid "$uuid")',
        '[ "$ctype" = "802-11-wireless" ] || { echo "安全拦截：禁止修改非无线配置 ($ctype)" >&2; exit 3; }',
    ]
    if skip_if_same_auto and mode == "auto":
        lines.extend([
            'cur_method=$(nmcli -g ipv4.method connection show uuid "$uuid" 2>/dev/null || true)',
            f'cur_state=$(nmcli -g GENERAL.STATE device show {q_if} 2>/dev/null || true)',
            'if [ "$cur_method" = "auto" ]; then',
            '  case "$cur_state" in',
            '    100*)',
            '      nmcli connection modify uuid "$uuid" ipv4.route-metric 600 >/dev/null 2>&1 || true',
            f'      nmcli device reapply {q_if} >/dev/null 2>&1 || true',
            f'      nmcli -f GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show {q_if}',
            f"      {_active_wifi_freq_snippet(q_if)}",
            "      exit 0",
            "      ;;",
            "  esac",
            "fi",
        ])
    lines.extend([
        f'(nmcli connection modify uuid "$uuid" {mod_args} && '
        f'nmcli --colors no --wait 25 connection up uuid "$uuid" ifname {q_if} && '
        f'nmcli -f GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show {q_if}) || exit $?',
        _active_wifi_freq_snippet(q_if),
    ])
    return "\n".join(lines)
