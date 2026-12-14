# @file: src/ui/home/ops_tab_env_license.py
# @brief: Merged Ops Center tab placing compact License Management on top and full-stretch Environment Precheck below.
# @exports: OpsTabEnvLicense

from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QVBoxLayout, QWidget

from src.ui.home.ops_tab_license import OpsTabLicense
from src.ui.home.ops_tab_precheck import OpsTabPrecheck


class OpsTabEnvLicense(QWidget):
    """Combined Ops Center page rendering License Management above full-height Environment Precheck."""

    licenseDeployed = Signal()

    def __init__(
        self,
        toast_mgr: Optional[Any] = None,
        target_ip_getter: Optional[Callable[[], str]] = None,
        target_ctx_getter: Optional[Callable[[], dict]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._closing_flag = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        self.license_panel = OpsTabLicense(toast_mgr=toast_mgr, embedded=True, target_ip_getter=target_ip_getter, target_ctx_getter=target_ctx_getter, parent=self)
        self.precheck_panel = OpsTabPrecheck(toast_mgr=toast_mgr, embedded=False, target_ip_getter=target_ip_getter, target_ctx_getter=target_ctx_getter, parent=self)
        self.precheck_panel.setMinimumHeight(200)
        self.license_panel.licenseDeployed.connect(self._on_license_deployed)

        lay.addWidget(self.license_panel, 0)
        lay.addWidget(self.precheck_panel, 1)

    @property
    def _closing(self) -> bool:
        return self._closing_flag

    @_closing.setter
    def _closing(self, value: bool) -> None:
        flag = bool(value)
        self._closing_flag = flag
        self.precheck_panel._closing = flag
        self.license_panel._closing = flag

    def _on_license_deployed(self) -> None:
        self.licenseDeployed.emit()
        if not self._closing_flag:
            self.precheck_panel.run_precheck()

    def fix_item(self, key: str) -> None:
        self.precheck_panel.fix_item(key)

    def reset_for_target_change(self) -> None:
        self.license_panel.reset_for_target_change()
        self.precheck_panel.reset_for_target_change()

    def on_activated(self) -> None:
        self.license_panel.on_activated()
        self.precheck_panel.on_activated()

    def on_deactivated(self) -> None:
        self.license_panel.on_deactivated()
        self.precheck_panel.on_deactivated()

    def cleanup(self) -> None:
        self._closing = True
        self.license_panel.cleanup()
        self.precheck_panel.cleanup()
