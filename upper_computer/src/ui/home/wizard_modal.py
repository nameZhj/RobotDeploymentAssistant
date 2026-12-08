# @file: src/ui/home/wizard_modal.py
# @brief: 5-step DeploymentWizardModal dialog hosting clickable progress bar, already-ready banner, and Step 1..5 stack.
# @exports: WIZARD_STEPS, DeploymentWizardModal

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent, QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from src.services.home_conn_ops import get_status_snapshot_op, run_startup_check_op
from src.ui.common.async_task import run_in_background
from src.ui.home.home_theme import build_home_stylesheet
from src.ui.home.wizard_step1_connect import WizardStep1Connect
from src.ui.home.wizard_step2_precheck import WizardStep2Precheck
from src.ui.home.wizard_step3_image import WizardStep3Image
from src.ui.home.wizard_step4_license import WizardStep4License
from src.ui.home.wizard_step5_ready import WizardStep5Ready

WIZARD_STEPS: Tuple[Tuple[int, str], ...] = (
    (1, "连接与发现"),
    (2, "环境预检"),
    (3, "镜像与自启配置"),
    (4, "机器码与License"),
    (5, "部署就绪"),
)


class DeploymentWizardModal(QDialog):
    """5-step automated deployment wizard modal mirroring #wizard-modal."""

    statusChanged = Signal()
    licenseDeployed = Signal()
    completedAndReturnRequested = Signal()

    def __init__(self, toast_mgr: Optional[Any] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._toast_mgr, self._closing = toast_mgr, False
        self.current_step = 1
        self.total_steps = len(WIZARD_STEPS)

        self.setObjectName("WizardModal")
        self.setWindowTitle("VSISLAB 机器人自动化部署向导")
        self.setModal(True)
        self.setMaximumWidth(1200)
        self.setMinimumSize(860, 620)
        self.resize(1120, 740)
        self.setStyleSheet(build_home_stylesheet())

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        title = QLabel("VSISLAB 机器人自动化部署向导", self)
        title.setStyleSheet("font-size: 16px; font-weight: 700; color: #f9fafb;")
        btn_close = QPushButton("✕", self)
        btn_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_close.setFixedSize(30, 30)
        btn_close.setToolTip("关闭向导 (右上角随时可重新唤起)")
        btn_close.setStyleSheet(
            "QPushButton { background: transparent; border: none; color: #9ca3af; font-size: 15px; border-radius: 6px; padding: 0; }"
            "QPushButton:hover { background: rgba(255,255,255,24); color: #ffffff; }"
        )
        btn_close.clicked.connect(self.close_modal)
        hdr.addWidget(title); hdr.addStretch(1); hdr.addWidget(btn_close)
        root.addLayout(hdr)

        self.ready_banner = QFrame(self)
        self.ready_banner.setStyleSheet(
            "QFrame { background: rgba(16,185,129,36); border: 1px solid rgba(16,185,129,115); border-radius: 8px; }"
        )
        r_lay = QHBoxLayout(self.ready_banner); r_lay.setContentsMargins(14, 10, 14, 10); r_lay.setSpacing(12)
        r_txt = QLabel("检测到机器人已完成部署，可正常发送指令与获取舞蹈，无需重复执行一键部署。", self.ready_banner)
        r_txt.setWordWrap(True); r_txt.setStyleSheet("color: #a7f3d0; font-size: 13px; background: transparent; border: none;")
        btn_ret = QPushButton("直接返回控制台", self.ready_banner)
        btn_ret.setFocusPolicy(Qt.FocusPolicy.NoFocus); btn_ret.setProperty("homeBtn", "success")
        btn_ret.clicked.connect(self.close_modal)
        r_lay.addWidget(r_txt, 1); r_lay.addWidget(btn_ret)
        self.ready_banner.setVisible(False)
        root.addWidget(self.ready_banner)

        steps_row = QHBoxLayout(); steps_row.setSpacing(8)
        self._step_buttons: List[Tuple[int, QPushButton]] = []
        for num, label in WIZARD_STEPS:
            btn = QPushButton(f"{num}  {label}", self)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, s=num: self.go_to_step(s, False))
            self._step_buttons.append((num, btn))
            steps_row.addWidget(btn, 1)
        root.addLayout(steps_row)

        self.stack = QStackedWidget(self)
        self.step1_page = WizardStep1Connect(toast_mgr=toast_mgr, parent=self.stack)
        self.step2_page = WizardStep2Precheck(toast_mgr=toast_mgr, parent=self.stack)
        self.step3_page = WizardStep3Image(toast_mgr=toast_mgr, parent=self.stack)
        self.step4_page = WizardStep4License(toast_mgr=toast_mgr, parent=self.stack)
        self.step5_page = WizardStep5Ready(parent=self.stack)
        self._step_pages: Dict[int, QWidget] = {
            1: self.step1_page,
            2: self.step2_page,
            3: self.step3_page,
            4: self.step4_page,
            5: self.step5_page,
        }
        for step_num in range(1, 6):
            self.stack.addWidget(self._step_pages[step_num])
        root.addWidget(self.stack, 1)

        self.step1_page.nextRequested.connect(self.next_step)
        self.step1_page.advanceToStepRequested.connect(self.go_to_step)
        self.step1_page.statusChanged.connect(self.statusChanged.emit)
        self.step2_page.prevRequested.connect(self.prev_step)
        self.step2_page.nextRequested.connect(self.next_step)
        self.step2_page.advanceToStepRequested.connect(self.go_to_step)
        self.step3_page.prevRequested.connect(self.prev_step)
        self.step3_page.nextRequested.connect(self.next_step)
        self.step3_page.statusChanged.connect(self.statusChanged.emit)
        self.step4_page.prevRequested.connect(self.prev_step)
        self.step4_page.nextRequested.connect(self.next_step)
        self.step4_page.advanceToStepRequested.connect(self.go_to_step)
        self.step4_page.licenseDeployed.connect(self.licenseDeployed.emit)
        self.step5_page.prevRequested.connect(self.prev_step)
        self.step5_page.enterConsoleRequested.connect(self._on_enter_console)

        self._update_step_styles()

    def set_step_page(self, step_num: int, widget: QWidget) -> None:
        """Replace a step pane (used by Step 09 for Steps 3..5)."""
        if step_num not in self._step_pages:
            return
        old = self._step_pages[step_num]
        idx = self.stack.indexOf(old)
        self.stack.removeWidget(old)
        old.setParent(None); old.deleteLater()
        self._step_pages[step_num] = widget
        self.stack.insertWidget(idx, widget)
        if self.current_step == step_num:
            self.stack.setCurrentWidget(widget)

    def _update_step_styles(self) -> None:
        for num, btn in self._step_buttons:
            if num == self.current_step:
                css = (
                    "QPushButton { background: rgba(0,210,255,46); border: 1px solid #00f0ff; "
                    "color: #00f0ff; font-weight: 700; border-radius: 8px; padding: 7px 10px; }"
                )
            elif num < self.current_step:
                css = (
                    "QPushButton { background: rgba(16,185,129,31); border: 1px solid rgba(16,185,129,115); "
                    "color: #34d399; font-weight: 600; border-radius: 8px; padding: 7px 10px; }"
                )
            else:
                css = (
                    "QPushButton { background: rgba(30,41,59,128); border: 1px solid rgba(255,255,255,26); "
                    "color: #9ca3af; font-weight: 500; border-radius: 8px; padding: 7px 10px; }"
                )
            btn.setStyleSheet(css)

    def open_modal(self, step: int = 1, check_ready: bool = True) -> None:
        if (scr := QGuiApplication.primaryScreen()) is not None:
            geo = scr.availableGeometry()
            self.resize(min(1140, int(geo.width() * 0.92)), min(760, int(geo.height() * 0.92)))
        self._closing = False
        for page in self._step_pages.values():
            if hasattr(page, "_closing"):
                page._closing = False
        self.show(); self.raise_(); self.activateWindow()
        self.go_to_step(step, auto_trigger=True)
        if check_ready:
            self.check_already_deployed_banner()

    def _on_enter_console(self) -> None:
        self.completedAndReturnRequested.emit()
        self.close_modal()

    def close_modal(self) -> None:
        self.close()

    def go_to_step(self, step: int, auto_trigger: bool = True) -> None:
        if step < 1 or step > self.total_steps or self._closing:
            return
        if self.current_step == 3 and step != 3:
            self.step3_page.stop_timers()
        self.current_step = step
        self._update_step_styles()
        page = self._step_pages.get(step)
        if page is not None:
            self.stack.setCurrentWidget(page)
            if callable(enter := getattr(page, "on_enter", None)):
                enter(auto_trigger)

    def next_step(self) -> None:
        if self.current_step == 1:
            run_in_background(
                get_status_snapshot_op,
                on_done=lambda st: (None if self._closing else self.go_to_step(3 if (isinstance(st, dict) and (st.get("connected") or st.get("ssh_connected"))) else 2, True)),
                on_error=lambda _e: (None if self._closing else self.go_to_step(2, True)),
            )
            return
        self.go_to_step(self.current_step + 1, True)

    def prev_step(self) -> None:
        self.go_to_step(self.current_step - 1, False)

    def check_already_deployed_banner(self) -> None:
        run_in_background(
            run_startup_check_op,
            on_done=lambda res: (None if self._closing else self.apply_ready_banner(res)),
            on_error=lambda _e: (None if self._closing else self.ready_banner.setVisible(False)),
        )

    def apply_ready_banner(self, res: Any) -> bool:
        ready = bool(
            isinstance(res, dict) and res.get("connected") and not res.get("first_time")
            and res.get("has_license") and res.get("license_valid")
            and res.get("is_container_running") and res.get("is_ctrl_running")
        )
        self.ready_banner.setVisible(ready)
        return ready

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closing = True
        for page in self._step_pages.values():
            if callable(fn := getattr(page, "cleanup", None)):
                fn()
        super().closeEvent(event)
