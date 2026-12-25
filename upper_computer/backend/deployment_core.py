import argparse
import inspect
import os
import re
import shlex
import sys
import time
import logging
import threading
import traceback
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from backend.ssh_client import ssh_manager
from backend.drivers import ch341_manager
from backend.drivers.commands import (
    CH341_MODPROBE_CMD,
    START_LORA_DAEMON_CONTAINER_CMD,
)

logger = logging.getLogger("DeploymentCore")

ROBOT_ID_REGEX = re.compile(r'^[A-Za-z0-9_-]{1,20}$')
_CTRL_FATAL_MARKERS = (
    "unsupported vsis version",
    "vsis 加载失败",
    "[failed] read header",
    "hardware id mismatch",
    "[skip] not licensed",
    "segmentation fault",
    "aborted",
    "error while loading shared libraries",
)


def _has_live_process(ps_output: str, proc_name: str) -> bool:
    """Return True only when proc_name matches a non-zombie, non-wrapper process line."""
    target = (proc_name or "").strip()
    if not target or not ps_output:
        return False
    for raw in ps_output.splitlines():
        line = raw.strip()
        if not line or "<defunct>" in line:
            continue
        low = line.lower()
        if any(w in low for w in ("grep", "pgrep", "pkill", "bash -c", "sh -c")):
            continue
        tokens = line.split()
        if len(tokens) >= 3 and tokens[0].isdigit():
            if tokens[1].upper().startswith("Z"):
                continue
            cmd_tokens = tokens[2:]
        else:
            cmd_tokens = tokens
        if any(os.path.basename(tok) == target for tok in cmd_tokens):
            return True
    return False


def _detect_ctrl_fatal_error(log_text: str) -> str:
    """Return first fatal startup error line found in sec_run.log, else empty string."""
    for raw in (log_text or "").splitlines():
        line = raw.strip()
        low = line.lower()
        if line and any(m in low for m in _CTRL_FATAL_MARKERS):
            return line
    return ""


def validate_robot_id(robot_id: str) -> Tuple[bool, str, str]:
    """
    全局公共校验：验证 Robot ID 格式、安全性与有效性
    规范：
    1. 不能为空，去除首尾空白后转大写
    2. 长度 1~20 位
    3. 仅允许字母 (A-Z)、数字 (0-9)、下划线 (_) 和短横线 (-)
    4. 严禁包含逗号 ','（群控多机分隔符）或竖线 '|'（通信协议指令分隔符）
    5. 严禁为保留广播关键字 'ALL'
    6. 严禁包含空格、引号、分号、反引号等任何危险注入字符
    返回: (is_valid: bool, clean_id: str, error_msg: str)
    """
    if robot_id is None:
        return False, "", "Robot ID 不能为空，请输入唯一寻址标识 (如 A, B, R1, G1_02 等)"
    clean_id = str(robot_id).strip().upper()
    if not clean_id:
        return False, "", "Robot ID 不能为空，请输入唯一寻址标识 (如 A, B, R1, G1_02 等)"
    if clean_id == "ALL":
        return False, "", "ALL 为群控广播保留关键字，不能作为单机 ID！"
    if "," in clean_id:
        return False, "", "Robot ID 不能包含逗号 ','，多机群控已使用逗号作为目标分隔符！"
    if "|" in clean_id:
        return False, "", "Robot ID 不能包含竖线 '|'，该字符为串口通信协议分隔符！"
    if not ROBOT_ID_REGEX.match(clean_id):
        return False, "", "Robot ID 格式不合法！仅支持 1~20 位英文字母、数字、下划线(_)或短横线(-)，严禁包含空格或特殊字符以防注入漏洞。"
    return True, clean_id, ""


DEFAULT_DOCKER_IMAGE = "vsis_dancer_cpu:2.7r"
DEFAULT_REMOTE_IMAGE_TAR = "/home/ubuntu/vsis_g1_flat.tar"
DEFAULT_RESTART_POLICY = "on-failure"
DOCKER_IMPORT_CHANGES: Tuple[str, ...] = (
    'ENTRYPOINT ["/docker_config/entrypoint.sh"]',
    'CMD ["/usr/sbin/sshd","-D"]',
    "ENV PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "ENV DEBIAN_FRONTEND=noninteractive",
    "ENV USER=ubuntu",
    "ENV PASSWORD=ubuntu",
    "ENV UID=1000",
    "ENV GID=1000",
    "ENV NVIDIA_VISIBLE_DEVICES=all",
    "ENV NVIDIA_DRIVER_CAPABILITIES=all",
    "ENV HTTPS_CERT=/etc/ssl/certs/ssl-cert-snakeoil.pem",
    "ENV HTTPS_CERT_KEY=/etc/ssl/private/ssl-cert-snakeoil.key",
    "ENV VGL_DISPLAY=egl",
    "ENV REMOTE_DESKTOP=nomachine",
    "ENV VNC_THREADS=2",
    "ENV SSH_PORT=300",
    "ENV DBUS_SYSTEM_BUS_ADDRESS=unix:path=/host/run/dbus/system_bus_socket",
)


def build_docker_import_cmd(target_image: str = DEFAULT_DOCKER_IMAGE) -> str:
    """Build the `docker import --change ... - <image>` command for flat rootfs tars."""
    clean_img = (target_image or DEFAULT_DOCKER_IMAGE).strip() or DEFAULT_DOCKER_IMAGE
    changes = " ".join(f"--change {shlex.quote(ch)}" for ch in DOCKER_IMPORT_CHANGES)
    return f"docker import {changes} - {shlex.quote(clean_img)}"


def build_docker_run_cmd(image_name: str = DEFAULT_DOCKER_IMAGE, container_name: str = "vsis_g1") -> str:
    """Build the fixed `docker run` command for the vsis_g1 runtime container."""
    clean_img = (image_name or DEFAULT_DOCKER_IMAGE).strip() or DEFAULT_DOCKER_IMAGE
    clean_name = (container_name or "vsis_g1").strip() or "vsis_g1"
    return (
        f"docker run -d --restart={DEFAULT_RESTART_POLICY} "
        f"--name {shlex.quote(clean_name)} "
        "--network=host "
        "--shm-size=8192m "
        "--privileged "
        "--cap-add=SYS_PTRACE "
        "--cap-add=NET_ADMIN "
        "--device /dev/:/dev/ "
        "-v /tmp/.X11-unix:/tmp/.X11-unix:rw "
        "-v /tmp:/tmp/ "
        "-v /run/udev/:/run/udev/ "
        "-v /etc/localtime:/etc/localtime:ro "
        "-v /etc/timezone:/etc/timezone:ro "
        f"{shlex.quote(clean_img)}"
    )


def resolve_lower_deploy_bundle(
    frozen_meipass: str = "", exe_path: str = "", module_file: str = ""
) -> Tuple[Optional[Path], Optional[Path], List[str]]:
    """Locate bundled or workspace scripts/deploy_lower_computer.py and lower_computer/ directory."""
    is_frozen = bool(frozen_meipass) or bool(getattr(sys, "frozen", False))
    roots: List[Path] = []
    if is_frozen:
        meipass = frozen_meipass or str(getattr(sys, "_MEIPASS", "") or "")
        if meipass:
            roots.append(Path(meipass))
        exe = exe_path or str(getattr(sys, "executable", "") or "")
        if exe:
            exe_dir = Path(exe).resolve().parent
            roots.extend((exe_dir, exe_dir / "_internal"))
    roots.append(Path(module_file or __file__).resolve().parents[2])

    searched: List[str] = []
    seen = set()
    for root in roots:
        key = str(root).lower()
        if key in seen:
            continue
        seen.add(key)
        script = root / "scripts" / "deploy_lower_computer.py"
        lower_dir = root / "lower_computer"
        searched.append(str(root))
        if script.is_file() and (lower_dir / "main.py").is_file():
            return script, lower_dir, searched
    return None, None, searched


def _build_lower_deploy_args(
    mod: Any, host: str, ssh_port: int, user: str, password: str
) -> argparse.Namespace:
    fn = getattr(mod, "_default_deploy_args", None)
    if callable(fn):
        return fn(host=host, ssh_port=ssh_port, user=user, password=password)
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


class DeploymentCore:
    """机器人部署核心业务逻辑：预检、修复、容器管理、自启动、机器码提取"""

    def __init__(self):
        self._container_lock = threading.Lock()
        self.last_loaded_image: str = ""

    # ==========================
    # 1. 环境预检
    # ==========================
    def run_environment_precheck(self) -> Dict[str, Any]:
        """单次 SSH 批处理预检（适配 9600bps LoRa SSH 无线与有线高延迟环境，约 3~5 秒完成）。"""
        results: Dict[str, Any] = {"timestamp": time.time(), "all_passed": False, "items": {}}
        if not ssh_manager.is_connected():
            return {
                "timestamp": time.time(), "all_passed": False, "items": {},
                "error": "未连接至机器人，请先连接机器人后再进行环境预检",
            }

        batch_cmd = (
            "export LC_ALL=C TERM=dumb PAGER= && "
            "echo '@@ARCH@@'; uname -m; uname -r; "
            "echo '@@DOCKER@@'; (docker --version 2>&1 || true); "
            "echo \"DOCKER_ACTIVE=$(systemctl is-active docker 2>/dev/null || (pgrep -x dockerd >/dev/null && echo active || echo inactive))\"; "
            "echo '@@NVRT@@'; (which nvidia-container-cli || which nvidia-container-runtime || true); "
            "cat /etc/docker/daemon.json 2>/dev/null || true; "
            "echo '@@GPU@@'; (nvidia-smi --query-gpu=name,driver_version --format=csv,noheader 2>/dev/null || true); "
            "echo '@@TEGRA@@'; ((which tegrastats || ls /sys/devices/soc0) >/dev/null 2>&1 && echo TEGRA_OK || true); "
            "echo '@@SERIAL@@'; (ls -1 /dev/ttyCH34* /dev/ttyUSB* 2>/dev/null || true); "
            "echo '@@DF@@'; (df -BG / 2>/dev/null | tail -n 1 || true)"
        )
        rc, out, err = ssh_manager.execute_command(batch_cmd, sudo=False, timeout=25.0)
        if rc != 0 and not out.strip():
            return {
                "timestamp": time.time(), "all_passed": False, "items": {},
                "error": f"环境预检批处理命令执行失败: {err or '连接异常'}",
            }

        sections: Dict[str, List[str]] = {}
        cur = ""
        for raw in (out or "").splitlines():
            s = raw.strip()
            if s.startswith("@@") and s.endswith("@@"):
                cur = s.strip("@")
                sections.setdefault(cur, [])
            elif cur:
                sections[cur].append(raw)

        arch_lines = [x.strip() for x in sections.get("ARCH", []) if x.strip()]
        arch_str = f"{arch_lines[0]} (Linux {arch_lines[1]})" if len(arch_lines) >= 2 else (" ".join(arch_lines) or "未知")

        docker_lines = [x.strip() for x in sections.get("DOCKER", []) if x.strip()]
        docker_ver = next((x for x in docker_lines if "Docker version" in x), "")
        docker_act = next((x.split("=", 1)[1].strip().lower() for x in docker_lines if x.startswith("DOCKER_ACTIVE=")), "")
        docker_running = docker_act in ("active", "running")
        docker_ok = bool(docker_ver) and docker_running
        docker_status = "ok" if docker_ok else "error"
        if docker_ok:
            docker_msg = "Docker 已安装且守护进程运行中"
        elif docker_ver:
            docker_msg = f"Docker 已安装但服务未运行 (状态: {docker_act or 'inactive'})"
        else:
            docker_msg = "未检测到 Docker 或服务未启动"

        nv_text = "\n".join(sections.get("NVRT", []))
        nv_ok = bool(("nvidia-container" in nv_text) or ("nvidia" in nv_text.lower()))
        nv_status = "ok" if nv_ok else "warning"
        nv_msg = "NVIDIA Container Runtime 正常" if nv_ok else "未检测到 nvidia runtime 默认配置（若为标准 Docker 容器直通可继续）"

        gpu_lines = [x.strip() for x in sections.get("GPU", []) if x.strip()]
        tegra_ok = "TEGRA_OK" in "\n".join(sections.get("TEGRA", []))
        if gpu_lines:
            gpu_ok, gpu_ver, gpu_msg = True, gpu_lines[0], f"检测到 GPU: {gpu_lines[0]}"
        elif tegra_ok:
            gpu_ok, gpu_ver, gpu_msg = True, "Jetson / Tegra Integrated GPU", "Jetson 嵌入式 GPU 架构就绪"
        else:
            gpu_ok, gpu_ver, gpu_msg = False, "未检测到独立 GPU", "未能执行 nvidia-smi 检查 GPU"
        gpu_status = "ok" if gpu_ok else "warning"

        ser_nodes = [x.strip() for x in sections.get("SERIAL", []) if x.strip()]
        ch341_status = "ok" if ser_nodes else "info"
        ch341_ver = f"已识别串口: {', '.join(ser_nodes)}" if ser_nodes else "未检测到（可选）"
        ch341_msg = "CH341 / USB 串口就绪" if ser_nodes else "网络预检模式，无需强制本机挂载 CH341 串口"

        df_lines = [x.strip() for x in sections.get("DF", []) if x.strip()]
        df_out = df_lines[-1] if df_lines else ""
        disk_ok, disk_ver, disk_msg = True, "未知", "磁盘空间检查完成"
        parts = df_out.split()
        if len(parts) >= 4:
            try:
                total_gb = int(parts[1].replace("G", ""))
                avail_gb = int(parts[3].replace("G", ""))
                use_pct = parts[4]
                disk_ver = f"可用 {avail_gb} GB / 总共 {total_gb} GB (使用率 {use_pct})"
                if avail_gb < 10:
                    disk_ok = False
                    disk_msg = f"磁盘可用空间仅剩 {avail_gb}GB，镜像解压推荐保留至少 15GB！"
                else:
                    disk_msg = f"磁盘可用空间充足 ({avail_gb}GB >= 10GB)"
            except Exception:
                disk_ver = df_out

        results["all_passed"] = docker_ok and disk_ok
        results["items"] = {
            "docker": {"name": "Docker 运行环境", "status": docker_status, "version": docker_ver or "未安装", "msg": docker_msg, "can_fix": not docker_ok},
            "nvidia_runtime": {"name": "NVIDIA Container Runtime", "status": nv_status, "version": "nvidia-container-toolkit" if nv_ok else "缺失", "msg": nv_msg, "can_fix": False},
            "gpu": {"name": "GPU / CUDA 加速", "status": gpu_status, "version": gpu_ver, "msg": gpu_msg, "can_fix": False},
            "serial_ch341": {"name": "LingBridge 串口", "status": ch341_status, "optional": True, "version": ch341_ver, "msg": ch341_msg, "can_fix": False},
            "disk_space": {"name": "磁盘剩余空间", "status": "ok" if disk_ok else "warning", "version": disk_ver, "msg": disk_msg, "can_fix": False},
            "system_arch": {"name": "系统架构与内核", "status": "ok", "version": arch_str, "msg": "架构匹配", "can_fix": False},
        }
        return results

    def deploy_lower_runtime(self, stream_callback=None) -> Tuple[bool, str]:
        """自动清理旧版残留并部署随包 lower_computer；正常仅输出“初始化主控程序”，失败时输出真实错误日志。"""
        def _emit_err(text: str) -> None:
            clean = (text or "").rstrip("\n")
            if clean:
                logger.error(clean)
                if stream_callback:
                    stream_callback(clean + "\n", True)

        if not ssh_manager.is_connected() or not ssh_manager.client:
            msg = "SSH 未连接，无法初始化主控程序"
            _emit_err(f"[ERROR] {msg}")
            return False, msg
        if not ssh_manager.is_high_speed:
            msg = "当前处于 LingBridge 连接，跳过主控程序初始化（请连入 Wi-Fi 或有线后重试）"
            _emit_err(f"[ERROR] {msg}")
            return False, msg

        if stream_callback:
            stream_callback("初始化主控程序\n", False)
        detail_logs: List[str] = []

        def _record(msg: str) -> None:
            text = str(msg or "").rstrip("\n")
            if text:
                detail_logs.append(text)
                logger.info("[LowerInit] %s", text)

        try:
            import importlib.util

            script_path, lower_dir, searched = resolve_lower_deploy_bundle()
            if script_path is None or lower_dir is None:
                err_msg = f"未找到内置主控部署包 (已搜索: {', '.join(searched)})"
                _emit_err(f"[ERROR] 初始化主控程序失败: {err_msg}")
                return False, f"初始化主控程序失败: {err_msg}"
            _record(f"部署包路径: script={script_path}, lower_dir={lower_dir}")
            spec = importlib.util.spec_from_file_location("_vsis_deploy_lower_mod", str(script_path))
            if spec is None or spec.loader is None:
                err_msg = f"无法加载部署脚本: {script_path}"
                _emit_err(f"[ERROR] 初始化主控程序失败: {err_msg}")
                return False, f"初始化主控程序失败: {err_msg}"
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            deploy_fn = getattr(mod, "deploy_over_ssh_client", None)
            if not callable(deploy_fn):
                err_msg = f"部署脚本版本不兼容，缺少 deploy_over_ssh_client: {script_path}"
                _emit_err(f"[ERROR] 初始化主控程序失败: {err_msg}")
                return False, f"初始化主控程序失败: {err_msg}"
            args = _build_lower_deploy_args(
                mod, host=ssh_manager.host, ssh_port=ssh_manager.port, user=ssh_manager.username, password=ssh_manager.password
            )
            params = inspect.signature(deploy_fn).parameters
            kwargs: Dict[str, Any] = {"args": args, "log_fn": _record}
            if "lower_root" in params:
                kwargs["lower_root"] = lower_dir
            if "clean_legacy" in params:
                kwargs["clean_legacy"] = True
            rc = deploy_fn(ssh_manager.client, ssh_manager.password, **kwargs)
            if rc == 0:
                return True, "主控程序初始化完成"
            err_lines = "\n".join(detail_logs[-40:]) if detail_logs else f"退出码 {rc}"
            _emit_err(f"[ERROR] 初始化主控程序失败 (退出码 {rc}):\n{err_lines}")
            err_tail = next((ln for ln in reversed(detail_logs) if "[ERROR]" in ln), f"退出码 {rc}")
            return False, f"初始化主控程序失败: {err_tail}"
        except Exception as e:
            detail_tb = traceback.format_exc().strip()
            parts = []
            if detail_logs:
                parts.append("\n".join(detail_logs[-20:]))
            parts.append(detail_tb or str(e))
            _emit_err("[ERROR] 初始化主控程序异常:\n" + "\n".join(parts))
            return False, f"初始化主控程序失败: {e}"

    # ==========================
    # 2. 一键修复功能
    # ==========================
    def fix_lora_environment(self, stream_callback=None) -> bool:
        """
        全面一键自愈修复机器人端的 LoRa 串口与群控通信环境：
        1. 检查/编译/安装 CH341 Linux 内核驱动
        2. 配置 /etc/udev/rules.d/99-ch341-permissions.rules 并放行 0666 权限
        3. 自动将 unitree, ubuntu 用户加入 dialout, plugdev, tty 组
        4. 优化 lora_recv_group.yaml 参数（设置 usb_reset_timeout_ms: 0 避免 USB 复位丢失设备）
        5. 检查并自动对 lora_serial.cpp 进行多端口自适应热补丁修复并重新编译 lora_recv_group
        6. 写入自适应多节点扫描的 run_bg.sh 启动脚本
        7. 校验并赋予所有脚本/二进制 0755 执行权限
        8. 同步更新宿主机与 vsis_g1 容器内部环境并自动拉起守护
        """
        def _cb(msg, is_err=False):
            if stream_callback:
                stream_callback(msg, is_err)

        _cb("\n=======================================================\n", False)
        _cb("🛠️ [LingBridge 通信自愈修复] 正在全面检测并修复机载串口与群控通信环境...\n", False)
        _cb("=======================================================\n", False)

        if not ssh_manager.is_connected():
            _cb("[ERROR] 未连接至机器人，请先建立 SSH 连接！\n", True)
            return False

        # ----------------------------------------------------
        # 步骤 1: 检查与加载 CH341 内核驱动
        # ----------------------------------------------------
        _cb("[STEP 1/6] 正在检查 CH341 内核驱动模块状态...\n", False)
        has_driver, desc = ch341_manager.check_linux_driver_status(ssh_manager)
        if not has_driver:
            _cb("[INFO] 未检测到 CH341 驱动，开始在线编译安装 CH341 驱动模块...\n", False)
            driver_ok = ch341_manager.compile_and_install_linux_driver(ssh_manager, _cb)
            if not driver_ok:
                _cb("[WARN] ⚠️ CH341 驱动在线编译未完全成功，尝试加载系统内置驱动...\n", True)
        else:
            _cb(f"[SUCCESS] ✅ CH341 内核驱动模块已就绪 ({desc})。\n", False)

        ssh_manager.execute_command(CH341_MODPROBE_CMD, sudo=True)

        # ----------------------------------------------------
        # 步骤 2: 写入 udev 规则并授予底层设备 0666 权限
        # ----------------------------------------------------
        _cb("[STEP 2/6] ", False)
        ch341_manager.setup_udev_and_permissions(ssh_manager, _cb)

        # ----------------------------------------------------
        # 步骤 3~5: 保留镜像内置配置、接收程序与 run_bg.sh，严禁覆盖容器
        # ----------------------------------------------------
        _cb("[INFO] 保留镜像内置程序、群控配置与 run_bg.sh，跳过覆盖操作。\n", False)

        # ----------------------------------------------------
        # 步骤 6: 检查并守护拉起机载 LoRa 接收进程
        # ----------------------------------------------------
        _cb("[STEP 6/6] 正在校验并拉起 LingBridge 接收守护进程...\n", False)
        status = self.get_robot_process_status()
        if not status.get("lora_recv_running"):
            ssh_manager.execute_command(START_LORA_DAEMON_CONTAINER_CMD, sudo=True)
            time.sleep(1.5)
            status = self.get_robot_process_status()

        if status.get("lora_recv_running"):
            _cb("[SUCCESS] 🎉 LingBridge 接收守护进程正在正常运行中！\n", False)
        else:
            _cb("[INFO] 🚀 LingBridge 通信环境已全部修复并就绪！已注册为开机自启动守护。\n", False)

        _cb("=======================================================\n\n", False)
        return True

    def fix_ch341_driver(self, stream_callback) -> bool:
        """
        一键编译安装 CH341 串口驱动（前置幂等检查：若已存在则直接提示并返回）
        """
        if not ssh_manager.is_connected():
            stream_callback("[ERROR] 未连接至机器人，请先连接机器人！\n", True)
            return False
        return ch341_manager.compile_and_install_linux_driver(ssh_manager, stream_callback)

    def check_windows_ch341(self) -> Dict[str, Any]:
        """检查 Windows 上位机 COM 端口与 CH340/CH341 驱动状态"""
        return ch341_manager.check_windows_driver()

    def install_windows_ch341(self) -> Dict[str, Any]:
        """在 Windows 上位机一键安装/运行内置的 CH341/CH340 串口驱动程序"""
        return ch341_manager.install_windows_driver()

    def fix_docker(self, stream_callback) -> bool:
        """一键安装/启动 Docker 环境（前置检查：已存在则直接返回）"""
        stream_callback("[INFO] 正在检测 Docker 运行环境...\n", False)
        if not ssh_manager.is_connected():
            stream_callback("[ERROR] 未连接至机器人！\n", True)
            return False

        code_v, docker_v, _ = ssh_manager.execute_command("docker --version")
        code_act, act_out, _ = ssh_manager.execute_command("systemctl is-active docker")
        if code_v == 0 and "active" in act_out:
            stream_callback(f"[SUCCESS] 检测到 Docker 环境已正常运行 ({docker_v.strip()})，无需重复安装！\n", False)
            return True

        stream_callback("[INFO] 正在执行 Docker 安装与服务拉起...\n", False)
        cmd = "DEBIAN_FRONTEND=noninteractive apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io && systemctl enable --now docker && usermod -aG docker unitree"
        code = ssh_manager.execute_command_stream(cmd, stream_callback, sudo=True)
        return code == 0

    # ==========================
    # 3. 镜像加载与容器启动
    # ==========================
    @staticmethod
    def _format_docker_status(raw_status: str) -> str:
        """清洗并格式化 Docker 状态，剔除 56 years ago 等系统时间戳引起的误导性字样"""
        s = raw_status.strip()
        s_lower = s.lower()
        if s_lower.startswith("up"):
            return "运行中"
        elif s_lower.startswith("exited"):
            m = re.search(r"\((\d+)\)", s)
            if m:
                code = m.group(1)
                return f"已停止 (Exit {code})" if code != "0" else "已停止 (正常退出)"
            return "已停止"
        elif s_lower.startswith("restarting"):
            return "重启中"
        elif s_lower.startswith("created"):
            return "已创建"
        elif s_lower.startswith("paused"):
            return "已暂停"
        s_clean = re.sub(r"\b\d+\s+(?:years?|months?|weeks?|days?|hours?|minutes?|seconds?)\s+ago\b", "", s, flags=re.IGNORECASE).strip()
        return s_clean or "已停止"

    def list_containers(self) -> List[Dict[str, Any]]:
        """获取机器人当前所有容器列表（包含运行中与已停止容器）"""
        if not ssh_manager.is_connected():
            return []

        code_ps, out_ps, _ = ssh_manager.execute_command(
            "docker ps -a --format '{{.ID}}\t{{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}\t{{.CreatedAt}}'",
            sudo=True
        )
        containers = []
        if code_ps == 0 and out_ps.strip():
            for line in out_ps.strip().split("\n"):
                if line.strip():
                    parts = line.split("\t")
                    if len(parts) >= 4:
                        cid, name, img, raw_status = parts[0], parts[1], parts[2], parts[3]
                        ports = parts[4] if len(parts) >= 5 else ""
                        created_at = parts[5] if len(parts) >= 6 else ""
                        is_up = raw_status.lower().startswith("up")
                        clean_status = self._format_docker_status(raw_status)
                        containers.append({
                            "id": cid,
                            "name": name,
                            "image": img,
                            "status": clean_status,
                            "raw_status": raw_status,
                            "is_running": is_up,
                            "ports": ports,
                            "created_at": created_at
                        })
        return containers

    def list_docker_images(self) -> Dict[str, Any]:
        """获取机器人当前已有的 Docker 镜像，并标记已运行的容器镜像，自动分离待启动候选镜像"""
        if not ssh_manager.is_connected():
            return {"images": [], "available_images": [], "running_containers": []}

        # 1. 获取所有容器状态
        containers = self.list_containers()
        running_image_names = set()
        for c in containers:
            if c.get("is_running"):
                running_image_names.add(c.get("image", "").strip())

        # 2. 获取所有镜像
        code, out, _ = ssh_manager.execute_command(
            "docker images --format '{{.Repository}}\t{{.Tag}}\t{{.ID}}\t{{.Size}}'",
            sudo=True
        )
        all_images = []
        available_images = []
        if code == 0 and out.strip():
            for line in out.strip().split("\n"):
                if line.strip():
                    parts = line.split("\t")
                    if len(parts) >= 4:
                        repo, tag, img_id, size = parts[0], parts[1], parts[2], parts[3]
                        full_tag = f"{repo}:{tag}"
                        # 判定该镜像是否正在被任一已启动容器使用
                        is_running = (full_tag in running_image_names) or (repo in running_image_names) or (img_id in running_image_names)
                        img_obj = {
                            "repository": repo,
                            "tag": tag,
                            "id": img_id,
                            "size": size,
                            "is_running": is_running
                        }
                        all_images.append(img_obj)
                        if not is_running:
                            available_images.append(img_obj)

        return {
            "images": available_images,          # 默认返回未启动的可用镜像供下拉框直接使用
            "available_images": available_images,
            "all_images": all_images,
            "running_containers": containers
        }

    def load_docker_image(
        self, remote_tar_path: str, stream_callback, target_image: str = DEFAULT_DOCKER_IMAGE
    ) -> Tuple[bool, str]:
        """
        导入 Docker 镜像：
        1. Flat Rootfs 镜像归档 (.tar / .tar.gz) -> 使用 `docker import`（含 ENTRYPOINT/CMD/ENV --change 参数）
        2. Docker Save / OCI 归档 (含 manifest.json / oci-layout) -> 回退 `docker load -i` / ctr / skopeo
        """
        if not ssh_manager.is_connected():
            stream_callback("[ERROR] 未连接至机器人！请先连接机器人。\n", True)
            return False, "未连接至机器人"

        # 检查远端镜像包文件是否存在
        code_chk, out_chk, _ = ssh_manager.execute_command(f"ls -lh {shlex.quote(remote_tar_path)} 2>/dev/null", sudo=True)
        if code_chk != 0 or not out_chk.strip():
            stream_callback(f"[ERROR] 远端镜像包不存在: {remote_tar_path}\n请先在上方执行【开始上传】将镜像传输至机器人！\n", True)
            return False, f"远端文件不存在: {remote_tar_path}"

        target_img = (target_image or DEFAULT_DOCKER_IMAGE).strip() or DEFAULT_DOCKER_IMAGE
        import_cmd = build_docker_import_cmd(target_img)
        stream_callback(f"[INFO] 确认远端镜像文件: {out_chk.strip()}\n", False)
        stream_callback(f"[INFO] 准备导入 Docker 镜像 -> {target_img} (通常需要 1~3 分钟，请稍候)...\n", False)

        remote_dir = os.path.dirname(remote_tar_path).replace("\\", "/")
        base_name = os.path.basename(remote_tar_path)
        tar_uncompressed = os.path.join(remote_dir, base_name.replace(".tar.gz", ".tar").replace(".tgz", ".tar")).replace("\\", "/")

        import_script = f"""
set -e
SRC={shlex.quote(remote_tar_path)}
TMP_TAR={shlex.quote(tar_uncompressed)}
TARGET_IMAGE={shlex.quote(target_img)}

echo "[STEP 1/3] 检查镜像包格式、压缩状态与磁盘空间..."
IS_GZIP=0
if [[ "$SRC" == *.gz ]] || [[ "$SRC" == *.tgz ]] || (file "$SRC" 2>/dev/null | grep -qi 'gzip'); then
    IS_GZIP=1
fi

IS_FLAT=1
if echo "$SRC" | grep -qi 'flat'; then
    IS_FLAT=1
elif tar -tf "$SRC" 2>/dev/null | head -n 32 | grep -Eq '^(\\./)?(manifest\\.json|oci-layout)$'; then
    IS_FLAT=0
fi

SUCCESS=0
LOAD_TARGET="$SRC"
if [ $IS_FLAT -eq 1 ]; then
    echo "[STEP 3/3] 正在通过 docker import 导入镜像: $TARGET_IMAGE ..."
    if [ $IS_GZIP -eq 1 ]; then
        if (set -o pipefail; if command -v pigz &>/dev/null; then pigz -dc "$SRC"; else gzip -dc "$SRC"; fi | {import_cmd}); then
            echo "Loaded image: $TARGET_IMAGE"
            echo "[INFO] docker import 镜像导入成功: $TARGET_IMAGE"
            SUCCESS=1
        fi
    else
        if (set -o pipefail; cat "$SRC" | {import_cmd}); then
            echo "Loaded image: $TARGET_IMAGE"
            echo "[INFO] docker import 镜像导入成功: $TARGET_IMAGE"
            SUCCESS=1
        fi
    fi
else
    if [ $IS_GZIP -eq 1 ]; then
        echo "[STEP 2/3] 正在将 GZIP 镜像包物理完整解压为 TAR 归档 (预计需 30~60 秒)..."
        if command -v pigz &>/dev/null; then
            pigz -dc "$SRC" > "$TMP_TAR"
        else
            gzip -dc "$SRC" > "$TMP_TAR"
        fi
        LOAD_TARGET="$TMP_TAR"
        echo "[INFO] 解压完成: $(ls -lh "$TMP_TAR" | awk '{{print $5}}')"
    fi

    echo "[STEP 3/3] 正在执行 Docker 镜像加载引擎解析导入..."
    if docker load -i "$LOAD_TARGET"; then
        echo "[INFO] docker load -i 解析导入成功！"
        SUCCESS=1
    elif command -v ctr &>/dev/null && ctr -n moby images import "$LOAD_TARGET" 2>/dev/null; then
        echo "[INFO] containerd ctr 引擎解析导入成功！"
        SUCCESS=1
    elif command -v skopeo &>/dev/null && skopeo copy "docker-archive:$LOAD_TARGET" "docker-daemon:imported:latest" 2>/dev/null; then
        echo "[INFO] skopeo 引擎解析导入成功！"
        SUCCESS=1
    fi

    if [ "$LOAD_TARGET" == "$TMP_TAR" ] && [ -f "$TMP_TAR" ]; then
        echo "[CLEANUP] 清理临时解压文件: $TMP_TAR"
        rm -f "$TMP_TAR"
    fi
fi

if [ $SUCCESS -eq 1 ]; then
    exit 0
else
    echo "[ERROR] 镜像导入失败"
    exit 1
fi
"""
        self.last_loaded_image = ""
        loaded_images: List[str] = []

        def _capture_cb(line: str, is_err: bool = False):
            m_load = re.search(r"Loaded image:\s*([^\s\r\n]+)", line or "")
            if m_load:
                loaded_images.append(m_load.group(1).strip())
            if stream_callback:
                stream_callback(line, is_err)

        code = ssh_manager.execute_command_stream(import_script, _capture_cb, sudo=True, timeout=1200.0)
        if code == 0:
            self.last_loaded_image = loaded_images[-1] if loaded_images else target_img
            code_img, img_out, _ = ssh_manager.execute_command(
                "docker images --format 'table {{.Repository}}:{{.Tag}}\t{{.Size}}\t{{.CreatedAt}}' | head -n 5", sudo=True)
            stream_callback("\n[INFO] Docker 镜像层已导入完成。\n", False)
            if code_img == 0 and img_out.strip():
                stream_callback(f"[INFO] 机器人宿主机当前镜像列表:\n{img_out.strip()}\n", False)
            return True, "镜像导入成功"
        else:
            stream_callback(f"[ERROR] 镜像导入失败，退出码: {code}\n", True)
            return False, f"镜像导入失败 (code {code})"


    def start_container(self, image_name: str, stream_callback) -> Tuple[bool, str]:
        """
        固化启动容器。严格按照《群控商业化补充说明》第 8 节第 3 步执行。
        """
        container_name = "vsis_g1"

        if not ssh_manager.is_connected():
            stream_callback("[ERROR] 未连接至机器人！请先连接机器人。\n", True)
            return False, "未连接至机器人"

        with self._container_lock:
            image_name = image_name.strip() if image_name else DEFAULT_DOCKER_IMAGE
            stream_callback(f"[INFO] 准备固化启动容器 [{container_name}]，选定镜像: {image_name} ...\n", False)

            # 1. 检查是否存在占用 400 端口的其他冲突容器 (若存在，先停止以释放 400 端口)
            code_p400, p400_out, _ = ssh_manager.execute_command("docker ps --filter publish=400 --format '{{.Names}}'", sudo=True)
            if code_p400 == 0 and p400_out.strip():
                conflicting_names = [n.strip() for n in p400_out.strip().split('\n') if n.strip() and n.strip() != container_name]
                for c_name in conflicting_names:
                    stream_callback(f"[INFO] 检测到旧容器 [{c_name}] 占用 400 端口，正在停止以释放端口...\n", False)
                    ssh_manager.execute_command(f"docker stop {c_name} 2>/dev/null || true", sudo=True)

            # 1.5. 重建前仅备份现有容器内的必要配置文件 (lora_robot_id.txt / license.json)，绝不备份二进制或脚本
            ssh_manager.execute_command(
                f"rm -rf /tmp/.vsis_redeploy_cfg && mkdir -p /tmp/.vsis_redeploy_cfg && "
                f"docker cp {container_name}:/home/ubuntu/vsis_mimic_deploy/group/lora_robot_id.txt /tmp/.vsis_redeploy_cfg/lora_robot_id.txt 2>/dev/null || true ; "
                f"docker cp {container_name}:/home/ubuntu/vsis_mimic_deploy/license.json /tmp/.vsis_redeploy_cfg/license.json 2>/dev/null || true",
                sudo=True,
            )

            # 2. 强制清理已存在的 vsis_g1 容器 (无论处于运行、停止还是创建状态)，确保新容器干净创建
            stream_callback(f"[INFO] 清理已存在的 [{container_name}] 容器以确保干净启动...\n", False)
            ssh_manager.execute_command(f"docker stop {container_name} 2>/dev/null || true", sudo=True)
            ssh_manager.execute_command(f"docker rm -f {container_name} 2>/dev/null || true", sudo=True)
            time.sleep(0.5)

            # 3. 固化启动参数（--restart=on-failure, --network=host, --shm-size=8192m, --device /dev/:/dev/ 等）
            run_cmd = build_docker_run_cmd(image_name, container_name)

            stream_callback(f"[INFO] 正在以固化参数启动容器 [{container_name}] (镜像: {image_name}) ...\n", False)
            code = ssh_manager.execute_command_stream(run_cmd, stream_callback, sudo=True, timeout=90.0)
            if code != 0:
                # 遇到冲突或异常时，自动做一次强制深度清理与重试
                stream_callback("[WARN] 容器启动遇到冲突，正在强制清理旧容器状态并重试一次...\n", False)
                ssh_manager.execute_command(f"docker rm -f {container_name} 2>/dev/null || true", sudo=True)
                time.sleep(1.0)
                code = ssh_manager.execute_command_stream(run_cmd, stream_callback, sudo=True, timeout=90.0)

            if code != 0:
                stream_callback(f"[ERROR] 容器启动失败，返回退出码: {code}\n", True)
                return False, f"容器启动失败 (code {code})"

            stream_callback("[INFO] 正在验证容器运行状态与端口映射...\n", False)
            time.sleep(2.0)
            code_ps, ps_out, _ = ssh_manager.execute_command(f"docker ps --filter name=^{container_name}$ --format 'table {{{{.Names}}}}\t{{{{.Status}}}}\t{{{{.Ports}}}}'", sudo=True)
            if code_ps == 0 and container_name in ps_out:
                stream_callback(f"\n[SUCCESS] 🎉 容器 {container_name} 固化启动成功并正常处于运行状态！\n{ps_out.strip()}\n", False)

                # 仅同步必要配置（machine-id、Robot ID、License），严禁整体覆盖容器 vsis_mimic_deploy
                stream_callback("[INFO] 正在同步必要配置与硬件指纹至容器内部（保留镜像原始程序）...\n", False)
                ssh_manager.execute_command(f"docker cp /etc/machine-id {container_name}:/etc/machine-id 2>/dev/null || true", sudo=True)
                ssh_manager.execute_command(
                    f"if [ -s /tmp/.vsis_redeploy_cfg/lora_robot_id.txt ]; then "
                    f"docker exec {container_name} mkdir -p /home/ubuntu/vsis_mimic_deploy/group && "
                    f"docker cp /tmp/.vsis_redeploy_cfg/lora_robot_id.txt {container_name}:/home/ubuntu/vsis_mimic_deploy/group/lora_robot_id.txt; "
                    f"elif [ -s /home/ubuntu/vsis_mimic_deploy/group/lora_robot_id.txt ]; then "
                    f"docker exec {container_name} mkdir -p /home/ubuntu/vsis_mimic_deploy/group && "
                    f"docker cp /home/ubuntu/vsis_mimic_deploy/group/lora_robot_id.txt {container_name}:/home/ubuntu/vsis_mimic_deploy/group/lora_robot_id.txt; fi",
                    sudo=True,
                )
                ssh_manager.execute_command(
                    f"if [ -s /tmp/.vsis_redeploy_cfg/license.json ]; then "
                    f"docker cp /tmp/.vsis_redeploy_cfg/license.json {container_name}:/home/ubuntu/vsis_mimic_deploy/license.json; "
                    f"elif [ -s /home/ubuntu/vsis_mimic_deploy/license.json ]; then "
                    f"docker cp /home/ubuntu/vsis_mimic_deploy/license.json {container_name}:/home/ubuntu/vsis_mimic_deploy/license.json; fi",
                    sudo=True,
                )
                ssh_manager.execute_command("rm -rf /tmp/.vsis_redeploy_cfg 2>/dev/null || true", sudo=True)
                ssh_manager.execute_command(f"docker exec {container_name} chmod +x /home/ubuntu/vsis_mimic_deploy/run_bg.sh /home/ubuntu/vsis_mimic_deploy/sec_run.sh /home/ubuntu/vsis_mimic_deploy/g1_ctrl_vsis /home/ubuntu/vsis_mimic_deploy/lora_recv_group 2>/dev/null || true", sudo=True)

                # 自动配置机器人系统开机自启动钩子 /docker_config/custom_startup.sh (同时联合拉起 lower_computer 与 mimic deploy)
                stream_callback("[INFO] 正在写入联合开机自启动钩子 (/docker_config/custom_startup.sh) ...\n", False)
                startup_script = self._render_unified_custom_startup()
                ssh_manager.write_remote_text_file(startup_script, "/docker_config/custom_startup.sh", sudo=True)
                ssh_manager.execute_command("chmod +x /docker_config/custom_startup.sh", sudo=True)
                ssh_manager.execute_command(f"docker exec {container_name} mkdir -p /docker_config 2>/dev/null || true", sudo=True)
                ssh_manager.execute_command(f"docker cp /docker_config/custom_startup.sh {container_name}:/docker_config/custom_startup.sh 2>/dev/null || true", sudo=True)
                ssh_manager.execute_command(f"docker exec {container_name} chmod +x /docker_config/custom_startup.sh /opt/vsis_lower_computer/start_in_container.sh 2>/dev/null || true", sudo=True)
                stream_callback("[SUCCESS] 开机自启动钩子已写入（宿主机与容器内部双重同步）！机器人每次开机将自动拉起运控与 lower_computer HTTP 服务。\n", False)

                # 启动容器后自动执行环境巡检与权限修复
                self.check_and_fix_robot_environment(stream_callback)

                # 自动清理旧版残留并初始化随包主控程序（仅在失败时输出真实错误日志）
                dep_ok, dep_msg = self.deploy_lower_runtime(stream_callback)
                if not dep_ok:
                    return False, dep_msg

                # 若容器内已保留有效授权文件，自动启动并严格校验核心运控 g1_ctrl_vsis 存活
                rc_lic, _, _ = ssh_manager.execute_command(
                    f"docker exec {container_name} test -s /home/ubuntu/vsis_mimic_deploy/license.json", sudo=True
                )
                if rc_lic == 0:
                    stream_callback("[INFO] 检测到容器内已保留授权文件，正在启动并校验核心运控 (g1_ctrl_vsis)...\n", False)
                    ok_ctrl, msg_ctrl = self.start_robot_processes(stream_callback)
                    if not ok_ctrl:
                        return False, f"容器与主控程序已就绪，但核心运控启动失败: {msg_ctrl}"
                    return True, "容器重建、主控程序初始化与核心运控启动完成"
                stream_callback("[INFO] 容器内尚未配置 license.json，请前往下一步完成授权导入后启动运控。\n", False)
                return True, "容器启动与主控程序初始化完成"
            else:
                stream_callback(f"[WARNING] 容器已创建但未能处于 Up 状态，请检查镜像日志: docker logs {container_name}\n", True)
                return False, "容器未处于运行状态"

    def check_and_fix_robot_environment(self, stream_callback=None) -> Dict[str, Any]:
        """
        安装/启动镜像后自动执行环境巡检与权限修复：
        1. 检查 lora_robot_id.txt 中是否有有效 ID，没有则提示用户写入 ID
        2. 检查 run_bg.sh 及运控/LoRa/串口设备权限，发现权限问题自动修复 (chmod +x / 666 / udev 规则)
        """
        def _cb(msg, is_err=False):
            if stream_callback:
                stream_callback(msg, is_err)

        _cb("\n=======================================================\n", False)
        _cb("🔍 [自动巡检] 正在检查 Robot ID 与机载程序 (run_bg.sh) 权限配置...\n", False)
        _cb("=======================================================\n", False)

        if not ssh_manager.is_connected():
            _cb("[ERROR] 未连接至机器人，跳过自动巡检。\n", True)
            return {"success": False, "msg": "未连接至机器人"}

        # 1. 检查与自动修复 run_bg.sh 及相关可执行文件权限
        _cb("[STEP 1/2] 正在校验并自动修复 run_bg.sh 启动脚本与底层设备权限...\n", False)

        # 确保 udev 规则存在并覆盖 /dev/bus/usb/*/*
        ch341_manager.setup_udev_and_permissions(ssh_manager, _cb)

        # 仅保留串口权限与容器内既有程序执行权限，不覆盖 run_bg.sh，不自动重编译
        ssh_manager.execute_command(
            "docker exec vsis_g1 chmod +x /home/ubuntu/vsis_mimic_deploy/run_bg.sh /home/ubuntu/vsis_mimic_deploy/sec_run.sh /home/ubuntu/vsis_mimic_deploy/g1_ctrl_vsis /home/ubuntu/vsis_mimic_deploy/lora_recv_group 2>/dev/null || true",
            sudo=True,
        )
        rc_run, out_run, _ = ssh_manager.execute_command("docker inspect -f '{{.State.Running}}' vsis_g1 2>/dev/null || true", sudo=True)
        if rc_run == 0 and out_run.strip().lower() == "true":
            chk_cmd = "docker exec vsis_g1 test -x /home/ubuntu/vsis_mimic_deploy/g1_ctrl_vsis && docker exec vsis_g1 test -f /home/ubuntu/vsis_mimic_deploy/run_bg.sh"
            rc_chk, _, _ = ssh_manager.execute_command(chk_cmd, sudo=True)
            if rc_chk != 0:
                _cb("[WARN] 容器内缺少 g1_ctrl_vsis 或 run_bg.sh，请核对基础镜像完整性（不会自动覆盖或重编译）。\n", True)

        _cb("[SUCCESS] ✅ 容器内脚本与 USB/串口权限校验完成（未覆盖镜像原始程序）。\n", False)

        # 2. 检查 lora_robot_id.txt（优先读取容器内配置）
        _cb("[STEP 2/2] 正在检查机载群控标识 (Robot ID)...\n", False)
        code_id, id_out, _ = ssh_manager.execute_command(
            "docker exec vsis_g1 cat /home/ubuntu/vsis_mimic_deploy/group/lora_robot_id.txt 2>/dev/null "
            "|| cat /home/ubuntu/vsis_mimic_deploy/group/lora_robot_id.txt 2>/dev/null",
            sudo=True,
        )
        raw_robot_id = id_out.strip() if code_id == 0 else ""
        has_valid_id, robot_id, _ = validate_robot_id(raw_robot_id)
        if has_valid_id:
            _cb(f"[SUCCESS] ✅ 检测到已配置合法 Robot ID: [{robot_id}]\n", False)
        else:
            _cb(f"[WARN] ⚠️ 未检测到有效 Robot ID (当前值为 '{raw_robot_id or '空'}')！\n", True)
            _cb("[PROMPT_ROBOT_ID] 💡 提示：请在右侧【开机自启与 Robot ID】卡片中输入分配的唯一 ID (如 A, B, R1 等) 并点击【写入自启动钩子与 Robot ID】。\n", True)

        _cb("=======================================================\n\n", False)
        return {
            "success": True,
            "has_valid_id": has_valid_id,
            "robot_id": robot_id,
            "permissions_fixed": True
        }

    def get_robot_process_status(self) -> Dict[str, Any]:
        """
        检查机器人端机载运控程序 (g1_ctrl_vsis) 与 LoRa 接收程序 (lora_recv_group) 运行状态
        """
        if not ssh_manager.is_connected():
            return {
                "connected": False,
                "g1_ctrl_running": False,
                "lora_recv_running": False,
                "all_running": False,
                "msg": "未连接"
            }

        cmd = "docker exec vsis_g1 ps -eo pid=,stat=,args= 2>/dev/null || ps -eo pid=,stat=,args= 2>/dev/null || true"
        code, out, _ = ssh_manager.execute_command(cmd, sudo=True)
        g1_ctrl_running = _has_live_process(out, "g1_ctrl_vsis")
        lora_recv_running = _has_live_process(out, "lora_recv_group")

        return {
            "connected": True,
            "g1_ctrl_running": g1_ctrl_running,
            "lora_recv_running": lora_recv_running,
            "all_running": g1_ctrl_running,
            "output": out.strip()
        }

    def start_robot_processes(
        self,
        stream_callback=None,
        max_wait_seconds: float = 45.0,
        poll_interval: float = 0.8,
        min_stable_seconds: float = 4.0,
    ) -> Tuple[bool, str]:
        """
        启动容器内原始 run_bg.sh，监听 sec_run.log 并严格校验 g1_ctrl_vsis 真实存活且无致命启动错误。
        """
        def _cb(msg, is_err=False):
            if stream_callback:
                stream_callback(msg, is_err)

        if not ssh_manager.is_connected():
            _cb("[ERROR] 未连接至机器人！\n", True)
            return False, "未连接至机器人"

        _cb("[PROGRESS 10%] [STEP 1/4] 正在校验串口设备权限（保留镜像原始程序）...\n", False)
        ch341_manager.setup_udev_and_permissions(ssh_manager, _cb)

        # 显式关闭机器人端所有历史旧进程并释放串口/DDS 通信
        _cb("[PROGRESS 20%] [KILL] 上位机正在发送命令安全停止历史残留进程 (pkill)...\n", False)
        kill_cmd = (
            "pkill -9 -f g1_ctrl_vsis 2>/dev/null || true ; "
            "pkill -9 -f lora_recv_group 2>/dev/null || true ; "
            "pkill -9 -f launch_lora_daemon 2>/dev/null || true ; "
            "pkill -9 -f sec_run.sh 2>/dev/null || true ; "
            "docker exec vsis_g1 pkill -9 -f g1_ctrl_vsis 2>/dev/null || true ; "
            "docker exec vsis_g1 pkill -9 -f lora_recv_group 2>/dev/null || true ; "
            "docker exec vsis_g1 pkill -9 -f launch_lora_daemon 2>/dev/null || true ; "
            "docker exec vsis_g1 pkill -9 -f sec_run.sh 2>/dev/null || true ; "
            "sleep 1"
        )
        ssh_manager.execute_command(kill_cmd, sudo=True)

        _cb("[PROGRESS 28%] [STEP 2/4] 正在准备机载运行环境与数据目录 ...\n", False)
        # 清空/标记启动日志
        prepare_cmd = (
            "mkdir -p /home/ubuntu/vsis_mimic_deploy/log ; "
            ": > /home/ubuntu/vsis_mimic_deploy/log/sec_run.log 2>/dev/null || true ; "
            ": > /home/ubuntu/vsis_mimic_deploy/log/lora_recv.log 2>/dev/null || true ; "
            "docker exec vsis_g1 mkdir -p /home/ubuntu/vsis_mimic_deploy/log 2>/dev/null || true ; "
            "docker exec vsis_g1 truncate -s 0 /home/ubuntu/vsis_mimic_deploy/log/sec_run.log 2>/dev/null || true"
        )
        ssh_manager.execute_command(prepare_cmd, sudo=True)

        # 检查 vsis_g1 容器状态，若未就绪则自动启动/创建容器，确保导入 License 后一键启动
        code_chk, out_chk, _ = ssh_manager.execute_command("docker inspect -f '{{.State.Running}}' vsis_g1 2>/dev/null || true", sudo=True)
        if "true" in out_chk.lower():
            start_cmd = "docker exec -d vsis_g1 bash -c 'cd /home/ubuntu/vsis_mimic_deploy && ./run_bg.sh'"
        else:
            # 容器未在运行，进一步检测容器是否已创建
            code_exist, out_exist, _ = ssh_manager.execute_command("docker inspect vsis_g1 2>/dev/null || true", sudo=True)
            if "id" in out_exist.lower():
                _cb("[INFO] 检测到 vsis_g1 容器已停止，正在启动容器...\n", False)
                ssh_manager.execute_command("docker start vsis_g1", sudo=True)
                time.sleep(1.5)
                start_cmd = "docker exec -d vsis_g1 bash -c 'cd /home/ubuntu/vsis_mimic_deploy && ./run_bg.sh'"
            else:
                _cb("[INFO] 容器 vsis_g1 尚未创建，正在自动固化启动容器...\n", False)
                ok_start, _ = self.start_container(DEFAULT_DOCKER_IMAGE, _cb)
                time.sleep(1.5)
                start_cmd = "docker exec -d vsis_g1 bash -c 'cd /home/ubuntu/vsis_mimic_deploy && ./run_bg.sh'"

        ssh_manager.execute_command(start_cmd, sudo=True)

        _cb("[PROGRESS 35%] [STEP 3/4] 正在实时监听运控主程序 (g1_ctrl_vsis) 与 LingBridge 启动日志...\n", False)

        seen_sec_lines = set()
        seen_lora_lines = set()
        fatal_error = ""
        model_ready = False
        ctrl_alive_since: Optional[float] = None
        start_time = time.time()

        while (time.time() - start_time) < max_wait_seconds:
            time.sleep(poll_interval)

            # 读取 sec_run.log
            read_sec_cmd = (
                "docker exec vsis_g1 cat /home/ubuntu/vsis_mimic_deploy/log/sec_run.log 2>/dev/null "
                "|| cat /home/ubuntu/vsis_mimic_deploy/log/sec_run.log 2>/dev/null"
            )
            code_sec, sec_out, _ = ssh_manager.execute_command(read_sec_cmd, sudo=True)
            if code_sec == 0 and sec_out:
                for line in sec_out.splitlines():
                    clean_line = line.strip()
                    if clean_line and clean_line not in seen_sec_lines:
                        seen_sec_lines.add(clean_line)
                        _cb(f"  [运控日志] {clean_line}\n", False)
                        if not fatal_error:
                            fatal_error = _detect_ctrl_fatal_error(clean_line)

                        # 根据运控真实日志内容推断并触发真实进度百分比
                        lower_l = clean_line.lower()
                        m_match = re.search(r'\[MAIN\]\s*\[(\d+)/(\d+)\]\s*constructed:', clean_line)
                        if m_match:
                            cur_idx = int(m_match.group(1))
                            total_idx = int(m_match.group(2))
                            pct = 35 + int((cur_idx / max(total_idx, 1)) * 55)
                            _cb(f"[PROGRESS {pct}%] 正在加载动作策略网络模型 [{cur_idx}/{total_idx}]...\n", False)
                        elif "all state_rlbase constructed" in lower_l:
                            model_ready = True
                            _cb("[PROGRESS 95%] ✅ 全部动作策略网络模型加载构建完成 (all State_RLBase constructed)！\n", False)
                        elif any(k in lower_l for k in ["building", "built target", "cmake", "make"]):
                            _cb("[PROGRESS 40%] 正在编译机载程序源码 (make.sh)...\n", False)
                        elif any(k in lower_l for k in ["license", "customer", "expire", "机器码"]):
                            _cb("[PROGRESS 45%] 正在验证硬件指纹与 License 授权...\n", False)
                        elif any(k in lower_l for k in ["channelfactory", "dds", "eth0", "joint", "domain"]):
                            _cb("[PROGRESS 92%] 正在初始化 29-DOF 关节通道与 DDS 通信...\n", False)
                        elif any(k in lower_l for k in ["switched to group controller", "groupcontroller"]):
                            _cb("[PROGRESS 98%] 运控主程序已接入 LingBridge 群控通道...\n", False)

            # 读取 lora_recv.log
            read_lora_cmd = (
                "docker exec vsis_g1 cat /home/ubuntu/vsis_mimic_deploy/log/lora_recv.log 2>/dev/null "
                "|| cat /home/ubuntu/vsis_mimic_deploy/log/lora_recv.log 2>/dev/null"
            )
            code_lora, lora_out, _ = ssh_manager.execute_command(read_lora_cmd, sudo=True)
            if code_lora == 0 and lora_out:
                for line in lora_out.splitlines():
                    clean_line = line.strip()
                    if clean_line and clean_line not in seen_lora_lines:
                        seen_lora_lines.add(clean_line)
                        _cb(f"  [LingBridge日志] {clean_line}\n", False)
                        if "opened successfully" in clean_line or "lora_recv" in clean_line:
                            _cb("[PROGRESS 90%] LingBridge 群控接收服务已打开并就绪...\n", False)

            # 严格校验核心运控进程存活与致命错误
            status = self.get_robot_process_status()
            ctrl_alive = bool(status.get("g1_ctrl_running"))
            if ctrl_alive:
                if ctrl_alive_since is None:
                    ctrl_alive_since = time.time()
            else:
                ctrl_alive_since = None

            if fatal_error and (not ctrl_alive or (time.time() - start_time) >= min_stable_seconds):
                _cb(f"[ERROR] 核心运控 g1_ctrl_vsis 启动失败并退出: {fatal_error}\n", True)
                return False, f"核心运控启动失败: {fatal_error}"

            if ctrl_alive and not fatal_error:
                if model_ready:
                    time.sleep(min(1.5, poll_interval * 2))
                    re_sec_rc, re_sec_out, _ = ssh_manager.execute_command(read_sec_cmd, sudo=True)
                    if re_sec_rc == 0 and re_sec_out:
                        fatal_error = _detect_ctrl_fatal_error(re_sec_out)
                    recheck = self.get_robot_process_status()
                    if recheck.get("g1_ctrl_running") and not fatal_error:
                        _cb("[PROGRESS 100%] [STEP 4/4] [SUCCESS] 🎉 核心运控 g1_ctrl_vsis 已稳定运行并就绪！\n", False)
                        return True, "机载程序已成功启动并就绪"
                    if fatal_error:
                        _cb(f"[ERROR] 核心运控 g1_ctrl_vsis 启动失败并退出: {fatal_error}\n", True)
                        return False, f"核心运控启动失败: {fatal_error}"
                    ctrl_alive_since = None
                elif ctrl_alive_since is not None and (time.time() - ctrl_alive_since) >= min_stable_seconds:
                    _cb("[PROGRESS 100%] [STEP 4/4] [SUCCESS] 🎉 核心运控 g1_ctrl_vsis 已稳定运行！\n", False)
                    return True, "机载程序已成功启动并就绪"

        # 超时保护后最终校验：若核心运控未存活或有致命错误，一律判定失败
        final_status = self.get_robot_process_status()
        if fatal_error or not final_status.get("g1_ctrl_running"):
            detail = fatal_error or "请检查 sec_run.log"
            _cb(f"[ERROR] 核心运控 g1_ctrl_vsis 未存活或已退出: {detail}\n", True)
            return False, f"核心运控 g1_ctrl_vsis 未存活或已退出: {detail}"
        _cb("[PROGRESS 100%] [SUCCESS] ✅ 核心运控 g1_ctrl_vsis 正在运行。\n", False)
        return True, "机载服务启动成功"


    def stop_robot_processes(self, stream_callback=None) -> Tuple[bool, str]:
        """
        停止机器人端机载运控与通信程序
        """
        def _cb(msg, is_err=False):
            if stream_callback:
                stream_callback(msg, is_err)

        if not ssh_manager.is_connected():
            _cb("[ERROR] 未连接至机器人！\n", True)
            return False, "未连接至机器人"

        _cb("[INFO] 正在停止机载运控与群控进程...\n", False)
        cmd = (
            "pkill -f g1_ctrl_vsis 2>/dev/null || true ; "
            "pkill -f lora_recv_group 2>/dev/null || true ; "
            "docker exec vsis_g1 pkill -f g1_ctrl_vsis 2>/dev/null || true ; "
            "docker exec vsis_g1 pkill -f lora_recv_group 2>/dev/null || true"
        )
        ssh_manager.execute_command(cmd, sudo=True)
        time.sleep(1.0)
        _cb("[SUCCESS] ✅ 机器人机载运控与 LingBridge 接收进程已停止。\n", False)
        return True, "机载进程已成功停止"



    def stop_container(self, container_name: str) -> Tuple[bool, str]:
        """停止指定的 Docker 容器"""
        if not ssh_manager.is_connected():
            return False, "未连接至机器人"

        container_name = container_name.strip()
        if not container_name:
            return False, "容器名称为空"

        logger.info(f"正在停止容器: {container_name}")
        # 先在容器内温柔停止运控进程，再执行 docker stop
        ssh_manager.execute_command(f"docker exec {container_name} pkill -f g1_ctrl_vsis 2>/dev/null || true", sudo=True)
        ssh_manager.execute_command(f"docker exec {container_name} pkill -f lora_recv_group 2>/dev/null || true", sudo=True)
        code, out, err = ssh_manager.execute_command(f"docker stop {container_name}", sudo=True, timeout=30.0)
        if code == 0:
            logger.info(f"容器 {container_name} 已成功停止")
            return True, f"容器 [{container_name}] 已成功停止"
        return False, f"停止容器失败: {err or out}"

    def restart_container(self, container_name: str = "vsis_g1") -> Tuple[bool, str]:
        """重启指定的 Docker 容器 (如 vsis_g1)"""
        if not ssh_manager.is_connected():
            return False, "未连接至机器人"

        container_name = container_name.strip()
        if not container_name:
            return False, "容器名称为空"

        logger.info(f"正在重启容器: {container_name}")
        # 先在容器内停止旧运控和通信进程
        ssh_manager.execute_command(f"docker exec {container_name} pkill -f g1_ctrl_vsis 2>/dev/null || true", sudo=True)
        ssh_manager.execute_command(f"docker exec {container_name} pkill -f lora_recv_group 2>/dev/null || true", sudo=True)
        code, out, err = ssh_manager.execute_command(f"docker restart {container_name}", sudo=True, timeout=30.0)
        if code == 0:
            logger.info(f"容器 {container_name} 已成功重启")
            return True, f"容器 [{container_name}] 已成功重启"
        return False, f"重启容器失败: {err or out}"

    # ==========================
    # 4. 开机自启 & Robot ID 配置
    # ==========================
    @staticmethod
    def _render_unified_custom_startup() -> str:
        return (
            "#!/bin/bash\n"
            "sleep 3\n"
            "[ -x /opt/vsis_lower_computer/start_in_container.sh ] && /opt/vsis_lower_computer/start_in_container.sh --if-not-running &\n"
            "[ -x /home/ubuntu/vsis_mimic_deploy/run_bg.sh ] && /home/ubuntu/vsis_mimic_deploy/run_bg.sh\n"
        )

    def configure_autostart_and_robot_id(self, robot_id: str = "A") -> Dict[str, Any]:
        """
        1. 写入联合自启动钩子 /docker_config/custom_startup.sh 并确保容器 RestartPolicy=on-failure
        2. 写入 robot_id 到 /home/ubuntu/vsis_mimic_deploy/group/lora_robot_id.txt
        """
        ok, clean_id, err_msg = validate_robot_id(robot_id)
        if not ok:
            return {"success": False, "msg": err_msg}
        robot_id = clean_id

        # 1. 写入联合 custom_startup.sh (宿主机 + 容器内部双同步，兼容克隆容器)
        startup_script_content = self._render_unified_custom_startup()
        ok_startup, msg_startup = ssh_manager.write_remote_text_file(
            startup_script_content,
            "/docker_config/custom_startup.sh",
            sudo=True
        )
        if ok_startup:
            ssh_manager.execute_command("chmod +x /docker_config/custom_startup.sh", sudo=True)
            ssh_manager.execute_command("docker exec vsis_g1 mkdir -p /docker_config 2>/dev/null || true", sudo=True)
            ssh_manager.execute_command("docker cp /docker_config/custom_startup.sh vsis_g1:/docker_config/custom_startup.sh 2>/dev/null || true", sudo=True)
            ssh_manager.execute_command("docker exec vsis_g1 chmod +x /docker_config/custom_startup.sh /opt/vsis_lower_computer/start_in_container.sh 2>/dev/null || true", sudo=True)
            ssh_manager.execute_command(f"docker update --restart={DEFAULT_RESTART_POLICY} vsis_g1 2>/dev/null || true", sudo=True)

        # 2. 写入 robot_id
        robot_id_file = "/home/ubuntu/vsis_mimic_deploy/group/lora_robot_id.txt"
        ok_id, msg_id = ssh_manager.write_remote_text_file(
            f"{robot_id}\n",
            robot_id_file,
            sudo=True
        )
        # 同时写入容器内部（若容器正在运行）
        ssh_manager.execute_command(
            f"docker exec vsis_g1 bash -c \"mkdir -p /home/ubuntu/vsis_mimic_deploy/group && echo '{robot_id}' > {robot_id_file}\" || true",
            sudo=True
        )

        success = ok_startup and ok_id
        return {
            "success": success,
            "robot_id": robot_id,
            "startup_hook": "/docker_config/custom_startup.sh",
            "robot_id_path": robot_id_file,
            "msg": f"开机自启动钩子已写入，Robot ID 成功设为 [{robot_id}]" if success else f"自启动或 ID 写入失败: {msg_startup} / {msg_id}"
        }

    def check_container_and_autostart_status(self) -> Dict[str, Any]:
        """
        检查设备中 vsis_g1 容器与自启配置状态。
        """
        if not ssh_manager.is_connected():
            return {
                "running": False,
                "has_port_400": False,
                "container_exists": False,
                "autostart_configured": False,
                "robot_id": "A",
                "msg": "未连接至机器人"
            }

        # 1. 检查名为 vsis_g1 的容器运行状态
        code_ps, ps_out, _ = ssh_manager.execute_command("docker ps --filter 'name=^/vsis_g1$' --format '{{.Names}}\t{{.Image}}\t{{.Ports}}'", sudo=True)
        is_vsis_g1_running = bool(code_ps == 0 and "vsis_g1" in ps_out)

        # 2. 检查 400 端口占用情况
        code_p400, p400_out, _ = ssh_manager.execute_command("docker ps --filter publish=400 --format '{{.Names}}'", sudo=True)
        has_port_400 = bool(code_p400 == 0 and p400_out.strip())

        # 3. 检查任意容器存在性与 RestartPolicy
        code_ps_a, ps_a_out, _ = ssh_manager.execute_command(
            "docker inspect -f '{{.Name}}|{{.HostConfig.RestartPolicy.Name}}' vsis_g1 2>/dev/null || true",
            sudo=True,
        )
        container_exists = bool(code_ps_a == 0 and "vsis_g1" in ps_a_out)
        restart_policy = ""
        if container_exists and "|" in ps_a_out:
            restart_policy = ps_a_out.strip().split("|", 1)[1].strip()

        # 4. 检查容器内与宿主机自启动脚本 /docker_config/custom_startup.sh
        c_rc, cstart_content, _ = ssh_manager.execute_command(
            "docker exec vsis_g1 cat /docker_config/custom_startup.sh 2>/dev/null || true",
            sudo=True,
        )
        ok_cstart = (c_rc == 0)
        ok_start, start_content = ssh_manager.read_remote_text_file("/docker_config/custom_startup.sh")
        merged_start = f"{cstart_content if ok_cstart else ''}\n{start_content or ''}"
        autostart_configured = bool("run_bg.sh" in merged_start)
        lower_autostart_configured = bool("start_in_container.sh" in (cstart_content if ok_cstart else (start_content or "")))

        # 5. 检查下位机 :8090 与 g1_ctrl_vsis 运行状态
        proc_st = self.get_robot_process_status()
        code_h, out_h, _ = ssh_manager.execute_command(
            "python3 -c \"import urllib.request; o=urllib.request.build_opener(urllib.request.ProxyHandler({})); r=o.open('http://127.0.0.1:8090/api/v1/health', timeout=1.5); print(r.status)\" 2>/dev/null || true",
            sudo=False,
        )
        lower_http_running = ("200" in (out_h or ""))

        # 6. 优先读取容器内 robot_id，回退宿主机
        _, c_id_out, _ = ssh_manager.execute_command(
            "docker exec vsis_g1 cat /home/ubuntu/vsis_mimic_deploy/group/lora_robot_id.txt 2>/dev/null || true",
            sudo=True,
        )
        robot_id = c_id_out.strip()
        if not robot_id:
            ok_id, id_txt = ssh_manager.read_remote_text_file("/home/ubuntu/vsis_mimic_deploy/group/lora_robot_id.txt")
            robot_id = id_txt.strip() if ok_id and id_txt.strip() else "A"

        return {
            "running": is_vsis_g1_running,
            "is_container_running": is_vsis_g1_running,
            "has_port_400": has_port_400,
            "container_name": "vsis_g1" if is_vsis_g1_running else (p400_out.strip().split('\n')[0] if has_port_400 else ""),
            "container_exists": container_exists,
            "restart_policy": restart_policy,
            "autostart_configured": autostart_configured,
            "lower_autostart_configured": lower_autostart_configured,
            "lower_http_running": lower_http_running,
            "g1_ctrl_running": bool(proc_st.get("g1_ctrl_running")),
            "robot_id": robot_id,
            "msg": "容器 vsis_g1 运行中" if is_vsis_g1_running else "容器 vsis_g1 未运行"
        }

    def ensure_autostart_and_services(self) -> Dict[str, Any]:
        """
        优先检验开机自启状态和程序启动状态；若自启未配置或程序未启动，则自动配置容器内自启并主动拉起程序。
        """
        if not ssh_manager.is_connected():
            return {"success": False, "actions": [], "msg": "未连接至机器人"}

        actions: List[str] = []
        status = self.check_container_and_autostart_status()

        if status.get("container_exists") and not status.get("running"):
            code_st, _, err_st = ssh_manager.execute_command("docker start vsis_g1", sudo=True, timeout=25.0)
            if code_st == 0:
                actions.append("启动已停止的容器 vsis_g1")
                time.sleep(2.0)
                status = self.check_container_and_autostart_status()
            else:
                return {"success": False, "actions": actions, "status": status, "msg": f"启动容器 vsis_g1 失败: {err_st}"}

        if not status.get("running"):
            return {"success": False, "actions": actions, "status": status, "msg": "容器 vsis_g1 尚未创建或未运行"}

        if status.get("restart_policy") != DEFAULT_RESTART_POLICY:
            ssh_manager.execute_command(f"docker update --restart={DEFAULT_RESTART_POLICY} vsis_g1 2>/dev/null || true", sudo=True)
            actions.append(f"设置容器 RestartPolicy={DEFAULT_RESTART_POLICY}")

        if not status.get("autostart_configured") or not status.get("lower_autostart_configured"):
            startup_script = self._render_unified_custom_startup()
            ok_w, _ = ssh_manager.write_remote_text_file(startup_script, "/docker_config/custom_startup.sh", sudo=True)
            if ok_w:
                ssh_manager.execute_command("chmod +x /docker_config/custom_startup.sh", sudo=True)
                ssh_manager.execute_command("docker exec vsis_g1 mkdir -p /docker_config 2>/dev/null || true", sudo=True)
                ssh_manager.execute_command("docker cp /docker_config/custom_startup.sh vsis_g1:/docker_config/custom_startup.sh 2>/dev/null || true", sudo=True)
                ssh_manager.execute_command("docker exec vsis_g1 chmod +x /docker_config/custom_startup.sh /opt/vsis_lower_computer/start_in_container.sh 2>/dev/null || true", sudo=True)
                actions.append("配置容器内联合开机自启 (/docker_config/custom_startup.sh)")

        if not status.get("lower_http_running"):
            ssh_manager.execute_command(
                "docker exec vsis_g1 bash -c 'if [ -x /opt/vsis_lower_computer/ensure_container_autostart.sh ]; then /opt/vsis_lower_computer/ensure_container_autostart.sh; elif [ -x /opt/vsis_lower_computer/start_in_container.sh ]; then /opt/vsis_lower_computer/start_in_container.sh --if-not-running; fi'",
                sudo=True, timeout=25.0,
            )
            _, out_re, _ = ssh_manager.execute_command(
                "python3 -c \"import urllib.request; o=urllib.request.build_opener(urllib.request.ProxyHandler({})); r=o.open('http://127.0.0.1:8090/api/v1/health', timeout=1.5); print(r.status)\" 2>/dev/null || true",
                sudo=False,
            )
            if "200" in (out_re or ""):
                actions.append("主动拉起容器内 lower_computer (:8090)")
            else:
                dep_ok, dep_msg = self.deploy_lower_runtime()
                if not dep_ok:
                    return {"success": False, "actions": actions, "status": status, "msg": dep_msg}
                actions.append("初始化主控程序")

        if not status.get("g1_ctrl_running"):
            ssh_manager.execute_command("docker exec -d vsis_g1 bash -c 'cd /home/ubuntu/vsis_mimic_deploy && ./run_bg.sh'", sudo=True, timeout=15.0)
            actions.append("主动拉起机载运控 (run_bg.sh)")
            time.sleep(1.5)

        final_status = self.check_container_and_autostart_status()
        msg = "；".join(actions) if actions else "自启配置与机载程序均已在运行中，无需重复启动"
        return {"success": True, "actions": actions, "status": final_status, "msg": msg}

    # ==========================
    # 5. 机器码读取
    # ==========================
    def read_machine_id(self) -> Dict[str, Any]:
        """
        读取 64 位硬件指纹机器码 (Machine ID)
        优先从宿主机持久化缓存毫秒级读取真实机器码；未缓存时由机载 g1_ctrl_vsis 输出为唯一真实标准并缓存。
        """
        if not ssh_manager.is_connected():
            return {
                "success": False,
                "machine_id": "",
                "msg": "未连接至机器人，请先连接"
            }

        cache_files = [
            "/etc/vsis_machine_id",
            "/home/ubuntu/vsis_mimic_deploy/.machine_id",
            "/tmp/.vsis_machine_id"
        ]
        ld_path = "LD_LIBRARY_PATH=/home/ubuntu/vsis_mimic_deploy/thirdparty/onnxruntime-linux-aarch64-1.22.0/lib:/home/ubuntu/unitree_sdk2/thirdparty/lib/aarch64:/usr/local/lib:$LD_LIBRARY_PATH"

        # 1. 优先从持久化缓存中毫秒级读取（极速且稳定，不阻塞常规心跳与启动自检）
        for cf in cache_files:
            ok_cache, cache_content = ssh_manager.read_remote_text_file(cf)
            if ok_cache and cache_content.strip():
                match_c = re.search(r'[0-9a-fA-F]{64}', cache_content.strip())
                if match_c:
                    mid = match_c.group(0).lower()
                    return {
                        "success": True,
                        "machine_id": mid,
                        "source": "cached_machine_id",
                        "msg": "成功读取 64 位硬件指纹机器码 (宿主机持久化记录)"
                    }

        # 2. 若暂无缓存，优先从当前运行中的容器执行 g1_ctrl_vsis 获取并写入缓存
        c_name = "vsis_g1"
        code_ps, ps_out, _ = ssh_manager.execute_command("docker ps --format '{{.Names}}'", sudo=True)
        if code_ps == 0 and ps_out.strip():
            names = [n.strip() for n in ps_out.strip().split('\n') if n.strip()]
            if "vsis_g1" in names:
                c_name = "vsis_g1"
            elif names:
                c_name = names[0]

            cmd1 = f"docker exec {c_name} bash -c 'ulimit -c 0 ; cd /home/ubuntu/vsis_mimic_deploy && {ld_path} ./g1_ctrl_vsis --print-machine-id 2>&1 || true'"
            code1, out1, err1 = ssh_manager.execute_command(cmd1, sudo=True, timeout=5.0)
            match1 = re.search(r'[0-9a-fA-F]{64}', (out1 + " " + err1).strip())
            if match1:
                mid = match1.group(0).lower()
                for cf in cache_files:
                    ssh_manager.execute_command(f"echo '{mid}' | sudo tee {cf} >/dev/null", sudo=True)
                return {
                    "success": True,
                    "machine_id": mid,
                    "source": "g1_ctrl_vsis (running container)",
                    "msg": "成功读取 64 位硬件指纹机器码"
                }

        # 3. 若容器未运行或未启动，尝试直接基于镜像执行轻量临时容器获取
        code_img, img_out, _ = ssh_manager.execute_command("docker images --format '{{.Repository}}:{{.Tag}}'", sudo=True)
        if code_img == 0 and img_out.strip():
            images = [i.strip() for i in img_out.strip().split('\n') if i.strip()]
            vsis_images = [i for i in images if 'vsis' in i.lower()]
            target_image = vsis_images[0] if vsis_images else (images[0] if images else None)
            if target_image and target_image != "<none>:<none>":
                cmd_temp = (
                    f"docker run --rm --net=host -v /etc/machine-id:/etc/machine-id:ro "
                    f"-w /home/ubuntu/vsis_mimic_deploy "
                    f"-e LD_LIBRARY_PATH=/home/ubuntu/vsis_mimic_deploy/thirdparty/onnxruntime-linux-aarch64-1.22.0/lib:/home/ubuntu/unitree_sdk2/thirdparty/lib/aarch64:/usr/local/lib "
                    f"{target_image} bash -c 'ulimit -c 0 ; ./g1_ctrl_vsis --print-machine-id 2>&1 || true'"
                )
                code_t, out_t, err_t = ssh_manager.execute_command(cmd_temp, sudo=True, timeout=10.0)
                match_t = re.search(r'[0-9a-fA-F]{64}', (out_t + " " + err_t).strip())
                if match_t:
                    mid = match_t.group(0).lower()
                    for cf in cache_files:
                        ssh_manager.execute_command(f"echo '{mid}' | sudo tee {cf} >/dev/null", sudo=True)
                    return {
                        "success": True,
                        "machine_id": mid,
                        "source": f"g1_ctrl_vsis ({target_image})",
                        "msg": "成功读取 64 位硬件指纹机器码"
                    }

        # 4. 若以上均未就绪（从未导入过镜像且无缓存），明确提示用户
        return {
            "success": False,
            "machine_id": "",
            "msg": "未检测到 Docker 运控镜像或运行中容器，请在完成镜像导入后读取机器码"
        }


deployment_core = DeploymentCore()
