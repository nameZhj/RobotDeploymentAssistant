# @file: src/ui/design_system/tokens.py
# @brief: Authoritative desktop design tokens for deep ink-green workspace, ash-paper sheet, apricot accents, and typography.
# @exports: C_CANVAS, C_BASE, C_PANEL, C_CARD, C_CONTROL, C_CONTROL_HOVER, C_TOOL_ACTIVE, C_FLOAT, C_FLOAT_2, C_FLOAT_3, C_FLOAT_EDGE, C_ACCENT, C_ACCENT_DIM, C_ACCENT_BORDER, C_ACCENT_BRIGHT, C_ON_ACCENT, C_DEV_CMD, C_DEV_EDGE, C_SHEET, C_SHEET_FIELD, C_SHEET_HOVER, C_SHEET_SELECT, C_SHEET_TEXT, C_SHEET_TEXT_2, C_SHEET_DIVIDER, C_SHEET_BOUNDARY, C_SHEET_EMPHASIS, C_OK, C_OK_DIM, C_WARN, C_WARN_DIM, C_DANGER, C_DANGER_DIM, ROBOT_COLORS, C_TEXT_1, C_TEXT_2, C_TEXT_3, LINE, LINE_STRONG, FONT_UI, FONT_MONO, R_CARD, R_BTN, R_CTRL, H_BTN, H_BTN_SM, H_BTN_XS, H_HEADER, H_STATUS, H_TL_HEADER, H_TL_RULER, H_TL_TRACK, W_RIGHT_LIB, W_OPBAR, W_TRACK_HEAD

from __future__ import annotations

# Deep Ink-Green Workspace Surfaces
C_CANVAS = "#0E1A19"
C_BASE = "#132120"
C_PANEL = "#1D302E"
C_CARD = "#243835"
C_CONTROL = "#293F3B"
C_CONTROL_HOVER = "#324C47"
C_TOOL_ACTIVE = "#3B4236"

# Floating Overlays & Modals
C_FLOAT = "#172725"
C_FLOAT_2 = "#1D302E"
C_FLOAT_3 = "#293F3B"
C_FLOAT_EDGE = "#82968D"

# Apricot Accent & Device-Command Outline
C_ACCENT = "#FFBE8C"
C_ACCENT_DIM = "rgba(255, 190, 140, 0.16)"
C_ACCENT_BORDER = "rgba(255, 190, 140, 0.55)"
C_ACCENT_BRIGHT = "#FFD3B0"
C_ON_ACCENT = "#2B211C"
C_DEV_CMD = "#F3DCB2"
C_DEV_EDGE = "#A79474"

# Ash-Paper Sheet Palette (P) for Library & Waypoint Parameter Sheet
C_SHEET = "#D9DDCF"
C_SHEET_FIELD = "#E8EBDD"
C_SHEET_HOVER = "#CFD5C4"
C_SHEET_SELECT = "#C7CFBC"
C_SHEET_TEXT = "#1B302C"
C_SHEET_TEXT_2 = "#485C53"
C_SHEET_DIVIDER = "#ACB8AC"
C_SHEET_BOUNDARY = "#637567"
C_SHEET_EMPHASIS = "#933F20"

# Semantic Status Colors (preserving safety/alert semantics)
C_OK = "#8FE1BE"
C_OK_DIM = "rgba(143, 225, 190, 0.16)"
C_WARN = "#F0B85A"
C_WARN_DIM = "rgba(240, 184, 90, 0.18)"
C_DANGER = "#FF968F"
C_DANGER_DIM = "rgba(255, 150, 143, 0.18)"

# Robot Track Color Coding (--robot-1..5) — preserved for identity consistency
ROBOT_COLORS = (
    "#2e7bf7",
    "#8b7cff",
    "#e06fc4",
    "#f0a228",
    "#2bb673",
)

# Typography & Hairlines (Dark Workspace)
C_TEXT_1 = "#F2F3EA"
C_TEXT_2 = "#B2C4BC"
C_TEXT_3 = "#7F968C"

LINE = "#3D514D"
LINE_STRONG = "#82968D"

# Font Stacks
FONT_UI = '"Microsoft YaHei UI", "PingFang SC", "Segoe UI", sans-serif'
FONT_MONO = '"JetBrains Mono", "Consolas", "Cascadia Mono", monospace'

# Radii & Control Dimensions
R_CARD = 3
R_BTN = 3
R_CTRL = 3

H_BTN = 32
H_BTN_SM = 28
H_BTN_XS = 24

# Fixed Stage Shell Geometry
H_HEADER = 32
H_STATUS = 28
H_TL_HEADER = 38
H_TL_RULER = 28
H_TL_TRACK = 54

W_RIGHT_LIB = 340
W_OPBAR = 40
W_TRACK_HEAD = 168
