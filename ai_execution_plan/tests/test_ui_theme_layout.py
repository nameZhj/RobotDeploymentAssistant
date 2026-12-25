# @file: ai_execution_plan/tests/test_ui_theme_layout.py
# @brief: Offline regression tests for Palette P tokens, 39 SVG icons, Layout A choreography, and ash-paper waypoint modal.

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO_ROOT = Path(__file__).resolve().parents[2]
UPPER_DIR = str(REPO_ROOT / "upper_computer")
if UPPER_DIR not in sys.path:
    sys.path.insert(0, UPPER_DIR)

from PySide6.QtWidgets import QApplication, QLabel, QWidget

from src.core import paths as paths_mod
from src.services.playback_coordinator import PlaybackCoordinator
from src.services.studio_state_service import StudioStateService
from src.ui.choreography.choreography_page import ChoreographyPage
from src.ui.choreography.stage_painters import screen_to_world, world_to_screen
from src.ui.design_system import tokens as tk
from src.ui.design_system.svg_icons import SVG_PATHS, get_icon_pixmap
from src.ui.design_system.ugc_v3_qss import build_ugc_v3_stylesheet
from src.ui.home.home_theme import HOME_PALETTE, build_home_stylesheet
from src.ui.mapping.navigation_map_page import NavigationMapPage
from src.ui.modals.trajectory_editor_modal import TrajectoryEditorModal
from src.ui.shell.studio_fleet_bar import StudioFleetBar
from src.ui.shell.u_titlebar import UTitlebar


class TestUiThemeAndLayoutA(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def _make_state(self, tmp_dir: str) -> tuple[StudioStateService, tuple[str | None, object]]:
        prev_env = os.environ.get("RDA_WORKSPACE_ROOT")
        prev_cache = paths_mod._CACHED_PATHS
        os.environ["RDA_WORKSPACE_ROOT"] = tmp_dir
        paths_mod.get_paths(reset=True)
        svc = StudioStateService()
        svc.reload_all()
        return svc, (prev_env, prev_cache)

    @staticmethod
    def _restore_paths(saved: tuple[str | None, object]) -> None:
        prev_env, prev_cache = saved
        if prev_env is None:
            os.environ.pop("RDA_WORKSPACE_ROOT", None)
        else:
            os.environ["RDA_WORKSPACE_ROOT"] = prev_env
        paths_mod._CACHED_PATHS = prev_cache

    def test_tokens_and_stylesheets_match_palette_p(self) -> None:
        self.assertEqual(tk.C_BASE.upper(), "#132120")
        self.assertEqual(tk.C_PANEL.upper(), "#1D302E")
        self.assertEqual(tk.C_SHEET.upper(), "#D9DDCF")
        self.assertEqual(tk.C_ACCENT.upper(), "#FFBE8C")
        self.assertEqual(tk.C_SHEET_EMPHASIS.upper(), "#933F20")
        self.assertEqual(tk.C_TEXT_1.upper(), "#F2F3EA")
        self.assertEqual(tk.ROBOT_COLORS, ("#2e7bf7", "#8b7cff", "#e06fc4", "#f0a228", "#2bb673"))
        self.assertEqual(HOME_PALETTE["bg_primary"].upper(), "#132120")
        self.assertEqual(HOME_PALETTE["accent_cyan"].upper(), "#FFBE8C")

        qss_studio = build_ugc_v3_stylesheet().lower()
        qss_home = build_home_stylesheet().lower()
        for legacy in ("#00d2ff", "#00f0ff", "#2e7bf7"):
            self.assertNotIn(legacy, qss_studio)
            self.assertNotIn(legacy, qss_home)
        self.assertIn("papersheet", qss_studio)
        self.assertIn("variant=\"device\"", qss_studio)
        self.assertIn("variant=\"tool_active\"", qss_studio)

    def test_bespoke_module_svg_icons_render_non_null(self) -> None:
        for name in ("dance", "group", "chart", "pulse", "bot", "stage", "control", "curve", "eye", "shield", "route", "act"):
            self.assertIn(name, SVG_PATHS)
            pm = get_icon_pixmap(name, color=tk.C_TEXT_1, size=16)
            self.assertFalse(pm.isNull(), name)

    def test_choreography_layout_a_and_canvas_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, saved = self._make_state(tmp)
            pb = PlaybackCoordinator(svc)
            page = ChoreographyPage(svc, pb)
            try:
                page.resize(1800, 1100)
                page.show()
                self._app.processEvents()

                lib_x = page.track_lib.mapTo(page, page.track_lib.rect().topLeft()).x()
                act_x = page.action_lib.mapTo(page, page.action_lib.rect().topLeft()).x()
                prev_x = page.preview_panel.mapTo(page, page.preview_panel.rect().topLeft()).x()
                tl_x = page.task_editor.mapTo(page, page.task_editor.rect().topLeft()).x()

                self.assertLess(lib_x, prev_x)
                self.assertLess(act_x, tl_x)
                self.assertTrue(bool(page.track_lib.property("paperSheet")))
                self.assertTrue(bool(page.action_lib.property("paperSheet")))
                self.assertFalse(hasattr(page.preview_panel.draw_toolbar, "sketch_btn"))
                self.assertFalse(hasattr(page.preview_panel.draw_toolbar, "clr_sketch_btn"))
                self.assertFalse(hasattr(page.preview_panel.canvas_2d, "clear_sketches"))
                page.preview_panel.canvas_2d.set_draw_mode("sketch")
                self.assertEqual(page.preview_panel.canvas_2d.draw_mode, "view")

                c = page.preview_panel.canvas_2d
                origin = c._origin_px()
                w, h = max(100, c.width()), max(100, c.height())
                for sx, sy in ((w / 2, h / 2), (24, 24), (w - 24, 24), (24, h - 24), (w - 24, h - 24)):
                    wx, wy = screen_to_world(sx, sy, origin, c.ppm)
                    p2 = world_to_screen(wx, wy, origin, c.ppm)
                    self.assertLess(abs(p2.x() - sx), 1.0)
                    self.assertLess(abs(p2.y() - sy), 1.0)
            finally:
                pb.pause()
                page.close()
                page.deleteLater()
                self._app.processEvents()
                self._restore_paths(saved)

    def test_waypoint_modal_paper_sheet_and_device_variant(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, saved = self._make_state(tmp)
            dlg = TrajectoryEditorModal(svc, None)
            try:
                dlg.show()
                self._app.processEvents()
                self.assertEqual(dlg.http_btn.property("variant"), "device")
                self.assertEqual(dlg.teleop_btn.property("variant"), "device")
                self.assertEqual(dlg.confirm_btn.property("variant"), "primary")
                self.assertIn("°", [lbl.text() for lbl in dlg.wp_yaw_deg_spin.findChildren(QLabel)])
                paper_children = [w for w in dlg.findChildren(QWidget) if w.property("paperSheet")]
                self.assertTrue(len(paper_children) >= 1)
            finally:
                dlg.close()
                dlg.deleteLater()
                self._app.processEvents()
                self._restore_paths(saved)

    def test_mapping_teleop_dock_no_excess_bottom_gap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, saved = self._make_state(tmp)
            self._app.setStyleSheet(build_ugc_v3_stylesheet())
            page = NavigationMapPage(svc)
            try:
                page.resize(1600, 960)
                page.show()
                self._app.processEvents()
                td, rc = page.teleop_dock, page.receipt_console
                save_bot = td.save_b.mapTo(td, td.save_b.rect().bottomLeft()).y()
                self.assertLessEqual(td.height() - save_bot, 24)
                self.assertGreater(rc.height(), td.height())
            finally:
                page.close()
                page.deleteLater()
                self._app.processEvents()
                self._restore_paths(saved)

    def test_titlebar_first_tab_flush_left(self) -> None:
        bar = UTitlebar()
        try:
            bar.resize(1200, 32)
            bar.show()
            self._app.processEvents()
            self.assertEqual(bar._tab_buttons["choreography"].mapTo(bar, bar._tab_buttons["choreography"].rect().topLeft()).x(), bar._brand_widget.width())
        finally:
            bar.close()
            bar.deleteLater()
            self._app.processEvents()

    def test_fleet_bar_badges_stay_compact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, saved = self._make_state(tmp)
            fb = StudioFleetBar(svc)
            try:
                fb.resize(1200, 56)
                fb.set_teleop_mode_hint("建图页单控: G1-A", "warn", True)
                fb.show()
                self._app.processEvents()
                self.assertLessEqual(fb.count_badge.height(), 24)
                self.assertLessEqual(fb.mode_badge.height(), 24)
                self.assertIn("border-radius: 3px", fb.count_badge.styleSheet())
                self.assertIn("border-radius: 3px", fb.mode_badge.styleSheet())
            finally:
                fb.close()
                fb.deleteLater()
                self._app.processEvents()
                self._restore_paths(saved)


if __name__ == "__main__":
    unittest.main()
