# @file: src/ui/home/wizard_step1_merged.py
# @brief: Merged Deployment Wizard Step 1 combining robot connection/discovery and automatic environment precheck.
# @exports: WizardStep1ConnectPrecheck

from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QScrollArea, QVBoxLayout, QWidget

from backend.ssh_client import ssh_manager
from src.ui.home.wizard_ssh_wifi_card import WizardSshWifiCard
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

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
        body = QWidget(scroll)
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 4, 0)
        bl.setSpacing(10)

        self.connect_panel = WizardStep1Connect(
            toast_mgr=toast_mgr,
            target_ip_getter=target_ip_getter,
            target_ctx_getter=target_ctx_getter,
            embedded=True,
            parent=body,
        )
        self.wifi_card = WizardSshWifiCard(toast_mgr=toast_mgr, parent=body)
        self.precheck_panel = WizardStep2Precheck(
            toast_mgr=toast_mgr,
            target_ip_getter=target_ip_getter,
            embedded=True,
            parent=body,
        )
        self.precheck_panel.setMinimumHeight(185)

        bl.addWidget(self.connect_panel, 0)
        bl.addWidget(self.wifi_card, 0)
        bl.addWidget(self.precheck_panel, 1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.btn_next = QPushButton("下一步：镜像与自启", self)
        self.btn_next.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next.setProperty("homeBtn", "primary")
        self.btn_next.clicked.connect(self.nextRequested.emit)
        footer.addWidget(self.btn_next)
        root.addLayout(footer)

        self.connect_panel.targetConnected.connect(self._on_target_connected)
        self.connect_panel.loraOnlyDetected.connect(self._on_lora_only)
        self.connect_panel.statusChanged.connect(self.statusChanged.emit)
        self.wifi_card.wifiUpgraded.connect(self._on_wifi_upgraded)
        self.precheck_panel.advanceToStepRequested.connect(self.advanceToStepRequested.emit)

    @property
    def _closing(self) -> bool:
        return self.__closing

    @_closing.setter
    def _closing(self, value: bool) -> None:
        flag = bool(value)
        self.__closing = flag
        for attr in ("connect_panel", "precheck_panel", "wifi_card"):
            if hasattr(self, attr):
                getattr(self, attr)._closing = flag

    def _on_target_connected(self, host: str, port: int) -> None:
        self.targetConnected.emit(host, port)
        is_fast = ssh_manager.is_high_speed if ssh_manager.is_connected() else True
        if is_fast:
            self.wifi_card.on_ssh_connected()
        else:
            self.wifi_card.set_expanded(True)
        if not self._closing:
            self.precheck_panel.run_precheck(auto_advance=is_fast, robot_ip=host)

    def _on_wifi_upgraded(self, wifi_ip: str, port: int) -> None:
        if self._closing:
            return
        self.connect_panel.host_input.setText(wifi_ip)
        self.connect_panel.port_spin.setValue(int(port))
        self.targetConnected.emit(wifi_ip, int(port))
        self.precheck_panel.run_precheck(auto_advance=True, robot_ip=wifi_ip)

    def _on_lora_only(self, lora_port: str) -> None:
        if not self._closing:
            self.precheck_panel.show_lora_only_hint(lora_port)

    def on_enter(self, auto_trigger: bool = True) -> None:
        if not ssh_manager.is_connected():
            self.wifi_card.reset_state()
            self.precheck_panel.reset_idle_hint()
        self.connect_panel.on_enter(auto_trigger=auto_trigger)

    def cleanup(self) -> None:
        self._closing = True
        self.connect_panel.cleanup()
        self.wifi_card.cleanup()
        self.precheck_panel.cleanup()
