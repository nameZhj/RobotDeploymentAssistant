# @file: src/ui/shell/app_shell_window.py
# @brief: Master main window shell with 32px UTitlebar, 4-page QStackedWidget, 28px UStatusBar, and GUI-thread event bus bridge.
# @exports: StudioAppShell

from __future__ import annotations

import logging
import os
from typing import Any, Callable, Dict, List, Optional, Tuple
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QStackedWidget, QVBoxLayout, QWidget

from src.core.event_bus import StudioEvent, Subscription
from src.core.settings import get_settings
from src.protocol.teleop_bridge import dispatch_global_estop_all
from src.services import PlaybackCoordinator, StudioStateService
from src.ui.common.async_task import run_in_background
from src.ui.common.teleop_key_filter import _is_text_input_widget
from src.ui.design_system.tokens import C_TEXT_2
from src.ui.design_system.brand_assets import load_brand_app_icon
from src.ui.design_system.u_dialog import show_alert_dialog
from src.ui.design_system.ugc_v3_qss import build_ugc_v3_stylesheet
from src.ui.shell.fleet_live_pose_coordinator import FleetLivePoseCoordinator
from src.ui.shell.global_status_monitor import GlobalStatusMonitor
from src.ui.shell.global_teleop_manager import GlobalTeleopManager
from src.ui.shell.shortcut_manager import ShortcutManager
from src.ui.shell.studio_fleet_bar import StudioFleetBar
from src.ui.shell.u_statusbar import UStatusBar
from src.ui.shell.u_titlebar import PAGE_DEFS, UTitlebar

logger = logging.getLogger(__name__)


class _EventBusBridge(QObject):
    """Marshals StudioEventBus.publish() calls made from worker threads onto the GUI thread."""

    _invoke = Signal(object)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._invoke.connect(self._run, Qt.ConnectionType.QueuedConnection)

    def submit(self, fn: Callable[[], None]) -> None:
        self._invoke.emit(fn)

    def _run(self, fn: Callable[[], None]) -> None:
        fn()


class StudioAppShell(QMainWindow):
    """Canonical desktop application shell hosting all 4 studio pages."""

    def __init__(
        self,
        serial_manager: Optional[Any] = None,
        dance_updater: Optional[Any] = None,
        ssh_channel: Optional[Any] = None,
        initial_page: str = "choreography",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("StudioAppShell")
        cfg = get_settings()
        self.setWindowTitle(cfg.app_title)
        if not (icon := load_brand_app_icon()).isNull(): self.setWindowIcon(icon)
        self.resize(cfg.ui_layout.default_width, cfg.ui_layout.default_height)
        self.setMinimumSize(cfg.ui_layout.min_width, cfg.ui_layout.min_height)
        self.setStyleSheet(build_ugc_v3_stylesheet())

        self.state = StudioStateService(
            serial_manager=serial_manager,
            dance_updater=dance_updater,
            ssh_channel=ssh_channel,
        )
        self.playback = PlaybackCoordinator(self.state, self)
        self._page_widgets: Dict[str, QWidget] = {}
        self._modal_hooks: Dict[str, Callable[[], None]] = {}
        self._bus_callback_pairs: Tuple[Tuple[StudioEvent, Callable[[Any], None]], ...] = ()
        self._bus_subscriptions: List[Subscription] = []
        self._active_page: str = initial_page

        # Worker threads (HTTP callbacks, background tasks) publish through this bridge so that
        # every Qt widget is only ever touched from the GUI thread that owns it.
        self._bus_bridge = _EventBusBridge(self)
        self.state.bus.set_dispatcher(self._bus_bridge.submit)

        central = QWidget(self)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.titlebar = UTitlebar(central)
        self.fleet_bar = StudioFleetBar(self.state, central)
        self.stack = QStackedWidget(central)
        self.statusbar = UStatusBar(version=cfg.version, parent=central)
        self.status_monitor = GlobalStatusMonitor(self.state, self.statusbar, self)
        self.live_pose_coordinator = FleetLivePoseCoordinator(self.state, self)
        self.global_teleop = GlobalTeleopManager(self.state, self, parent=self)
        self.state.global_teleop = self.global_teleop

        root_layout.addWidget(self.titlebar)
        root_layout.addWidget(self.fleet_bar)
        root_layout.addWidget(self.stack, 1)
        root_layout.addWidget(self.statusbar)
        self.setCentralWidget(central)

        self._init_default_pages(); self._wire_signals(); self._bind_shortcuts()
        self.switch_page(initial_page); self.live_pose_coordinator.start(); self.fleet_bar.start()
        self._refresh_statusbar()

    def _init_default_pages(self) -> None:
        for key, title in PAGE_DEFS:
            placeholder = QWidget(self.stack)
            l = QVBoxLayout(placeholder)
            lbl = QLabel(f"{title} ({key}) — Ready", placeholder)
            lbl.setStyleSheet(f"color: {C_TEXT_2}; font-size: 14px; padding: 24px;")
            l.addWidget(lbl)
            self._page_widgets[key] = placeholder
            self.stack.addWidget(placeholder)

    def set_page_widget(self, page_key: str, widget: QWidget) -> None:
        """Replace a stacked page slot cleanly without breaking outer shell references."""
        if (old := self._page_widgets.get(page_key)) is not None:
            idx = self.stack.indexOf(old); self.stack.removeWidget(old); old.deleteLater(); self.stack.insertWidget(max(0, idx), widget)
        else:
            self.stack.addWidget(widget)
        self._page_widgets[page_key] = widget
        if self.titlebar._tab_buttons.get(page_key) and self.titlebar._tab_buttons[page_key].isChecked():
            self.stack.setCurrentWidget(widget)

    def register_modal_hook(self, hook_name: str, callback: Callable[[], None]) -> None:
        self._modal_hooks[hook_name] = callback

    def switch_page(self, page_key: str) -> None:
        widget = self._page_widgets.get(page_key)
        if widget is None:
            page_key = "choreography"
            widget = self._page_widgets.get(page_key)
        if widget is not None:
            self.stack.setCurrentWidget(widget)
            self.titlebar.set_active_page(page_key)
        self._active_page = page_key
        self.global_teleop.set_mapping_exclusive(page_key == "mapping")
        self.global_teleop.set_solo_scope_active(page_key == "choreography")
        self._sync_teleop_mode_ui()

    def _sync_teleop_mode_ui(self) -> None:
        summary, tone = self.global_teleop.active_target_summary()
        self.fleet_bar.set_teleop_mode_hint(summary, tone, visible=(self.global_teleop.is_mapping_exclusive() or self.global_teleop._single_exclusive))
        self.titlebar.btn_teleop.setToolTip(f"全局键盘遥控（当前: {summary}）")

    def _wire_signals(self) -> None:
        self.titlebar.pageSelected.connect(self.switch_page)
        self.titlebar.deviceOverviewClicked.connect(lambda: self._invoke_hook("device_overview"))
        self.titlebar.sceneMenuClicked.connect(lambda: self._invoke_hook("stage_size"))
        self.titlebar.teleopToggleRequested.connect(self.global_teleop.set_active)
        self.global_teleop.activeChanged.connect(self.titlebar.set_teleop_active)
        self.global_teleop.targetChanged.connect(self._sync_teleop_mode_ui)
        self.fleet_bar._fleetChangedSignal.connect(self._sync_teleop_mode_ui)
        self.global_teleop.emergencyStopRequested.connect(self._trigger_global_estop)
        self.global_teleop.activeChanged.connect(
            lambda on: self._space_shortcut.setEnabled(not on) if getattr(self, "_space_shortcut", None) is not None else None
        )
        self.titlebar.helpMenuClicked.connect(self._show_help_dialog)
        self.statusbar.initPointsClicked.connect(lambda: self._invoke_hook("init_points"))

        from src.services.task_chain_normalizer import active_chain_node_label
        self.playback.timeChanged.connect(
            lambda t: self.statusbar.set_timecode(
                t, self.state.effective_playback_duration() or self.state.total_duration(),
                active_chain_node_label(self.state.blocks, t, is_playing=self.playback.is_playing),
            )
        )
        # 急停回原点：services 层仅复位，HTTP 指令由 UI 层在后台线程下发（分层单向依赖）
        self.playback.stoppedToOrigin.connect(self._dispatch_stop_to_origin_http)
        self._subscribe_bus_events()

    def _subscribe_bus_events(self) -> None:
        """(Re)register the six shell-level bus listeners, keeping Subscription handles for closeEvent (R-8)."""
        if not self._bus_callback_pairs:
            self._bus_callback_pairs = (
                (StudioEvent.SCENE_CHANGED, lambda _p: self._refresh_statusbar()),
                (StudioEvent.TRACKS_UPDATED, lambda _p: self._refresh_statusbar()),
                (StudioEvent.TIMELINE_UPDATED, lambda _p: self._refresh_statusbar()),
                (StudioEvent.INIT_POINTS_UPDATED, lambda p: self._refresh_statusbar(p)),
                (StudioEvent.STATUS_NOTIFICATION, self._on_status_notice),
                (StudioEvent.PAGE_NAVIGATION_REQUESTED, lambda k: self.switch_page(str(k))),
            )
        self._bus_subscriptions = [
            self.state.bus.subscribe(topic, cb) for topic, cb in self._bus_callback_pairs
        ]

    def _trigger_global_estop(self) -> None:
        self.global_teleop.release_all(send_stop=False); self.playback.pause()
        self._dispatch_estop_op(dispatch_global_estop_all, "全局急停已下发（可按 1 解锁站立或点击复位急停）", "warn", "正在向全部在线机器人下发全局急停...")

    def rearm_event_flow(self) -> None:
        """Re-arm the GUI-thread dispatcher, shell subscriptions and telemetry listener for window reuse (R-1)."""
        self._subscribe_bus_events(); self.state.bus.set_dispatcher(self._bus_bridge.submit)
        self.global_teleop.rearm(); self.state.reload_all()
        self.state.bus.publish(StudioEvent.TRACKS_UPDATED, None); self.live_pose_coordinator.start(); self.fleet_bar.start()
        if not self.state.callback_listener.is_running:
            try: self.state.callback_listener.start()
            except Exception as ex: logger.error(f"遥测回调监听器重启失败: {ex}", exc_info=True)

    def _dispatch_estop_op(self, fn: Callable[[], Dict[str, Any]], label: str, ok_tone: str, busy_text: str) -> None:
        run_in_background(
            fn,
            on_done=lambda res: self.state.notify(f"{label}：{res.get('ok_count', 0)}/{res.get('total_count', 0)} 台确认", ok_tone if res.get("ok") else "danger"),
            on_error=lambda err: self.state.notify(f"{label}异常: {err.splitlines()[0]}", "danger"),
            busy_text=busy_text, notifier=self.state.notify,
        )

    def _on_space_shortcut(self) -> None:
        if _is_text_input_widget(QApplication.focusWidget()):
            return
        if self._active_page in ("mapping", "monitoring"):
            self._trigger_global_estop()
        else:
            self.playback.toggle_play()

    def _bind_shortcuts(self) -> None:
        sm = ShortcutManager(self)
        self._space_shortcut = sm.register("Space", self._on_space_shortcut)
        sm.register("Ctrl+Z", lambda: self._run_undo(redo=False))
        sm.register("Ctrl+Y", lambda: self._run_undo(redo=True))
        sm.register("Ctrl+S", lambda: self._invoke_hook("save_all"))
        for idx, (key, _) in enumerate(PAGE_DEFS, 1):
            sm.register(f"Ctrl+{idx}", lambda k=key: self.switch_page(k))

    def _run_undo(self, redo: bool) -> None:
        desc = self.state.undo_stack.redo() if redo else self.state.undo_stack.undo()
        if desc:
            verb = "重做" if redo else "撤销"
            self.state.notify(f"已{verb}: {desc}", "ok")

    def _dispatch_stop_to_origin_http(self) -> None:
        """Wi-Fi HTTP 原地停止指令的 UI 层后台下发（订阅 playback.stoppedToOrigin）。"""
        if not self.state.tracks:
            return
        run_in_background(
            lambda: self.state.stop_all_robots_and_return_origin_http(return_to_origin=False),
            on_done=self._on_stop_http_done,
            on_error=lambda err: self.state.notify(f"停止指令下发异常: {err.splitlines()[0]}", "warn"),
            busy_text="正在向全队下发原地停止指令...",
            notifier=self.state.notify,
        )

    def _on_stop_http_done(self, results: object) -> None:
        rows = results if isinstance(results, list) else []
        ok_cnt = sum(1 for r in rows if isinstance(r, dict) and r.get("ok"))
        if rows:
            self.state.notify(f"原地停止指令下发完成：{ok_cnt}/{len(rows)} 台响应", "ok" if ok_cnt == len(rows) else "warn")

    def _invoke_hook(self, name: str) -> None:
        fn = self._modal_hooks.get(name)
        if fn is not None:
            fn()

    def _refresh_statusbar(self, init_preset_name: object = None) -> None:
        from src.services.task_chain_normalizer import active_chain_node_label
        music_name = os.path.basename(self.state.scene.audio_path) if self.state.scene.audio_path else ""
        init_txt = str(init_preset_name) if isinstance(init_preset_name, str) and init_preset_name else ""
        self.statusbar.set_scene_summary(self.state.scene.name, len(self.state.tracks), music_name, init_txt)
        self.statusbar.set_timecode(
            self.state.playhead_s,
            self.state.effective_playback_duration() or self.state.total_duration(),
            active_chain_node_label(self.state.blocks, self.state.playhead_s, is_playing=self.playback.is_playing),
        )

    def _on_status_notice(self, payload: object) -> None:
        if isinstance(payload, dict):
            self.statusbar.set_notification(str(payload.get("text", "")), str(payload.get("tone", "info")))

    def _show_help_dialog(self) -> None:
        show_alert_dialog(
            self,
            "使用说明与快捷键",
            "【通用快捷键】Space：编排/队形页预演播放暂停；建图/监测页或开启全局遥控后触发全队急停 | Ctrl+S：保存工程 | Ctrl+Z/Y：撤销/重做 | Ctrl+1..4：切换工作区\n"
            "【全局遥控】点击右上角「启动遥控 / 关闭遥控」后，可在任意界面使用 W/A/S/D/Q/E/空格/1/2 控制机器人。\n"
            "【舞蹈编排】在舞台点击「绘制轨迹」后左键落点、右键完成保存，按 Esc 可切回选择模式拖拽机器人初始站位。\n"
            "【遥控建图】在「遥控建图」支持建图、自由旋转校准舞台方向、已有地图管理与 2D/3D 预览。\n"
            "【表演监测】在「表演监测」执行一键演出（开始/暂停/继续/急停）、重定位及 2D 地图指点前往。",
            confirm_text="我知道了",
            tone="info",
        )

    def closeEvent(self, event) -> None:
        self.global_teleop.suspend_for_hide()
        self.status_monitor.stop()
        self.fleet_bar.stop()
        self.live_pose_coordinator.stop()
        self.playback.pause()
        # R-8：退订壳层全局总线订阅，避免窗口销毁后旧死回调残留中断其余监听者（复用路径由 rearm_event_flow 重挂）
        for sub in self._bus_subscriptions:
            self.state.bus.unsubscribe(sub.topic, sub.callback)
        self._bus_subscriptions = []
        self.state.bus.clear_dispatcher()
        self.state.callback_listener.stop()
        super().closeEvent(event)
