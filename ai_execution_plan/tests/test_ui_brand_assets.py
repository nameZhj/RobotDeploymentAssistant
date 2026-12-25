# @file: ai_execution_plan/tests/test_ui_brand_assets.py
# @brief: Offline regression tests verifying LingCrew brand assets, aspect-locked SVG logos, icons, and legacy icon cleanup.

from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO_ROOT = Path(__file__).resolve().parents[2]
UPPER_DIR = REPO_ROOT / "upper_computer"
if str(UPPER_DIR) not in sys.path:
    sys.path.insert(0, str(UPPER_DIR))

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from src.ui.design_system.brand_assets import (
    BRAND_ICO,
    BRAND_LOCKUP_STAGE,
    BRAND_NAME,
    BRAND_PNG,
    BRAND_SYMBOL_APRICOT,
    load_brand_app_icon,
    render_brand_svg_pixmap,
    resolve_brand_asset,
)
from src.ui.design_system.window_chrome import TITLEBAR_BG, TITLEBAR_BORDER, TITLEBAR_TEXT, hex_to_colorref
from src.ui.home.home_main_window import HomeMainWindow
from src.ui.mapping.navigation_map_page import NavigationMapPage
from src.ui.shell.u_titlebar import UTitlebar
from src.core import paths as paths_mod
from src.services.studio_state_service import StudioStateService
import tempfile


class TestLingCrewBrandAssets(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_brand_assets_exist_and_legacy_icons_removed(self) -> None:
        for name in (BRAND_ICO, BRAND_PNG, BRAND_LOCKUP_STAGE, BRAND_SYMBOL_APRICOT):
            p = resolve_brand_asset(name)
            self.assertIsNotNone(p, name)
            self.assertTrue(p.is_file(), name)
        self.assertFalse((UPPER_DIR / "app_icon.ico").exists())
        self.assertFalse((UPPER_DIR / "assets" / "app_icon.png").exists())
        self.assertFalse(load_brand_app_icon().isNull())

    def test_svg_lockup_renders_locked_aspect_ratio(self) -> None:
        pm_stage = render_brand_svg_pixmap(BRAND_LOCKUP_STAGE, height_px=28, dpr=2.0)
        self.assertIsNotNone(pm_stage)
        self.assertFalse(pm_stage.isNull())
        ratio = pm_stage.width() / pm_stage.height()
        self.assertAlmostEqual(ratio, 688.0 / 116.0, delta=0.15)
        pm_sym = render_brand_svg_pixmap(BRAND_SYMBOL_APRICOT, height_px=20, dpr=2.0)
        self.assertIsNotNone(pm_sym)
        self.assertFalse(pm_sym.isNull())

    def test_windows_and_bars_use_lingcrew_branding(self) -> None:
        home = HomeMainWindow(auto_start_monitor=False)
        bar = UTitlebar()
        try:
            self.assertIn(BRAND_NAME, home.windowTitle())
            self.assertFalse(home.windowIcon().isNull())
            bar.resize(1200, 32)
            bar.show()
            self._app.processEvents()
            self.assertGreater(bar._brand_widget.width(), 80)
            self.assertEqual(
                bar._tab_buttons["choreography"].mapTo(bar, bar._tab_buttons["choreography"].rect().topLeft()).x(),
                bar._brand_widget.width(),
            )
        finally:
            home.close()
            home.deleteLater()
            bar.close()
            bar.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self._app.processEvents()

    def test_packaging_specs_reference_lingcrew_ico(self) -> None:
        for rel in ("ChoreoNexus.spec", "build.bat", "build.ps1", "installer/ChoreoNexus.iss"):
            txt = (UPPER_DIR / rel).read_text(encoding="utf-8")
            self.assertIn("LingCrew.ico", txt, rel)
            self.assertNotIn("app_icon.ico", txt, rel)
        iss = (UPPER_DIR / "installer" / "ChoreoNexus.iss").read_text(encoding="utf-8")
        self.assertIn('IconFilename: "{app}\\LingCrew.ico"', iss)
        self.assertIn("[InstallDelete]", iss)
        self.assertIn("SHChangeNotify", iss)

    def test_navbar_no_nested_box_and_mapping_right_col_aligned(self) -> None:
        home = HomeMainWindow(auto_start_monitor=False)
        prev_env, prev_cache = os.environ.get("RDA_WORKSPACE_ROOT"), paths_mod._CACHED_PATHS
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["RDA_WORKSPACE_ROOT"] = tmp
            paths_mod.get_paths(reset=True)
            svc = StudioStateService(); svc.reload_all()
            page = NavigationMapPage(svc)
            try:
                badge = home.navbar._status_badge
                self.assertIs(badge.parentWidget(), home.navbar)
                self.assertIn("border-radius: 3px", badge.styleSheet())
                page.resize(1600, 960); page.show(); self._app.processEvents()
                td, rc = page.teleop_dock, page.receipt_console
                self.assertEqual(td.width(), rc.width())
                self.assertEqual(td.x(), rc.x())
            finally:
                page.close(); page.deleteLater()
                home.close(); home.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self._app.processEvents()
                if prev_env is None: os.environ.pop("RDA_WORKSPACE_ROOT", None)
                else: os.environ["RDA_WORKSPACE_ROOT"] = prev_env
                paths_mod._CACHED_PATHS = prev_cache

    def test_native_titlebar_chrome_colorref_tokens(self) -> None:
        self.assertEqual(TITLEBAR_BG.upper(), "#132120")
        self.assertEqual(TITLEBAR_TEXT.upper(), "#B2C4BC")
        self.assertEqual(TITLEBAR_BORDER.upper(), "#3D514D")
        self.assertEqual(hex_to_colorref("#132120"), 0x00202113)
        self.assertEqual(hex_to_colorref("#B2C4BC"), 0x00BCC4B2)
        self.assertEqual(hex_to_colorref("#3D514D"), 0x004D513D)


if __name__ == "__main__":
    unittest.main()
