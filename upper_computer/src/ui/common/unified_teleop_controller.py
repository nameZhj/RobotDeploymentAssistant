# @file: src/ui/common/unified_teleop_controller.py
# @brief: Unified Qt 5Hz teleop controller & key filter matching homepage parallel non-blocking G1 HTTP command semantics.
# @exports: UnifiedQtTeleopController, UnifiedTeleopKeyFilter, clear_stray_input_focus

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from PySide6.QtCore import QObject, QTimer, Signal

from src.core.diag_logger import log_diag_event
from src.protocol.teleop_bridge import dispatch_teleop_command, dispatch_teleop_stop
from src.protocol.teleop_control import (
    TELEOP_ROTATION_KEYS, TELEOP_TICK_INTERVAL_MS, TELEOP_TRANSLATION_KEYS,
    TeleopKeyController, TeleopSessionSequencer, normalize_qt_key, parse_teleop_command,
)
from src.ui.common.teleop_key_filter import UnifiedTeleopKeyFilter, clear_stray_input_focus


class UnifiedQtTeleopController(QObject):
    """Homepage-identical dual-track parallel 5Hz HTTP teleop controller without global QThreadPool blocking."""

    errorOccurred = Signal(str)

    def __init__(
        self, http_client: Any, target_resolver: Callable[[], Tuple[str, str]], is_active: Callable[[], bool],
        is_input_focused: Callable[[], bool] = lambda: False, pad_buttons: Optional[Dict[str, Any]] = None,
        active_variant: str = "primary", exit_nav_on_posture: bool = False,
        on_frame_sent: Optional[Callable[[str], None]] = None, parent: Optional[QObject] = None,
        target_bundle_resolver: Optional[Callable[[], Tuple[str, str, Dict[str, Any]]]] = None,
        is_mapping_active: Callable[[], bool] = lambda: False, use_shared_bridge: bool = True,
        on_emergency_stop: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent)
        self._http, self._target_resolver, self._is_active = http_client, target_resolver, is_active
        self._target_bundle_resolver, self._is_mapping_active = target_bundle_resolver, is_mapping_active
        self._use_shared_bridge, self._is_input_focused = bool(use_shared_bridge), is_input_focused
        self._on_emergency_stop = on_emergency_stop
        self._pad_groups: List[Tuple[Dict[str, Any], str]] = [(pad_buttons, active_variant)] if pad_buttons else []
        self._exit_nav, self._on_frame_sent = bool(exit_nav_on_posture), on_frame_sent
        self._pool: Optional[ThreadPoolExecutor] = ThreadPoolExecutor(max_workers=12, thread_name_prefix="TeleopHTTP")
        self._stop_pool: Optional[ThreadPoolExecutor] = ThreadPoolExecutor(max_workers=4, thread_name_prefix="TeleopStop")
        self._shutting_down = False
        self._cmd_gen, self._seq = 0, TeleopSessionSequencer()
        self._track_busy: Dict[str, bool] = {"translation": False, "rotation": False}
        self._track_gen: Dict[str, int] = {"translation": 0, "rotation": 0}
        self._track_started: Dict[str, float] = {"translation": 0.0, "rotation": 0.0}
        self.ctrl = TeleopKeyController()
        self.timer = QTimer(self); self.timer.setInterval(TELEOP_TICK_INTERVAL_MS)
        self.timer.timeout.connect(self._send_active_tick)
        self.destroyed.connect(self.shutdown)

    def rearm(self) -> None:
        """Restore worker thread pool when a hidden Studio window is shown again."""
        if self._shutting_down or self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=12, thread_name_prefix="TeleopHTTP")
            self._shutting_down = False
        if self._stop_pool is None:
            self._stop_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="TeleopStop")
        self._cmd_gen += 1
        self._track_busy = {"translation": False, "rotation": False}

    def attach_pad_buttons(self, buttons: Dict[str, Any], variant: str = "primary") -> None:
        self.detach_pad_buttons(buttons); self._pad_groups.append((buttons, variant))

    def detach_pad_buttons(self, buttons: Dict[str, Any]) -> None:
        self._pad_groups = [(b, v) for (b, v) in self._pad_groups if b is not buttons]

    def _resolve_bundle(self) -> Tuple[str, str, Dict[str, Any]]:
        if self._target_bundle_resolver is not None:
            return self._target_bundle_resolver()
        tid, ip = self._target_resolver()
        ctid, cip = (tid or "A").strip().upper(), (ip or "").strip()
        return ctid, cip, ({ctid: {"ip": cip}} if cip else {})

    def _submit(self, fn: Callable[[], None]) -> None:
        if self._shutting_down or self._pool is None:
            self.rearm()
        try:
            if self._pool is not None:
                self._pool.submit(fn)
        except RuntimeError:
            self._shutting_down = True; self.rearm()
            if self._pool is not None:
                self._pool.submit(fn)

    def _submit_stop(self, fn: Callable[[], None]) -> None:
        if self._shutting_down or self._stop_pool is None:
            self.rearm()
        try:
            if self._stop_pool is not None:
                self._stop_pool.submit(fn)
        except RuntimeError:
            self._stop_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="TeleopStop")
            self._stop_pool.submit(fn)

    def _is_track_busy(self, track: str) -> bool:
        if self._track_busy.get(track) and (time.monotonic() - self._track_started.get(track, 0.0)) > 1.5:
            self._track_busy[track] = False
        return bool(self._track_busy.get(track))

    def _set_btn_active(self, tok: str, active: bool) -> None:
        if tok == "Space":
            return
        for buttons, variant in list(self._pad_groups):
            if (btn := buttons.get(tok)) is not None:
                try:
                    btn.set_variant(variant if active else "default")
                except RuntimeError:
                    pass

    def _clear_all_pad_buttons(self) -> None:
        for buttons, _ in list(self._pad_groups):
            for k in list(buttons):
                self._set_btn_active(k, False)

    def _dispatch_cmd(
        self, tid: str, ip: str, tmap: Dict[str, Any], cmd_str: str, exit_nav: Optional[bool],
        timeout_s: Optional[float], notify_fail: bool, teleop_meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        try:
            res = dispatch_teleop_command(
                tid, cmd_str, robot_ip=ip, targets_map=tmap, exit_nav=exit_nav, teleop_meta=teleop_meta,
                mapping_active=bool(self._is_mapping_active()), timeout_override=timeout_s,
                direct_http=None if self._use_shared_bridge else self._http,
            )
            ok, sc, msg = bool(res.get("ok")), int(res.get("status_code") or 0), str(res.get("msg") or "")
            if ok and self._on_frame_sent is not None:
                self._on_frame_sent(f"{tid}|{cmd_str}")
            elif not ok and (notify_fail or sc):
                log_diag_event("TELEOP_HTTP_FAIL", f"{tid}|{cmd_str} -> {msg}", target=tid)
                self.errorOccurred.emit(f"遥控指令 {cmd_str} 下发失败: {msg}")
        except Exception as ex:
            if notify_fail:
                self.errorOccurred.emit(f"遥控指令异常: {ex}")

    def _send_track_cmd(self, track: str, cmd_str: str, force: bool = False) -> None:
        if not force and self._is_track_busy(track):
            return
        tid, ip, tmap = self._resolve_bundle()
        if not ip and not tmap:
            if force:
                self.errorOccurred.emit("请先添加并配置机器人设备地址")
            return
        gen, tmeta = self._cmd_gen, self._seq.next_meta()
        self._track_gen[track] += 1; tgen = self._track_gen[track]
        self._track_busy[track], self._track_started[track] = True, time.monotonic()

        def _bg() -> None:
            try:
                if gen == self._cmd_gen:
                    self._dispatch_cmd(tid, ip, tmap, cmd_str, False, 1.8, force, teleop_meta=tmeta)
            finally:
                if self._track_gen.get(track) == tgen:
                    self._track_busy[track] = False

        self._submit_stop(_bg)

    def send_cmd_async(self, cmd_str: str, movement_tick: bool = False) -> None:
        if cmd_str.strip().upper() == "STOP":
            self.send_stop_async(emergency=False); return
        tid, ip, tmap = self._resolve_bundle()
        if not ip and not tmap:
            self.errorOccurred.emit("请先添加并配置机器人设备地址"); return
        cmd, _ = parse_teleop_command(cmd_str)
        exit_nav = None if self._use_shared_bridge else bool(self._exit_nav and cmd in ("STAND", "GAIT"))
        self._submit(lambda: self._dispatch_cmd(tid, ip, tmap, cmd_str, exit_nav, 2.0 if movement_tick else None, not movement_tick))

    def send_stop_async(self, emergency: bool = False) -> None:
        self._cmd_gen += 1
        for trk in ("translation", "rotation"):
            self._track_gen[trk] += 1; self._track_busy[trk] = False
        tid, ip, tmap = self._resolve_bundle()
        if not ip and not tmap:
            return
        gen, tmeta = self._cmd_gen, self._seq.next_meta()
        log_diag_event("TELEOP_INPUT", f"send_stop emergency={emergency}", session=tmeta["teleop_session"], seq=tmeta["teleop_seq"], target=tid)

        def _bg() -> None:
            try:
                if not emergency and gen != self._cmd_gen:
                    return
                res = dispatch_teleop_stop(
                    tid, emergency=emergency, robot_ip=ip, targets_map=tmap, teleop_meta=tmeta,
                    direct_http=None if self._use_shared_bridge else self._http,
                )
                ok, msg = bool(res.get("ok")), str(res.get("msg") or "")
                if self._on_frame_sent is not None and ok:
                    self._on_frame_sent(f"{tid}|{'STOP->STAND' if emergency else 'STOP'}")
                elif not ok:
                    self.errorOccurred.emit(msg or ("急停失败" if emergency else "STOP 下发失败"))
            except Exception as ex:
                self.errorOccurred.emit(f"遥控停止异常: {ex}")

        self._submit_stop(_bg)

    def _send_active_tick(self) -> None:
        if not self._is_active():
            self.release_all(send_stop=False); return
        if self.ctrl.active_translation and (cmd := TELEOP_TRANSLATION_KEYS.get(self.ctrl.active_translation[-1])):
            self._send_track_cmd("translation", cmd, force=False)
        if self.ctrl.active_rotation and (cmd := TELEOP_ROTATION_KEYS.get(self.ctrl.active_rotation[-1])):
            self._send_track_cmd("rotation", cmd, force=False)

    def _handle_key_event(
        self, is_press: bool, key_code: int, text: str = "", is_repeat: bool = False,
        bypass_focus_check: bool = False, native_vk: int = 0, native_scan_code: int = 0,
    ) -> bool:
        if not bypass_focus_check and self._is_input_focused():
            return False
        if is_press and not self._is_active():
            return False
        tok = normalize_qt_key(key_code, text, native_vk=native_vk, native_scan_code=native_scan_code)
        src = "pad" if bypass_focus_check else "key"
        if not is_press:
            res = self.ctrl.key_release(tok, is_repeat=is_repeat)
            if not res["handled"]:
                return False
            self._set_btn_active(tok, False)
            log_diag_event("TELEOP_INPUT", f"release src={src} tok={tok}", stop=res["send_soft_stop"], active=self.ctrl.active_tokens())
            if res["stop_timer"]:
                self.timer.stop()
            if res["send_soft_stop"] and self._is_active():
                self.send_stop_async(emergency=False)
            return True
        res = self.ctrl.key_press(tok, is_repeat=is_repeat)
        if not res["handled"] or is_repeat:
            return bool(res["handled"])
        self._set_btn_active(tok, True)
        log_diag_event("TELEOP_INPUT", f"press src={src} tok={tok}", key_code=key_code, active=self.ctrl.active_tokens())
        if res["emergency_stop"]:
            self.timer.stop(); self._clear_all_pad_buttons()
            if self._on_emergency_stop is not None:
                self._cmd_gen += 1
                for trk in ("translation", "rotation"):
                    self._track_gen[trk] += 1; self._track_busy[trk] = False
                self._on_emergency_stop()
            else:
                self.send_stop_async(emergency=True)
            return True
        if res["kind"] == "one_shot":
            for cmd in res["commands"]:
                self.send_cmd_async(cmd, movement_tick=False)
            return True
        if res["kind"] == "translation" and (cmd := TELEOP_TRANSLATION_KEYS.get(tok)):
            self._send_track_cmd("translation", cmd, force=True)
        elif res["kind"] == "rotation" and (cmd := TELEOP_ROTATION_KEYS.get(tok)):
            self._send_track_cmd("rotation", cmd, force=True)
        if not self.timer.isActive():
            self.timer.start()
        return True

    def handle_key_press(
        self, key_code: int, text: str = "", is_repeat: bool = False, bypass_focus_check: bool = False,
        native_vk: int = 0, native_scan_code: int = 0,
    ) -> bool:
        return self._handle_key_event(True, key_code, text, is_repeat, bypass_focus_check, native_vk, native_scan_code)

    def handle_key_release(
        self, key_code: int, text: str = "", is_repeat: bool = False, bypass_focus_check: bool = False,
        native_vk: int = 0, native_scan_code: int = 0,
    ) -> bool:
        return self._handle_key_event(False, key_code, text, is_repeat, bypass_focus_check, native_vk, native_scan_code)

    def release_all(self, send_stop: bool = True) -> None:
        self._cmd_gen += 1; self.timer.stop(); had = self.ctrl.clear()
        if had:
            log_diag_event("TELEOP_INPUT", f"release_all send_stop={send_stop}", session=self._seq.session_id)
        self._clear_all_pad_buttons()
        if send_stop and had and self._is_active():
            self.send_stop_async(emergency=False)

    def shutdown(self, _=None) -> None:
        if not self._shutting_down:
            self._shutting_down = True; self.timer.stop()
            if self._pool is not None:
                self._pool.shutdown(wait=False, cancel_futures=True); self._pool = None
            if self._stop_pool is not None:
                self._stop_pool.shutdown(wait=False, cancel_futures=True); self._stop_pool = None
