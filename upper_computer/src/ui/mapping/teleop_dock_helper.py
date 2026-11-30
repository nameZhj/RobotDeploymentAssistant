# @file: src/ui/mapping/teleop_dock_helper.py
# @brief: Shared Qt keyboard/pad teleop bridge, window key event filter, and SLAM PCD persistence helper.
# @exports: TeleopQtBridge, MappingKeyEventFilter, persist_slam_pcd_map

from __future__ import annotations

import threading
from typing import Callable, Dict, List, Optional
from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QLineEdit, QPlainTextEdit, QTextEdit

from src.core.paths import get_paths
from src.domain.map_entities import PcdMapEntity
from src.math.map_stage_transform import resolve_pcd_floor_leveling
from src.persistence.pcd_grid_generator import generate_occupancy_grid_png
from src.persistence.pcd_parser import PcdPointCloud, load_pcd
from src.protocol.teleop_control import TELEOP_TICK_INTERVAL_MS, TeleopKeyController, normalize_qt_key
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import run_in_background
from src.ui.design_system.u_buttons import UButton


class TeleopQtBridge(QObject):
    """Drives 5Hz QTimer and homepage-identical keyboard/pad state transitions for TeleopMappingDock."""

    def __init__(
        self,
        state: StudioStateService,
        is_mapping_active: Callable[[], bool],
        is_input_focused: Callable[[], bool],
        pad_buttons: Dict[str, UButton],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.state = state
        self._is_active = is_mapping_active
        self._is_input_focused = is_input_focused
        self._pad_buttons = pad_buttons
        self._teleop_lock = threading.Lock()
        self._cmd_gen: int = 0
        self._tick_in_flight: bool = False
        self.ctrl = TeleopKeyController()
        self.timer = QTimer(self)
        self.timer.setInterval(TELEOP_TICK_INTERVAL_MS)
        self.timer.timeout.connect(self._send_active_tick)

    def _set_btn_active(self, tok: str, active: bool) -> None:
        btn = self._pad_buttons.get(tok)
        if btn is not None and tok != "Space":
            btn.set_variant("primary" if active else "default")

    def _run_tick_batch_async(self, cmds: List[str]) -> None:
        if not cmds or self._tick_in_flight:
            return
        gen = self._cmd_gen
        self._tick_in_flight = True

        def _bg():
            try:
                with self._teleop_lock:
                    for c in cmds:
                        if gen != self._cmd_gen:
                            return (True, "")
                        ok, msg = self.state.slam_client.send_teleop_command(c)
                        if not ok:
                            return (False, msg)
                    return (True, "")
            finally:
                self._tick_in_flight = False

        run_in_background(
            _bg,
            on_done=lambda res: self.state.notify(res[1], "warn") if not res[0] else None,
            on_error=lambda err: self.state.notify(f"遥控指令异常: {err.splitlines()[0]}", "warn"),
        )

    def send_cmd_async(self, cmd_str: str, movement_tick: bool = False) -> None:
        if movement_tick and self._tick_in_flight:
            return
        gen = self._cmd_gen
        if movement_tick:
            self._tick_in_flight = True

        def _bg():
            try:
                with self._teleop_lock:
                    if movement_tick and gen != self._cmd_gen:
                        return (True, "")
                    return self.state.slam_client.send_teleop_command(cmd_str)
            finally:
                if movement_tick:
                    self._tick_in_flight = False

        run_in_background(
            _bg,
            on_done=lambda res: self.state.notify(res[1], "warn") if not res[0] else None,
            on_error=lambda err: self.state.notify(f"遥控指令异常: {err.splitlines()[0]}", "warn"),
        )

    def send_stop_async(self, emergency: bool) -> None:
        self._cmd_gen += 1

        def _bg():
            with self._teleop_lock:
                return self.state.slam_client.send_teleop_stop(emergency=emergency)

        run_in_background(
            _bg,
            on_done=lambda res: self.state.notify(res[1], "warn") if not res[0] else None,
            on_error=lambda err: self.state.notify(f"遥控停止异常: {err.splitlines()[0]}", "warn"),
        )

    def _send_active_tick(self) -> None:
        if not self._is_active():
            self.release_all(send_stop=False)
            return
        cmds = self.ctrl.current_tick_commands()
        if len(cmds) == 1:
            self.send_cmd_async(cmds[0], movement_tick=True)
        elif cmds:
            self._run_tick_batch_async(cmds)

    def handle_key_press(self, key_code: int, text: str = "", is_repeat: bool = False, bypass_focus_check: bool = False) -> bool:
        if (not bypass_focus_check and self._is_input_focused()) or not self._is_active():
            return False
        tok = normalize_qt_key(key_code, text)
        res = self.ctrl.key_press(tok, is_repeat=is_repeat)
        if not res["handled"]:
            return False
        if is_repeat:
            return True
        self._set_btn_active(tok, True)
        if res["emergency_stop"]:
            self.timer.stop()
            for k in list(self._pad_buttons):
                self._set_btn_active(k, False)
            self.send_stop_async(emergency=True)
            return True
        if res["kind"] == "one_shot":
            for cmd in res["commands"]:
                self.send_cmd_async(cmd)
            return True
        self._send_active_tick()
        if not self.timer.isActive():
            self.timer.start()
        return True

    def handle_key_release(self, key_code: int, text: str = "", is_repeat: bool = False) -> bool:
        if self._is_input_focused():
            return False
        tok = normalize_qt_key(key_code, text)
        res = self.ctrl.key_release(tok, is_repeat=is_repeat)
        if not res["handled"]:
            return False
        self._set_btn_active(tok, False)
        if res["stop_timer"]:
            self.timer.stop()
        if res["send_soft_stop"] and self._is_active():
            self.send_stop_async(emergency=False)
        return True

    def release_all(self, send_stop: bool = True) -> None:
        self._cmd_gen += 1
        self.timer.stop()
        had = self.ctrl.clear()
        for k in list(self._pad_buttons):
            self._set_btn_active(k, False)
        if send_stop and had and self._is_active():
            self.send_stop_async(emergency=False)


class MappingKeyEventFilter(QObject):
    """App-level key interceptor active only while NavigationMapPage is visible & mapping."""

    def __init__(self, page, dock, parent: Optional[QObject] = None) -> None:
        super().__init__(parent or page)
        self._page = page
        self._dock = dock

    def eventFilter(self, _obj, event) -> bool:
        et = event.type()
        if et == QEvent.Type.WindowDeactivate:
            self._dock.release_all_teleop_keys(send_stop=True)
            return False
        if not self._page.isVisible() or not self._dock.is_mapping_active():
            return False
        win = self._page.window()
        if win is not None and not win.isActiveWindow():
            return False
        if QApplication.activeModalWidget() is not None or isinstance(
            QApplication.focusWidget(), (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)
        ):
            if not self._dock.key_bridge.ctrl.is_idle() or self._dock.key_bridge.timer.isActive():
                self._dock.release_all_teleop_keys(send_stop=True)
            return False
        if et == QEvent.Type.KeyPress:
            if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier):
                return False
            return self._dock.handle_key_press(event.key(), event.text(), is_repeat=event.isAutoRepeat())
        if et == QEvent.Type.KeyRelease:
            return self._dock.handle_key_release(event.key(), event.text(), is_repeat=event.isAutoRepeat())
        return False


def persist_slam_pcd_map(state: StudioStateService, name: str) -> tuple[PcdMapEntity, PcdPointCloud]:
    """Finish mapping on lower computer, exit nav mode, download .pcd, and index dense grid PNG (worker-safe)."""
    out_pcd = state.slam_client.save_live_map(name)
    cloud = load_pcd(out_pcd, max_points=250000)
    png = get_paths().pcd_cache_dir / f"{out_pcd.stem}_grid_v2.png"
    lvl = resolve_pcd_floor_leveling(out_pcd)
    grid = generate_occupancy_grid_png(cloud, png, level_tf=lvl)
    ent = PcdMapEntity(
        name=out_pcd.stem, file_path=str(out_pcd), file_size=out_pcd.stat().st_size,
        point_count=cloud.header.points, grid_png_path=grid.png_path,
        resolution=grid.resolution, origin_x=grid.origin_x, origin_y=grid.origin_y,
    )
    saved = state.map_repo.upsert_map(ent)
    return saved, cloud
