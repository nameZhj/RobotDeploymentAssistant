# @file: src/ui/home/ops_center_modal.py
# @brief: 6-tab OpsCenterModal shell mirroring #ops-modal with 230px sidebar, tab aliases, and lifecycle dispatch.
# @exports: OPS_TABS, OPS_TAB_ALIASES, OpsCenterModal

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent, QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from src.network.network_constants import WIRED_DEFAULT_ROBOT_IP
from src.services.home_deploy_ops import config_autostart_op
from src.ui.common.async_task import run_in_background
from src.ui.design_system.brand_assets import BRAND_NAME, BRAND_SYMBOL_APRICOT, load_brand_app_icon, make_brand_label
from src.ui.home.home_theme import build_home_stylesheet
from src.ui.home.ops_tab_env_license import OpsTabEnvLicense
from src.ui.home.ops_tab_image import OpsTabImage
from src.ui.home.ops_tab_logs import OpsTabLogs
from src.ui.home.ops_tab_network import OpsTabNetwork
from src.ui.home.ops_tab_robots import OpsTabRobots
from src.ui.home.ops_tab_tutorial import OpsTabTutorial
from src.ui.home.ops_target_bar import OpsTargetBar

OPS_TABS: Tuple[Tuple[str, str], ...] = (
    ("tab-robots", "机器人管理"),
    ("tab-network", "网络管理"),
    ("tab-license", "环境预检与 License"),
    ("tab-image", "舞蹈与镜像管理"),
    ("tab-logs", "实时日志与诊断"),
    ("tab-tutorial", "使用教程与图解"),
)

OPS_TAB_ALIASES: Dict[str, str] = {
    "tab-3d-player": "tab-network",
    "tab-dance-update": "tab-image",
    "tab-precheck": "tab-license",
}


class OpsCenterModal(QDialog):
    """独立运维与调试中心模态窗口，对应 #ops-modal。"""

    licenseDeployed = Signal()
    statusChanged = Signal()
    danceUpdated = Signal()
    tabChanged = Signal(str)

    def __init__(
        self,
        fleet_banner: Optional[Any] = None,
        toast_mgr: Optional[Any] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._fleet_banner, self._toast_mgr, self._closing = fleet_banner, toast_mgr, False
        self.active_tab = "tab-robots"

        self.setObjectName("OpsCenterModal")
        self.setWindowTitle(f"{BRAND_NAME} - 运维与调试中心")
        if not (icon := load_brand_app_icon()).isNull():
            self.setWindowIcon(icon)
        self.setModal(True)
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setMinimumSize(960, 640)
        self.resize(1280, 820)
        self.setStyleSheet(build_home_stylesheet())

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(0)
        self._header_bar = self._build_header(); root.addWidget(self._header_bar)

        body = QWidget(self); body_lay = QHBoxLayout(body); body_lay.setContentsMargins(0, 0, 0, 0); body_lay.setSpacing(0)
        self._sidebar_nav = self._build_sidebar(); body_lay.addWidget(self._sidebar_nav)

        self.stack = QStackedWidget(body)
        self.stack.setStyleSheet("QStackedWidget { background: #132120; }")
        self.tab_robots = OpsTabRobots(fleet_banner=fleet_banner, toast_mgr=toast_mgr, parent=self.stack)
        ctx_getter = self.target_bar.current_context
        self.tab_network = OpsTabNetwork(fleet_banner=fleet_banner, toast_mgr=toast_mgr, target_ip_getter=self.target_bar.current_ip, target_ctx_getter=ctx_getter, parent=self.stack)
        self.tab_env_license = OpsTabEnvLicense(toast_mgr=toast_mgr, target_ip_getter=self.target_bar.current_ip, target_ctx_getter=ctx_getter, parent=self.stack)
        self.tab_license = self.tab_env_license.license_panel
        self.tab_precheck = self.tab_env_license.precheck_panel
        self.tab_image = OpsTabImage(toast_mgr=toast_mgr, target_ip_getter=self.target_bar.current_ip, target_ctx_getter=ctx_getter, parent=self.stack)
        self.tab_logs = OpsTabLogs(toast_mgr=toast_mgr, target_ip_getter=self.target_bar.current_ip, target_ctx_getter=ctx_getter, parent=self.stack)
        self.tab_tutorial = OpsTabTutorial(parent=self.stack)
        self.tab_robots.fleetChanged.connect(lambda: (self.statusChanged.emit(), self.target_bar.reload_options()))
        self.tab_robots.selectOpsTargetRequested.connect(self._on_robot_ops_selected)
        self.target_bar.targetChanged.connect(self._on_ops_target_changed)
        self.tab_network.statusChanged.connect(self.statusChanged.emit)
        self.tab_network.wiredTargetRequested.connect(self._on_wired_target_requested)
        self.tab_env_license.licenseDeployed.connect(self.licenseDeployed.emit)
        self.tab_image.danceUpdated.connect(self.danceUpdated.emit)
        self.tab_image.statusChanged.connect(self.statusChanged.emit)
        self.tab_logs.fixActionRequested.connect(self.handle_diag_fix_action)
        self.tab_logs.fullscreenToggled.connect(self._on_logs_fullscreen)

        self._tab_widgets: Dict[str, QWidget] = {
            "tab-robots": self.tab_robots,
            "tab-network": self.tab_network,
            "tab-license": self.tab_env_license,
            "tab-image": self.tab_image,
            "tab-logs": self.tab_logs,
            "tab-tutorial": self.tab_tutorial,
        }
        for key, _label in OPS_TABS:
            self.stack.addWidget(self._tab_widgets[key])

        stack_wrap = QWidget(body); swl = QVBoxLayout(stack_wrap); swl.setContentsMargins(16, 14, 16, 14); swl.addWidget(self.stack, 1)
        body_lay.addWidget(stack_wrap, 1)
        root.addWidget(body, 1)
        self._update_nav_styles()

    def _build_header(self) -> QFrame:
        bar = QFrame(self)
        bar.setStyleSheet("QFrame { background: #1D302E; border-bottom: 1px solid rgba(255,255,255,24); }")
        hl = QHBoxLayout(bar); hl.setContentsMargins(18, 12, 18, 12); hl.setSpacing(8)
        hl.addWidget(make_brand_label(BRAND_SYMBOL_APRICOT, height_px=20, parent=bar))
        title = QLabel(f"{BRAND_NAME} - 运维与调试中心", bar)
        title.setStyleSheet("font-size: 16px; font-weight: 700; color: #F2F3EA; border: none;")
        hl.addWidget(title); hl.addStretch(1)
        self.target_bar = OpsTargetBar(toast_mgr=self._toast_mgr, parent=bar)
        hl.addWidget(self.target_bar)
        return bar

    def _build_sidebar(self) -> QFrame:
        nav = QFrame(self); nav.setFixedWidth(230)
        nav.setStyleSheet("QFrame { background: #1D302E; border-right: 1px solid rgba(255,255,255,20); }")
        vl = QVBoxLayout(nav); vl.setContentsMargins(12, 14, 12, 14); vl.setSpacing(6)
        self._nav_buttons: List[Tuple[str, QPushButton]] = []
        for key, label in OPS_TABS:
            btn = QPushButton(label, nav); btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=key: self.switch_tab(k, True))
            self._nav_buttons.append((key, btn)); vl.addWidget(btn)
        vl.addStretch(1)
        return nav

    def _build_placeholder(self, key: str, label: str) -> QFrame:
        ph = QFrame(self.stack); ph.setProperty("homeCard", True)
        vl = QVBoxLayout(ph); vl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lb = QLabel(f"{label} ({key})", ph); lb.setStyleSheet("color: #B2C4BC; font-size: 14px;")
        vl.addWidget(lb); return ph

    def _update_nav_styles(self) -> None:
        for key, btn in self._nav_buttons:
            if key == self.active_tab:
                css = "QPushButton { text-align: left; padding: 9px 14px; border-radius: 3px; background: rgba(255, 190, 140, 41); border: 1px solid #FFBE8C; color: #FFBE8C; font-weight: 700; font-size: 13px; }"
            else:
                css = "QPushButton { text-align: left; padding: 9px 14px; border-radius: 3px; background: transparent; border: 1px solid transparent; color: #B2C4BC; font-weight: 500; font-size: 13px; } QPushButton:hover { background: rgba(255,255,255,14); color: #F2F3EA; }"
            btn.setStyleSheet(css)

    @staticmethod
    def resolve_tab_key(tab_key: str) -> str:
        clean = str(tab_key or "tab-robots").strip()
        resolved = OPS_TAB_ALIASES.get(clean, clean)
        valid_keys = {k for k, _ in OPS_TABS}
        return resolved if resolved in valid_keys else "tab-robots"

    def set_tab_widget(self, tab_key: str, widget: QWidget) -> None:
        """Replace a placeholder tab widget (used by Steps 11–13)."""
        key = self.resolve_tab_key(tab_key)
        old = self._tab_widgets.get(key)
        if old is widget:
            return
        idx = self.stack.indexOf(old) if old is not None else -1
        if old is not None:
            self.stack.removeWidget(old); old.hide(); old.deleteLater()
        self._tab_widgets[key] = widget
        if idx >= 0: self.stack.insertWidget(idx, widget)
        else: self.stack.addWidget(widget)
        if self.active_tab == key: self.stack.setCurrentWidget(widget)

    def open_tab(self, tab_key: str = "tab-robots", auto_activate: bool = True) -> str:
        self._closing = False; self.target_bar._closing = False
        for w in self._tab_widgets.values():
            if hasattr(w, "_closing"): w._closing = False
        self.target_bar.reload_options()
        self.target_bar.probe_current(emit_on_resolve=True)
        if not self.isMaximized() and (scr := QGuiApplication.primaryScreen()) is not None:
            geo = scr.availableGeometry()
            if geo.width() > 200 and geo.height() > 200:
                self.resize(min(1480, max(960, int(geo.width() * 0.95))), min(960, max(640, int(geo.height() * 0.90))))
        self.show(); self.raise_(); self.activateWindow()
        return self.switch_tab(tab_key, auto_activate=auto_activate)

    def switch_tab(self, tab_key: str, auto_activate: bool = True) -> str:
        target = self.resolve_tab_key(tab_key)
        old_w = self._tab_widgets.get(self.active_tab)
        if old_w is not None and self.active_tab != target and callable(deact := getattr(old_w, "on_deactivated", None)):
            deact()
        self.active_tab = target
        self._update_nav_styles()
        new_w = self._tab_widgets.get(target)
        if new_w is not None:
            self.stack.setCurrentWidget(new_w)
            if auto_activate and callable(act := getattr(new_w, "on_activated", None)):
                act()
        self.tabChanged.emit(target)
        return target

    def _on_robot_ops_selected(self, rid: str, ip: str, port: int) -> None:
        self.target_bar.select_target(rid, ip, port)
        self._toast(f"已切换独立运维目标: Robot {rid} ({ip or '无 IP'})", "info")

    def _on_wired_target_requested(self, wired_ip: str) -> None:
        clean_ip = (wired_ip or WIRED_DEFAULT_ROBOT_IP).strip()
        if clean_ip == WIRED_DEFAULT_ROBOT_IP:
            self.target_bar.select_target("AUTO", "")
        else:
            self.target_bar.select_target("CUSTOM", clean_ip)

    def _on_ops_target_changed(self, _rid: str, _ip: str, _port: int) -> None:
        if self._closing:
            return
        for k, w in self._tab_widgets.items():
            if k not in ("tab-robots", "tab-tutorial") and callable(rst := getattr(w, "reset_for_target_change", None)):
                rst()
        if self.active_tab in ("tab-robots", "tab-tutorial"):
            return
        cur = self._tab_widgets.get(self.active_tab)
        if cur is not None and callable(act := getattr(cur, "on_activated", None)):
            act()

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None:
            self._toast_mgr.show_toast(msg, kind)

    def _on_logs_fullscreen(self, fs: bool) -> None:
        self._header_bar.setVisible(not fs)
        self._sidebar_nav.setVisible(not fs)

    def handle_diag_fix_action(self, action: str) -> None:
        """Route all 6 smart-diagnostics fix actions matching LogViewer.triggerFix."""
        if action == "fix_ch341":
            self._toast("请通过 LingBridge 在「网络管理」配网，或接入「一键部署向导」检查裸机驱动", "info")
            self.switch_tab("tab-network", True)
        elif action == "goto_license":
            self.switch_tab("tab-license", True)
        elif action == "restart_processes":
            self._toast("正在重启控制进程...", "info")
            self.switch_tab("tab-image", False)
            self.tab_image.proc_card.start_processes()
        elif action == "goto_precheck":
            self.switch_tab("tab-precheck", True)
        elif action == "fix_robot_id":
            ip = self.target_bar.current_ip()
            run_in_background(
                lambda: config_autostart_op("A", robot_ip=ip),
                on_done=lambda r: (self._toast(str((r or {}).get("msg") or "Robot ID 已重置为 A"), "success" if (r or {}).get("success") else "error"), self.tab_logs.fetch_current_logs(False)),
            )
        elif action == "fix_port_conflict":
            self._toast("正在释放 400/4001/4002 端口并重启容器...", "info")
            self.switch_tab("tab-image", False)
            self.tab_image.container_card.start_container()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closing = True; self.target_bar.cleanup()
        self._on_logs_fullscreen(False)
        cur = self._tab_widgets.get(self.active_tab)
        if cur is not None and callable(deact := getattr(cur, "on_deactivated", None)):
            deact()
        for w in self._tab_widgets.values():
            if callable(fn := getattr(w, "cleanup", None)):
                fn()
        super().closeEvent(event)
