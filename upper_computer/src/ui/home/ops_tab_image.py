# @file: src/ui/home/ops_tab_image.py
# @brief: Ops Center Tab 4 (Dance & Docker Image Management) assembling 2x2 cards, 4s active-only poll, and console.
# @exports: OpsTabImage

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Optional

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from src.services.home_deploy_ops import get_container_status_op, list_images_op, run_check_robot_env_stream_op
from src.services.home_task_stream import QtTaskStreamEmitter
from src.ui.common.async_task import run_in_background
from src.ui.home.home_console_strip import ExpandableConsoleStrip
from src.ui.home.ops_dance_hot_update_card import OpsDanceHotUpdateCard
from src.ui.home.ops_docker_cards import OpsContainerIdCard, OpsDockerImageCard, OpsProcessStatusCard


class OpsTabImage(QWidget):
    """Tab 4 mirroring #tab-image (2x2 top grid + ExpandableConsoleStrip)."""

    danceUpdated = Signal()
    statusChanged = Signal()

    def __init__(
        self,
        toast_mgr: Optional[Any] = None,
        target_ip_getter: Optional[Callable[[], str]] = None,
        target_ctx_getter: Optional[Callable[[], Any]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._toast_mgr, self._closing, self._target_ip_getter, self._target_ctx_getter = toast_mgr, False, target_ip_getter, target_ctx_getter
        self._active_env_task: Optional[str] = None
        self._target_seq = 0
        self._emitter = QtTaskStreamEmitter(self)
        self._emitter.lineReceived.connect(self._on_env_line)
        self._emitter.taskFinished.connect(self._on_env_finished)

        self._process_poll_timer = QTimer(self)
        self._process_poll_timer.setInterval(4000)

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(10)
        grid = QHBoxLayout(); grid.setSpacing(12)

        left_col = QWidget(self); ll = QVBoxLayout(left_col); ll.setContentsMargins(0, 0, 0, 0); ll.setSpacing(10)
        self.dance_card = OpsDanceHotUpdateCard(toast_mgr=toast_mgr, target_ip_getter=target_ip_getter, parent=left_col)
        self.proc_card = OpsProcessStatusCard(toast_mgr=toast_mgr, target_ip_getter=target_ip_getter, parent=left_col)
        ll.addWidget(self.dance_card); ll.addWidget(self.proc_card); ll.addStretch(1)

        right_col = QWidget(self); rl = QVBoxLayout(right_col); rl.setContentsMargins(0, 0, 0, 0); rl.setSpacing(10)
        self.image_card = OpsDockerImageCard(toast_mgr=toast_mgr, target_ip_getter=target_ip_getter, parent=right_col)
        self.container_card = OpsContainerIdCard(toast_mgr=toast_mgr, target_ip_getter=target_ip_getter, parent=right_col)
        rl.addWidget(self.image_card); rl.addWidget(self.container_card); rl.addStretch(1)

        grid.addWidget(left_col, 1); grid.addWidget(right_col, 1)
        root.addLayout(grid, 1)

        self.console_strip = ExpandableConsoleStrip(title="执行日志", toast_mgr=toast_mgr, parent=self)
        self.console_strip.append_line("就绪。", "info")
        root.addWidget(self.console_strip)

        self._process_poll_timer.timeout.connect(self.proc_card.check_process_status)
        self.dance_card.logMessage.connect(self.append_log)
        self.dance_card.danceUpdated.connect(self.danceUpdated.emit)
        self.dance_card.processRefreshRequested.connect(self.proc_card.check_process_status)
        self.proc_card.logMessage.connect(self.append_log)
        self.image_card.logMessage.connect(self.append_log)
        self.image_card.refreshRequested.connect(self.load_images)
        self.image_card.loadCompleted.connect(self._on_docker_load_completed)
        self.container_card.logMessage.connect(self.append_log)
        self.container_card.refreshRequested.connect(self.load_images)
        self.container_card.statusChanged.connect(self.statusChanged.emit)

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)

    def append_log(self, msg: str, is_err: bool = False) -> None:
        if self._closing: return
        text = str(msg or "").rstrip("\r\n")
        if not text: return
        ts = datetime.now().strftime("%H:%M:%S")
        if is_err or any(k in text for k in ("ERROR", "failed", "失败", "Permission denied")): lvl = "error"
        elif any(k in text for k in ("WARN", "警告", "warning")): lvl = "warn"
        elif any(k in text for k in ("SUCCESS", "成功", "就绪", "完成")): lvl = "success"
        else: lvl = "info"
        self.console_strip.append_line(f"[{ts}] {text}", lvl)

    def _target_ip(self) -> str: return str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""

    def _is_lora_mode(self) -> bool:
        return bool(self._target_ctx_getter and str((self._target_ctx_getter() or {}).get("transport") or "") == "lora_serial")

    def reset_for_target_change(self) -> None:
        self._target_seq += 1; self._active_env_task = None; self._process_poll_timer.stop()
        self.proc_card.reset_for_target_change(); self.container_card.reset_for_target_change()

    def load_images(self) -> None:
        if self._is_lora_mode():
            return
        tip, seq = self._target_ip(), self._target_seq
        run_in_background(lambda: list_images_op(robot_ip=tip), on_done=lambda r, s=seq: self._on_images_loaded(r, s))

    def _on_images_loaded(self, res: Any, seq: int = 0) -> None:
        if self._closing or (seq and seq != self._target_seq) or not isinstance(res, dict): return
        imgs = res.get("available_images") or res.get("images") or []
        containers = res.get("running_containers") or []
        self.container_card.set_images_and_containers(imgs, containers)

    def check_container_status(self) -> None:
        if self._is_lora_mode():
            return
        tip, seq = self._target_ip(), self._target_seq
        run_in_background(lambda: get_container_status_op(robot_ip=tip), on_done=lambda r, s=seq: (self.container_card.apply_container_status(r) if s == self._target_seq else None))

    def check_process_status(self) -> None:
        if not self._is_lora_mode():
            self.proc_card.check_process_status()

    def _on_docker_load_completed(self) -> None:
        self.load_images()
        self.check_and_fix_environment()

    def check_and_fix_environment(self) -> None:
        self.append_log("正在检测机器人运行环境...", False)
        self._toast("正在检测机器人运行环境...", "info")
        self._active_env_task = run_check_robot_env_stream_op(self._emitter, robot_ip=self._target_ip())

    def _on_env_line(self, tid: str, line: str, is_err: bool) -> None:
        if not self._closing and tid == self._active_env_task: self.append_log(line, is_err)

    def _on_env_finished(self, tid: str, ok: bool, _summary: str) -> None:
        if self._closing or tid != self._active_env_task: return
        self._active_env_task = None
        if ok:
            self._toast("机器人环境检测已完成", "success")
            self.check_container_status(); self.check_process_status(); self.statusChanged.emit()
        else:
            self._toast("环境修复检测发现警告，请查看日志", "warning")

    def on_activated(self) -> None:
        if self._is_lora_mode():
            self._process_poll_timer.stop()
            self.append_log("当前通过 LingBridge 连接，仅支持「网络管理」配网；舞蹈热更新与容器管理请接入有线或无线网络。", True)
            return
        self.load_images()
        self.check_container_status()
        self.check_process_status()
        if not self._process_poll_timer.isActive():
            self._process_poll_timer.start()

    def on_deactivated(self) -> None:
        self._process_poll_timer.stop()
        self.image_card.stop_timers()
        self.proc_card.stop_timers()

    def cleanup(self) -> None:
        self._closing = True
        self._process_poll_timer.stop()
        for c in (self.dance_card, self.proc_card, self.image_card, self.container_card):
            c.cleanup()
