# @file: ai_execution_plan/tests/test_ui_offscreen_smoke.py
# @brief: Headless QT_QPA_PLATFORM=offscreen instantiation and anti-crush geometry smoke tests for Wizard and Ops Center.

from __future__ import annotations

import os
import pathlib
import sys
import unittest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
UPPER_DIR = str(REPO_ROOT / "upper_computer")
if UPPER_DIR not in sys.path:
    sys.path.insert(0, UPPER_DIR)

from PySide6.QtWidgets import QApplication
from src.ui.home.ops_center_modal import OpsCenterModal
from src.ui.home.wizard_modal import DeploymentWizardModal


class TestUiOffscreenSmoke(unittest.TestCase):
    _app: QApplication

    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_wizard_step1_layout_no_vertical_crush_when_wifi_expanded(self) -> None:
        modal = DeploymentWizardModal()
        try:
            modal.resize(1120, 760)
            modal.show()
            self._app.processEvents()

            modal.step1_page.wifi_card.set_expanded(True)
            self._app.processEvents()

            c = modal.step1_page.connect_panel
            self.assertGreaterEqual(c.port_spin.height(), 30)
            self.assertEqual(c.port_spin.height(), c.user_input.height())
            self.assertGreaterEqual(c.nic_badge.height(), 26)
            self.assertGreaterEqual(c._btn_static.height(), 30)
            self.assertGreaterEqual(c._btn_auto.height(), 30)
            self.assertGreaterEqual(modal.step1_page.wifi_card._btn_connect.height(), 28)

            # Switch across all wizard steps without triggering remote network actions
            for step in (2, 3, 4, 1):
                modal.go_to_step(step, auto_trigger=False)
                self._app.processEvents()
        finally:
            modal.close()
            self._app.processEvents()

    def test_ops_center_tabs_instantiate_and_switch_cleanly(self) -> None:
        ops = OpsCenterModal()
        try:
            ops.resize(1280, 820)
            ops.show()
            self._app.processEvents()
            self.assertGreaterEqual(ops.target_bar.target_combo.height(), 28)
            for tab_key in ("tab-robots", "tab-network", "tab-license", "tab-image", "tab-logs", "tab-tutorial"):
                ops.switch_tab(tab_key, auto_activate=False)
                self._app.processEvents()
        finally:
            ops.close()
            self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
