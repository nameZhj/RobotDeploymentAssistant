# @file: src/ui/home/wizard_step3_widgets.py
# @brief: Shared constants and compact UI widget factories for Deployment Wizard Step 2 image & autostart card.
# @exports: DEFAULT_REMOTE_TAR, ROBOT_ID_CHIPS, LOAD_STAGES, mk_wiz_btn, mk_wiz_lbl, mk_wiz_card, mk_progress_box

from __future__ import annotations

from typing import Any, Callable, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

from backend.deployment_core import DEFAULT_REMOTE_IMAGE_TAR

DEFAULT_REMOTE_TAR = DEFAULT_REMOTE_IMAGE_TAR

ROBOT_ID_CHIPS: Tuple[str, ...] = ("A", "B", "C", "D", "R1", "G1_02")
LOAD_STAGES = (
    ("[STEP 1/", 12.0, "正在检查板载镜像归档..."),
    ("[STEP 2/", 30.0, "正在解压镜像归档 (预计 30~60 秒)..."),
    ("[STEP 3/", 55.0, "正在导入 Docker 镜像..."),
    ("固化启动容器", 75.0, "正在启动容器 vsis_g1 并同步配置..."),
    ("[5/6]", 90.0, "正在自动部署下位机 :8090 与桥接..."),
)


def mk_wiz_btn(text: str, parent: QWidget, variant: str = "", on_click: Optional[Callable[[], Any]] = None) -> QPushButton:
    btn = QPushButton(text, parent)
    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if variant:
        btn.setProperty("homeBtn", variant)
    if on_click is not None:
        btn.clicked.connect(on_click)
    return btn


def mk_wiz_lbl(text: str, parent: QWidget, css: str = "color: #9ca3af; font-size: 11px;") -> QLabel:
    lbl = QLabel(text, parent)
    lbl.setStyleSheet(css)
    return lbl


def mk_wiz_card(parent: QWidget, title: str, badge_text: str, badge_css: str) -> Tuple[QFrame, QVBoxLayout, QLabel]:
    card = QFrame(parent)
    card.setProperty("homeCard", True)
    vl = QVBoxLayout(card)
    vl.setContentsMargins(14, 12, 14, 12)
    vl.setSpacing(8)
    hdr = QHBoxLayout()
    hdr.addWidget(mk_wiz_lbl(title, card, "font-size: 13px; font-weight: 700; color: #f9fafb;"))
    hdr.addStretch(1)
    badge = mk_wiz_lbl(badge_text, card, badge_css)
    hdr.addWidget(badge)
    vl.addLayout(hdr)
    return card, vl, badge


def mk_progress_box(parent: QWidget, init_text: str, pct_color: str) -> Tuple[QFrame, QLabel, QLabel, QProgressBar]:
    wrap = QFrame(parent)
    wrap.hide()
    wrap.setStyleSheet("background: rgba(15,23,42,160); border: 1px solid #334155; border-radius: 6px;")
    vl = QVBoxLayout(wrap)
    vl.setContentsMargins(10, 8, 10, 8)
    vl.setSpacing(4)
    top = QHBoxLayout()
    lbl = mk_wiz_lbl(init_text, wrap, "color: #cbd5e1; font-size: 11px;")
    pct = mk_wiz_lbl("0%", wrap, f"color: {pct_color}; font-weight: 700; font-size: 11px;")
    top.addWidget(lbl)
    top.addStretch(1)
    top.addWidget(pct)
    bar = QProgressBar(wrap)
    bar.setRange(0, 100)
    bar.setTextVisible(False)
    bar.setFixedHeight(6)
    vl.addLayout(top)
    vl.addWidget(bar)
    return wrap, lbl, pct, bar
