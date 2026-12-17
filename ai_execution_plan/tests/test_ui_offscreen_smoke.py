# @file: ai_execution_plan/tests/test_ui_offscreen_smoke.py
# @brief: Headless QT_QPA_PLATFORM=offscreen instantiation and anti-crush geometry smoke tests for Wizard and Ops Center.

from __future__ import annotations

import os
import pathlib
import sys
import unittest
import warnings

os.environ["QT_QPA_PLATFORM"] = "offscreen"

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
UPPER_DIR = str(REPO_ROOT / "upper_computer")
if UPPER_DIR not in sys.path:
    sys.path.insert(0, UPPER_DIR)

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from src.ui.home.ops_center_modal import OpsCenterModal
from src.ui.home.wizard_modal import DeploymentWizardModal
from src.ui.mapping.nav_live_poller import NavLiveStreamWorker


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
            self.assertGreaterEqual(c._btn_connect.height(), 30)
            self.assertEqual(c._btn_connect.text(), "连接")
            self.assertFalse(hasattr(c, "_btn_lora_connect"))
            self.assertFalse(hasattr(c, "_btn_auto"))
            self.assertFalse(hasattr(c, "_btn_scan_connect"))
            self.assertGreaterEqual(c.scan_combo.height(), 30)
            c.render_scan_results([{"ip": "192.168.31.62", "port": 8090, "device_type": "机器人节点"}])
            self.assertEqual(c.scan_combo.currentData(), "192.168.31.62")
            self.assertEqual(c.host_input.text(), "192.168.31.62")
            self.assertEqual(c.port_spin.value(), 22)
            c._on_lora_ports_loaded([])
            self.assertEqual(c.lora_combo.currentData(), "")
            c._on_lora_ports_loaded([{"port": "COM6", "is_ch340": True}])
            self.assertEqual(c.lora_combo.currentData(), "COM6")
            self.assertGreaterEqual(modal.step1_page.wifi_card._btn_connect.height(), 28)
            self.assertFalse(hasattr(modal.step1_page, "precheck_panel"))
            self.assertFalse(any(lbl.property("homeBadge") for lbl in modal.step1_page.findChildren(type(c.nic_badge))))
            self.assertGreaterEqual(modal.step1_page.wifi_card.ap_list.height(), 140)
            self.assertGreaterEqual(modal.step1_page.wifi_card.ssid_input.height(), 30)
            self.assertIn("QWidget#WizFieldWrap", modal.step1_page.wifi_card._static_extra_wrap.styleSheet())
            self.assertIn("QWidget#WizFieldWrap", modal.step1_page.wifi_card._static_ip_wrap.styleSheet())
            self.assertEqual(modal.step1_page.wifi_card.ssid_input.styleSheet(), "")

            modal.go_to_step(2, auto_trigger=False)
            self._app.processEvents()
            self.assertTrue(hasattr(modal.step3_page, "precheck_panel"))
            self.assertTrue(modal.step3_page.precheck_panel.isVisible())
            self.assertGreaterEqual(modal.step3_page.precheck_panel.height(), 180)
            self.assertTrue(hasattr(modal.step3_page.precheck_panel, "precheckCompleted"))
            self.assertTrue(hasattr(modal.step3_page, "_on_precheck_completed"))

            # Switch across remaining wizard steps without triggering remote network actions
            modal.go_to_step(3, auto_trigger=False)
            self._app.processEvents()
            modal.go_to_step(4, auto_trigger=False)
            self._app.processEvents()
            r_page = modal.step5_page
            self.assertFalse(r_page.btn_enter.isEnabled())
            r_page.apply_readiness_result({"ready": False, "first_fix_step": 3, "summary": "缺少授权", "checks": []})
            self.assertFalse(r_page.btn_enter.isEnabled())
            self.assertTrue(r_page.btn_goto_fix.isVisible())
            self.assertEqual(r_page._title_lbl.text(), "部署尚未就绪")
            r_page.apply_readiness_result({"ready": True, "first_fix_step": 0, "summary": "全部通过", "checks": []})
            self.assertTrue(r_page.btn_enter.isEnabled())
            self.assertFalse(r_page.btn_goto_fix.isVisible())
            self.assertEqual(r_page._title_lbl.text(), "机器人环境部署就绪")
            modal.go_to_step(1, auto_trigger=False)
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

    def test_nav_live_stream_worker_shutdown_emits_no_disconnect_warning(self) -> None:
        worker = NavLiveStreamWorker()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            worker.shutdown()
            worker.shutdown()
        runtime_warns = [w for w in caught if issubclass(w.category, RuntimeWarning)]
        self.assertEqual(runtime_warns, [])

    def test_wifi_ap_list_clearing_spawns_no_orphan_top_level_windows(self) -> None:
        modal = DeploymentWizardModal()
        try:
            modal.show()
            ap_list = modal.step1_page.wifi_card.ap_list
            ap_list.set_scan_data([{"ssid": "NetA", "signal": 80, "band": "5GHz", "security": "WPA2", "is_5ghz": True}])
            ap_list.set_scanning(True)
            ap_list.set_scan_data([])
            ap_list.set_scanning(True)
            orphans = [
                type(w).__name__
                for w in self._app.topLevelWidgets()
                if w.windowType() == Qt.WindowType.Window and w.windowTitle() == ""
            ]
            self.assertEqual(orphans, [])
        finally:
            modal.close()
            self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
