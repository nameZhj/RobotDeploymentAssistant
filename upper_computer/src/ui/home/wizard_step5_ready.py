# @file: src/ui/home/wizard_step5_ready.py
# @brief: Deployment Wizard Step 5 centered completion pane with Enter Console action.
# @exports: WizardStep5Ready

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class WizardStep5Ready(QWidget):
    """Step 5 pane mirroring #wizard-step-5 completion view."""

    enterConsoleRequested = Signal()
    prevRequested = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        card = QFrame(self)
        card.setProperty("homeCard", True)
        cl = QVBoxLayout(card)
        cl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cl.setContentsMargins(32, 36, 32, 36)
        cl.setSpacing(14)

        icon_lbl = QLabel("✓", card)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_lbl.setFixedSize(64, 64)
        icon_lbl.setStyleSheet(
            "background: rgba(16,185,129,40); border: 2px solid #10b981; border-radius: 32px;"
            "color: #34d399; font-size: 30px; font-weight: 800;"
        )

        title = QLabel("机器人环境部署就绪", card)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 20px; font-weight: 800; color: #f9fafb;")

        desc = QLabel(
            "下位机镜像、物理编号自启与 License 授权均已配置完成，核心服务运行正常。",
            card,
        )
        desc.setWordWrap(True)
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        desc.setStyleSheet("font-size: 13px; color: #9ca3af; max-width: 460px;")

        self.btn_enter = QPushButton("进入控制台", card)
        self.btn_enter.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_enter.setProperty("homeBtn", "primary")
        self.btn_enter.setMinimumSize(180, 38)
        self.btn_enter.clicked.connect(self.enterConsoleRequested.emit)

        cl.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignCenter)
        cl.addWidget(title)
        cl.addWidget(desc)
        cl.addSpacing(6)
        cl.addWidget(self.btn_enter, 0, Qt.AlignmentFlag.AlignCenter)
        root.addWidget(card, 1)

        footer = QHBoxLayout()
        btn_prev = QPushButton("上一步", self)
        btn_prev.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_prev.clicked.connect(self.prevRequested.emit)
        footer.addWidget(btn_prev)
        footer.addStretch(1)
        root.addLayout(footer)
