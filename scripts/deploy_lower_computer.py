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
from typing import Dict, List, Optional, Tuple

import paramiko

REPO_ROOT = Path(__file__).resolve().parents[1]
LOWER_DIR = REPO_ROOT / "lower_computer"
TEXT_SUFFIXES = {".py", ".sh", ".txt", ".md", ".yaml", ".yml", ".json", ".service"}
EXCLUDE_PARTS = {"__pycache__", ".pytest_cache", ".agent_workspace", "runtime_cache", "tests"}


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
        f'INSTALL_DIR="{install_dir}"\n'
        "if [ -f /opt/ros/noetic/setup.bash ]; then\n"
        "  # shellcheck disable=SC1091\n"
        "  source /opt/ros/noetic/setup.bash\n"
        "fi\n"
        'pkill -f "python3.*${INSTALL_DIR}/main\\.py" >/dev/null 2>&1 || true\n'
        'pkill -f "vsis_http_slam_tap" >/dev/null 2>&1 || true\n'
        "sleep 0.8\n"
        'cd "${INSTALL_DIR}"\n'
        'nohup setsid python3 "${INSTALL_DIR}/main.py" \\\n'
        f"  --host 0.0.0.0 --port {int(port)} \\\n"
        f"{bridge_flag}"
        f"  --motion-udp-host {shlex.quote(motion_udp_host)} \\\n"
        f"  --motion-udp-port {int(motion_udp_port)} \\\n"
        f"  --motion-udp-source-ip {shlex.quote(motion_udp_source_ip)} \\\n"
        f"  --motion-udp-source-port {int(motion_udp_source_port)} \\\n"
        '  --lora-serial-port auto \\\n'
        '  > "${INSTALL_DIR}/lower_computer.log" 2>&1 < /dev/null &\n'
        "sleep 0.8\n"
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
        '> "${BRIDGE_DIR}/host_bridge.log" 2>&1 < /dev/null &\n'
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
        f"exec docker exec {container} bash {install_dir}/start_in_container.sh'\n"
        f"ExecStop=/bin/bash -c '/usr/bin/docker exec {container} pkill -f \"python3.*{install_dir}/main.py\" >/dev/null 2>&1 || true'\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )
    return bridge_unit, lower_unit


def deploy_to_robot(args: argparse.Namespace) -> int:
    pw = args.password or os.environ.get("ROBOT_SSH_PASSWORD", "")
    if not pw:
        print("[ERROR] 缺少 SSH 密码（请通过 -Password 参数或 ROBOT_SSH_PASSWORD 环境变量传入）", file=sys.stderr)
        return 2

    target_host = detect_robot_host(ssh_port=args.ssh_port) if args.host.lower() == "auto" else args.host
    print(f"[1/6] 连接机器人 {args.user}@{target_host}:{args.ssh_port} ...")
    tar_bytes, file_count = build_lower_tar_bytes()
    print(f"[2/6] 已打包 lower_computer 运行时 ({file_count} 个文件, {len(tar_bytes) // 1024} KB, LF 换行已对齐)")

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
        q_cont = shlex.quote(args.container)
        rc, out, err = _ssh_exec(ssh, f"docker inspect -f '{{{{.State.Running}}}}' {q_cont}")
        if rc != 0 or out.strip().lower() != "true":
            print(f"[ERROR] 目标容器 {args.container} 未运行 (status={out or err})，遵守零新建/不干扰原则中止部署。", file=sys.stderr)
            return 3
        print(f"[3/6] 已确认目标容器 {args.container} 正在运行（保持现有容器不重建、不重启、不修改 /home/ubuntu/vsis_mimic_deploy 与 /opt/vsis_nav）")

        remote_tar = f"/tmp/vsis_lower_deploy_{os.getpid()}.tar.gz"
        _upload_bytes(ssh, remote_tar, tar_bytes)

        bridge_url = "" if args.skip_host_bridge else f"http://127.0.0.1:{args.bridge_port}"
        start_sh = _render_container_start_sh(
            args.install_dir,
            args.port,
            bridge_url,
            motion_udp_host=args.motion_udp_host,
            motion_udp_port=args.motion_udp_port,
            motion_udp_source_ip=args.motion_udp_source_ip,
            motion_udp_source_port=args.motion_udp_source_port,
        )
        _upload_bytes(ssh, "/tmp/vsis_start_in_container.sh", start_sh.encode("utf-8"))

        # Check port conflicts before deploying (ignoring our own previous processes)
        rc_p, out_p, _ = _ssh_exec(
            ssh,
            f"if ! pgrep -af '{args.install_dir}/main.py' >/dev/null; then "
            f"ss -lun | grep ':{int(args.motion_udp_source_port)}\\b' || true; fi",
        )
        if out_p.strip():
            print(f"[ERROR] UDP 源端口 {args.motion_udp_source_port} 已被其它进程占用:\n{out_p}", file=sys.stderr)
            return 3
        # Upload into existing container /opt/vsis_lower_computer
        q_inst = shlex.quote(args.install_dir)
        in_cont_cmds = (
            f"mkdir -p {q_inst} && "
            f"tar -xzf /tmp/vsis_lower_deploy.tar.gz -C {q_inst} && "
            f"rm -f /tmp/vsis_lower_deploy.tar.gz && "
            f"chmod +x {q_inst}/start_in_container.sh"
        )
        prep_cmd = (
            f"docker exec {q_cont} rm -f /tmp/vsis_lower_deploy.tar.gz && "
            f"docker exec {q_cont} mkdir -p {q_inst} && "
            f"docker cp {remote_tar} {args.container}:/tmp/vsis_lower_deploy.tar.gz && "
            f"docker cp /tmp/vsis_start_in_container.sh {args.container}:{args.install_dir}/start_in_container.sh && "
            f"docker exec {q_cont} bash -c {shlex.quote(in_cont_cmds)} && "
            f"rm -f /tmp/vsis_start_in_container.sh"
        )
        rc, out, err = _ssh_exec(ssh, prep_cmd, timeout_s=30.0)
        if rc != 0:
            _ssh_exec(ssh, f"rm -f {remote_tar}")
            print(f"[ERROR] 同步代码到容器 {args.container}:{args.install_dir} 失败: {err or out}", file=sys.stderr)
            return 4
        print(f"[4/6] 已同步 lower_computer 至容器 {args.container}:{args.install_dir}")

        if not args.skip_host_bridge:
            q_bdir = shlex.quote(args.bridge_dir)
            bridge_sh = _render_host_bridge_sh(args.bridge_dir, args.bridge_port)
            _upload_bytes(ssh, "/tmp/vsis_start_host_bridge.sh", bridge_sh.encode("utf-8"))
            host_cmd = (
                f"sudo -S -k -p '' bash -c {shlex.quote(f'mkdir -p {q_bdir} && tar -xzf {shlex.quote(remote_tar)} -C {q_bdir} && cp /tmp/vsis_start_host_bridge.sh {q_bdir}/start_host_bridge.sh && chmod +x {q_bdir}/start_host_bridge.sh && rm -f {shlex.quote(remote_tar)} /tmp/vsis_start_host_bridge.sh')}"
            )
            rc, out, err = _ssh_exec(ssh, host_cmd, sudo_pw=pw, timeout_s=25.0)
            if rc != 0:
                print(f"[ERROR] 部署宿主机桥接至 {args.bridge_dir} 失败: {err or out}", file=sys.stderr)
                return 5
            print(f"[5/6] 已同步回环宿主机桥接至 {args.bridge_dir} (127.0.0.1:{args.bridge_port})")
        else:
            _ssh_exec(ssh, f"rm -f {remote_tar}")
            print("[5/6] 已按 --skip-host-bridge 跳过宿主机桥接部署")

        auto_script = REPO_ROOT / "scripts" / "robot_auto_deploy.sh"
        if auto_script.is_file():
            raw_sync_sh = auto_script.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            _upload_bytes(ssh, "/tmp/vsis_robot_auto_deploy.sh", raw_sync_sh)
            sync_inst_cmd = (
                "mkdir -p /opt/vsis_lower_sync && "
                "install -m 0755 /tmp/vsis_robot_auto_deploy.sh /opt/vsis_lower_sync/robot_auto_deploy.sh && "
                "ln -sf /opt/vsis_lower_sync/robot_auto_deploy.sh /usr/local/bin/vsis-lower-update && "
                "rm -f /tmp/vsis_robot_auto_deploy.sh"
            )
            rc_as, out_as, err_as = _ssh_exec(ssh, f"sudo -S -k -p '' bash -c {shlex.quote(sync_inst_cmd)}", sudo_pw=pw, timeout_s=15.0)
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
                    print(f"[ERROR] 启用方案 B 自动拉取定时器失败: {err_tm or out_tm}", file=sys.stderr)
                    return 6
                print(f"[5.2/6] 已启用方案 B 定时自动拉取部署 (每 {args.auto_sync_interval}s 检查 {args.auto_sync_repo})；手动命令: sudo vsis-lower-update")

        if args.install_autostart:
            bridge_unit, lower_unit = _render_systemd_units(args.container, args.install_dir, args.bridge_dir, args.bridge_port)
            _upload_bytes(ssh, "/tmp/vsis-lower-host-bridge.service", bridge_unit.encode("utf-8"))
            _upload_bytes(ssh, "/tmp/vsis-lower-computer.service", lower_unit.encode("utf-8"))
            sysd_script = (
                "mv /tmp/vsis-lower-host-bridge.service /etc/systemd/system/vsis-lower-host-bridge.service && "
                "mv /tmp/vsis-lower-computer.service /etc/systemd/system/vsis-lower-computer.service && "
                "systemctl daemon-reload && "
                "systemctl enable vsis-lower-host-bridge.service vsis-lower-computer.service && "
                "systemctl restart vsis-lower-host-bridge.service && "
                "systemctl restart vsis-lower-computer.service"
            )
            rc, out, err = _ssh_exec(ssh, f"sudo -S -k -p '' bash -c {shlex.quote(sysd_script)}", sudo_pw=pw, timeout_s=45.0)
            if rc != 0:
                print(f"[ERROR] 安装并启动 systemd 自启服务失败: {err or out}", file=sys.stderr)
                return 6
            print("[5.5/6] 已注册并启用 systemd 开机自启（vsis-lower-host-bridge + vsis-lower-computer）")
        else:
            if not args.skip_host_bridge:
                rc_b, out_b, err_b = _ssh_exec(
                    ssh, f"sudo -S -k -p '' bash {shlex.quote(args.bridge_dir + '/start_host_bridge.sh')}", sudo_pw=pw, timeout_s=15.0,
                )
                if rc_b != 0:
                    print(f"[ERROR] 启动宿主机桥接失败: {err_b or out_b}", file=sys.stderr)
                    return 6
            rc_c, out_c, err_c = _ssh_exec(
                ssh, f"docker exec {q_cont} bash {shlex.quote(args.install_dir + '/start_in_container.sh')}", timeout_s=20.0,
            )
            if rc_c != 0:
                print(f"[ERROR] 在容器内启动 lower_computer 失败: {err_c or out_c}", file=sys.stderr)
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
            "for ep in ('/api/v1/health', '/api/v1/wifi/status?ifname=wlan0', '/api/v1/wifi/status?ifname=eth0', '/api/v1/navigation/discovery', '/api/v1/slam/maps', '/api/v1/slam/live_state', '/api/v1/control/probe', '/api/v1/system/precheck', '/api/v1/system/docker'):\n"
            "  try:\n"
            "    with opener.open(base + ep, timeout=6.0) as r:\n"
            "      print(ep, r.status, r.read().decode()[:260])\n"
            "  except urllib.error.HTTPError as e:\n"
            "    print(ep, e.code, e.read().decode()[:200])\n"
        )
        rc_v, out_v, err_v = _ssh_exec(ssh, f"docker exec {q_cont} python3 -c {shlex.quote(verify_py)}", timeout_s=20.0)
        rc_ps, out_ps, _ = _ssh_exec(ssh, f"docker exec {q_cont} bash -c \"ps -ef | grep -E 'g1_ctrl_vsis|lora_recv_group|rosmaster|nav_gait_bridge|main.py' | grep -v grep\"")
        print("[6/6] 部署完成，实机联调自检输出：")
        print(out_v or err_v)
        print("=== 容器内并行进程状态 ===")
        print(out_ps)
        if rc_v != 0 or "/api/v1/health 200" not in out_v:
            print("[ERROR] 下位机 HTTP 服务自检未通过，请查看容器内 /opt/vsis_lower_computer/lower_computer.log", file=sys.stderr)
            return 7
        return 0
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
    parser.add_argument("--enable-auto-sync", action="store_true", help="Install Plan B systemd timer pulling lower_computer/ automatically")
    parser.add_argument("--auto-sync-interval", type=int, default=120, help="Seconds between Plan B auto-pull checks (default: 120)")
    parser.add_argument("--auto-sync-repo", default="https://github.com/nameZhj/RobotDeploymentAssistant.git", help="Git URL for Plan B auto-pull")
    return deploy_to_robot(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
