# @file: src/ui/home/home_main_window.py
# @brief: Pure-Python top-level HomeMainWindow shell hosting HomeNavbar, workspace container, overlays, and 4s status monitor.
# @exports: HomeMainWindow

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QCloseEvent, QGuiApplication, QIcon
from PySide6.QtWidgets import QFrame, QHBoxLayout, QMainWindow, QScrollArea, QVBoxLayout, QWidget

from src.services.ai_log_reporter import get_ai_log_reporter
from src.services.home_conn_ops import get_status_snapshot_op
from src.services.home_license_dance_ops import get_license_status_op
from src.ui.common.async_task import run_in_background
from src.ui.home.command_log_monitor import CommandLogMonitor
from src.ui.home.dance_library_card import DanceLibraryCard
from src.ui.home.fleet_target_banner import FleetTargetBanner
from src.ui.home.home_license_popover import SettingsLicensePopover
from src.ui.home.home_navbar import HomeNavbar
from src.ui.home.home_overlays import BlockingProgressOverlay, ToastManager
from src.ui.home.home_teleop_binder import HomeTeleopBinder
from src.ui.home.home_theme import build_home_stylesheet, resolve_home_asset
from src.ui.home.posture_motion_cards import MotionDpadCard, PostureControlCard
from src.ui.home.ops_center_modal import OpsCenterModal
from src.ui.home.wizard_modal import DeploymentWizardModal

_logger = logging.getLogger(__name__)
_TAB_ALIASES = {"tab-dance-update": "tab-image", "tab-3d-player": "tab-network", "tab-precheck": "tab-license"}


class HomeMainWindow(QMainWindow):
    """Top-level pure-Python Home desktop window mirroring web/index.html + js/app.js shell."""

    openWizardRequested = Signal(int)
    openOpsTabRequested = Signal(str)
    statusSnapshotUpdated = Signal(dict)
    licenseStatusUpdated = Signal(dict)

    def __init__(self, parent: Optional[QWidget] = None, auto_start_monitor: bool = True) -> None:
        super().__init__(parent)
        self._closing = False
        self._last_connected_state: Optional[bool] = None
        self._fleet_status_override = False
        self._status_poll_inflight = False
        self._license_poll_inflight = False
        self._workspace_widget: Optional[QWidget] = None
        self._wizard_handler: Optional[Callable[[int], None]] = None
        self._ops_handler: Optional[Callable[[str], None]] = None
        self._wizard_modal: Optional[DeploymentWizardModal] = None
        self._ops_modal: Optional[OpsCenterModal] = None

        self.setObjectName("HomeRoot")
        self.setWindowTitle("VSISLAB 机器人助手 - G1 商业化部署系统")
        self.setMinimumSize(960, 620)
        if (scr := QGuiApplication.primaryScreen()) is not None:
            geo = scr.availableGeometry()
            self.resize(min(1320, max(960, int(geo.width() * 0.94))), min(860, max(620, int(geo.height() * 0.92))))
        else:
            self.resize(1320, 860)
        if (icon_path := resolve_home_asset("app_icon.ico") or resolve_home_asset("app_icon.png")) is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setStyleSheet(build_home_stylesheet())

        central = QWidget(self); central.setObjectName("HomeRoot")
        shell_lay = QVBoxLayout(central); shell_lay.setContentsMargins(0, 0, 0, 0); shell_lay.setSpacing(0)

        self.navbar = HomeNavbar(central); shell_lay.addWidget(self.navbar)

        self._body_scroll = QScrollArea(central)
        self._body_scroll.setWidgetResizable(True); self._body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._body_scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
        self.content_container = QWidget(self._body_scroll); self.content_container.setObjectName("HomeRoot")
        self.content_lay = QVBoxLayout(self.content_container)
        self.content_lay.setContentsMargins(20, 12, 20, 12); self.content_lay.setSpacing(10)
        self._body_scroll.setWidget(self.content_container); shell_lay.addWidget(self._body_scroll, 1)
        self.setCentralWidget(central)

        self.blocking_overlay = BlockingProgressOverlay(self)
        self.toast_manager = ToastManager(self)
        self.settings_popover = SettingsLicensePopover(self)

        self.navbar.openWizardRequested.connect(lambda: self.open_wizard(1))
        self.navbar.openStudioRequested.connect(self.open_studio_window)
        self.navbar.openOpsTabRequested.connect(self.open_ops_tab)
        self.navbar.settingsMenuToggled.connect(self._on_toggle_settings_menu)
        self.settings_popover.importLicenseRequested.connect(lambda: self.open_ops_tab("tab-license"))
        self.settings_popover.openOpsTabRequested.connect(self.open_ops_tab)

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(4000)
        self._status_timer.timeout.connect(self.poll_status_once)
        self._build_control_workspace(auto_start=auto_start_monitor)
        if auto_start_monitor:
            self.start_status_monitor()
            get_ai_log_reporter().start()

    def _build_control_workspace(self, auto_start: bool) -> None:
        ws = QWidget(self.content_container)
        ws_lay = QVBoxLayout(ws); ws_lay.setContentsMargins(0, 0, 0, 0); ws_lay.setSpacing(10)
        self.fleet_banner = FleetTargetBanner(toast_mgr=self.toast_manager, parent=ws, auto_start=auto_start)
        ws_lay.addWidget(self.fleet_banner)

        split = QHBoxLayout(); split.setSpacing(14)
        left = QWidget(ws); left.setMinimumWidth(360)
        ll = QVBoxLayout(left); ll.setContentsMargins(0, 0, 0, 0); ll.setSpacing(12)
        self.posture_card = PostureControlCard(left); self.motion_card = MotionDpadCard(left)
        ll.addWidget(self.posture_card); ll.addWidget(self.motion_card, 1)

        right = QFrame(ws); right.setProperty("homeCard", True); right.setMinimumWidth(420)
        rl = QVBoxLayout(right); rl.setContentsMargins(14, 12, 14, 12); rl.setSpacing(10)
        self.dance_card = DanceLibraryCard(
            target_resolver=lambda: (self.fleet_banner.get_effective_selected_robots(), self.fleet_banner.get_targets_map()), parent=right,
        )
        self.log_monitor = CommandLogMonitor(toast_mgr=self.toast_manager, parent=right)
        rl.addWidget(self.dance_card); rl.addWidget(self.log_monitor, 1)
        split.addWidget(left, 9); split.addWidget(right, 11)
        ws_lay.addLayout(split, 1)
        self.set_workspace_widget(ws)

        self.teleop_binder = HomeTeleopBinder(
            self, self.posture_card, self.motion_card, self._resolve_teleop_bundle,
            is_active=self._is_control_teleop_active, toast_mgr=self.toast_manager,
            ctrl_shortcut_handler=self.fleet_banner.handle_shortcut_key, parent=self,
        )
        self.fleet_banner.healthUpdated.connect(self.update_fleet_status)
        self.fleet_banner.selectionChanged.connect(self._on_fleet_selection_changed)
        self.fleet_banner.fleetChanged.connect(lambda _f: self.motion_card.set_target_prefix(self.fleet_banner.get_command_prefix_text()))
        self.fleet_banner.terminalLog.connect(self.log_monitor.append_log)
        self.teleop_binder.terminalLog.connect(self.log_monitor.append_log)
        self.dance_card.terminalLog.connect(self.log_monitor.append_log)
        self.teleop_binder.healthRefreshRequested.connect(lambda: self.fleet_banner.refresh_fleet_health(True))
        self.dance_card.danceTriggered.connect(lambda cmd, _a, _l: self.teleop_binder.send_command(cmd))
        self.dance_card.backendFleetSyncReceived.connect(self._on_dance_backend_sync)

        self.motion_card.set_target_prefix(self.fleet_banner.get_command_prefix_text())
        self.log_monitor.append_log("system", "[SYSTEM] 机器人群控控制台已就绪（Wi-Fi 局域网 HTTP 通信模式）。")
        if auto_start and (eff := self.fleet_banner.get_effective_selected_robots()):
            self.dance_card.schedule_sync(eff, self.fleet_banner.get_targets_map())

    def _is_control_teleop_active(self) -> bool:
        return (not self._closing) and self.isVisible() and (not self.blocking_overlay.isVisible())

    def _resolve_teleop_bundle(self) -> Tuple[str, str, Dict[str, Any]]:
        eff = self.fleet_banner.get_effective_selected_robots()
        tmap = self.fleet_banner.get_targets_map()
        first_ip = str((tmap.get(eff[0]) or {}).get("ip") or "") if eff else ""
        return ",".join(eff), first_ip, tmap

    def _on_fleet_selection_changed(self, selected: List[str]) -> None:
        self.motion_card.set_target_prefix(self.fleet_banner.get_command_prefix_text())
        self.dance_card.schedule_sync(selected, self.fleet_banner.get_targets_map())

    def _on_dance_backend_sync(self, fleet_list: Any, rebound_map: Any) -> None:
        if self.fleet_banner._saving_selection_count == 0:
            changed, _ = self.fleet_banner._state.apply_backend_sync(fleet_list, rebound_map=rebound_map)
            if changed:
                self.fleet_banner.render_target_cards()

    def set_workspace_widget(self, widget: QWidget) -> None:
        if self._workspace_widget is widget:
            return
        if self._workspace_widget is not None:
            self.content_lay.removeWidget(self._workspace_widget)
            self._workspace_widget.setParent(None)
        self._workspace_widget = widget
        self.content_lay.addWidget(widget, 1)

    def set_wizard_handler(self, handler: Optional[Callable[[int], None]]) -> None:
        self._wizard_handler = handler

    def set_ops_handler(self, handler: Optional[Callable[[str], None]]) -> None:
        self._ops_handler = handler

    def open_wizard(self, step: int = 1) -> None:
        self.settings_popover.hide()
        self.openWizardRequested.emit(int(step))
        if self._wizard_handler is not None:
            self._wizard_handler(int(step))
            return
        if self._wizard_modal is None:
            self._wizard_modal = DeploymentWizardModal(toast_mgr=self.toast_manager, parent=self)
            self._wizard_modal.statusChanged.connect(self.poll_status_once)
            self._wizard_modal.licenseDeployed.connect(self.refresh_license_status)
            self._wizard_modal.completedAndReturnRequested.connect(lambda: self.fleet_banner.refresh_fleet_health(False))
        self._wizard_modal.open_modal(step=int(step))

    def open_ops_tab(self, tab_id: str = "tab-robots") -> None:
        self.settings_popover.hide()
        normalized = _TAB_ALIASES.get(str(tab_id or "tab-robots").strip(), str(tab_id or "tab-robots").strip())
        self.openOpsTabRequested.emit(normalized)
        if self._ops_handler is not None:
            self._ops_handler(normalized); return
        if self._ops_modal is None:
            self._ops_modal = OpsCenterModal(fleet_banner=self.fleet_banner, toast_mgr=self.toast_manager, parent=self)
            self._ops_modal.licenseDeployed.connect(self.refresh_license_status)
            self._ops_modal.statusChanged.connect(self.poll_status_once)
            self._ops_modal.danceUpdated.connect(self.dance_card.refresh_now)
        self._ops_modal.open_tab(normalized)

    def open_studio_window(self, initial_page: str = "choreography") -> None:
        self.settings_popover.hide()
        try:
            from src.services.studio_launcher import launch_studio_window

            ok, msg = launch_studio_window(initial_page=initial_page)
            self.toast_manager.show_toast(
                msg or "正在启动舞台编导控制台...",
                "success" if ok else "warning",
            )
        except Exception as exc:
            _logger.error("唤起舞台编导窗口失败: %s", exc, exc_info=True)
            self.toast_manager.show_toast("启动舞台编导服务通信异常", "error")

    def _on_toggle_settings_menu(self) -> None:
        if self.settings_popover.toggle_below(self.navbar.settings_button):
            self.refresh_license_status()

    def start_status_monitor(self) -> None:
        if not self._closing:
            self._status_timer.start()
            QTimer.singleShot(0, self.poll_status_once)

    def stop_status_monitor(self) -> None:
        self._status_timer.stop()

    def poll_status_once(self) -> None:
        if self._closing or self._status_poll_inflight:
            return
        self._status_poll_inflight = True
        run_in_background(
            get_status_snapshot_op,
            on_done=self._on_status_snapshot,
            on_error=lambda _err: setattr(self, "_status_poll_inflight", False),
        )

    def _on_status_snapshot(self, res: Any) -> None:
        self._status_poll_inflight = False
        if self._closing or not isinstance(res, dict):
            return
        connected = bool(res.get("connected"))
        prev = self._last_connected_state
        self._last_connected_state = connected

        if not self._fleet_status_override:
            if connected:
                self.navbar.set_connection_status("connected", "已连接")
            elif res.get("ssh_connected"):
                self.navbar.set_connection_status("warning", "维护模式已连")
            elif res.get("auto_detecting") or res.get("auto_connect_enabled"):
                self.navbar.set_connection_status("connecting", "连接中...")
            else:
                self.navbar.set_connection_status("disconnected", "未连接")

        if connected and prev is not True:
            self.refresh_license_status()
        if "has_license" in res:
            self.settings_popover.update_license_display(res)
        self.statusSnapshotUpdated.emit(dict(res))

    def update_fleet_status(self, online_count: int, total_count: int) -> None:
        """Apply multi-robot online/total counter parity onto the navbar pill."""
        self._fleet_status_override = True
        self.navbar.update_fleet_status(online_count, total_count)
        connected = online_count > 0
        prev = self._last_connected_state
        self._last_connected_state = connected
        if connected and prev is not True:
            self.refresh_license_status()

    def refresh_license_status(self) -> None:
        if self._closing: return
        if not self._last_connected_state:
            self.settings_popover.update_license_display({"connected": False}); return
        if self._license_poll_inflight: return
        self._license_poll_inflight = True
        run_in_background(get_license_status_op, on_done=self._on_license_result, on_error=lambda _e: setattr(self, "_license_poll_inflight", False))

    def _on_license_result(self, res: Any) -> None:
        self._license_poll_inflight = False
        if self._closing or not isinstance(res, dict): return
        self.settings_popover.update_license_display(res); self.licenseStatusUpdated.emit(dict(res))

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closing = True; self.stop_status_monitor(); get_ai_log_reporter().stop()
        self.teleop_binder.cleanup(); self.dance_card.cleanup(); self.fleet_banner.cleanup()
        self.settings_popover.hide(); self.settings_popover.close()
        self.blocking_overlay.cleanup(); self.toast_manager.cleanup()
        if self._wizard_modal is not None: self._wizard_modal.close()
        if self._ops_modal is not None: self._ops_modal.close()
        from src.services.studio_launcher import close_studio_window
        close_studio_window()
        super().closeEvent(event)
