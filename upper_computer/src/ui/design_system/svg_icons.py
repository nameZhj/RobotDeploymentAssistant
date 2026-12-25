# @file: src/ui/design_system/svg_icons.py
# @brief: Bespoke DPI-aware vector SVG icon factory incorporating custom 24x24 choreography/group/map/pulse paths.
# @exports: SVG_PATHS, render_svg_icon, get_icon_pixmap

from __future__ import annotations

from typing import Dict
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from src.ui.design_system.tokens import C_TEXT_1

_S = 'fill="none" stroke="currentColor" stroke-width="1.72" stroke-linecap="round" stroke-linejoin="round"'

SVG_PATHS: Dict[str, str] = {
    # Signature 4-module icons (bespoke stroke-width 1.72 paths)
    "dance": f'<path d="M2 18 C7 18,6 5,11 4 M5 20 C11 18,9 6,15 4 M9 20 C15 17,13 5,19 4 M13 20 C19 17,17 7,22 6" {_S}/>',
    "group": f'<path d="M12 2 16 6 12 10 8 6 Z M6 10 10 14 6 18 2 14Z M18 10 22 14 18 18 14 14Z M9 19 12 22 15 19" {_S}/>',
    "chart": f'<path d="M3 5 9 3 15 6 21 4 V19 L15 21 9 18 3 20Z M9 3V18 M15 6V21" {_S}/>',
    "pulse": f'<path d="M2 12H6L9 4 14 20 17 12H22 M2 6V3H5 M19 21H22V18" {_S}/>',
    # Additional bespoke paths
    "act": f'<path d="M2 12 L8 4H16L22 12L16 20H8Z M6 12 11 4 M10 12 15 4 M9 20 14 12M13 20 18 12" {_S}/>',
    "bot": f'<path d="M4 8H20V19H4Z M2 11V16 M22 11V16 M12 8V4 M10 4H14 M9 12V14 M15 12V14" {_S}/>',
    "clock": f'<path d="M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M12 6V12L16 14" {_S}/>',
    "control": f'<path d="M3 9Q4 6 6 6H18Q20 6 21 10L22 17Q21 21 17 17L15 15H9L7 17Q2 21 2 16Z M6 11H10M8 9V13 M15 12h.5 M18 10h.5" {_S}/>',
    "curve": f'<path d="M2 16H6V20H2Z M18 4H22V8H18Z M6 18C15 18 8 6 18 6" {_S}/>',
    "eye": f'<path d="M2 12Q12 -3 22 12 Q12 27 2 12Z M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0" {_S}/>',
    "help": f'<path d="M22 12A10 10 0 1 1 2 12A10 10 0 1 1 22 12Z M9 9a3 3 0 1 1 5 2l-2 2v1 M12 17v.4" {_S}/>',
    "move": f'<path d="M12 2V22 M2 12H22 M8 6 12 2 16 6M8 18 12 22 16 18 M6 8 2 12 6 16 M18 8 22 12 18 16" {_S}/>',
    "route": f'<path d="M3 17C8 17 4 5 10 5H14 M10 19H15C20 19 16 7 21 7 M1.3 15.5H4.7V19H1.3Z M19 5H22.5V8.5H19Z M8 4L16 20" {_S}/>',
    "ruler": f'<path d="M2 7H22V17H2Z M6 7V10M10 7V12M14 7V10M18 7V12" {_S}/>',
    "search": f'<path d="M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15 21 21" {_S}/>',
    "shield": f'<path d="M12 2L21 6V12Q20 18 12 22Q4 18 3 12V6Z M8 12 11 15 16 9" {_S}/>',
    "signal": f'<path d="M3 3 21 21 M4 9A14 14 0 0 1 6 8 M10 6A15 15 0 0 1 21 9 M7 13A8 8 0 0 1 11 11 M10 17Q12 15 14 17 M12 20v.1" {_S}/>',
    "stage": f'<path d="M2 8V3H8 M16 3H22V8 M22 16V21H16 M8 21H2V16 M6 15 12 8 18 15Z" {_S}/>',
    # Updated existing keys mapped to bespoke paths
    "play": '<path d="M6 3 20 12 6 21Z" fill="currentColor" stroke="currentColor" stroke-width="1.72" stroke-linecap="round" stroke-linejoin="round"/>',
    "pause": '<rect x="6" y="4" width="4" height="16" rx="1" fill="currentColor"/><rect x="14" y="4" width="4" height="16" rx="1" fill="currentColor"/>',
    "replay": f'<path d="M4 10A8 8 0 1 1 5 17 M4 4V10H10" {_S}/>',
    "stop": '<path d="M5 5H19V19H5Z" fill="currentColor" stroke="currentColor" stroke-width="1.72" stroke-linecap="round" stroke-linejoin="round"/>',
    "plus": f'<path d="M12 4V20M4 12H20" {_S}/>',
    "trash": f'<path d="M3 6H21 M9 6V3H15V6 M6 6 7 21H17L18 6 M10 10V17 M14 10V17" {_S}/>',
    "delete": f'<path d="M3 6H21 M9 6V3H15V6 M6 6 7 21H17L18 6 M10 10V17 M14 10V17" {_S}/>',
    "save": f'<path d="M4 3H16L21 8V21H4Z M8 3V10H16V3 M8 21V15H17V21" {_S}/>',
    "import": f'<path d="M12 4v11m0 0l-4-4m4 4l4-4M4 17v3h16v-3" {_S}/>',
    "export": f'<path d="M12 15V4m0 0L8 8m4-4l4 4M4 17v3h16v-3" {_S}/>',
    "upload": f'<path d="M12 16V3M6 9L12 3 18 9M3 16V21H21V16" {_S}/>',
    "sort": f'<path d="M4 7h12M4 12h8M4 17h5M17 6v12m0 0l-3-3m3 3l3-3" {_S}/>',
    "copy": f'<rect x="8" y="8" width="11" height="11" rx="1" {_S}/><path d="M5 15V5h10" {_S}/>',
    "edit": f'<path d="M4 16 16 4 20 8 8 20 3 21Z M14 6 18 10" {_S}/>',
    "select_all": f'<rect x="4" y="4" width="16" height="16" rx="1" stroke-dasharray="3 2" {_S}/><path d="M8 12l3 3 5-6" {_S}/>',
    "range_export": f'<path d="M6 5v14M18 5v14M9 12h6m0 0l-2-2m2 2l-2 2" {_S}/>',
    "eye_off": f'<path d="M3 3l18 18M10.6 10.6a2 2 0 0 0 2.8 2.8M6.5 6.5C4.2 8.2 2.8 10.6 2.2 12c1.6 3.5 5.4 6 9.8 6 1.7 0 3.3-.4 4.7-1.1" {_S}/>',
    "music": f'<path d="M9 18V6l10-2v12" {_S}/><circle cx="7" cy="18" r="2.5" {_S}/><circle cx="17" cy="16" r="2.5" {_S}/>',
    "code": f'<path d="M8 8l-4 4 4 4M16 8l4 4-4 4M13 6l-2 12" {_S}/>',
    "refresh": f'<path d="M4 10A8 8 0 0 1 18 6L20 9 M20 4v5h-5 M20 14A8 8 0 0 1 6 18L4 15M4 20v-5h5" {_S}/>',
    "pin": f'<path d="M12 21s-6-5.5-6-10a6 6 0 1 1 12 0c0 4.5-6 10-6 10z" {_S}/><circle cx="12" cy="11" r="2" fill="currentColor"/>',
    "map": f'<path d="M3 5 9 3 15 6 21 4 V19 L15 21 9 18 3 20Z M9 3V18 M15 6V21" {_S}/>',
    "fullscreen": f'<path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5" {_S}/>',
    "wifi": f'<path d="M4 10a12 12 0 0 1 16 0M7.5 13.5a7 7 0 0 1 9 0M11 17h2" {_S}/>',
    "radar": f'<path d="M19 8a8 8 0 1 1-4-4 M12 12l9-9M16 12A4 4 0 1 1 12 8" {_S}/>',
    "robots": f'<path d="M4 8H20V19H4Z M2 11V16 M22 11V16 M12 8V4 M10 4H14 M9 12V14 M15 12V14" {_S}/>',
    "check": '<path d="M4 12 10 18 20 6" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>',
    "close": f'<path d="M6 6 18 18 M18 6 6 18" {_S}/>',
    "chevron_down": f'<path d="M5 9L12 16 19 9" {_S}/>',
    "chevron_right": f'<path d="M9 6l6 6-6 6" {_S}/>',
    "sparkle": f'<path d="M12 3l2.2 6.8L21 12l-6.8 2.2L12 21l-2.2-6.8L3 12l6.8-2.2z" {_S}/>',
    "cursor": f'<path d="M4 3 20 11 13 13 10 20Z" {_S}/>',
    "cut": f'<circle cx="6.5" cy="17.5" r="2.5" {_S}/><circle cx="17.5" cy="17.5" r="2.5" {_S}/><path d="M8.5 15.5L18 5M15.5 15.5L6 5" {_S}/>',
    "undo": f'<path d="M4 10H14Q21 10 21 15Q21 20 14 20H10 M10 4 4 10 10 16" {_S}/>',
    "redo": f'<path d="M20 10H10Q3 10 3 15Q3 20 10 20H14 M14 4 20 10 14 16" {_S}/>',
    "layers": f'<path d="M2 7 12 2 22 7 12 12Z M2 12 12 17 22 12 M2 17 12 22 22 17" {_S}/>',
    "zoom_in": f'<circle cx="11" cy="11" r="6.5" {_S}/><path d="M16 16l4 4M11 8v6M8 11h6" {_S}/>',
    "zoom_out": f'<circle cx="11" cy="11" r="6.5" {_S}/><path d="M16 16l4 4M8 11h6" {_S}/>',
    "sliders": f'<path d="M4 7h16M4 17h16M9 4v6M15 14v6" {_S}/>',
    "home": f'<path d="M3 11 12 3 21 11V21H15V14H9V21H3Z" {_S}/>',
    "folder": f'<path d="M2 6 H9 L11 8H22V20H2Z M2 6V4H9L11 6H19" {_S}/>',
    "target": f'<path d="M2 12H8 M16 12H22 M12 2V8 M12 16V22 M19 12a7 7 0 1 1-14 0 7 7 0 1 1 14 0" {_S}/>',
    "bookmark": f'<path d="M6 4h12v16l-6-4-6 4V4z" {_S}/>',
    "file": f'<path d="M5 2H14L20 8V22H5Z M14 2V8H20 M9 12H16 M9 16H16" {_S}/>',
    "grid": f'<rect x="4" y="4" width="6.5" height="6.5" rx="1" {_S}/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1" {_S}/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1" {_S}/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1" {_S}/>',
}


def get_icon_pixmap(name: str, color: str = C_TEXT_1, size: int = 16) -> QPixmap:
    """Rasterize named vector SVG glyph cleanly at high precision."""
    body = SVG_PATHS.get(name, SVG_PATHS["code"]).replace("currentColor", color)
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>'
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    renderer.render(painter, QRectF(0, 0, size * 2, size * 2))
    painter.end()
    pm.setDevicePixelRatio(2.0)
    return pm


def render_svg_icon(name: str, color: str = C_TEXT_1, size: int = 16) -> QIcon:
    """Create a QIcon backed by the crisp vector SVG glyph."""
    return QIcon(get_icon_pixmap(name, color=color, size=size))
