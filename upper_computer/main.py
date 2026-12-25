# @file: main.py
# @brief: Pure-Python single-QApplication entrypoint launching HomeMainWindow or MainStudioWindow (--studio).
# @exports: main, launch_studio_window, notify_studio_fleet_updated

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
import sys

# --windowed 构建下 sys.stdout/sys.stderr 可能为 None，兜底避免 print/StreamHandler 抛异常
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

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "lingcrew.robotdeploymentassistant.suite.2.0"
        )
    except Exception:
        pass

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication

from backend.dance_updater import dance_updater
from backend.serial_manager import serial_manager
from backend.ssh_client import ssh_manager
from src.core.crash_guard import install_crash_guard
from src.core.paths import get_paths
from src.services.studio_launcher import (
    close_studio_window,
    launch_studio_window as launch_studio_window,
    notify_studio_fleet_updated as notify_studio_fleet_updated,
)
from src.ui.design_system.brand_assets import load_brand_app_icon
from src.ui.home.home_main_window import HomeMainWindow
from src.ui.theme.studio_dark_theme import apply_studio_theme
from src.ui.windows.main_studio_window import MainStudioWindow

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
install_crash_guard()


def main() -> int:
    is_offscreen = os.environ.get("QT_QPA_PLATFORM") == "offscreen"
    app_qt = QApplication.instance() or QApplication(sys.argv)
    apply_studio_theme(app_qt)
    if not (app_icon := load_brand_app_icon()).isNull():
        app_qt.setWindowIcon(app_icon)

    if "--studio" in sys.argv:
        win = MainStudioWindow(
            serial_manager=serial_manager,
            dance_updater=dance_updater,
            ssh_channel=ssh_manager,
        )
    else:
        win = HomeMainWindow(auto_start_monitor=(not is_offscreen))

    if is_offscreen:
        win.close()
        close_studio_window()
        QThreadPool.globalInstance().waitForDone(2000)
        return 0

    win.show()
    try:
        return app_qt.exec()
    finally:
        win.close()
        close_studio_window()
        QThreadPool.globalInstance().waitForDone(2000)


if __name__ == "__main__":
    sys.exit(main())
