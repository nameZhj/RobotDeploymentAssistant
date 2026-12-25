# @file: src/ui/home/wizard_step5_ready.py
# @brief: Deployment Wizard Step 4 real 5-item readiness verification pane gating Console entry.
# @exports: WizardStep5Ready

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLayout, QPushButton, QVBoxLayout, QWidget

from src.services.deployment_ready_check import verify_deployment_ready_op
from src.ui.common.async_task import run_in_background

_IDLE_CHECKS: List[Dict[str, Any]] = [
    {"key": "http", "name": "下位机通信 :8090", "ok": False, "detail": "待检测", "fix_step": 1},
    {"key": "container", "name": "Docker 容器 vsis_g1", "ok": False, "detail": "待检测", "fix_step": 2},
    {"key": "autostart", "name": "机器人编号与自启", "ok": False, "detail": "待检测", "fix_step": 2},
    {"key": "license", "name": "License 授权", "ok": False, "detail": "待检测", "fix_step": 3},
    {"key": "ctrl", "name": "核心运控服务", "ok": False, "detail": "待检测", "fix_step": 3},
]


def _clear_layout(lay: QLayout) -> None:
    while lay.count() > 0:
        if (w := lay.takeAt(0).widget()) is not None:
            w.hide()
            w.deleteLater()


class WizardStep5Ready(QWidget):
    """Step 4 pane running live 5-item readiness verification before allowing Enter Console."""

    enterConsoleRequested = Signal()
    prevRequested = Signal()
    goToStepRequested = Signal(int, bool)

    def __init__(
        self,
        toast_mgr: Optional[Any] = None,
        target_ip_getter: Optional[Callable[[], str]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._toast_mgr, self._target_ip_getter, self._closing = toast_mgr, target_ip_getter, False
        self._check_gen, self._first_fix_step = 0, 0

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(12)
        card = QFrame(self); card.setProperty("homeCard", True)
        cl = QVBoxLayout(card); cl.setContentsMargins(24, 22, 24, 22); cl.setSpacing(14)

        hdr = QHBoxLayout(); hdr.setSpacing(14)
        self._icon_lbl = QLabel("...", card)
        self._icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon_lbl.setFixedSize(48, 48)
        tbox = QVBoxLayout(); tbox.setSpacing(3)
        self._title_lbl = QLabel("等待部署就绪校验", card)
        self._title_lbl.setStyleSheet("font-size: 18px; font-weight: 800; color: #F2F3EA;")
        self._desc_lbl = QLabel("将核对下位机通信、容器、自启、License 与核心运控状态。", card)
        self._desc_lbl.setWordWrap(True)
        self._desc_lbl.setStyleSheet("font-size: 12px; color: #B2C4BC;")
        tbox.addWidget(self._title_lbl); tbox.addWidget(self._desc_lbl)
        hdr.addWidget(self._icon_lbl); hdr.addLayout(tbox, 1)
        cl.addLayout(hdr)

        list_wrap = QWidget(card); list_wrap.setObjectName("ReadyListWrap")
        list_wrap.setStyleSheet("QWidget#ReadyListWrap { background: transparent; border: none; }")
        self._checks_lay = QVBoxLayout(list_wrap)
        self._checks_lay.setContentsMargins(0, 0, 0, 0); self._checks_lay.setSpacing(8)
        cl.addWidget(list_wrap, 1)

        actions = QHBoxLayout(); actions.setSpacing(10)
        self.btn_recheck = QPushButton("重新校验", card)
        self.btn_recheck.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_recheck.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_recheck.clicked.connect(self.run_readiness_check)

        self.btn_goto_fix = QPushButton("前往处理", card)
        self.btn_goto_fix.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_goto_fix.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_goto_fix.clicked.connect(self._on_goto_fix)
        self.btn_goto_fix.hide()

        self.btn_enter = QPushButton("进入控制台", card)
        self.btn_enter.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_enter.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_enter.setProperty("homeBtn", "primary")
        self.btn_enter.setMinimumSize(160, 36)
        self.btn_enter.setEnabled(False)
        self.btn_enter.clicked.connect(self.enterConsoleRequested.emit)

        actions.addStretch(1); actions.addWidget(self.btn_recheck); actions.addWidget(self.btn_goto_fix); actions.addWidget(self.btn_enter)
        cl.addLayout(actions)
        root.addWidget(card, 1)

        footer = QHBoxLayout()
        btn_prev = QPushButton("上一步", self); btn_prev.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_prev.clicked.connect(self.prevRequested.emit)
        footer.addWidget(btn_prev); footer.addStretch(1)
        root.addLayout(footer)
        self._set_idle_ui()

    def _style_icon(self, symbol: str, fg: str, bg: str, border: str) -> None:
        self._icon_lbl.setText(symbol)
        self._icon_lbl.setStyleSheet(
            f"background: {bg}; border: 2px solid {border}; border-radius: 24px;"
            f"color: {fg}; font-size: 22px; font-weight: 800;"
        )

    def _render_checks(self, checks: List[Dict[str, Any]], pending: bool = False) -> None:
        _clear_layout(self._checks_lay)
        for item in checks:
            row = QFrame(self)
            ok = bool(item.get("ok"))
            border = "rgba(255, 190, 140, 60)" if pending else ("rgba(143, 225, 190, 85)" if ok else "rgba(255, 150, 143, 95)")
            bg = "rgba(29, 48, 46, 155)"
            row.setStyleSheet(f"QFrame {{ background: {bg}; border: 1px solid {border}; border-radius: 3px; }}")
            rl = QHBoxLayout(row); rl.setContentsMargins(14, 10, 14, 10); rl.setSpacing(10)
            name = QLabel(str(item.get("name") or ""), row)
            name.setStyleSheet("font-size: 13px; font-weight: 700; color: #F2F3EA; border: none; background: transparent;")
            detail = QLabel(str(item.get("detail") or ""), row)
            detail.setStyleSheet("font-size: 12px; color: #B2C4BC; border: none; background: transparent;")
            st_txt = "检测中" if pending else ("通过" if ok else "未通过")
            st_fg = "#FFD3B0" if pending else ("#8FE1BE" if ok else "#FF968F")
            st_lbl = QLabel(st_txt, row)
            st_lbl.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {st_fg}; border: none; background: transparent;")
            rl.addWidget(name); rl.addWidget(detail, 1); rl.addWidget(st_lbl)
            self._checks_lay.addWidget(row)

    def _set_idle_ui(self) -> None:
        self._first_fix_step = 0
        self.btn_enter.setEnabled(False)
        self.btn_goto_fix.hide()
        self._style_icon("...", "#FFD3B0", "rgba(255, 190, 140, 28)", "#FFD3B0")
        self._title_lbl.setText("等待部署就绪校验")
        self._desc_lbl.setText("进入本页后自动执行 5 项实机校验，全部通过后可进入控制台。")
        self._render_checks(_IDLE_CHECKS, pending=True)

    def _on_goto_fix(self) -> None:
        if self._first_fix_step > 0:
            self.goToStepRequested.emit(self._first_fix_step, self._first_fix_step in (2, 3))

    def on_enter(self, auto_trigger: bool = True) -> None:
        if not auto_trigger:
            self._set_idle_ui()
            return
        self.run_readiness_check()

    def run_readiness_check(self) -> None:
        self._check_gen += 1
        gen = self._check_gen
        self.btn_enter.setEnabled(False)
        self.btn_goto_fix.hide()
        self._style_icon("...", "#FFD3B0", "rgba(255, 190, 140, 28)", "#FFD3B0")
        self._title_lbl.setText("正在校验部署状态...")
        self._desc_lbl.setText("正在实机核对通信、容器、自启、License 与核心运控...")
        self._render_checks(_IDLE_CHECKS, pending=True)
        tip = str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""
        run_in_background(
            lambda: verify_deployment_ready_op(robot_ip=tip, allow_ssh=True),
            busy_widgets=[self.btn_recheck],
            on_done=lambda res, g=gen: self._on_check_done(res, g),
            on_error=lambda err, g=gen: self._on_check_error(str(err), g),
        )

    def _on_check_done(self, res: Any, gen: int) -> None:
        if self._closing or gen != self._check_gen or not isinstance(res, dict):
            return
        self.apply_readiness_result(res)

    def _on_check_error(self, err: str, gen: int) -> None:
        if self._closing or gen != self._check_gen:
            return
        self.apply_readiness_result(
            {"ready": False, "first_fix_step": 1, "summary": f"校验异常: {err}", "checks": _IDLE_CHECKS}
        )

    def apply_readiness_result(self, res: Dict[str, Any]) -> None:
        ready = bool(res.get("ready"))
        checks = list(res.get("checks") or _IDLE_CHECKS)
        self._first_fix_step = 0 if ready else int(res.get("first_fix_step") or 0)
        self._render_checks(checks, pending=False)
        self.btn_enter.setEnabled(ready)
        if ready:
            self._style_icon("✓", "#8FE1BE", "rgba(143, 225, 190, 40)", "#8FE1BE")
            self._title_lbl.setText("机器人环境部署就绪")
            self.btn_goto_fix.hide()
        else:
            self._style_icon("!", "#FF968F", "rgba(255, 150, 143, 36)", "#FF968F")
            self._title_lbl.setText("部署尚未就绪")
            if self._first_fix_step > 0:
                self.btn_goto_fix.setText(f"返回第 {self._first_fix_step} 步处理")
                self.btn_goto_fix.show()
            else:
                self.btn_goto_fix.hide()
        self._desc_lbl.setText(str(res.get("summary") or ""))

    def cleanup(self) -> None:
        self._closing = True
