# @file: src/ui/home/wizard_step1_merged.py
# @brief: Merged Deployment Wizard Step 1 combining robot connection/discovery and automatic environment precheck.
# @exports: WizardStep1ConnectPrecheck

from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from src.ui.home.wizard_step1_connect import WizardStep1Connect
from src.ui.home.wizard_step2_precheck import WizardStep2Precheck


class WizardStep1ConnectPrecheck(QWidget):
    """Unified Step 1 pane: connect to single target then auto-run precheck before advancing to Step 2."""

    nextRequested = Signal()
    advanceToStepRequested = Signal(int, bool)
    targetConnected = Signal(str, int)
    statusChanged = Signal()

    def __init__(
        self,
        toast_mgr: Optional[Any] = None,
        target_ip_getter: Optional[Callable[[], str]] = None,
        target_ctx_getter: Optional[Callable[[], dict]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.__closing = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        self.connect_panel = WizardStep1Connect(
            toast_mgr=toast_mgr,
            target_ip_getter=target_ip_getter,
            target_ctx_getter=target_ctx_getter,
            embedded=True,
            parent=self,
        )
        self.precheck_panel = WizardStep2Precheck(
            toast_mgr=toast_mgr,
            target_ip_getter=target_ip_getter,
            embedded=True,
            parent=self,
        )
        self.precheck_panel.setMinimumHeight(185)

        root.addWidget(self.connect_panel, 0)
        root.addWidget(self.precheck_panel, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.btn_next = QPushButton("下一步：镜像与自启配置", self)
        self.btn_next.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next.setProperty("homeBtn", "primary")
        self.btn_next.clicked.connect(self.nextRequested.emit)
        footer.addWidget(self.btn_next)
        root.addLayout(footer)

        self.connect_panel.targetConnected.connect(self._on_target_connected)
        self.connect_panel.loraOnlyDetected.connect(self._on_lora_only)
        self.connect_panel.statusChanged.connect(self.statusChanged.emit)
        self.precheck_panel.advanceToStepRequested.connect(self.advanceToStepRequested.emit)

    @property
    def _closing(self) -> bool:
        return self.__closing

    @_closing.setter
    def _closing(self, value: bool) -> None:
        flag = bool(value)
        self.__closing = flag
        if hasattr(self, "connect_panel"):
            self.connect_panel._closing = flag
        if hasattr(self, "precheck_panel"):
            self.precheck_panel._closing = flag

    def _on_target_connected(self, host: str, port: int) -> None:
        self.targetConnected.emit(host, port)
        if not self._closing:
            self.precheck_panel.run_precheck(auto_advance=True, robot_ip=host)

    def _on_lora_only(self, lora_port: str) -> None:
        if not self._closing:
            self.precheck_panel.show_lora_only_hint(lora_port)

    def on_enter(self, auto_trigger: bool = True) -> None:
        self.precheck_panel.reset_idle_hint()
        self.connect_panel.on_enter(auto_trigger=auto_trigger)

    def cleanup(self) -> None:
        self._closing = True
        self.connect_panel.cleanup()
        self.precheck_panel.cleanup()
