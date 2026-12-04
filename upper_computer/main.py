"""
@file: main.py
@brief: 机器人助手主程序（支持原生部署控制台与舞台编导控制台交互唤起）
@exports: main, launch_studio_window, notify_studio_fleet_updated
"""
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import webbrowser

# --windowed 构建下 sys.stdout/sys.stderr 为 None，先兜底避免 print/StreamHandler 抛异常
if getattr(sys, "frozen", False):
    for _stream_name in ("stdout", "stderr"):
        if getattr(sys, _stream_name, None) is None:
            try:
                setattr(sys, _stream_name, open(os.devnull, "w", encoding="utf-8"))
            except OSError:
                pass

# Windows 任务栏专属应用 ID 绑定
if sys.platform == "win32":
    try:
        import ctypes
        app_id = "visislab.robotdeploymentassistant.suite.2.0"
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass

from app import app
from backend.dance_updater import dance_updater
from backend.serial_manager import serial_manager
from backend.ssh_client import ssh_manager
from src.core.paths import get_paths
from src.services.studio_launcher import launch_studio_window, notify_studio_fleet_updated
from werkzeug.serving import make_server

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
try:
    _log_path = get_paths().logs_dir / "choreonexus_app.log"
    _log_path.parent.mkdir(parents=True, exist_ok=True)
    _root_log = logging.getLogger()
    if not any(isinstance(h, RotatingFileHandler) for h in _root_log.handlers):
        _fh = RotatingFileHandler(str(_log_path), maxBytes=3 * 1024 * 1024, backupCount=3, encoding="utf-8")
        _fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] [%(name)s] %(message)s"))
        _root_log.addHandler(_fh)
except Exception:
    pass
# R-2：恢复 werkzeug 错误级日志（app.py 导入期整体禁用了该 logger），绑定失败等关键错误必须可见
logging.getLogger("werkzeug").setLevel(logging.ERROR)
logging.getLogger("werkzeug").disabled = False

logger = logging.getLogger("Launcher")

PORT = 8088
HOST = "127.0.0.1"

# R-2：Flask 线程以 Event 回传绑定成败；绑定失败原因由主线程读取并给用户可见错误
_flask_ready = threading.Event()
_flask_bind_error: List[str] = []


def _looks_like_app_process(p: Any) -> bool:
    """R-3：以 exe/命令行白名单确认占用进程是否为本应用实例（打包 exe 或本仓 main.py/app.py）。"""
    try:
        if getattr(sys, "frozen", False):
            return Path(p.exe()).name.lower() == Path(sys.executable).name.lower()
        own_dir = Path(__file__).resolve().parent
        for arg in p.cmdline():
            arg_path = Path(str(arg))
            if arg_path.name.lower() not in ("main.py", "app.py"):
                continue
            base = arg_path if arg_path.is_absolute() else Path(p.cwd()) / arg_path
            if base.resolve().parent == own_dir:
                return True
        return False
    except Exception as ex:
        logger.warning(f"读取进程 {getattr(p, 'pid', '?')} 身份信息失败，按非本应用处理: {ex}")
        return False


def ensure_port_available(port: int) -> bool:
    """释放被本应用旧实例占用的端口；身份确认失败或释放失败时返回 False，由调用方中止启动并告警。"""
    try:
        import psutil
    except ImportError as ex:
        logger.warning(f"psutil 不可用({ex})，跳过端口 {port} 占用清理，直接尝试绑定（占用时将以绑定失败上报）")
        return True
    victim: Optional[int] = None
    try:
        for conn in psutil.net_connections(kind="inet"):
            if conn.laddr and conn.laddr.port == port and conn.status == "LISTEN":
                if conn.pid and conn.pid != os.getpid():
                    victim = conn.pid
                    break
    except Exception as ex:
        logger.warning(f"端口 {port} 占用检测失败，直接尝试绑定（占用时将以绑定失败上报）: {ex}")
        return True
    if victim is None:
        return True
    try:
        proc = psutil.Process(victim)
    except psutil.NoSuchProcess:
        return True
    if not _looks_like_app_process(proc):
        logger.error(f"端口 {port} 被无法确认为本应用的进程 (PID {victim}) 占用，为避免误杀不自动终止，启动中止")
        return False
    logger.info(f"检测到端口 {port} 被本应用旧进程 (PID {victim}) 占用，正在自动释放...")
    try:
        proc.terminate()
        proc.wait(timeout=2)
    except Exception as ex:
        logger.error(f"释放端口 {port} 失败 (PID {victim})：{ex}，请手动结束该进程后重试")
        return False
    return True


def is_port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex((HOST, port)) == 0


def run_flask() -> None:
    if not ensure_port_available(PORT):
        _flask_bind_error.append(f"端口 {PORT} 被占用且未自动释放（非本应用进程或释放失败）")
        _flask_ready.set()
        return
    logger.info(f"正在启动后台服务: http://{HOST}:{PORT} ...")
    try:
        # R-2：make_server 显式绑定，绑定成败立即可知（app.run 的绑定异常只会在线程内消亡，无上报通道）
        server = make_server(HOST, PORT, app, threaded=True)
    except OSError as ex:
        _flask_bind_error.append(f"Flask 服务绑定 {HOST}:{PORT} 失败: {ex}")
        _flask_ready.set()
        logger.error(_flask_bind_error[-1])
        return
    _flask_ready.set()
    try:
        server.serve_forever()
    except Exception as ex:
        logger.error(f"Flask 服务异常退出: {ex}", exc_info=True)


def _self_identify(timeout: float = 2.0) -> bool:
    """R-2：请求本服务纯本地零阻塞自标识端点 /api/local_health（绕过系统代理），确认 8088 上应答的是本进程。"""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://{HOST}:{PORT}/api/local_health", timeout=timeout) as resp:
            data = json.loads(resp.read(4096).decode("utf-8", errors="replace"))
    except Exception:
        return False
    return isinstance(data, dict) and data.get("ok") is True and data.get("app") == "VSISLAB" and data.get("pid") == os.getpid()


def wait_for_server(timeout: float = 10.0) -> bool:
    """等待本进程 Flask 完成绑定并通过自标识端点应答；绑定已确定失败时立即返回 False。"""
    start = time.time()
    while time.time() - start < timeout:
        if _flask_bind_error:
            return False
        if _flask_ready.is_set() and is_port_in_use(PORT) and _self_identify():
            return True
        time.sleep(0.2)
    return False


def _notify_startup_failure(detail: str) -> None:
    """R-2/R-3：--windowed 构建无控制台，启动失败必须以弹窗形式给用户可见错误。"""
    logger.error(f"后台服务启动失败: {detail}")
    if sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None, f"后台服务启动失败，程序即将退出。\n\n{detail}", "VSISLAB 机器人助手", 0x10,
        )
    except Exception as ex:
        logger.warning(f"无法弹出错误对话框: {ex}")


def main() -> int:
    if "--studio" in sys.argv:
        from PySide6.QtWidgets import QApplication
        from src.ui.theme.fusion_dark_theme import apply_fusion_dark_theme
        from src.ui.windows.main_studio_window import MainStudioWindow
        app_qt = QApplication.instance() or QApplication(sys.argv)
        apply_fusion_dark_theme(app_qt)
        win = MainStudioWindow(serial_manager=serial_manager, dance_updater=dance_updater, ssh_channel=ssh_manager)
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            win.show()
        return app_qt.exec() if os.environ.get("QT_QPA_PLATFORM") != "offscreen" else 0

    # R-3：移除 main() 处与 run_flask() 重复的 ensure_port_available 调用，收敛 check-then-bind TOCTOU
    _flask_ready.clear()
    _flask_bind_error.clear()
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()

    if not wait_for_server():
        detail = _flask_bind_error[0] if _flask_bind_error else "后台服务绑定超时（端口可能被占用）"
        _notify_startup_failure(detail)
        return 1

    url = f"http://{HOST}:{PORT}"
    logger.info(f"后台服务已就绪: {url}")

    use_webview = True
    try:
        import webview
        logger.info("正在唤起 pywebview 原生客户端窗口...")
        window = webview.create_window(
            title="VSISLAB 机器人助手 - G1 商业化部署系统",
            url=url,
            width=1320,
            height=860,
            min_size=(1050, 720),
            background_color="#0a0e17",
        )
        webview.start()
    except Exception as e:
        logger.warning(f"无法启动 pywebview 原生窗口 ({e})，正在自动回退至系统默认浏览器...")
        use_webview = False

    if not use_webview:
        webbrowser.open(url)
        print("\n" + "=" * 60)
        print(f"  VSISLAB 机器人助手已在浏览器中启动: {url}")
        print("  按 Ctrl+C 退出程序")
        print("=" * 60 + "\n")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            logger.info("程序已退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
