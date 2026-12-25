# @file: src/ui/design_system/ugc_v3_qss.py
# @brief: Complete desktop QSS for deep ink-green workspace, ash-paper sheets, apricot accents, and quiet hairline borders.
# @exports: build_ugc_v3_stylesheet

from __future__ import annotations

from src.ui.design_system.tokens import (
    C_ACCENT,
    C_ACCENT_BORDER,
    C_ACCENT_BRIGHT,
    C_ACCENT_DIM,
    C_BASE,
    C_CANVAS,
    C_CARD,
    C_CONTROL,
    C_CONTROL_HOVER,
    C_DANGER,
    C_DANGER_DIM,
    C_DEV_CMD,
    C_DEV_EDGE,
    C_FLOAT,
    C_FLOAT_2,
    C_FLOAT_EDGE,
    C_ON_ACCENT,
    C_PANEL,
    C_SHEET,
    C_SHEET_BOUNDARY,
    C_SHEET_DIVIDER,
    C_SHEET_EMPHASIS,
    C_SHEET_FIELD,
    C_SHEET_HOVER,
    C_SHEET_TEXT,
    C_SHEET_TEXT_2,
    C_TEXT_1,
    C_TEXT_2,
    C_TEXT_3,
    C_TOOL_ACTIVE,
    FONT_UI,
    LINE,
    LINE_STRONG,
    R_BTN,
    R_CARD,
    R_CTRL,
)


def build_ugc_v3_stylesheet() -> str:
    """Return global PySide6 QSS styling for deep ink-green workspace and ash-paper sheets."""
    return f"""
QWidget {{
    background-color: {C_BASE};
    color: {C_TEXT_1};
    font-family: {FONT_UI};
    font-size: 13px;
}}

QMainWindow, #StudioAppShell {{
    background-color: {C_BASE};
}}

UPanel, QFrame[studioPanel="true"] {{
    background-color: {C_PANEL};
    border: 1px solid {LINE};
    border-radius: {R_CARD}px;
}}

UPanel[paperSheet="true"], QWidget[paperSheet="true"], QFrame[paperSheet="true"] {{
    background-color: {C_SHEET};
    color: {C_SHEET_TEXT};
    border: 1px solid {C_SHEET_DIVIDER};
    border-radius: {R_CARD}px;
}}

#StageCanvasContainer {{
    background-color: {C_CANVAS};
    border: 1px solid {LINE};
    border-radius: {R_CARD}px;
}}

#UTitlebar {{
    background-color: {C_PANEL};
    border-bottom: 1px solid {LINE};
}}

#UStatusBar {{
    background-color: {C_PANEL};
    border-top: 1px solid {LINE};
}}

QLabel {{
    background: transparent;
    border: none;
    color: {C_TEXT_1};
}}
QLabel[muted="true"] {{ color: {C_TEXT_2}; }}
QLabel[dim="true"] {{ color: {C_TEXT_3}; }}

[paperSheet="true"] QLabel {{ color: {C_SHEET_TEXT}; background: transparent; border: none; }}
[paperSheet="true"] QLabel[muted="true"] {{ color: {C_SHEET_TEXT_2}; }}
[paperSheet="true"] QLabel[dim="true"] {{ color: {C_SHEET_TEXT_2}; }}

QPushButton[uBtn="true"] {{
    background-color: {C_CONTROL};
    color: {C_TEXT_1};
    border: 1px solid {LINE};
    border-radius: {R_BTN}px;
    padding: 0 10px;
    font-size: 12px;
    font-weight: 500;
}}
QPushButton[uBtn="true"]:hover {{ background-color: {C_CONTROL_HOVER}; border-color: {LINE_STRONG}; }}
QPushButton[uBtn="true"]:pressed {{ background-color: {C_PANEL}; }}
QPushButton[uBtn="true"]:disabled {{ color: {C_TEXT_3}; background-color: {C_PANEL}; border-color: {LINE}; }}

QPushButton[uBtn="true"][variant="primary"] {{
    background-color: {C_ACCENT};
    color: {C_ON_ACCENT};
    border: 1px solid {C_ACCENT};
    font-weight: 600;
}}
QPushButton[uBtn="true"][variant="primary"]:hover {{ background-color: #FFD0AB; border-color: #FFD0AB; }}
QPushButton[uBtn="true"][variant="primary"]:disabled {{ background-color: #5C574D; border-color: #5C574D; color: {C_TEXT_2}; }}

QPushButton[uBtn="true"][variant="device"] {{
    background-color: transparent;
    color: {C_DEV_CMD};
    border: 1px solid {C_DEV_EDGE};
    font-weight: 600;
}}
QPushButton[uBtn="true"][variant="device"]:hover {{ background-color: {C_CONTROL}; border-color: {C_ACCENT}; color: {C_ACCENT_BRIGHT}; }}

QPushButton[uBtn="true"][variant="tool_active"] {{
    background-color: {C_TOOL_ACTIVE};
    color: {C_TEXT_1};
    border: 1px solid {LINE};
    border-left: 3px solid {C_ACCENT};
    font-weight: 600;
}}
QPushButton[uBtn="true"][variant="tool_active"]:hover {{ background-color: #464E40; }}

QPushButton[uBtn="true"][variant="danger"] {{
    background-color: {C_DANGER_DIM};
    color: {C_DANGER};
    border: 1px solid rgba(255, 150, 143, 0.48);
}}
QPushButton[uBtn="true"][variant="danger"]:hover {{ background-color: rgba(255, 150, 143, 0.28); }}

QPushButton[uBtn="true"][variant="ghost"] {{
    background-color: transparent;
    border: 1px solid transparent;
    color: {C_TEXT_2};
}}
QPushButton[uBtn="true"][variant="ghost"]:hover {{ background-color: {C_CONTROL_HOVER}; color: {C_TEXT_1}; }}

[paperSheet="true"] QPushButton[uBtn="true"] {{
    background-color: {C_SHEET_FIELD};
    color: {C_SHEET_TEXT};
    border: 1px solid {C_SHEET_BOUNDARY};
}}
[paperSheet="true"] QPushButton[uBtn="true"]:hover {{ background-color: {C_SHEET_HOVER}; }}
[paperSheet="true"] QPushButton[uBtn="true"]:disabled {{ color: #6F7F75; background-color: #D2D6C8; border-color: {C_SHEET_DIVIDER}; }}
[paperSheet="true"] QPushButton[uBtn="true"][variant="primary"] {{
    background-color: {C_ACCENT};
    color: {C_ON_ACCENT};
    border: 1px solid {C_ACCENT};
    font-weight: 600;
}}
[paperSheet="true"] QPushButton[uBtn="true"][variant="device"] {{
    background-color: transparent;
    color: {C_SHEET_EMPHASIS};
    border: 1px solid {C_SHEET_EMPHASIS};
    font-weight: 600;
}}
[paperSheet="true"] QPushButton[uBtn="true"][variant="device"]:hover {{ background-color: rgba(147, 63, 32, 0.10); }}
[paperSheet="true"] QPushButton[uBtn="true"][variant="ghost"] {{
    background-color: transparent;
    border: 1px solid transparent;
    color: {C_SHEET_TEXT_2};
}}
[paperSheet="true"] QPushButton[uBtn="true"][variant="ghost"]:hover {{ background-color: {C_SHEET_HOVER}; color: {C_SHEET_EMPHASIS}; }}
[paperSheet="true"] QPushButton[uBtn="true"][variant="danger"] {{
    background-color: rgba(176, 54, 48, 0.10);
    color: #9A2B26;
    border: 1px solid rgba(154, 43, 38, 0.55);
}}

QPushButton[uNavTab="true"] {{
    background-color: transparent;
    color: {C_TEXT_2};
    border: none;
    border-radius: 0px;
    padding: 0 12px;
    font-size: 12px;
    font-weight: 500;
}}
QPushButton[uNavTab="true"]:hover {{ color: {C_TEXT_1}; background-color: {C_CONTROL}; }}
QPushButton[uNavTab="true"]:checked {{
    color: {C_ON_ACCENT};
    background-color: {C_ACCENT};
    font-weight: 700;
}}

QLineEdit, QComboBox, QTextEdit, QPlainTextEdit {{
    background-color: {C_CONTROL};
    color: {C_TEXT_1};
    border: 1px solid {LINE};
    border-radius: {R_CTRL}px;
    padding: 3px 8px;
    min-height: 22px;
    selection-background-color: {C_ACCENT};
    selection-color: {C_ON_ACCENT};
}}
QLineEdit:focus, QComboBox:focus {{ border: 1px solid {C_ACCENT_BORDER}; }}

[paperSheet="true"] QLineEdit, [paperSheet="true"] QComboBox, [paperSheet="true"] QFrame#uNumBox {{
    background-color: {C_SHEET_FIELD};
    color: {C_SHEET_TEXT};
    border: 1px solid {C_SHEET_BOUNDARY};
    selection-background-color: {C_SHEET_EMPHASIS};
    selection-color: #FFFFFF;
}}
[paperSheet="true"] QLineEdit:focus, [paperSheet="true"] QComboBox:focus {{ border: 1px solid {C_SHEET_EMPHASIS}; }}
[paperSheet="true"] QDoubleSpinBox, [paperSheet="true"] QSpinBox {{ color: {C_SHEET_TEXT}; background: transparent; }}

QFrame#uNumBox {{ background-color: {C_CONTROL}; border: 1px solid {LINE}; border-radius: {R_CTRL}px; }}
QDoubleSpinBox, QSpinBox {{
    background-color: transparent; color: {C_TEXT_1}; border: none; padding: 0px; margin: 0px;
    selection-background-color: {C_ACCENT}; selection-color: {C_ON_ACCENT};
}}
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button, QSpinBox::up-button, QSpinBox::down-button {{ width: 0px; height: 0px; border: none; }}
QComboBox::drop-down {{ border: none; width: 18px; }}
QComboBox QAbstractItemView {{
    background-color: {C_FLOAT_2}; color: {C_TEXT_1}; border: 1px solid {C_FLOAT_EDGE};
    selection-background-color: {C_ACCENT_DIM}; selection-color: {C_TEXT_1};
}}

QTableWidget, QTreeWidget, QListWidget {{
    background-color: {C_PANEL}; alternate-background-color: {C_CARD}; color: {C_TEXT_1};
    border: 1px solid {LINE}; border-radius: {R_CTRL}px; gridline-color: {LINE}; outline: none;
}}
QHeaderView::section {{
    background-color: {C_CONTROL}; color: {C_TEXT_2}; border: none;
    border-bottom: 1px solid {LINE}; border-right: 1px solid {LINE};
    padding: 4px 6px; font-size: 11px; font-weight: 600;
}}
QTableWidget::item:selected, QListWidget::item:selected {{ background-color: {C_ACCENT_DIM}; color: {C_TEXT_1}; }}

QCheckBox {{ color: {C_TEXT_2}; spacing: 6px; background: transparent; }}
[paperSheet="true"] QCheckBox {{ color: {C_SHEET_TEXT}; }}
[paperSheet="true"] QCheckBox::indicator {{
    width: 13px; height: 13px; border: 1px solid {C_SHEET_BOUNDARY}; border-radius: 2px; background: {C_SHEET_FIELD};
}}
[paperSheet="true"] QCheckBox::indicator:checked {{ background: {C_SHEET_EMPHASIS}; border-color: {C_SHEET_EMPHASIS}; }}

QSlider::groove:horizontal {{ height: 4px; background: {C_CONTROL_HOVER}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {C_ACCENT}; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }}

QScrollBar:vertical, QScrollBar:horizontal {{ background: transparent; width: 7px; height: 7px; margin: 0; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{ background: {LINE_STRONG}; border-radius: 3px; min-height: 24px; min-width: 24px; }}
QScrollBar::handle:hover {{ background: {C_TEXT_2}; }}
[paperSheet="true"] QScrollBar::handle:vertical, [paperSheet="true"] QScrollBar::handle:horizontal {{ background: {C_SHEET_DIVIDER}; }}
[paperSheet="true"] QScrollBar::handle:hover {{ background: {C_SHEET_BOUNDARY}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; border: none; width: 0; height: 0; }}

QScrollArea {{ background: transparent; border: none; }}
[paperSheet="true"] QScrollArea, [paperSheet="true"] QScrollArea > QWidget > QWidget {{ background: {C_SHEET}; border: none; }}

QDialog[uDialog="true"] {{ background-color: {C_FLOAT}; border: 1px solid {C_FLOAT_EDGE}; border-radius: {R_CARD}px; }}
QToolTip {{ background-color: {C_FLOAT_2}; color: {C_TEXT_1}; border: 1px solid {C_FLOAT_EDGE}; padding: 4px 8px; font-size: 12px; }}
QMenu {{ background-color: {C_FLOAT_2}; color: {C_TEXT_1}; border: 1px solid {C_FLOAT_EDGE}; border-radius: {R_CTRL}px; padding: 4px; }}
QMenu::item {{ padding: 6px 14px; border-radius: {R_BTN}px; font-size: 12px; }}
QMenu::item:selected {{ background-color: {C_ACCENT_DIM}; color: {C_TEXT_1}; }}
QMenu::item:disabled {{ color: {C_TEXT_3}; background-color: transparent; }}
QMenu::separator {{ height: 1px; background: {LINE}; margin: 4px 8px; }}
"""
