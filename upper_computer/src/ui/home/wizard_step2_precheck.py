# @file: src/ui/home/wizard_step2_precheck.py
# @brief: Deployment Wizard environment precheck grid with auto-advance to Step 2 and FixStreamModal repair hook.
# @exports: WizardStep2Precheck

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from backend.deployment_core import deployment_core
from backend.ssh_client import ssh_manager
from src.services.home_conn_ops import get_single_robot_status_op
from src.services.home_deploy_ops import run_fix_docker_stream_op, run_precheck_op
from src.services.home_task_stream import QtTaskStreamEmitter
from src.ui.common.async_task import run_in_background
from src.ui.home.home_modals import FixStreamModal
from src.ui.home.home_theme import copy_text_to_clipboard

_BADGE_MAP = {
    "ok": ("正常", "rgba(143, 225, 190, 38)", "#8FE1BE"),
    "error": ("异常", "rgba(255, 150, 143, 46)", "#FF968F"),
    "warning": ("关注", "rgba(240, 184, 90, 46)", "#F0B85A"),
    "info": ("可选", "rgba(255, 190, 140, 41)", "#FFD3B0"),
}


def _clear_grid(grid: QLayout) -> None:
    while grid.count() > 0:
        item = grid.takeAt(0)
        if (w := item.widget()) is not None:
            w.hide()
            w.deleteLater()


class WizardStep2Precheck(QWidget):
    """Step 2 pane mirroring #wizard-step-2 environment precheck grid."""

    prevRequested = Signal()
    nextRequested = Signal()
    advanceToStepRequested = Signal(int, bool)
    precheckCompleted = Signal(bool)

    def __init__(
        self,
        toast_mgr: Optional[Any] = None,
        target_ip_getter: Optional[Callable[[], str]] = None,
        embedded: bool = False,
        allow_auto_advance: Optional[bool] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._toast_mgr, self._target_ip_getter, self._closing = toast_mgr, target_ip_getter, False
        self._embedded = embedded
        self._allow_auto_advance = (not embedded) if allow_auto_advance is None else bool(allow_auto_advance)
        self._precheck_gen = 0
        self._fix_modal: Optional[FixStreamModal] = None
        self._emitter = QtTaskStreamEmitter(self)
        self._active_task_id: Optional[str] = None
        self._emitter.taskFinished.connect(self._on_fix_finished)

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(12)
        card = QFrame(self); card.setProperty("homeCard", True)
        cl = QVBoxLayout(card); cl.setContentsMargins(16, 12, 16, 12); cl.setSpacing(8)

        hdr = QHBoxLayout()
        title = QLabel("环境预检", card); title.setStyleSheet("font-size: 14px; font-weight: 700; color: #F2F3EA;")
        self.btn_recheck = QPushButton("重新检测", card); self.btn_recheck.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_recheck.clicked.connect(lambda: self.run_precheck(self._allow_auto_advance))
        hdr.addWidget(title); hdr.addStretch(1); hdr.addWidget(self.btn_recheck)
        cl.addLayout(hdr)

        scroll = QScrollArea(card); scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
        self._grid_host = QWidget(scroll)
        self._grid = QGridLayout(self._grid_host); self._grid.setContentsMargins(0, 0, 0, 0); self._grid.setSpacing(10)
        self.reset_idle_hint()
        scroll.setWidget(self._grid_host)
        cl.addWidget(scroll, 1)
        root.addWidget(card, 1)

        if not embedded:
            footer = QHBoxLayout()
            btn_prev = QPushButton("上一步", self); btn_prev.setFocusPolicy(Qt.FocusPolicy.NoFocus); btn_prev.clicked.connect(self.prevRequested.emit)
            btn_next = QPushButton("下一步：镜像与自启配置", self); btn_next.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn_next.setProperty("homeBtn", "primary"); btn_next.clicked.connect(self.nextRequested.emit)
            footer.addWidget(btn_prev); footer.addStretch(1); footer.addWidget(btn_next)
            root.addLayout(footer)

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None:
            self._toast_mgr.show_toast(msg, kind)

    def show_lora_only_hint(self, lora_port: str = "") -> None:
        self._precheck_gen += 1; _clear_grid(self._grid)
        port_s = f" ({lora_port})" if lora_port else ""
        lbl = QLabel(f"当前为 LingBridge 连接{port_s}，请先在第一步配置 Wi-Fi 或接入网线后再执行预检。", self._grid_host)
        lbl.setWordWrap(True); lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("color: #F0B85A; font-size: 13px; padding: 20px;")
        self._grid.addWidget(lbl, 0, 0, 1, 2)

    def reset_idle_hint(self) -> None:
        self._precheck_gen += 1
        _clear_grid(self._grid)
        hint = "进入本页后自动检测，或点击「重新检测」" if self._embedded else "正在检测环境指标..."
        lbl = QLabel(hint, self._grid_host)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("color: #B2C4BC; font-size: 13px; padding: 20px;")
        self._grid.addWidget(lbl, 0, 0, 1, 2)

    def on_enter(self, auto_trigger: bool = True) -> None:
        self.run_precheck(auto_advance=auto_trigger)

    def run_precheck(self, auto_advance: bool = True, robot_ip: str = "") -> None:
        self._precheck_gen += 1
        gen = self._precheck_gen
        _clear_grid(self._grid)
        lbl = QLabel("正在检测环境指标，请稍候...", self._grid_host)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter); lbl.setStyleSheet("color: #FFBE8C; font-size: 13px; padding: 20px;")
        self._grid.addWidget(lbl, 0, 0, 1, 2)
        tip = (robot_ip or "").strip() or (str(self._target_ip_getter() or "").strip() if self._target_ip_getter else "")
        run_in_background(
            lambda: self._fetch_precheck_bundle(tip),
            busy_widgets=[self.btn_recheck],
            on_done=lambda bundle, g=gen: self._on_bundle_ready(bundle, auto_advance, g),
            on_error=lambda err, g=gen: self._show_precheck_err(f"预检异常: {err}", g),
        )

    @staticmethod
    def _fetch_precheck_bundle(robot_ip: str) -> Dict[str, Any]:
        if ssh_manager.is_connected():
            data = deployment_core.run_environment_precheck()
            if isinstance(data, dict) and data.get("error"):
                return {"net_connected": True, "precheck": {"success": False, "msg": str(data["error"]), "data": data}}
            return {"net_connected": True, "precheck": {"success": True, "data": data}}
        st = get_single_robot_status_op(robot_ip)
        net_conn = bool(st.get("connected") or st.get("ssh_connected"))
        return {"net_connected": net_conn, "precheck": run_precheck_op(robot_ip=robot_ip, allow_ssh=True)}

    def _on_bundle_ready(self, bundle: Any, auto_advance: bool, gen: int) -> None:
        if self._closing or gen != self._precheck_gen or not isinstance(bundle, dict):
            return
        self.render_precheck_result(bundle.get("precheck"), bool(bundle.get("net_connected")), auto_advance)

    def _show_precheck_err(self, msg: str, gen: int = 0) -> None:
        if self._closing or (gen and gen != self._precheck_gen):
            return
        _clear_grid(self._grid)
        lbl = QLabel(msg, self._grid_host); lbl.setWordWrap(True); lbl.setStyleSheet("color: #FF968F; padding: 18px;")
        self._grid.addWidget(lbl, 0, 0, 1, 2)
        self.precheckCompleted.emit(False)

    def render_precheck_result(self, res: Any, net_connected: bool, auto_advance: bool = False) -> None:
        if self._closing:
            return
        if not isinstance(res, dict) or not res.get("success") or not isinstance(res.get("data"), dict):
            msg = res.get("msg") if isinstance(res, dict) else "未知错误"
            return self._show_precheck_err(f"预检失败: {msg}")
        data = res["data"]
        items = data.get("items") or {}
        _clear_grid(self._grid)
        col_idx = 0
        for key, item in items.items():
            if (net_connected and key == "serial_ch341") or not isinstance(item, dict):
                continue
            card = self._build_item_card(key, item)
            self._grid.addWidget(card, col_idx // 2, col_idx % 2)
            col_idx += 1
        passed = bool(data.get("all_passed"))
        if passed:
            if auto_advance and self._allow_auto_advance:
                self._toast("运行环境预检通过，自动进入镜像与自启配置...", "success")
                QTimer.singleShot(800, lambda: (None if self._closing else self.advanceToStepRequested.emit(2, True)))
            else:
                self._toast("运行环境预检通过", "success")
        else:
            self._toast("检测到部分环境指标异常，请处理后继续", "warning")
        self.precheckCompleted.emit(passed)

    def _build_item_card(self, key: str, item: Dict[str, Any]) -> QFrame:
        box = QFrame(self._grid_host)
        box.setStyleSheet("QFrame { background: rgba(29, 48, 46, 166); border: 1px solid rgba(255,255,255,20); border-radius: 3px; }")
        bl = QVBoxLayout(box); bl.setContentsMargins(12, 10, 12, 10); bl.setSpacing(5)
        top = QHBoxLayout(); top.setSpacing(6)
        name = str(item.get("name") or key)
        nl = QLabel(name, box); nl.setStyleSheet("font-size: 13px; font-weight: 700; color: #F2F3EA; background: transparent; border: none;")
        top.addWidget(nl)
        b_txt, b_bg, b_fg = _BADGE_MAP.get(str(item.get("status") or ""), _BADGE_MAP["ok"])
        badge = QLabel(b_txt, box)
        badge.setStyleSheet(f"background: {b_bg}; color: {b_fg}; border: none; border-radius: 3px; padding: 1px 6px; font-size: 11px; font-weight: 600;")
        top.addWidget(badge); top.addStretch(1)

        copy_txt = f"【{name}】状态: {item.get('status')}\n指标/版本: {item.get('version')}\n说明: {item.get('msg')}"
        btn_cp = QPushButton("复制", box); btn_cp.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_cp.setStyleSheet("padding: 2px 6px; font-size: 11px;")
        btn_cp.clicked.connect(lambda _=False, t=copy_txt: copy_text_to_clipboard(t, self._toast_mgr, "指标信息已复制"))
        top.addWidget(btn_cp)
        if item.get("can_fix") and key == "docker":
            btn_fix = QPushButton("修复", box); btn_fix.setFocusPolicy(Qt.FocusPolicy.NoFocus); btn_fix.setProperty("homeBtn", "primary")
            btn_fix.setStyleSheet("padding: 2px 8px; font-size: 11px;")
            btn_fix.clicked.connect(lambda _=False, k=key: self.run_fix_item(k))
            top.addWidget(btn_fix)
        bl.addLayout(top)

        ver = QLabel(str(item.get("version") or "无版本信息"), box)
        ver.setWordWrap(True); ver.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ver.setStyleSheet("color: #FFBE8C; font-family: Consolas, monospace; font-size: 12px; background: transparent; border: none;")
        msg = QLabel(str(item.get("msg") or ""), box)
        msg.setWordWrap(True); msg.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        msg.setStyleSheet("color: #B2C4BC; font-size: 11.5px; background: transparent; border: none;")
        bl.addWidget(ver); bl.addWidget(msg)
        return box

    def run_fix_item(self, key: str) -> None:
        if key != "docker":
            return
        if self._fix_modal is None:
            self._fix_modal = FixStreamModal(self._toast_mgr, self)
        self._fix_modal.reset_for_task(title="正在自动修复 Docker 运行环境", status="正在初始化修复任务...")
        tip = str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""
        self._active_task_id = run_fix_docker_stream_op(self._emitter, robot_ip=tip, allow_ssh=True)
        self._fix_modal.bind_stream(self._emitter, task_id=self._active_task_id)
        self._fix_modal.show(); self._fix_modal.raise_()

    def _on_fix_finished(self, tid: str, ok: bool, _summary: str) -> None:
        if self._closing or tid != self._active_task_id:
            return
        self._active_task_id = None
        self.run_precheck(auto_advance=bool(ok and self._allow_auto_advance))

    def cleanup(self) -> None:
        self._closing = True
        if self._fix_modal is not None:
            self._fix_modal.close()
