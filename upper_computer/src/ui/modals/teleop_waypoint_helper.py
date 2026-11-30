# @file: src/ui/modals/teleop_waypoint_helper.py
# @brief: Modal teleop-waypoint helper providing WASD/QE 5Hz teleop + live localization pose capture for TrajectoryEditorModal.
# @exports: TeleopWaypointPanel

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QTextEdit, QVBoxLayout, QWidget

from src.core.event_bus import StudioEvent
from src.protocol.teleop_control import TELEOP_TICK_INTERVAL_MS, TeleopKeyController, normalize_qt_key, parse_teleop_command
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import run_in_background
from src.ui.design_system.tokens import C_CARD, C_TEXT_2, FONT_MONO, LINE
from src.ui.design_system.u_buttons import UButton
from src.ui.design_system.u_inputs import USelect
from src.ui.mapping.nav_live_poller import NavLiveStreamWorker

_INPUT_TYPES = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)
_BLOCK_MODS = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier


class _ModalTeleopKeyFilter(QObject):
    """Modal-scoped W/S/A/D/Q/E/Space key filter safe alongside editable text/number fields."""

    def __init__(self, owner: QDialog, panel: "TeleopWaypointPanel") -> None:
        super().__init__(owner)
        self._owner, self._panel = owner, panel

    def eventFilter(self, _obj: QObject, event: QEvent) -> bool:
        if not self._panel.is_active():
            return False
        et = event.type()
        if et == QEvent.Type.WindowDeactivate:
            self._panel.release_all_keys()
            return False
        if et not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return False
        modal = QApplication.activeModalWidget()
        if modal is not None and modal is not self._owner:
            return False
        if isinstance(QApplication.focusWidget(), _INPUT_TYPES):
            return False
        ke = event if isinstance(event, QKeyEvent) else None
        if ke is None or (ke.modifiers() & _BLOCK_MODS):
            return False
        tok = normalize_qt_key(ke.key(), ke.text())
        if not tok:
            return False
        return self._panel.handle_key_press(tok, ke.isAutoRepeat()) if et == QEvent.Type.KeyPress else self._panel.handle_key_release(tok, ke.isAutoRepeat())


class TeleopWaypointPanel(QWidget):
    """Embedded teleop pad + live SSE localization capture panel inside TrajectoryEditorModal."""

    livePoseChanged = Signal(object, str)
    markPointRequested = Signal(float, float, float)
    activeChanged = Signal(bool)

    def __init__(self, state: StudioStateService, owner: QDialog, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.state, self._owner = state, owner
        self.live_worker = NavLiveStreamWorker(state.http_rpc, self)
        self.live_worker.set_cloud_enabled(False)
        self.live_worker.liveStateReceived.connect(self._on_live_state)
        self.live_worker.streamStatusChanged.connect(self._on_stream_status)
        self._teleop = TeleopKeyController()
        self._timer = QTimer(self)
        self._timer.setInterval(TELEOP_TICK_INTERVAL_MS)
        self._timer.timeout.connect(self._on_tick)
        self._key_filter = _ModalTeleopKeyFilter(owner, self)
        self._active = self._tick_in_flight = False
        self._cmd_gen, self._active_tid, self._active_ip = 0, "A", ""
        self._latest_pose: Optional[Tuple[float, float, float]] = None
        self._latest_leveled_z: Optional[float] = None
        self._pad_buttons: Dict[str, UButton] = {}
        self._build_ui()
        self.hide()

    @property
    def latest_leveled_z(self) -> Optional[float]:
        return self._latest_leveled_z

    def _build_ui(self) -> None:
        self.setObjectName("TeleopWpPanel")
        self.setStyleSheet(f"QWidget#TeleopWpPanel {{ background: {C_CARD}; border: 1px solid {LINE}; border-radius: 6px; }}")
        lay = QVBoxLayout(self); lay.setContentsMargins(8, 8, 8, 8); lay.setSpacing(6)
        top = QHBoxLayout(); top.setSpacing(6)
        self.target_sel = USelect([], self); self.target_sel.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.target_sel.currentIndexChanged.connect(self._on_target_changed)
        self.pose_lbl = QLabel("位置获取中...", self)
        self.pose_lbl.setStyleSheet(f"color: {C_TEXT_2}; font-family: {FONT_MONO}; font-size: 11px;")
        top.addWidget(self.target_sel, 1); top.addWidget(self.pose_lbl, 2); lay.addLayout(top)

        pad = QGridLayout(); pad.setSpacing(4)
        for r, c, label, tok in [
            (0, 0, "Q\n左转", "q"), (0, 1, "W\n前进", "w"), (0, 2, "E\n右转", "e"),
            (1, 0, "A\n左移", "a"), (1, 1, "Space\n急停", "Space"), (1, 2, "D\n右移", "d"), (2, 1, "S\n后退", "s"),
        ]:
            btn = UButton(label, variant="danger" if tok == "Space" else "default", size="xs", parent=self)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus); btn.setFixedHeight(36)
            btn.pressed.connect(lambda t=tok: self.handle_key_press(t, False))
            if tok != "Space":
                btn.released.connect(lambda t=tok: self.handle_key_release(t, False))
            self._pad_buttons[tok] = btn; pad.addWidget(btn, r, c)
        lay.addLayout(pad)

        act = QHBoxLayout(); act.setSpacing(6)
        self.mark_btn = UButton("打点", variant="primary", size="sm", parent=self)
        self.mark_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.mark_btn.setEnabled(False)
        self.mark_btn.setToolTip("等待获取到当前机器人定位后即可打点"); self.mark_btn.clicked.connect(self._on_mark_clicked)
        self.exit_btn = UButton("退出遥控", variant="default", size="sm", parent=self)
        self.exit_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus); self.exit_btn.clicked.connect(self.stop_teleop)
        act.addWidget(self.mark_btn, 2); act.addWidget(self.exit_btn, 1); lay.addLayout(act)
        self.reload_targets()

    def is_active(self) -> bool:
        return self._active

    def reload_targets(self) -> None:
        cur = self.target_sel.current_data()
        items = [(f"机器人 {t.target_id}", (str(t.target_id or "A").upper(), t.robot_ip.strip())) for t in self.state.tracks if getattr(t, "robot_ip", "").strip()]
        self.target_sel.blockSignals(True)
        self.target_sel.clear()
        for label, data in (items or [("未配置机器人", ("A", ""))]):
            self.target_sel.addItem(label, data)
        if cur:
            self.target_sel.set_current_data(cur)
        self.target_sel.blockSignals(False)

    def _selected_target(self) -> Tuple[str, str]:
        d = self.target_sel.current_data()
        return (str(d[0] or "A").upper(), str(d[1] or "").strip()) if isinstance(d, tuple) and len(d) == 2 else ("A", "")

    def set_active(self, active: bool) -> bool:
        if active:
            return self.start_teleop()
        self.stop_teleop()
        return True

    def start_teleop(self) -> bool:
        self.reload_targets()
        tid, ip = self._selected_target()
        if not ip:
            self.state.notify("请先添加并配置机器人连接", "warn"); self._active = False; self.activeChanged.emit(False); return False
        for fw in (self._owner.focusWidget(), QApplication.focusWidget()):
            if fw is not None:
                fw.clearFocus()
        self._teleop.clear(); self._sync_pad_highlights()
        self._active, self._active_tid, self._active_ip = True, tid, ip
        self._apply_stage_pose(self.state.live_poses.get_stage_pose(tid))
        self.show()
        if (app := QApplication.instance()) is not None:
            app.removeEventFilter(self._key_filter); app.installEventFilter(self._key_filter)
        run_in_background(lambda: self._prepare_teleop_and_loc(ip), on_done=self._on_gait_ready)
        self.live_worker.start_stream(ip); self.activeChanged.emit(True)
        return True

    def _apply_stage_pose(self, pose_t: Optional[Tuple[float, float, float]]) -> None:
        if pose_t is None:
            self._latest_pose = None
            self._latest_leveled_z = None
            self.mark_btn.setEnabled(False)
            self.pose_lbl.setText("位置获取中...")
            self.livePoseChanged.emit(None, "")
            return
        sx, sy, syaw = pose_t
        self._latest_pose = (round(sx, 3), round(sy, 3), round(syaw, 4))
        self._latest_leveled_z = self.state.live_poses.get_robot_leveled_z(self._active_tid, default=None)
        self.pose_lbl.setText(f"X:{sx:.2f} Y:{sy:.2f} 朝向:{math.degrees(syaw):.0f}°")
        self.mark_btn.setEnabled(True)
        self.livePoseChanged.emit(self._latest_pose, f"实机 {self._active_tid}")

    def _prepare_teleop_and_loc(self, ip: str) -> Any:
        resp = self.state.http_rpc.ensure_localization(ip, prepare_posture=True, allow_interrupt_mapping=True)
        return self.state.http_rpc.ensure_gait(ip) if getattr(resp, "status_code", 0) == 404 else resp

    def stop_teleop(self) -> None:
        was_active = self._active or self.isVisible()
        self._active = False; self.release_all_keys()
        if (app := QApplication.instance()) is not None:
            app.removeEventFilter(self._key_filter)
        self.live_worker.stop_stream()
        self._latest_pose = None; self._latest_leveled_z = None; self.mark_btn.setEnabled(False); self.pose_lbl.setText("位置获取中..."); self.hide()
        self.livePoseChanged.emit(None, "")
        if was_active:
            self.activeChanged.emit(False)

    def _on_target_changed(self, _idx: int) -> None:
        if not self._active:
            return
        self.release_all_keys()
        tid, ip = self._selected_target()
        if not ip:
            self.stop_teleop()
            return
        self._active_tid, self._active_ip = tid, ip
        self._apply_stage_pose(self.state.live_poses.get_stage_pose(tid))
        run_in_background(lambda: self._prepare_teleop_and_loc(ip), on_done=self._on_gait_ready)
        self.live_worker.start_stream(ip)

    def _on_gait_ready(self, res: Any) -> None:
        if self._active and res is not None and not getattr(res, "ok", True):
            self.state.notify("定位或步态未就绪，请检查机器人状态", "warn")

    def _on_stream_status(self, ok: bool, _msg: str) -> None:
        if self._active and self._active_ip:
            self.state.bus.publish(StudioEvent.GLOBAL_STATUS_UPDATED, {"ip": self._active_ip, "online": bool(ok), "has_pose": self._latest_pose is not None, "locating": bool(ok and self._latest_pose is None)})

    def _on_live_state(self, st: Dict[str, Any]) -> None:
        if not self._active:
            return
        pose_t = self.state.live_poses.update_from_sse(self._active_tid, self._active_ip, st)
        if pose_t is not None:
            self._apply_stage_pose(pose_t)

    def _on_mark_clicked(self) -> None:
        if self._latest_pose is not None:
            self.markPointRequested.emit(*self._latest_pose)

    def handle_key_press(self, key_token: str, is_repeat: bool = False) -> bool:
        if not self._active or not (res := self._teleop.key_press(key_token, is_repeat=is_repeat))["handled"]:
            return False
        self._sync_pad_highlights()
        if res["emergency_stop"]:
            self._cmd_gen += 1
            self._timer.stop()
            if self._active_ip:
                ip = self._active_ip
                run_in_background(lambda: self.state.http_rpc.send_stop(ip, emergency=True))
            return True
        if res["start_timer"] and not self._timer.isActive():
            self._timer.start()
        if res["commands"]:
            self._send_commands(res["commands"], self._cmd_gen)
        return True

    def handle_key_release(self, key_token: str, is_repeat: bool = False) -> bool:
        if not (res := self._teleop.key_release(key_token, is_repeat=is_repeat))["handled"]:
            return False
        self._sync_pad_highlights()
        if res["stop_timer"]:
            self._timer.stop()
        if res["send_soft_stop"]:
            self._send_soft_stop()
        return True

    def release_all_keys(self) -> None:
        self._timer.stop()
        had_active = self._teleop.clear()
        self._sync_pad_highlights()
        if had_active:
            self._send_soft_stop()

    def _sync_pad_highlights(self) -> None:
        active = set(self._teleop.active_tokens())
        for tok, btn in self._pad_buttons.items():
            if tok != "Space":
                btn.set_variant("accent" if tok in active else "default")

    def _on_tick(self) -> None:
        if not self._active or self._teleop.is_idle():
            self._timer.stop()
            return
        if (cmds := self._teleop.current_tick_commands()) and not self._tick_in_flight:
            self._tick_in_flight = True
            self._send_commands(cmds, self._cmd_gen, track_tick=True)

    def _send_commands(self, cmds: List[str], gen: int, track_tick: bool = False) -> None:
        tid, ip = self._active_tid, self._active_ip
        if not ip:
            if track_tick:
                self._tick_in_flight = False
            return
        def _send() -> None:
            for c in cmds:
                if gen == self._cmd_gen:
                    cmd, params = parse_teleop_command(c)
                    self.state.http_rpc.send_command(ip, tid, cmd, params)
        def _done(_r=None) -> None:
            if track_tick:
                self._tick_in_flight = False
        run_in_background(_send, on_done=_done, on_error=_done)

    def _send_soft_stop(self) -> None:
        self._cmd_gen += 1
        if (ip := self._active_ip):
            run_in_background(lambda: self.state.http_rpc.send_stop(ip, emergency=False))
