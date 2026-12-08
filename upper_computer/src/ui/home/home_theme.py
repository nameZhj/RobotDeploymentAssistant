# @file: src/ui/home/home_theme.py
# @brief: Cyber-dark Home CSS token parity, scoped QSS stylesheet, robot ID validator, and clipboard helper.
# @exports: HOME_PALETTE, HOME_RADIUS, build_home_stylesheet, validate_robot_id, copy_text_to_clipboard, resolve_home_asset

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from PySide6.QtWidgets import QApplication

_logger = logging.getLogger(__name__)

HOME_PALETTE: Dict[str, str] = {
    "bg_primary": "#0a0e17",
    "bg_secondary": "#111827",
    "bg_card": "rgba(17, 24, 39, 191)",
    "bg_card_hover": "rgba(31, 41, 55, 217)",
    "border_color": "rgba(59, 130, 246, 51)",
    "border_active": "#3b82f6",
    "text_primary": "#f9fafb",
    "text_secondary": "#9ca3af",
    "text_muted": "#6b7280",
    "accent_blue": "#00d2ff",
    "accent_cyan": "#00f0ff",
    "accent_green": "#10b981",
    "accent_yellow": "#f59e0b",
    "accent_red": "#ef4444",
    "accent_purple": "#8b5cf6",
    "console_bg": "#060910",
}

HOME_RADIUS: Dict[str, int] = {"sm": 6, "md": 10, "lg": 16}

_SCOPES = ("#HomeRoot", "#WizardModal", "#OpsModal", "#HomeDialog")
_ROBOT_ID_RE = re.compile(r"^[A-Z0-9_-]{1,20}$")


def _scoped(sel: str) -> str:
    return ", ".join(f"{root} {sel}" for root in _SCOPES)


def build_home_stylesheet() -> str:
    """Return scoped QSS mirroring web/css/style.css without leaking into MainStudioWindow."""
    p = HOME_PALETTE
    roots = ", ".join(_SCOPES)
    return f"""
{roots} {{
    background-color: {p['bg_primary']};
    color: {p['text_primary']};
    font-family: "Microsoft YaHei UI", "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
}}
{_scoped('QLabel')} {{
    color: {p['text_primary']};
    background: transparent;
}}
{_scoped('QLabel[homeMuted="true"]')} {{
    color: {p['text_secondary']};
}}
{_scoped('QFrame[homeCard="true"]')} {{
    background-color: {p['bg_card']};
    border: 1px solid {p['border_color']};
    border-radius: {HOME_RADIUS['md']}px;
}}
{_scoped('QFrame[homeCard="true"]:hover')} {{
    border-color: rgba(0, 210, 255, 102);
}}
{_scoped('QLabel[homeBadge="true"]')} {{
    font-size: 12px;
    padding: 2px 8px;
    border-radius: 10px;
    background-color: rgba(0, 210, 255, 38);
    color: {p['accent_cyan']};
    border: 1px solid rgba(0, 210, 255, 76);
}}
{_scoped('QPushButton')} {{
    border-radius: {HOME_RADIUS['sm']}px;
    padding: 7px 14px;
    font-size: 13px;
    font-weight: 600;
    color: {p['text_primary']};
    background-color: rgba(255, 255, 255, 20);
    border: 1px solid rgba(255, 255, 255, 38);
}}
{_scoped('QPushButton:hover')} {{
    background-color: rgba(255, 255, 255, 38);
}}
{_scoped('QPushButton:disabled')} {{
    color: {p['text_muted']};
    background-color: rgba(255, 255, 255, 10);
    border-color: rgba(255, 255, 255, 20);
}}
{_scoped('QPushButton[homeBtn="primary"]')} {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0070f3, stop:1 #00d2ff);
    border: none;
    color: #ffffff;
}}
{_scoped('QPushButton[homeBtn="primary"]:hover')} {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0060df, stop:1 #00e0ff);
}}
{_scoped('QPushButton[homeBtn="success"]')} {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #059669, stop:1 #10b981);
    border: none;
    color: #ffffff;
}}
{_scoped('QPushButton[homeBtn="danger"]')} {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #dc2626, stop:1 #ef4444);
    border: none;
    color: #ffffff;
}}
{_scoped('QPushButton[active="true"]')} {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(0, 210, 255, 64), stop:1 rgba(139, 92, 246, 64));
    border: 1px solid {p['accent_cyan']};
    color: {p['accent_cyan']};
    font-weight: 700;
}}
{_scoped('QLineEdit, QComboBox, QSpinBox')} {{
    padding: 7px 10px;
    background-color: rgba(0, 0, 0, 90);
    border: 1px solid rgba(255, 255, 255, 31);
    border-radius: {HOME_RADIUS['sm']}px;
    color: #ffffff;
    font-family: "Consolas", "Courier New", monospace;
    font-size: 13px;
    selection-background-color: rgba(0, 240, 255, 97);
    selection-color: #ffffff;
}}
{_scoped('QLineEdit:focus, QComboBox:focus, QSpinBox:focus')} {{
    border-color: {p['accent_cyan']};
}}
{_scoped('QLineEdit[invalid="true"]')} {{
    border-color: {p['accent_red']};
}}
{_scoped('QPlainTextEdit[homeConsole="true"]')} {{
    background-color: {p['console_bg']};
    border: 1px solid rgba(255, 255, 255, 20);
    border-radius: {HOME_RADIUS['sm']}px;
    color: #cbd5e1;
    font-family: "Consolas", "Courier New", monospace;
    font-size: 12px;
    padding: 6px 10px;
    selection-background-color: rgba(0, 240, 255, 97);
    selection-color: #ffffff;
}}
{_scoped('QScrollBar:vertical')} {{
    width: 5px;
    background: transparent;
}}
{_scoped('QScrollBar::handle:vertical')} {{
    background: rgba(0, 210, 255, 76);
    border-radius: 2px;
    min-height: 24px;
}}
{_scoped('QScrollBar::handle:vertical:hover')} {{
    background: rgba(0, 210, 255, 128);
}}
{_scoped('QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical')} {{
    height: 0px;
}}
"""


def validate_robot_id(raw_id: Any) -> Tuple[bool, str, str]:
    """Validate Robot ID identically to web/js/api.js validateRobotId."""
    if raw_id is None:
        return False, "", "Robot ID 不能为空！请输入唯一寻址标识"
    clean_id = str(raw_id).strip().upper()
    if not clean_id:
        return False, "", "Robot ID 不能为空！请输入唯一寻址标识"
    if clean_id == "ALL":
        return False, "", "ALL 不能作为单机 ID"
    if "," in clean_id:
        return False, "", "Robot ID 不能包含逗号 ','"
    if "|" in clean_id:
        return False, "", "Robot ID 不能包含竖线 '|'"
    if not _ROBOT_ID_RE.fullmatch(clean_id):
        return (
            False,
            "",
            "Robot ID 格式不合法！仅支持 1~20 位英文字母、数字、下划线(_)或短横线(-)，严禁包含空格或特殊字符。",
        )
    return True, clean_id, ""


def copy_text_to_clipboard(
    text: Any,
    toast_mgr: Optional[Any] = None,
    notify_text: str = "已复制到剪贴板",
) -> bool:
    """Copy stringifiable text to Qt clipboard and trigger copy feedback toast."""
    if (text is None or text == "") and text != 0:
        return False
    try:
        clipboard = QApplication.clipboard()
        if clipboard is None:
            raise RuntimeError("QApplication clipboard unavailable")
        clipboard.setText(str(text))
        if toast_mgr is not None:
            toast_mgr.show_toast(notify_text, "success", 2000, show_copy=False)
        return True
    except Exception as exc:
        _logger.warning("Failed copying text to clipboard: %s", exc)
        if toast_mgr is not None:
            toast_mgr.show_toast("复制失败，请手动选择复制", "error")
        return False


def resolve_home_asset(filename: str) -> Optional[Path]:
    """Resolve Home icon/asset path across frozen MEIPASS, upper_computer/assets, root, and web/assets."""
    clean = str(filename or "").strip().lstrip("/\\")
    if not clean:
        return None
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        repo_root = Path(meipass).resolve() if meipass else Path(sys.executable).resolve().parent
    else:
        repo_root = Path(__file__).resolve().parents[3]
    for candidate in (
        repo_root / "assets" / clean,
        repo_root / clean,
        repo_root / "web" / "assets" / clean,
    ):
        if candidate.is_file():
            return candidate
    return None
