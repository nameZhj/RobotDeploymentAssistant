# @file: src/commands/wifi_nmcli_ops.py
# @brief: Resilient nmcli shell command builders for onboard Wi-Fi connect and IPv4 modification.
# @exports: build_connect_script, build_configure_ipv4_script

from __future__ import annotations

import shlex


def _ssid_lookup_loop(target_var: str, out_var: str) -> str:
    return (
        f'{out_var}=""\n'
        'for u in $(nmcli -t -f UUID,TYPE connection show 2>/dev/null | '
        'awk -F: \'$2 ~ /wireless|wifi/{print $1}\'); do\n'
        '  cur_s=$(nmcli -g 802-11-wireless.ssid connection show uuid "$u" 2>/dev/null || true)\n'
        f'  if [ "$cur_s" = "${target_var}" ]; then {out_var}="$u"; break; fi\n'
        'done'
    )


def build_connect_script(ifname: str, ssid: str, password: str) -> str:
    """Build resilient nmcli Wi-Fi connect shell script supporting saved-profile reuse and state settling."""
    q_if, q_ssid = shlex.quote(ifname), shlex.quote(ssid)
    lines = [
        "export LC_ALL=C TERM=dumb PAGER=",
        "nmcli radio wifi on >/dev/null 2>&1 || true",
        f"nmcli -t -f SSID device wifi list ifname {q_if} --rescan yes >/dev/null 2>&1 || true",
        f"TARGET_SSID={q_ssid}",
    ]
    if password:
        pwd_arg = f" password {shlex.quote(password)}"
        lines.append(f"nmcli --colors no --wait 60 device wifi connect {q_ssid}{pwd_arg} ifname {q_if} || exit $?")
    else:
        lines.extend([
            _ssid_lookup_loop("TARGET_SSID", "SAVED_UUID"),
            'if [ -n "$SAVED_UUID" ]; then',
            f'  nmcli --colors no --wait 45 connection up uuid "$SAVED_UUID" ifname {q_if} || nmcli --colors no --wait 60 device wifi connect {q_ssid} ifname {q_if} || exit $?',
            "else",
            f"  nmcli --colors no --wait 60 device wifi connect {q_ssid} ifname {q_if} || exit $?",
            "fi",
        ])
    lines.extend([
        "for _i in 1 2 3 4 5 6; do",
        f'  st=$(nmcli -g GENERAL.STATE device show {q_if} 2>/dev/null || true)',
        f'  ip4=$(nmcli -g IP4.ADDRESS device show {q_if} 2>/dev/null | head -n 1 || true)',
        '  case "$st" in 100*) [ -n "$ip4" ] && [ "$ip4" != "--" ] && break ;; esac',
        "  sleep 0.5",
        "done",
        f"nmcli -f GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show {q_if}",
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
            f'      nmcli -f GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show {q_if}',
            "      exit 0",
            "      ;;",
            "  esac",
            "fi",
        ])
    lines.extend([
        f'nmcli connection modify uuid "$uuid" {mod_args} && '
        f'nmcli --colors no --wait 25 connection up uuid "$uuid" ifname {q_if} && '
        f'nmcli -f GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show {q_if}',
    ])
    return "\n".join(lines)
