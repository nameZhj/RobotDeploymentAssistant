"""
VSISLAB 机器人助手 - CH341 驱动管理与下位机注入服务
封装上位机 (Windows) 驱动探测与安装、机器人下位机 (Linux) 驱动在线编译、udev 权限放行与守护部署等公共方法
"""
import os
import sys
import logging
from typing import Dict, Any, Optional, Tuple, Callable

from backend.drivers.commands import (
    CH341_DEV_PROBE_CMD,
    CH341_LSMOD_CMD,
    CH341_MODINFO_CMD,
    CH341_LINUX_BUILD_PIPELINE,
    UDEV_RULES_PATH,
    UDEV_RULES_CONTENT,
    UDEV_RELOAD_CMD,
    USER_GROUPS_CMD,
    CHMOD_DEV_NODES_CMD,
    RUN_BG_SYNC_AND_CHMOD_CMD,
    WINDOWS_DRIVER_FILENAMES
)

logger = logging.getLogger("CH341Manager")


class CH341Manager:
    """CH341 / CH340 驱动探测、安装与下位机串口环境加固公共服务"""

    def __init__(self):
        pass

    # =========================================================
    # 一、Windows 上位机驱动检测与安装
    # =========================================================
    def find_windows_driver_path(self) -> Optional[str]:
        """
        在打包环境 (PyInstaller)、当前工作目录与相对目录中智能搜寻 Windows CH341 驱动安装程序
        """
        roots = []
        if getattr(sys, 'frozen', False):
            if hasattr(sys, '_MEIPASS'):
                roots.append(sys._MEIPASS)
            roots.append(os.path.dirname(sys.executable))
        
        # 源码运行模式下的候选根目录
        current_file_dir = os.path.dirname(os.path.abspath(__file__))
        roots.append(current_file_dir)
        roots.append(os.path.dirname(current_file_dir))  # backend
        roots.append(os.path.dirname(os.path.dirname(current_file_dir)))  # 项目根目录
        roots.append(os.path.abspath("."))

        candidates = []
        for r in roots:
            for fname in WINDOWS_DRIVER_FILENAMES:
                candidates.extend([
                    os.path.join(r, fname),
                    os.path.join(r, "backend", "drivers", fname),
                    os.path.join(r, "drivers", fname),
                ])

        for c in candidates:
            if os.path.exists(c) and os.path.isfile(c):
                return os.path.abspath(c)

        return None

    def check_windows_driver(self) -> Dict[str, Any]:
        """
        检查 Windows 上位机 COM 端口与 CH340/CH341 驱动状态
        """
        ports = []
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'HARDWARE\DEVICEMAP\SERIALCOMM')
            i = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(key, i)
                    ports.append({"device": name, "port": val})
                    i += 1
                except WindowsError:
                    break
        except Exception:
            pass

        has_ch341 = any("ch34" in p["device"].lower() or "usbserial" in p["device"].lower() for p in ports)
        return {
            "has_driver": len(ports) > 0 or has_ch341,
            "ports": ports,
            "count": len(ports),
            "msg": f"检测到 {len(ports)} 个活跃串口 ({', '.join(p['port'] for p in ports)})" if ports else "未检测到已插入的串口设备"
        }

    def install_windows_driver(self) -> Dict[str, Any]:
        """
        在 Windows 上位机一键运行内置的 CH341/CH340 驱动安装程序
        """
        import ctypes
        import subprocess

        driver_path = self.find_windows_driver_path()
        if not driver_path:
            return {
                "success": False,
                "msg": "未在软件内置目录中找到 Windows CH340/CH341 驱动安装程序 (CH341SER.EXE)"
            }

        try:
            # 优先以管理员权限弹出驱动安装器 (UAC 提权)
            ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", driver_path, "", None, 1)
            if ret > 32:
                return {"success": True, "msg": "已弹出 Windows CH341 驱动安装程序，请点击【安装】按钮完成配置。"}
            else:
                subprocess.Popen([driver_path], shell=True)
                return {"success": True, "msg": "已启动 Windows CH341 驱动程序。"}
        except Exception as e:
            return {"success": False, "msg": f"启动驱动安装程序异常: {str(e)}"}

    # =========================================================
    # 二、下位机 (Linux) 驱动状态探测与在线编译
    # =========================================================
    def check_linux_driver_status(self, ssh_client) -> Tuple[bool, str]:
        """
        检查机器人下位机端的 CH341 内核驱动模块状态
        返回: (has_driver: bool, description: str)
        """
        code_dev, ch341_ls, _ = ssh_client.execute_command(CH341_DEV_PROBE_CMD)
        code_mod, lsmod_out, _ = ssh_client.execute_command(CH341_LSMOD_CMD)
        code_info, modinfo_out, _ = ssh_client.execute_command(CH341_MODINFO_CMD)

        has_driver = bool(
            (code_dev == 0 and "ttyCH34" in ch341_ls) or
            (code_mod == 0 and "ch341" in lsmod_out.lower()) or
            (code_info == 0 and modinfo_out.strip())
        )
        desc = ch341_ls.strip() if (code_dev == 0 and "ttyCH34" in ch341_ls) else "内核 ch341 驱动模块就绪"
        return has_driver, desc

    def compile_and_install_linux_driver(self, ssh_client, stream_callback: Optional[Callable[[str, bool], None]] = None) -> bool:
        """
        一键在线编译安装机器人端的 CH341 串口驱动（包含幂等检测）
        """
        def _cb(msg: str, is_err: bool = False):
            if stream_callback:
                stream_callback(msg, is_err)

        _cb("[INFO] 正在检测机器人端现有驱动状态...\n", False)
        has_driver, desc = self.check_linux_driver_status(ssh_client)
        if has_driver:
            _cb(f"[SUCCESS] 检测到机器人端已有 CH341 驱动 ({desc})，驱动已就绪，无需重复安装！\n", False)
            return True

        for step_title, step_cmd in CH341_LINUX_BUILD_PIPELINE:
            _cb(f"\n[STEP] 正在执行: {step_title} ...\n", False)
            code = ssh_client.execute_command_stream(step_cmd, _cb, sudo=True)
            if code != 0 and "apt purge" not in step_cmd:
                _cb(f"[ERROR] 执行失败，退出码: {code}\n", True)
                return False

        # 验证驱动是否加载成功
        _cb("\n[CHECK] 正在验证 /dev/ttyCH34* 设备...\n", False)
        code, out, _ = ssh_client.execute_command(CH341_DEV_PROBE_CMD)
        if code == 0:
            _cb(f"[SUCCESS] CH341 驱动加载成功！设备节点: {out.strip()}\n", False)
            return True
        else:
            _cb("[WARNING] 驱动已编译加载，未检测到插入的 USB 转串口设备，请确认硬件是否牢固插入机器 USB 口。\n", True)
            return True

    # =========================================================
    # 三、下位机 Udev 规则与权限放行公共方法
    # =========================================================
    def setup_udev_and_permissions(self, ssh_client, stream_callback: Optional[Callable[[str, bool], None]] = None) -> bool:
        """
        在机器人端配置 99-ch341-permissions.rules，放行 0666 读写权限并将用户加入 dialout 组
        """
        def _cb(msg: str, is_err: bool = False):
            if stream_callback:
                stream_callback(msg, is_err)

        _cb("[STEP] 正在配置 udev 规则并放行 USB/串口 0666 读写权限...\n", False)
        try:
            ssh_client.write_remote_text_file(UDEV_RULES_CONTENT, UDEV_RULES_PATH, sudo=True)
            ssh_client.execute_command(UDEV_RELOAD_CMD, sudo=True)
            ssh_client.execute_command(USER_GROUPS_CMD, sudo=True)
            ssh_client.execute_command(CHMOD_DEV_NODES_CMD, sudo=True)
            _cb("[SUCCESS] ✅ udev 规则与底层设备读写权限已放行！\n", False)
            return True
        except Exception as e:
            _cb(f"[ERROR] 配置 udev 规则异常: {e}\n", True)
            return False

    def disable_usb_reset(self, ssh_client, stream_callback: Optional[Callable[[str, bool], None]] = None) -> bool:
        """
        只读保护镜像自带群控配置，严禁改写 /home/ubuntu/vsis_mimic_deploy/ 内的文件。
        """
        if stream_callback:
            stream_callback("[INFO] 保留镜像内置群控配置，跳过改写 /home/ubuntu/vsis_mimic_deploy/group/lora_recv_group.yaml。\n", False)
        return True

    # =========================================================
    # 四、下位机 C++ 串口动态容灾补丁（保留镜像原始程序）
    # =========================================================
    def patch_and_recompile_lora_serial(self, ssh_client, stream_callback: Optional[Callable[[str, bool], None]] = None) -> bool:
        """
        保留镜像原始 LingBridge 接收程序，严禁覆盖源码或重编译替换镜像内二进制。
        """
        if stream_callback:
            stream_callback("[INFO] 保留镜像内置 LingBridge 接收程序，跳过源码补丁与重编译。\n", False)
        return True

    # =========================================================
    # 五、机载启动脚本与设备权限校验（严禁覆盖镜像内 run_bg.sh）
    # =========================================================
    def deploy_run_bg_script(self, ssh_client, stream_callback: Optional[Callable[[str, bool], None]] = None) -> bool:
        """
        仅对容器内既有脚本、二进制与串口设备执行安全赋权，严禁覆盖镜像自带 run_bg.sh。
        """
        def _cb(msg: str, is_err: bool = False):
            if stream_callback:
                stream_callback(msg, is_err)

        _cb("[STEP] 正在校验容器内既有启动脚本与串口设备权限（保留镜像原始程序）...\n", False)
        try:
            ssh_client.execute_command(RUN_BG_SYNC_AND_CHMOD_CMD, sudo=True)
            _cb("[SUCCESS] ✅ 容器内脚本与串口设备权限校验完成。\n", False)
            return True
        except Exception as e:
            _cb(f"[ERROR] 校验权限异常: {e}\n", True)
            return False


# 全局单例
ch341_manager = CH341Manager()
