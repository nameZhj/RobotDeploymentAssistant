# @file: src/ui/design_system/window_chrome.py
# @brief: Native Windows 10/11 DWM dark ink-green title bar theme matching the LingCrew palette with subtle depth.
# @exports: TITLEBAR_BG, TITLEBAR_TEXT, TITLEBAR_BORDER, hex_to_colorref, apply_native_titlebar_theme, install_native_titlebar_filter

from __future__ import annotations

import ctypes
import os
import sys
from typing import Any

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QWidget

from src.ui.design_system.tokens import C_BASE, C_TEXT_2, LINE

# One step deeper than C_PANEL (#1D302E) so the OS bar frames the navbar with subtle hierarchy.
TITLEBAR_BG = C_BASE
TITLEBAR_TEXT = C_TEXT_2
TITLEBAR_BORDER = LINE

_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY = 19
_DWMWA_BORDER_COLOR = 34
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36

_SKIP_WINDOW_TYPES = (
    Qt.WindowType.ToolTip,
    Qt.WindowType.Popup,
    Qt.WindowType.SplashScreen,
)


def hex_to_colorref(hex_color: str) -> int:
    """Convert #RRGGBB hex string into Windows COLORREF (0x00BBGGRR)."""
    clean = str(hex_color or "").strip().lstrip("#")
    if len(clean) != 6:
        raise ValueError(f"Invalid hex color: {hex_color!r}")
    r = int(clean[0:2], 16)
    g = int(clean[2:4], 16)
    b = int(clean[4:6], 16)
    return (b << 16) | (g << 8) | r


def apply_native_titlebar_theme(
    window: QWidget,
    bg_hex: str = TITLEBAR_BG,
    text_hex: str = TITLEBAR_TEXT,
    border_hex: str = TITLEBAR_BORDER,
) -> bool:
    """Apply dark ink-green caption colors via Windows DWM API; safe no-op elsewhere."""
    if sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return False
    if not isinstance(window, QWidget) or not window.isWindow():
        return False
    flags = window.windowFlags()
    if (flags & Qt.WindowType.FramelessWindowHint) or (window.windowType() in _SKIP_WINDOW_TYPES):
        return False
    if not window.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
        return False
    try:
        hwnd_val = int(window.winId())
        if hwnd_val <= 0:
            return False
        dwmapi = ctypes.windll.dwmapi
        fn = dwmapi.DwmSetWindowAttribute
        fn.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
        fn.restype = ctypes.c_long
        hwnd = ctypes.c_void_p(hwnd_val)

        dark = ctypes.c_int(1)
        if fn(hwnd, _DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark), ctypes.sizeof(dark)) != 0:
            fn(hwnd, _DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY, ctypes.byref(dark), ctypes.sizeof(dark))

        applied = False
        for attr, color_hex in (
            (_DWMWA_CAPTION_COLOR, bg_hex),
            (_DWMWA_TEXT_COLOR, text_hex),
            (_DWMWA_BORDER_COLOR, border_hex),
        ):
            val = ctypes.c_uint32(hex_to_colorref(color_hex))
            if fn(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)) == 0:
                applied = True
        return applied
    except Exception:
        return False


class _NativeTitlebarFilter(QObject):
    """Applies the native dark ink-green title bar whenever a top-level window is shown."""

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        etype = event.type()
        if etype in (QEvent.Type.Show, QEvent.Type.WinIdChange) and isinstance(obj, QWidget) and obj.isWindow():
            apply_native_titlebar_theme(obj)
        return False


def install_native_titlebar_filter(app: Any) -> None:
    """Install the idempotent application-wide native title bar theming filter."""
    if app is None or sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return
    if getattr(app, "_lingcrew_titlebar_filter", None) is not None:
        return
    flt = _NativeTitlebarFilter(app)
    app.installEventFilter(flt)
    app._lingcrew_titlebar_filter = flt
