# @file: src/ui/design_system/brand_assets.py
# @brief: Centralized LingCrew brand asset resolver, app icon loader, and aspect-locked SVG renderer.
# @exports: BRAND_NAME, resolve_brand_asset, load_brand_app_icon, render_brand_svg_pixmap, make_brand_label

from __future__ import annotations

from pathlib import Path
import sys
from typing import Optional

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QLabel, QWidget

BRAND_NAME = "LingCrew 灵伍"
BRAND_LOCKUP_STAGE = "LingCrew-Stage.svg"
BRAND_SYMBOL_APRICOT = "LingCrew-Symbol-Apricot.svg"
BRAND_ICO = "LingCrew.ico"
BRAND_PNG = "LingCrew-256.png"


def _upper_root() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        return Path(meipass).resolve() if meipass else Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


def resolve_brand_asset(filename: str) -> Optional[Path]:
    """Resolve a LingCrew brand asset under assets/brand/ for both dev and PyInstaller runs."""
    clean = str(filename or "").strip().lstrip("/\\")
    if not clean:
        return None
    candidate = _upper_root() / "assets" / "brand" / clean
    return candidate if candidate.is_file() else None


def load_brand_app_icon() -> QIcon:
    """Load the official LingCrew Windows/desktop application icon."""
    ico = resolve_brand_asset(BRAND_ICO)
    if ico is not None:
        icon = QIcon(str(ico))
        if not icon.isNull():
            return icon
    png = resolve_brand_asset(BRAND_PNG)
    if png is not None:
        icon = QIcon(str(png))
        if not icon.isNull():
            return icon
    return QIcon()


def render_brand_svg_pixmap(filename: str, height_px: int, dpr: float = 2.0) -> Optional[QPixmap]:
    """Render a brand SVG at locked aspect ratio and HiDPI scale without clipping."""
    svg_path = resolve_brand_asset(filename)
    if svg_path is None:
        return None
    renderer = QSvgRenderer(str(svg_path))
    if not renderer.isValid():
        return None
    def_size: QSize = renderer.defaultSize()
    if def_size.height() <= 0 or def_size.width() <= 0:
        return None
    logical_h = max(12, int(height_px))
    logical_w = max(12, int(round(logical_h * (def_size.width() / def_size.height()))))
    scale = max(1.0, float(dpr))
    pm = QPixmap(int(round(logical_w * scale)), int(round(logical_h * scale)))
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter, QRectF(0.0, 0.0, float(pm.width()), float(pm.height())))
    painter.end()
    pm.setDevicePixelRatio(scale)
    return pm


def make_brand_label(
    filename: str = BRAND_LOCKUP_STAGE,
    height_px: int = 24,
    parent: Optional[QWidget] = None,
) -> QLabel:
    """Create a crisp aspect-locked brand QLabel with warm fallback text."""
    lbl = QLabel(parent)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setStyleSheet("background: transparent; border: none; color: #F2F3EA; font-weight: 700;")
    dpr = 2.0
    if parent is not None:
        try:
            dpr = max(1.5, float(parent.devicePixelRatioF()))
        except Exception:
            dpr = 2.0
    pm = render_brand_svg_pixmap(filename, height_px=height_px, dpr=dpr)
    if pm is not None:
        logical_w = int(round(pm.width() / pm.devicePixelRatio()))
        logical_h = int(round(pm.height() / pm.devicePixelRatio()))
        lbl.setFixedSize(logical_w, logical_h)
        lbl.setPixmap(pm)
    else:
        lbl.setText(BRAND_NAME)
    return lbl
