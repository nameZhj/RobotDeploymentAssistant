# @file: src/ui/home/home_theme.py
# @brief: Unified deep ink-green + apricot Home/Wizard/Ops palette tokens, scoped QSS, robot ID validator, and clipboard helper.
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
    "bg_primary": "#132120",
    "bg_secondary": "#1D302E",
    "bg_card": "#1D302E",
    "bg_card_hover": "#293F3B",
    "border_color": "#3D514D",
    "border_active": "#82968D",
    "text_primary": "#F2F3EA",
    "text_secondary": "#B2C4BC",
    "text_muted": "#7F968C",
    "accent_blue": "#FFBE8C",
    "accent_cyan": "#FFBE8C",
    "accent_green": "#8FE1BE",
    "accent_yellow": "#F0B85A",
    "accent_red": "#FF968F",
    "accent_purple": "#F3DCB2",
    "console_bg": "#0E1A19",
    "on_accent": "#2B211C",
    "tool_active": "#3B4236",
    "device_edge": "#A79474",
}

HOME_RADIUS: Dict[str, int] = {"sm": 3, "md": 3, "lg": 3}

_SCOPES = ("#HomeRoot", "#WizardModal", "#OpsModal", "#OpsCenterModal", "#HomeDialog")
_ROBOT_ID_RE = re.compile(r"^[A-Z0-9_-]{1,20}$")


def _scoped(sel: str) -> str:
    return ", ".join(f"{root} {sel}" for root in _SCOPES)


def build_home_stylesheet() -> str:
    """Return scoped QSS for Home, Deployment Wizard, and Ops Center aligned with the deep ink-green palette."""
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
    border-color: {p['border_active']};
}}
{_scoped('QLabel[homeBadge="true"]')} {{
    font-size: 12px;
    padding: 2px 8px;
    border-radius: 3px;
    background-color: rgba(255, 190, 140, 36);
    color: {p['accent_cyan']};
    border: 1px solid rgba(255, 190, 140, 115);
}}
{_scoped('QPushButton')} {{
    border-radius: {HOME_RADIUS['sm']}px;
    padding: 7px 14px;
    font-size: 13px;
    font-weight: 600;
    color: {p['text_primary']};
    background-color: {p['bg_card_hover']};
    border: 1px solid {p['border_color']};
}}
{_scoped('QPushButton:hover')} {{
    background-color: #324C47;
    border-color: {p['border_active']};
}}
{_scoped('QPushButton:pressed')} {{
    background-color: {p['bg_secondary']};
}}
{_scoped('QPushButton:disabled')} {{
    color: {p['text_muted']};
    background-color: {p['bg_secondary']};
    border-color: {p['border_color']};
}}
{_scoped('QPushButton[homeBtn="primary"]')} {{
    background-color: {p['accent_cyan']};
    border: 1px solid {p['accent_cyan']};
    color: {p['on_accent']};
}}
{_scoped('QPushButton[homeBtn="primary"]:hover')} {{
    background-color: #FFD0AB;
    border-color: #FFD0AB;
}}
{_scoped('QPushButton[homeBtn="primary"]:disabled')} {{
    background-color: #5C574D;
    border-color: #5C574D;
    color: {p['text_secondary']};
}}
{_scoped('QPushButton[homeBtn="success"]')} {{
    background-color: rgba(143, 225, 190, 36);
    border: 1px solid {p['accent_green']};
    color: {p['accent_green']};
}}
{_scoped('QPushButton[homeBtn="success"]:hover')} {{
    background-color: rgba(143, 225, 190, 56);
}}
{_scoped('QPushButton[homeBtn="danger"]')} {{
    background-color: rgba(255, 150, 143, 38);
    border: 1px solid {p['accent_red']};
    color: {p['accent_red']};
}}
{_scoped('QPushButton[homeBtn="danger"]:hover')} {{
    background-color: rgba(255, 150, 143, 64);
}}
{_scoped('QPushButton[active="true"]')} {{
    background-color: {p['tool_active']};
    border: 1px solid {p['accent_cyan']};
    color: {p['accent_cyan']};
    font-weight: 700;
}}
{_scoped('QLineEdit, QComboBox, QSpinBox')} {{
    padding: 6px 10px;
    min-height: 20px;
    background-color: {p['console_bg']};
    border: 1px solid {p['border_color']};
    border-radius: {HOME_RADIUS['sm']}px;
    color: {p['text_primary']};
    font-family: "Consolas", "Courier New", monospace;
    font-size: 13px;
    selection-background-color: {p['accent_cyan']};
    selection-color: {p['on_accent']};
}}
{_scoped('QLineEdit:focus, QComboBox:focus, QSpinBox:focus')} {{
    border-color: {p['accent_cyan']};
}}
{_scoped('QLineEdit[invalid="true"]')} {{
    border-color: {p['accent_red']};
}}
{_scoped('QPlainTextEdit[homeConsole="true"]')} {{
    background-color: {p['console_bg']};
    border: 1px solid {p['border_color']};
    border-radius: {HOME_RADIUS['sm']}px;
    color: {p['text_secondary']};
    font-family: "Consolas", "Courier New", monospace;
    font-size: 12px;
    padding: 6px 10px;
    selection-background-color: {p['accent_cyan']};
    selection-color: {p['on_accent']};
}}
{_scoped('QScrollBar:vertical')} {{
    width: 6px;
    background: transparent;
}}
{_scoped('QScrollBar::handle:vertical')} {{
    background: {p['border_active']};
    border-radius: 3px;
    min-height: 24px;
}}
{_scoped('QScrollBar::handle:vertical:hover')} {{
    background: {p['text_secondary']};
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
    ):
        if candidate.is_file():
            return candidate
    return None
