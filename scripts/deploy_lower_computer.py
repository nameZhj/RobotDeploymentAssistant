# @file: scripts/deploy_lower_computer.py
# @brief: Deploy lower_computer into the existing vsis_g1 Docker container and run loopback host bridge without touching non-repo robot files.
# @exports: build_lower_tar_bytes, detect_robot_host, deploy_to_robot, main

from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import shlex
import socket
import sys
import tarfile
import time
from typing import Callable, Dict, List, Optional, Tuple

import paramiko

REPO_ROOT = Path(__file__).resolve().parents[1]
LOWER_DIR = REPO_ROOT / "lower_computer"
TEXT_SUFFIXES = {".py", ".sh", ".txt", ".md", ".yaml", ".yml", ".json", ".service"}
EXCLUDE_PARTS = {"__pycache__", ".pytest_cache", ".agent_workspace", "runtime_cache", "tests"}
_LEGACY_CONTAINER_DIRS = (
    "/opt/vsis_lower_computer",
    "/opt/lower_computer",
    "/home/ubuntu/lower_computer",
    "/root/lower_computer",
    "/tmp/vsis_lower_computer",
)
_LEGACY_HOST_DIRS = (
    "/opt/vsis_lower_host_bridge",
    "/opt/vsis_lower_computer",
    "/opt/lower_computer",
    "/home/ubuntu/lower_computer",
    "/root/lower_computer",
    "/tmp/vsis_lower_computer",
)
_FORBIDDEN_PREFIXES = ("/home/ubuntu/vsis_mimic_deploy", "/opt/vsis_nav")
_UNSAFE_ROOT_DIRS = {"", "/", "/opt", "/home", "/home/ubuntu", "/root", "/tmp"}


def _is_safe_cleanup_dir(path_str: str) -> bool:
    norm = os.path.normpath((path_str or "").strip()).replace("\\", "/")
    if norm in _UNSAFE_ROOT_DIRS or not norm.startswith("/"):
        return False
    return not any(norm == p or norm.startswith(p + "/") for p in _FORBIDDEN_PREFIXES)


def _cleanup_legacy_lower_computer(
    ssh: paramiko.SSHClient,
    args: argparse.Namespace,
    pw: str,
    emit: Callable[[str], None],
) -> None:
    """Stop residual lower_computer processes/services and remove legacy dirs safely."""
    q_cont = shlex.quote(args.container)
    host_dirs = []
    for cand in (*_LEGACY_HOST_DIRS, args.bridge_dir):
        if _is_safe_cleanup_dir(cand) and cand not in host_dirs:
            host_dirs.append(cand)
    cont_dirs = []
    for cand in (*_LEGACY_CONTAINER_DIRS, args.install_dir):
        if _is_safe_cleanup_dir(cand) and cand not in cont_dirs:
            cont_dirs.append(cand)

    host_rm = " ".join(
        f'if [ -e {shlex.quote(d)} ]; then echo "HOST_RM:{d}"; rm -rf {shlex.quote(d)}; fi'
        for d in host_dirs
    )
    host_cmd = (
        "systemctl stop vsis-lower-computer.service vsis-lower-host-bridge.service 2>/dev/null || true; "
        "pkill -f 'host_wifi_bridge\\.py' 2>/dev/null || true; "
        "pkill -f 'lower_computer/main\\.py' 2>/dev/null || true; "
        "pkill -f 'vsis_lower_computer/main\\.py' 2>/dev/null || true; "
        "rm -f /tmp/vsis_lower_deploy*.tar.gz /tmp/vsis_start_in_container.sh /tmp/vsis_start_host_bridge.sh; "
        f"{host_rm}"
    )
    rc_h, out_h, err_h = _ssh_exec(ssh, f"sudo -S -k -p '' bash -c {shlex.quote(host_cmd)}", sudo_pw=pw, timeout_s=25.0)
    if out_h.strip():
        emit(f"[CLEAN] 宿主机旧版清理: {out_h.strip().replace(chr(10), ', ')}")
    elif rc_h != 0 and err_h.strip():
        emit(f"[WARN] 宿主机旧版清理告警: {err_h.strip()}")

    cont_rm = " ".join(
        f'if [ -e {shlex.quote(d)} ]; then echo "CONT_RM:{d}"; rm -rf {shlex.quote(d)}; fi'
        for d in cont_dirs
    )
    cont_cmd = (
        "pkill -f 'lower_computer/main\\.py' 2>/dev/null || true; "
        "pkill -f 'vsis_lower_computer/main\\.py' 2>/dev/null || true; "
        "pkill -f 'vsis_http_slam_tap' 2>/dev/null || true; "
        f"{cont_rm}"
    )
    rc_c, out_c, err_c = _docker_ssh_exec(ssh, f"docker exec {q_cont} bash -c {shlex.quote(cont_cmd)}", pw=pw, timeout_s=25.0)
    if out_c.strip():
        emit(f"[CLEAN] 容器内旧版清理: {out_c.strip().replace(chr(10), ', ')}")
    elif rc_c != 0 and err_c.strip():
        emit(f"[WARN] 容器内旧版清理告警: {err_c.strip()}")


def _ensure_utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def build_lower_tar_bytes(lower_root: Path = LOWER_DIR) -> Tuple[bytes, int]:
    """Package lower_computer runtime files in-memory with LF line endings."""
    buf = io.BytesIO()
    count = 0
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for path in sorted(lower_root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(lower_root)
            if any(part in EXCLUDE_PARTS for part in rel.parts) or rel.suffix == ".pyc" or rel.name == "lower_computer.log":
                continue
            raw = path.read_bytes()
            if rel.suffix.lower() in TEXT_SUFFIXES:
                raw = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            info = tarfile.TarInfo(name=rel.as_posix())
            info.size = len(raw)
            info.mode = 0o755 if rel.suffix == ".sh" else 0o644
            tf.addfile(info, io.BytesIO(raw))
            count += 1
        for tok_cand in (lower_root.parent / "gitea_log_token.local", lower_root / "gitea_log_token.local"):
            if tok_cand.is_file():
                tok_raw = tok_cand.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
                tok_info = tarfile.TarInfo(name="runtime_cache/gitea_log_token.local")
                tok_info.size = len(tok_raw)
                tok_info.mode = 0o600
                tf.addfile(tok_info, io.BytesIO(tok_raw))
                count += 1
                break
    return buf.getvalue(), count


def _probe_ssh_banner(host: str, ssh_port: int = 22, timeout_s: float = 2.0) -> bool:
    """Return True only when TCP peer returns an authentic SSH- banner (filters VPN/TUN fake TCP handshakes)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout_s)
    try:
        if sock.connect_ex((host, ssh_port)) != 0:
            return False
        sock.settimeout(timeout_s)
        banner = sock.recv(64)
        return banner.startswith(b"SSH-")
    except OSError:
        return False
    finally:
        sock.close()


def detect_robot_host(candidates: Tuple[str, ...] = ("192.168.123.164", "192.168.10.34"), ssh_port: int = 22) -> str:
    """Probe candidates via authentic SSH- banner read and return the first real robot host."""
    for host in candidates:
        if _probe_ssh_banner(host, ssh_port=ssh_port, timeout_s=2.0):
            return host
    raise RuntimeError(
        f"无法连接机器人真实 SSH（已尝试 {', '.join(candidates)}:{ssh_port} 均未返回 SSH- 协议头；"
        "若 VPN/TUN 拦截了 192.168.123.x 或网线未连通，请检查 Wi-Fi/网线或使用 -RobotHost 指定 IP）"
    )


def _ssh_exec(
    client: paramiko.SSHClient, cmd: str, sudo_pw: Optional[str] = None, timeout_s: float = 30.0,
) -> Tuple[int, str, str]:
    stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout_s)
    if sudo_pw is not None:
        stdin.write(f"{sudo_pw}\n")
        stdin.flush()
    stdin.close()
    rc = stdout.channel.recv_exit_status()
    out = stdout.read().decode("utf-8", errors="replace").strip()
    err = stderr.read().decode("utf-8", errors="replace").strip()
    return rc, out, err


def _upload_bytes(client: paramiko.SSHClient, remote_path: str, data: bytes) -> None:
    sftp = client.open_sftp()
    try:
        with sftp.open(remote_path, "wb") as f:
            f.write(data)
    finally:
        sftp.close()


def _render_container_start_sh(
    install_dir: str,
    port: int,
    bridge_url: str,
    motion_udp_host: str = "127.0.0.1",
    motion_udp_port: int = 8899,
    motion_udp_source_ip: str = "127.0.0.1",
    motion_udp_source_port: int = 8900,
) -> str:
    bridge_flag = f'  --host-bridge-url "{bridge_url}" \\\n' if bridge_url else ""
    return (
        "#!/usr/bin/env bash\n"
        "set -eo pipefail\n"
        f'INSTALL_DIR="${{VSIS_LOWER_INSTALL_DIR:-{install_dir}}}"\n'
        f'PORT="${{VSIS_HTTP_PORT:-{int(port)}}}"\n'
        "IF_NOT_RUNNING=0\n"
        "while [[ $# -gt 0 ]]; do\n"
        '  case "$1" in\n'
        "    --if-not-running) IF_NOT_RUNNING=1; shift ;;\n"
        '    --port) PORT="$2"; shift 2 ;;\n'
        "    *) shift ;;\n"
        "  esac\n"
        "done\n"
        'LOCK_DIR="/tmp/vsis_lower_start.lock"\n'
        'if [[ -d "$LOCK_DIR" ]]; then\n'
        '  LOCK_AGE=$(( $(date +%s) - $(stat -c %Y "$LOCK_DIR" 2>/dev/null || echo 0) ))\n'
        '  [[ "$LOCK_AGE" -gt 30 ]] && rmdir "$LOCK_DIR" >/dev/null 2>&1 || true\n'
        "fi\n"
        "ACQUIRED=0\n"
        'for _ in $(seq 1 20); do mkdir "$LOCK_DIR" 2>/dev/null && { ACQUIRED=1; break; }; sleep 0.25; done\n'
        'cleanup_lock() { [[ "$ACQUIRED" -eq 1 ]] && rmdir "$LOCK_DIR" >/dev/null 2>&1 || true; }\n'
        "trap cleanup_lock EXIT\n"
        "health_is_ok() {\n"
        '  python3 - "$PORT" <<\'PY\' >/dev/null 2>&1\n'
        "import sys, urllib.request\n"
        "opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))\n"
        'with opener.open(f"http://127.0.0.1:{int(sys.argv[1])}/api/v1/health", timeout=1.5) as r:\n'
        "    sys.exit(0 if r.status == 200 else 1)\n"
        "PY\n"
        "}\n"
        'if [[ "$IF_NOT_RUNNING" -eq 1 ]] && pgrep -af "${INSTALL_DIR}/main\\.py" >/dev/null 2>&1 && health_is_ok; then\n'
        '  echo "[SKIP] lower_computer 已在容器内健康运行 (:${PORT})"\n'
        "  exit 0\n"
        "fi\n"
        "if [ -f /opt/ros/noetic/setup.bash ]; then\n"
        "  # shellcheck disable=SC1091\n"
        "  source /opt/ros/noetic/setup.bash\n"
        "elif [ -f /opt/ros/melodic/setup.bash ]; then\n"
        "  # shellcheck disable=SC1091\n"
        "  source /opt/ros/melodic/setup.bash\n"
        "fi\n"
        'pkill -f "python3.*${INSTALL_DIR}/main\\.py" >/dev/null 2>&1 || true\n'
        'pkill -f "vsis_http_slam_tap" >/dev/null 2>&1 || true\n'
        "sleep 0.6\n"
        'cd "${INSTALL_DIR}"\n'
        'nohup setsid python3 "${INSTALL_DIR}/main.py" \\\n'
        '  --host 0.0.0.0 --port "${PORT}" \\\n'
        f"{bridge_flag}"
        f"  --motion-udp-host {shlex.quote(motion_udp_host)} \\\n"
        f"  --motion-udp-port {int(motion_udp_port)} \\\n"
        f"  --motion-udp-source-ip {shlex.quote(motion_udp_source_ip)} \\\n"
        f"  --motion-udp-source-port {int(motion_udp_source_port)} \\\n"
        '  --lora-serial-port "${VSIS_LORA_SERIAL_PORT:-none}" \\\n'
        '  > "${INSTALL_DIR}/lower_computer.log" 2>&1 < /dev/null 9>&- &\n'
        'for _ in $(seq 1 20); do health_is_ok && exit 0; sleep 0.4; done\n'
        "exit 0\n"
    )


def _render_host_bridge_sh(bridge_dir: str, bridge_port: int) -> str:
    return (
        "#!/usr/bin/env bash\n"
        "set -eo pipefail\n"
        f'BRIDGE_DIR="{bridge_dir}"\n'
        'pkill -f "python3.*${BRIDGE_DIR}/host_wifi_bridge\\.py" >/dev/null 2>&1 || true\n'
        "sleep 0.3\n"
        'cd "${BRIDGE_DIR}"\n'
        f'nohup setsid python3 "${{BRIDGE_DIR}}/host_wifi_bridge.py" --host 127.0.0.1 --port {int(bridge_port)} '
        '> "${BRIDGE_DIR}/host_bridge.log" 2>&1 < /dev/null 9>&- &\n'
        "sleep 0.5\n"
    )


def _render_systemd_units(container: str, install_dir: str, bridge_dir: str, bridge_port: int) -> Tuple[str, str]:
    bridge_unit = (
        "[Unit]\n"
        "Description=VSIS Lower Computer Host Loopback Wi-Fi & Docker Bridge\n"
        "After=network.target NetworkManager.service docker.service\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={bridge_dir}\n"
        f"ExecStart=/usr/bin/python3 {bridge_dir}/host_wifi_bridge.py --host 127.0.0.1 --port {int(bridge_port)}\n"
        "Restart=always\n"
        "RestartSec=2\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )
    lower_unit = (
        "[Unit]\n"
        "Description=VSIS Lower Computer Agent inside Existing Container\n"
        "After=docker.service vsis-lower-host-bridge.service\n"
        "Requires=docker.service\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "RemainAfterExit=yes\n"
        "ExecStart=/bin/bash -lc 'for i in $(seq 1 30); do "
        f"[ \"$(docker inspect -f {{{{.State.Running}}}} {container} 2>/dev/null)\" = \"true\" ] && break; sleep 2; done; "
        f"exec docker exec {container} bash {install_dir}/start_in_container.sh --if-not-running'\n"
        f"ExecStop=/bin/bash -c '/usr/bin/docker exec {container} pkill -f \"python3.*{install_dir}/main.py\" >/dev/null 2>&1 || true'\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )
    return bridge_unit, lower_unit


def _docker_ssh_exec(
    client: paramiko.SSHClient, cmd: str, pw: str = "", timeout_s: float = 30.0,
) -> Tuple[int, str, str]:
    """Run Docker commands with sudo when password is available so stock non-docker-group users never fail."""
    if pw:
        return _ssh_exec(client, f"sudo -S -k -p '' bash -c {shlex.quote(cmd)}", sudo_pw=pw, timeout_s=timeout_s)
    return _ssh_exec(client, cmd, timeout_s=timeout_s)


def _inspect_autostart_and_running(
    ssh: paramiko.SSHClient, args: argparse.Namespace, pw: str = "",
) -> Dict[str, object]:
    """Priority check: inspect container state, restart policy, in-container autostart hook, systemd, and :8090 health."""
    q_cont = shlex.quote(args.container)
    _, out_st, _ = _docker_ssh_exec(
        ssh,
        f"docker inspect -f '{{{{.State.Running}}}}|{{{{.HostConfig.RestartPolicy.Name}}}}' {q_cont} 2>/dev/null || echo 'MISSING|'",
        pw=pw,
    )
    parts = (out_st or "MISSING|").splitlines()[0].split("|")
    cont_running = parts[0].strip().lower() == "true"
    cont_exists = parts[0].strip() != "MISSING"
    restart_policy = parts[1].strip() if len(parts) > 1 else ""

    hook_ok = False
    http_ok = False
    proc_ok = False
    if cont_running:
        _, out_h, _ = _docker_ssh_exec(
            ssh,
            f"docker exec {q_cont} bash -c "
            + shlex.quote(
                "test -x /docker_config/custom_startup.sh && grep -q start_in_container.sh /docker_config/custom_startup.sh && echo HOOK_OK || echo HOOK_MISSING; "
                f"pgrep -af '{args.install_dir}/main\\.py' >/dev/null 2>&1 && echo PROC_OK || echo PROC_MISSING; "
                f"python3 -c \"import urllib.request; opener=urllib.request.build_opener(urllib.request.ProxyHandler({{}})); r=opener.open('http://127.0.0.1:{int(args.port)}/api/v1/health', timeout=2.0); print('HTTP_OK' if r.status==200 else 'HTTP_BAD')\" 2>/dev/null || echo HTTP_MISSING"
            ),
            pw=pw,
        )
        text = out_h or ""
        hook_ok = "HOOK_OK" in text
        proc_ok = "PROC_OK" in text
        http_ok = "HTTP_OK" in text

    _, out_sd, _ = _ssh_exec(ssh, "systemctl is-enabled vsis-lower-computer.service 2>/dev/null || echo disabled")
    systemd_enabled = out_sd.strip() == "enabled"
    return {
        "container_exists": cont_exists,
        "container_running": cont_running,
        "restart_policy": restart_policy,
        "container_hook_ok": hook_ok,
        "process_running": proc_ok,
        "http_healthy": http_ok,
        "systemd_enabled": systemd_enabled,
    }


def _ensure_in_container_autostart_remote(
    ssh: paramiko.SSHClient, args: argparse.Namespace, pw: str, restart: bool = True,
) -> bool:
    """Install container RestartPolicy=unless-stopped and /docker_config/custom_startup.sh hook inside container."""
    q_cont = shlex.quote(args.container)
    q_inst = shlex.quote(args.install_dir)
    _ssh_exec(ssh, f"sudo -S -k -p '' docker update --restart=unless-stopped {q_cont} >/dev/null 2>&1 || true", sudo_pw=pw, timeout_s=15.0)
    ensure_local = LOWER_DIR / "ensure_container_autostart.sh"
    if ensure_local.is_file():
        raw_ens = ensure_local.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        _upload_bytes(ssh, "/tmp/vsis_ensure_autostart.sh", raw_ens)
        _docker_ssh_exec(
            ssh,
            f"docker cp /tmp/vsis_ensure_autostart.sh {q_cont}:{shlex.quote(args.install_dir + '/ensure_container_autostart.sh')} && "
            f"docker exec {q_cont} chmod +x {q_inst}/ensure_container_autostart.sh && rm -f /tmp/vsis_ensure_autostart.sh",
            pw=pw,
            timeout_s=15.0,
        )
    flag = "--restart " if restart else ""
    rc_e, out_e, err_e = _docker_ssh_exec(
        ssh,
        f"docker exec {q_cont} bash {q_inst}/ensure_container_autostart.sh {flag}--port {int(args.port)}",
        pw=pw,
        timeout_s=25.0,
    )
    if out_e:
        print(out_e)
    if rc_e != 0 and err_e:
        print(f"[WARN] ensure_container_autostart.sh 输出异常: {err_e}", file=sys.stderr)
    return rc_e == 0


def _default_deploy_args(
    host: str = "192.168.123.164",
    ssh_port: int = 22,
    user: str = "unitree",
    password: str = "",
) -> argparse.Namespace:
    return argparse.Namespace(
        host=host, ssh_port=ssh_port, user=user, password=password,
        container="vsis_g1", port=8090, bridge_port=8091,
        install_dir="/opt/vsis_lower_computer", bridge_dir="/opt/vsis_lower_host_bridge",
        motion_udp_host="127.0.0.1", motion_udp_port=8899,
        motion_udp_source_ip="127.0.0.1", motion_udp_source_port=8900,
        skip_host_bridge=False, install_autostart=True, ensure_only=False,
        enable_auto_sync=False, auto_sync_interval=120,
        auto_sync_repo="https://github.com/nameZhj/RobotDeploymentAssistant.git",
    )


def deploy_over_ssh_client(
    ssh: paramiko.SSHClient,
    pw: str,
    args: Optional[argparse.Namespace] = None,
    log_fn: Optional[Callable[[str], None]] = None,
    lower_root: Optional[Path] = None,
    clean_legacy: bool = False,
) -> int:
    """Reuse an already-connected Paramiko SSHClient to deploy lower_computer + host bridge + systemd + health check."""
    args = args or _default_deploy_args(password=pw)
    emit = log_fn or (lambda msg: print(msg))
    tar_bytes, file_count = build_lower_tar_bytes(lower_root or LOWER_DIR)
    emit(f"[2/6] 已打包 lower_computer 运行时 ({file_count} 个文件, {len(tar_bytes) // 1024} KB, LF 换行已对齐)")

    q_cont = shlex.quote(args.container)
    pre = _inspect_autostart_and_running(ssh, args, pw=pw)
    emit(
        f"[0/6] 优先自检状态: 容器={args.container}({'运行中' if pre['container_running'] else ('已停止' if pre['container_exists'] else '不存在')}, "
        f"RestartPolicy={pre['restart_policy'] or 'none'}), "
        f"容器自启钩子={'已配置' if pre['container_hook_ok'] else '缺失'}, "
        f"宿主机systemd={'已启用' if pre['systemd_enabled'] else '未启用'}, "
        f"下位机:{args.port}={'健康' if pre['http_healthy'] else '未启动'}"
    )
    if not pre["container_exists"]:
        emit(f"[ERROR] 目标容器 {args.container} 不存在，遵守零新建/不干扰原则中止部署。")
        return 3
    if not pre["container_running"]:
        emit(f"[AUTO] 检测到容器 {args.container} 未运行，正在主动拉起现有容器...")
        rc_start, out_start, err_start = _ssh_exec(
            ssh, f"sudo -S -k -p '' docker start {q_cont}", sudo_pw=pw, timeout_s=25.0,
        )
        if rc_start != 0:
            emit(f"[ERROR] 启动容器 {args.container} 失败: {err_start or out_start}")
            return 3
        time.sleep(2.0)
        pre = _inspect_autostart_and_running(ssh, args, pw=pw)
    emit(f"[3/6] 已确认目标容器 {args.container} 正在运行（不重建容器、不重启、不修改内置部署目录）")

    if getattr(args, "ensure_only", False):
        bridge_url = "" if args.skip_host_bridge else f"http://127.0.0.1:{args.bridge_port}"
        rc_has_start, _, _ = _docker_ssh_exec(ssh, f"docker exec {q_cont} test -x {shlex.quote(args.install_dir + '/start_in_container.sh')}", pw=pw)
        if rc_has_start != 0:
            start_sh = _render_container_start_sh(
                args.install_dir, args.port, bridge_url,
                motion_udp_host=args.motion_udp_host, motion_udp_port=args.motion_udp_port,
                motion_udp_source_ip=args.motion_udp_source_ip, motion_udp_source_port=args.motion_udp_source_port,
            )
            _upload_bytes(ssh, "/tmp/vsis_start_in_container.sh", start_sh.encode("utf-8"))
            _docker_ssh_exec(
                ssh,
                f"docker exec {q_cont} mkdir -p {shlex.quote(args.install_dir)} && "
                f"docker cp /tmp/vsis_start_in_container.sh {q_cont}:{shlex.quote(args.install_dir + '/start_in_container.sh')} && "
                f"docker exec {q_cont} chmod +x {shlex.quote(args.install_dir + '/start_in_container.sh')} && rm -f /tmp/vsis_start_in_container.sh",
                pw=pw,
            )
        if not args.skip_host_bridge:
            rc_hb, _, _ = _ssh_exec(
                ssh,
                f"python3 -c \"import urllib.request; o=urllib.request.build_opener(urllib.request.ProxyHandler({{}})); r=o.open('http://127.0.0.1:{int(args.bridge_port)}/internal/health', timeout=1.5)\" 2>/dev/null",
            )
            if rc_hb != 0:
                _ssh_exec(
                    ssh,
                    f"test -x {shlex.quote(args.bridge_dir + '/start_host_bridge.sh')} && sudo -S -k -p '' bash {shlex.quote(args.bridge_dir + '/start_host_bridge.sh')} || true",
                    sudo_pw=pw, timeout_s=15.0,
                )
        _ensure_in_container_autostart_remote(ssh, args, pw, restart=not bool(pre["http_healthy"]))
        post = _inspect_autostart_and_running(ssh, args, pw=pw)
        emit(
            f"[OK] 自检修复完成: RestartPolicy={post['restart_policy']}, "
            f"容器自启={'已配置' if post['container_hook_ok'] else '异常'}, "
            f"下位机:{args.port}={'健康' if post['http_healthy'] else '异常'}"
        )
        return 0 if (post["container_hook_ok"] and post["http_healthy"]) else 7

    if clean_legacy and not getattr(args, "ensure_only", False):
        _cleanup_legacy_lower_computer(ssh, args, pw, emit)

    remote_tar = f"/tmp/vsis_lower_deploy_{os.getpid()}.tar.gz"
    _upload_bytes(ssh, remote_tar, tar_bytes)

    bridge_url = "" if args.skip_host_bridge else f"http://127.0.0.1:{args.bridge_port}"
    start_sh = _render_container_start_sh(
        args.install_dir, args.port, bridge_url,
        motion_udp_host=args.motion_udp_host, motion_udp_port=args.motion_udp_port,
        motion_udp_source_ip=args.motion_udp_source_ip, motion_udp_source_port=args.motion_udp_source_port,
    )
    _upload_bytes(ssh, "/tmp/vsis_start_in_container.sh", start_sh.encode("utf-8"))

    _, out_p, _ = _ssh_exec(
        ssh,
        f"if ! pgrep -af '{args.install_dir}/main.py' >/dev/null; then "
        f"ss -lun | grep ':{int(args.motion_udp_source_port)}\\b' || true; fi",
    )
    if out_p.strip():
        emit(f"[ERROR] UDP 源端口 {args.motion_udp_source_port} 已被其它进程占用:\n{out_p}")
        return 3
    q_inst = shlex.quote(args.install_dir)
    in_cont_cmds = (
        f"mkdir -p {q_inst} && tar -xzf /tmp/vsis_lower_deploy.tar.gz -C {q_inst} && "
        f"rm -f /tmp/vsis_lower_deploy.tar.gz && chmod +x {q_inst}/start_in_container.sh {q_inst}/ensure_container_autostart.sh"
    )
    prep_cmd = (
        f"docker exec {q_cont} rm -f /tmp/vsis_lower_deploy.tar.gz && "
        f"docker exec {q_cont} mkdir -p {q_inst} && "
        f"docker cp {shlex.quote(remote_tar)} {q_cont}:/tmp/vsis_lower_deploy.tar.gz && "
        f"docker cp /tmp/vsis_start_in_container.sh {q_cont}:{shlex.quote(args.install_dir + '/start_in_container.sh')} && "
        f"docker exec {q_cont} bash -c {shlex.quote(in_cont_cmds)} && rm -f /tmp/vsis_start_in_container.sh"
    )
    rc, out, err = _docker_ssh_exec(ssh, prep_cmd, pw=pw, timeout_s=30.0)
    if rc != 0:
        _ssh_exec(ssh, f"rm -f {remote_tar}")
        emit(f"[ERROR] 同步代码到容器 {args.container}:{args.install_dir} 失败: {err or out}")
        return 4
    emit(f"[4/6] 已同步 lower_computer 至容器 {args.container}:{args.install_dir}")

    if not args.skip_host_bridge:
        q_bdir = shlex.quote(args.bridge_dir)
        bridge_sh = _render_host_bridge_sh(args.bridge_dir, args.bridge_port)
        _upload_bytes(ssh, "/tmp/vsis_start_host_bridge.sh", bridge_sh.encode("utf-8"))
        host_cmd = (
            f"sudo -S -k -p '' bash -c {shlex.quote(f'mkdir -p {q_bdir} && tar -xzf {shlex.quote(remote_tar)} -C {q_bdir} && cp /tmp/vsis_start_host_bridge.sh {q_bdir}/start_host_bridge.sh && chmod +x {q_bdir}/start_host_bridge.sh && rm -f {shlex.quote(remote_tar)} /tmp/vsis_start_host_bridge.sh')}"
        )
        rc, out, err = _ssh_exec(ssh, host_cmd, sudo_pw=pw, timeout_s=25.0)
        if rc != 0:
            emit(f"[ERROR] 部署宿主机桥接至 {args.bridge_dir} 失败: {err or out}")
            return 5
        emit(f"[5/6] 已同步回环宿主机桥接至 {args.bridge_dir} (127.0.0.1:{args.bridge_port})")
    else:
        _ssh_exec(ssh, f"rm -f {remote_tar}")
        emit("[5/6] 已按 --skip-host-bridge 跳过宿主机桥接部署")

    local_sync_script = Path(__file__).resolve().parent / "robot_auto_deploy.sh"
    auto_script = local_sync_script if local_sync_script.is_file() else (REPO_ROOT / "scripts" / "robot_auto_deploy.sh")
    if auto_script.is_file():
        raw_sync_sh = auto_script.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        _upload_bytes(ssh, "/tmp/vsis_robot_auto_deploy.sh", raw_sync_sh)
        sync_inst_cmd = (
            "mkdir -p /opt/vsis_lower_sync && "
            "install -m 0755 /tmp/vsis_robot_auto_deploy.sh /opt/vsis_lower_sync/robot_auto_deploy.sh && "
            "ln -sf /opt/vsis_lower_sync/robot_auto_deploy.sh /usr/local/bin/vsis-lower-update && "
            "rm -f /tmp/vsis_robot_auto_deploy.sh"
        )
        rc_as, _, _ = _ssh_exec(ssh, f"sudo -S -k -p '' bash -c {shlex.quote(sync_inst_cmd)}", sudo_pw=pw, timeout_s=15.0)
        if rc_as == 0 and args.enable_auto_sync:
            timer_cmd = (
                f"/opt/vsis_lower_sync/robot_auto_deploy.sh --repo {shlex.quote(args.auto_sync_repo)} "
                f"--branch main --port {int(args.port)} --bridge-port {int(args.bridge_port)} "
                f"--install-timer {int(args.auto_sync_interval)}"
            )
            if args.skip_host_bridge:
                timer_cmd += " --skip-host-bridge"
            rc_tm, out_tm, err_tm = _ssh_exec(ssh, f"sudo -S -k -p '' bash -c {shlex.quote(timer_cmd)}", sudo_pw=pw, timeout_s=20.0)
            if rc_tm != 0:
                emit(f"[ERROR] 启用自动拉取定时器失败: {err_tm or out_tm}")
                return 6

    if args.install_autostart:
        bridge_unit, lower_unit = _render_systemd_units(args.container, args.install_dir, args.bridge_dir, args.bridge_port)
        _upload_bytes(ssh, "/tmp/vsis-lower-host-bridge.service", bridge_unit.encode("utf-8"))
        _upload_bytes(ssh, "/tmp/vsis-lower-computer.service", lower_unit.encode("utf-8"))
        sysd_script = (
            "mv /tmp/vsis-lower-host-bridge.service /etc/systemd/system/vsis-lower-host-bridge.service && "
            "mv /tmp/vsis-lower-computer.service /etc/systemd/system/vsis-lower-computer.service && "
            "systemctl daemon-reload && "
            "systemctl enable vsis-lower-host-bridge.service vsis-lower-computer.service && "
            "systemctl restart vsis-lower-host-bridge.service"
        )
        rc, out, err = _ssh_exec(ssh, f"sudo -S -k -p '' bash -c {shlex.quote(sysd_script)}", sudo_pw=pw, timeout_s=45.0)
        if rc != 0:
            emit(f"[ERROR] 安装并启动 systemd 自启服务失败: {err or out}")
            return 6
        emit("[5.5/6] 已注册宿主机 systemd 开机自启（vsis-lower-host-bridge + vsis-lower-computer）")
    elif not args.skip_host_bridge:
        rc_b, out_b, err_b = _ssh_exec(
            ssh, f"sudo -S -k -p '' bash {shlex.quote(args.bridge_dir + '/start_host_bridge.sh')}", sudo_pw=pw, timeout_s=15.0,
        )
        if rc_b != 0:
            emit(f"[ERROR] 启动宿主机桥接失败: {err_b or out_b}")
            return 6

    emit("[5.8/6] 正在配置容器内原生开机自启 (/docker_config/custom_startup.sh) 并拉起下位机...")
    if not _ensure_in_container_autostart_remote(ssh, args, pw, restart=True):
        rc_c, out_c, err_c = _docker_ssh_exec(
            ssh, f"docker exec {q_cont} bash {shlex.quote(args.install_dir + '/start_in_container.sh')}", pw=pw, timeout_s=20.0,
        )
        if rc_c != 0:
            emit(f"[ERROR] 在容器内启动 lower_computer 失败: {err_c or out_c}")
            return 6

    time.sleep(1.2)
    verify_py = (
        "import json, time, urllib.error, urllib.request\n"
        f"base = 'http://127.0.0.1:{int(args.port)}'\n"
        "opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))\n"
        "deadline = time.monotonic() + 10.0\n"
        "while time.monotonic() < deadline:\n"
        "  try:\n"
        "    with opener.open(base + '/api/v1/health', timeout=2.0) as _:\n"
        "      break\n"
        "  except Exception:\n"
        "    time.sleep(0.4)\n"
        "for ep in ('/api/v1/health', '/api/v1/wifi/status?ifname=wlan0', '/api/v1/system/precheck'):\n"
        "  try:\n"
        "    with opener.open(base + ep, timeout=6.0) as r:\n"
        "      print(ep, r.status, r.read().decode()[:200])\n"
        "  except urllib.error.HTTPError as e:\n"
        "    print(ep, e.code, e.read().decode()[:160])\n"
    )
    rc_v, out_v, err_v = _docker_ssh_exec(ssh, f"docker exec {q_cont} python3 -c {shlex.quote(verify_py)}", pw=pw, timeout_s=20.0)
    emit(out_v or err_v)
    if rc_v != 0 or "/api/v1/health 200" not in out_v:
        _, tail_c, _ = _docker_ssh_exec(
            ssh,
            f"docker exec {q_cont} tail -n 40 {shlex.quote(args.install_dir + '/lower_computer.log')} 2>/dev/null || true",
            pw=pw, timeout_s=10.0,
        )
        if tail_c.strip():
            emit(f"[LOG] 容器下位机日志尾部 ({args.install_dir}/lower_computer.log):\n{tail_c.strip()}")
        _, tail_h, _ = _ssh_exec(
            ssh,
            f"sudo -S -k -p '' tail -n 40 {shlex.quote(args.bridge_dir + '/host_bridge.log')} 2>/dev/null || true",
            sudo_pw=pw, timeout_s=10.0,
        )
        if tail_h.strip():
            emit(f"[LOG] 宿主机桥接日志尾部 ({args.bridge_dir}/host_bridge.log):\n{tail_h.strip()}")
        emit("[ERROR] 下位机 HTTP 服务自检未通过，请查看容器内 /opt/vsis_lower_computer/lower_computer.log")
        return 7
    emit("[6/6] 下位机 :8090 与 host_wifi_bridge :8091 验证健康 (200 OK)")
    return 0


def deploy_to_robot(args: argparse.Namespace) -> int:
    pw = args.password or os.environ.get("ROBOT_SSH_PASSWORD", "")
    if not pw:
        print("[ERROR] 缺少 SSH 密码（请通过 -Password 参数或 ROBOT_SSH_PASSWORD 环境变量传入）", file=sys.stderr)
        return 2

    target_host = detect_robot_host(ssh_port=args.ssh_port) if args.host.lower() == "auto" else args.host
    print(f"[1/6] 连接机器人 {args.user}@{target_host}:{args.ssh_port} ...")

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    last_ssh_err: Optional[Exception] = None
    for attempt in range(1, 4):
        try:
            ssh.connect(
                target_host, port=args.ssh_port, username=args.user, password=pw,
                timeout=12.0, banner_timeout=25.0, auth_timeout=15.0, allow_agent=False, look_for_keys=False,
            )
            last_ssh_err = None
            break
        except (paramiko.SSHException, OSError, EOFError) as ex:
            last_ssh_err = ex
            if attempt < 3:
                print(f"[RETRY] SSH 连接/Banner 失败 (第 {attempt}/3 次): {ex}")
                time.sleep(2.0)
    if last_ssh_err is not None:
        raise last_ssh_err
    try:
        return deploy_over_ssh_client(ssh, pw, args=args, log_fn=print)
    finally:
        ssh.close()


def main(argv: Optional[List[str]] = None) -> int:
    _ensure_utf8_console()
    parser = argparse.ArgumentParser(description="Deploy lower_computer into existing vsis_g1 Docker container")
    parser.add_argument("--host", default="auto", help="Robot SSH IP or 'auto'")
    parser.add_argument("--ssh-port", type=int, default=22)
    parser.add_argument("--user", default="unitree")
    parser.add_argument("--password", default="")
    parser.add_argument("--container", default="vsis_g1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--bridge-port", type=int, default=8091)
    parser.add_argument("--install-dir", default="/opt/vsis_lower_computer")
    parser.add_argument("--bridge-dir", default="/opt/vsis_lower_host_bridge")
    parser.add_argument("--motion-udp-host", default="127.0.0.1")
    parser.add_argument("--motion-udp-port", type=int, default=8899)
    parser.add_argument("--motion-udp-source-ip", default="127.0.0.1")
    parser.add_argument("--motion-udp-source-port", type=int, default=8900)
    parser.add_argument("--skip-host-bridge", action="store_true")
    parser.add_argument("--install-autostart", action="store_true")
    parser.add_argument("--ensure-only", action="store_true", help="Only inspect autostart & running status, configure autostart and start if stopped")
    parser.add_argument("--enable-auto-sync", action="store_true", help="Install Plan B systemd timer pulling lower_computer/ automatically")
    parser.add_argument("--auto-sync-interval", type=int, default=120, help="Seconds between Plan B auto-pull checks (default: 120)")
    parser.add_argument("--auto-sync-repo", default="https://github.com/nameZhj/RobotDeploymentAssistant.git", help="Git URL for Plan B auto-pull")
    return deploy_to_robot(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
