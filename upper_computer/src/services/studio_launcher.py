# @file: src/services/studio_launcher.py
# @brief: Single-QApplication main-thread StudioWindowManager lifecycle, fleet-to-studio sync, and window launcher.
# @exports: StudioWindowManager, launch_studio_window, notify_studio_fleet_updated, close_studio_window

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Dict, Optional, Tuple

from backend.dance_updater import dance_updater
from backend.serial_manager import serial_manager
from backend.ssh_client import ssh_manager

logger = logging.getLogger("Launcher")


class StudioWindowManager:
    """管理主线程单 QApplication 下的 MainStudioWindow 生命周期。"""

    def __init__(self) -> None:
        self._app: Optional[Any] = None
        self._window: Optional[Any] = None
        self._bridge: Optional[Any] = None
        self._fleet_cb: Optional[Any] = None
        self._last_synced_ports: Dict[str, int] = {}
        self._init_error: Optional[str] = None
        self._lock = threading.Lock()

    def ensure_qt_running(self) -> None:
        with self._lock:
            if self._bridge is not None:
                return
            self._init_error = None
            from PySide6.QtWidgets import QApplication

            app_inst = QApplication.instance()
            if app_inst is None:
                self._init_error = "主线程尚未创建 QApplication 实例"
                logger.error(self._init_error)
                return
            if threading.current_thread() is not threading.main_thread():
                self._init_error = "StudioWindowManager 必须在主线程 QApplication 下初始化"
                logger.error(self._init_error)
                return
            self._init_bridge(app_inst)

    def _init_bridge(self, app_inst: Any) -> None:
        from PySide6.QtCore import QObject, Qt, Signal
        from src.network.robot_fleet_registry import get_fleet_registry
        from src.ui.windows.main_studio_window import MainStudioWindow

        class _LauncherBridge(QObject):
            request_show = Signal(object, object, object, str)
            request_sync_fleet = Signal()

        self._app = app_inst
        self._bridge = _LauncherBridge()

        def _handle_sync_fleet() -> None:
            if self._window is None:
                return
            try:
                _ = self._window.isVisible()
                from src.core.event_bus import StudioEvent

                reg = get_fleet_registry()
                reg.reload()
                reg_robots = {r["id"]: (r.get("ip") or "").strip() for r in reg.get_robots()}
                reg_ports = reg.get_port_map()
                tracks = getattr(self._window.state, "tracks", [])
                track_map = {
                    (tr.target_id or "").strip().upper(): (tr.robot_ip or "").strip()
                    for tr in tracks
                }
                ips_in_sync = (
                    all(track_map.get(rid) == ip for rid, ip in reg_robots.items() if ip)
                    and all(track_map[tid] == reg_robots[tid] for tid in track_map if tid in reg_robots)
                )
                if ips_in_sync and reg_ports == self._last_synced_ports:
                    return
                self._window.state.reload_all()
                self._last_synced_ports = dict(reg_ports)
                self._window.state.bus.publish(StudioEvent.TRACKS_UPDATED, None)
            except (RuntimeError, AttributeError):
                pass
            except Exception as ex:
                logger.warning(f"同步机群 IP 至舞台编导失败: {ex}")

        def _handle_show(s_mgr: Any, d_upd: Any, s_chan: Any, initial_page: str = "choreography") -> None:
            try:
                is_alive = False
                if self._window is not None:
                    try:
                        _ = self._window.isVisible()
                        is_alive = True
                    except (RuntimeError, AttributeError):
                        is_alive = False
                        self._window = None

                if not is_alive:
                    self._window = MainStudioWindow(
                        serial_manager=s_mgr,
                        dance_updater=d_upd,
                        ssh_channel=s_chan,
                        initial_page=initial_page,
                    )
                elif hasattr(self._window, "switch_page"):
                    rearm = getattr(self._window, "rearm_event_flow", None)
                    if callable(rearm):
                        rearm()
                    self._window.switch_page(initial_page)
                self._last_synced_ports = get_fleet_registry().get_port_map()
                if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
                    if self._window.isMinimized():
                        self._window.showNormal()
                    self._window.show()
                    self._window.raise_()
                    self._window.activateWindow()
                logger.info("舞台编导控制台已就绪并展示")
            except Exception as ex:
                logger.error(f"实例化 MainStudioWindow 失败: {ex}", exc_info=True)

        self._bridge.request_show.connect(_handle_show)
        self._bridge.request_sync_fleet.connect(_handle_sync_fleet, Qt.ConnectionType.QueuedConnection)
        reg = get_fleet_registry()
        self._last_synced_ports = reg.get_port_map()
        if self._fleet_cb is not None:
            reg.unsubscribe(self._fleet_cb)
        self._fleet_cb = lambda _snap: self.notify_fleet_updated()
        reg.subscribe(self._fleet_cb)

    def notify_fleet_updated(self) -> None:
        if self._bridge is not None:
            try:
                self._bridge.request_sync_fleet.emit()
            except Exception:
                pass

    def show_studio(
        self,
        s_mgr: Any = None,
        d_upd: Any = None,
        s_chan: Any = None,
        initial_page: str = "choreography",
    ) -> Tuple[bool, str]:
        try:
            self.ensure_qt_running()
            if self._init_error:
                return False, f"Qt 初始化失败: {self._init_error}"
            if self._bridge is not None:
                self._bridge.request_show.emit(s_mgr, d_upd, s_chan, initial_page)
                return True, "舞台编导控制台正在唤起"
            return False, "Qt 窗口桥接未就绪"
        except Exception as e:
            logger.error(f"唤起舞台编导异常: {e}", exc_info=True)
            return False, str(e)

    def close_studio(self) -> None:
        from src.network.robot_fleet_registry import get_fleet_registry

        if self._fleet_cb is not None:
            get_fleet_registry().unsubscribe(self._fleet_cb)
            self._fleet_cb = None
        if self._window is not None:
            try:
                self._window.close()
            except (RuntimeError, AttributeError):
                pass
            self._window = None
        self._bridge = None


_studio_manager = StudioWindowManager()


def launch_studio_window(initial_page: str = "choreography") -> Tuple[bool, str]:
    """在主线程单 QApplication 内唤起或激活舞台编导控制台。"""
    return _studio_manager.show_studio(
        s_mgr=serial_manager,
        d_upd=dance_updater,
        s_chan=ssh_manager,
        initial_page=initial_page,
    )


def notify_studio_fleet_updated() -> None:
    """通知已打开的舞台编导窗口实时同步最新机群 Wi-Fi IP。"""
    _studio_manager.notify_fleet_updated()


def close_studio_window() -> None:
    """主窗关闭时优雅关闭舞台编导子窗口并解绑注册表订阅。"""
    _studio_manager.close_studio()
