# @file: src/ui/home/wizard_step4_license.py
# @brief: Deployment Wizard Step 4 Machine ID fetch, .json License auto-verify & auto-deploy, and 1000ms auto-advance.
# @exports: WizardStep4License

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QMouseEvent
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from src.services.home_conn_ops import run_startup_check_op
from src.services.home_deploy_ops import get_robot_process_status_op, start_robot_processes_op
from src.services.home_license_dance_ops import deploy_license_op, get_machine_id_op, parse_and_verify_license_op
from src.services.home_task_stream import QtTaskStreamEmitter
from src.ui.common.async_task import run_in_background
from src.ui.home.home_theme import copy_text_to_clipboard

_PROGRESS_RE = re.compile(r"\[PROGRESS\s+(\d+)%\]")


def _btn(text: str, parent: QWidget, variant: str = "") -> QPushButton:
    b = QPushButton(text, parent); b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if variant:
        b.setProperty("homeBtn", variant)
    return b


def is_json_license_path(file_path: str) -> bool:
    """Enforce .json suffix whitelist for License files."""
    return bool(file_path) and Path(file_path).suffix.lower() == ".json"


class _LicenseDropZone(QFrame):
    """Drag-and-drop & clickable target accepting strictly .json license files."""

    fileDropped = Signal(str)
    invalidDropped = Signal(str)
    clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True); self.setCursor(Qt.CursorShape.PointingHandCursor); self.setMinimumHeight(108)
        self.setStyleSheet(
            "QFrame { border: 1.5px dashed #3D514D; border-radius: 3px; background: rgba(29, 48, 46, 140); }"
            "QFrame:hover { border-color: #FFBE8C; background: rgba(255, 190, 140, 14); }"
        )
        vl = QVBoxLayout(self); vl.setAlignment(Qt.AlignmentFlag.AlignCenter); vl.setSpacing(6)
        self.title_lbl = QLabel("点击选择或拖拽 license.json 文件到此处", self)
        self.title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_lbl.setStyleSheet("border: none; background: transparent; color: #F2F3EA; font-size: 13px; font-weight: 600;")
        sub = QLabel("仅接受 .json 授权文件；校验通过后将自动部署并拉起核心服务", self)
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setStyleSheet("border: none; background: transparent; color: #B2C4BC; font-size: 11px;")
        vl.addWidget(self.title_lbl); vl.addWidget(sub)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        event.acceptProposedAction() if any(is_json_license_path(u.toLocalFile()) for u in urls) else event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        local = urls[0].toLocalFile() if urls else ""
        if not is_json_license_path(local):
            self.invalidDropped.emit("仅支持 .json 格式的授权文件"); event.ignore(); return
        event.acceptProposedAction(); self.fileDropped.emit(local)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class WizardStep4License(QWidget):
    """Step 4 pane mirroring #wizard-step-4 Machine ID, License drop, and service launch."""

    prevRequested = Signal()
    nextRequested = Signal()
    advanceToStepRequested = Signal(int, bool)
    licenseDeployed = Signal()

    def __init__(self, toast_mgr: Optional[Any] = None, target_ip_getter: Optional[Callable[[], str]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._toast_mgr, self._target_ip_getter, self._closing = toast_mgr, target_ip_getter, False
        self._machine_id, self._selected_path = "", ""
        self._active_proc_task: Optional[str] = None
        self._auto_advance_pending = False

        self._emitter = QtTaskStreamEmitter(self)
        self._emitter.lineReceived.connect(self._on_proc_line)
        self._emitter.taskFinished.connect(self._on_proc_finished)

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(10)

        # Card 1: Machine ID banner
        mc = QFrame(self); mc.setProperty("homeCard", True)
        ml = QVBoxLayout(mc); ml.setContentsMargins(14, 12, 14, 12); ml.setSpacing(8)
        mt = QHBoxLayout(); mt.addWidget(self._title_lbl("硬件机器码", mc)); mt.addStretch(1)
        self.btn_copy_mid = _btn("复制机器码", mc)
        self.btn_copy_mid.clicked.connect(lambda: (copy_text_to_clipboard(self.machine_id_input.text()), self._toast("机器码已复制", "success")))
        self.btn_refresh_mid = _btn("刷新机器码", mc); self.btn_refresh_mid.clicked.connect(self.fetch_machine_id)
        mt.addWidget(self.btn_copy_mid); mt.addWidget(self.btn_refresh_mid); ml.addLayout(mt)

        self.machine_id_input = QLineEdit("", mc); self.machine_id_input.setReadOnly(True)
        self.machine_id_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.machine_id_input.setPlaceholderText("正在获取下位机 64 位机器码...")
        self.machine_id_input.setStyleSheet("font-family: Consolas, monospace; font-size: 12px; color: #FFD3B0;")
        ml.addWidget(self.machine_id_input)
        mh = QLabel("请将此 64 位机器码发送给管理员以获取对应的 license.json 授权文件。", mc)
        mh.setStyleSheet("color: #B2C4BC; font-size: 11px;"); ml.addWidget(mh); root.addWidget(mc)

        # Card 2: License Drop & Verification
        lc = QFrame(self); lc.setProperty("homeCard", True)
        ll = QVBoxLayout(lc); ll.setContentsMargins(14, 12, 14, 12); ll.setSpacing(8)
        lh = QHBoxLayout(); lh.addWidget(self._title_lbl("上传并部署 License 授权文件", lc)); lh.addStretch(1)
        self.btn_pick_lic = _btn("选择 license.json", lc); self.btn_pick_lic.clicked.connect(self.pick_license_file)
        lh.addWidget(self.btn_pick_lic); ll.addLayout(lh)

        self.drop_zone = _LicenseDropZone(lc)
        self.drop_zone.clicked.connect(self.pick_license_file)
        self.drop_zone.fileDropped.connect(self.handle_license_file)
        self.drop_zone.invalidDropped.connect(lambda m: self._toast(m, "error"))
        ll.addWidget(self.drop_zone)

        self.lbl_lic_info = QLabel("尚未导入授权文件", lc); self.lbl_lic_info.setWordWrap(True)
        self.lbl_lic_info.setStyleSheet("color: #B2C4BC; font-size: 11px; padding: 6px 8px; background: rgba(29, 48, 46, 120); border-radius: 3px;")
        ll.addWidget(self.lbl_lic_info); root.addWidget(lc)

        # Card 3: Service launch & dual badges
        sc = QFrame(self); sc.setProperty("homeCard", True)
        sl = QVBoxLayout(sc); sl.setContentsMargins(14, 12, 14, 12); sl.setSpacing(8)
        st = QHBoxLayout(); st.addWidget(self._title_lbl("服务状态", sc)); st.addSpacing(8)
        self.badge_ctrl = QLabel("运控：待检测", sc); self.badge_http = QLabel("HTTP：待检测", sc)
        self._style_badge(self.badge_ctrl, False); self._style_badge(self.badge_http, False)
        self.btn_start_svc = _btn("启动核心服务", sc, "primary")
        self.btn_start_svc.clicked.connect(lambda: self.start_robot_processes_with_progress(False))
        st.addWidget(self.badge_ctrl); st.addWidget(self.badge_http); st.addStretch(1); st.addWidget(self.btn_start_svc); sl.addLayout(st)

        pr = QHBoxLayout()
        self.lbl_proc_status = QLabel("等待授权部署后自动启动核心服务...", sc); self.lbl_proc_status.setStyleSheet("color: #B2C4BC; font-size: 11px;")
        self.lbl_proc_pct = QLabel("0%", sc); self.lbl_proc_pct.setStyleSheet("color: #FFBE8C; font-weight: 700; font-size: 11px;")
        pr.addWidget(self.lbl_proc_status); pr.addStretch(1); pr.addWidget(self.lbl_proc_pct)
        self.proc_bar = QProgressBar(sc); self.proc_bar.setRange(0, 100); self.proc_bar.setTextVisible(False); self.proc_bar.setFixedHeight(6)
        sl.addLayout(pr); sl.addWidget(self.proc_bar); root.addWidget(sc); root.addStretch(1)

        footer = QHBoxLayout()
        btn_prev = _btn("上一步", self); btn_prev.clicked.connect(self.prevRequested.emit)
        btn_next = _btn("下一步：就绪总览", self, "primary"); btn_next.clicked.connect(self.nextRequested.emit)
        footer.addWidget(btn_prev); footer.addStretch(1); footer.addWidget(btn_next); root.addLayout(footer)

    @staticmethod
    def _title_lbl(text: str, parent: QWidget) -> QLabel:
        lbl = QLabel(text, parent); lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #F2F3EA;"); return lbl

    @staticmethod
    def _style_badge(badge: QLabel, running: bool) -> None:
        bg, fg = ("rgba(143, 225, 190, 40)", "#8FE1BE") if running else ("rgba(100,116,139,35)", "#B2C4BC")
        badge.setStyleSheet(f"background: {bg}; color: {fg}; padding: 2px 8px; border-radius: 3px; font-size: 11px; font-weight: 600;")

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None:
            self._toast_mgr.show_toast(msg, kind)

    def on_enter(self, auto_trigger: bool = True) -> None:
        self._auto_advance_pending = False; self.fetch_machine_id(); self.refresh_process_status()
        if (tip := self._target_ip()):
            run_in_background(lambda: run_startup_check_op(robot_ip=tip, allow_fleet_fallback=False), on_done=self._on_existing_lic_checked)
    def _on_existing_lic_checked(self, res: Any) -> None:
        if not self._closing and isinstance(res, dict) and res.get("has_license") and res.get("license_valid") and not self._selected_path:
            self.lbl_lic_info.setText("已检测到有效 License 授权，可直接下一步或重新拖入替换")

    def _target_ip(self) -> str: return str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""

    def fetch_machine_id(self) -> None:
        self.machine_id_input.setPlaceholderText("正在读取机器码..."); tip = self._target_ip()
        run_in_background(lambda: get_machine_id_op(robot_ip=tip, allow_ssh=True), on_done=self._on_machine_id_done)

    def _on_machine_id_done(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict):
            return
        mid = str(res.get("machine_id") or "").strip()
        if res.get("success") and mid:
            self._machine_id = mid; self.machine_id_input.setText(mid)
        else:
            self.machine_id_input.setPlaceholderText(str(res.get("msg") or "获取机器码失败，请检查 SSH/HTTP 连接"))

    def refresh_process_status(self) -> None:
        tip = self._target_ip()
        run_in_background(lambda: get_robot_process_status_op(robot_ip=tip, allow_ssh=True), on_done=self._on_process_status)

    def _on_process_status(self, st: Any) -> None:
        if self._closing or not isinstance(st, dict):
            return
        if not st.get("connected"):
            ctrl_ok, http_ok = False, False
        else:
            ctrl_ok, http_ok = bool(st.get("g1_ctrl_running")), bool(st.get("http_agent_running"))
        self.badge_ctrl.setText(f"运控: {'运行中' if ctrl_ok else '未启动'}")
        self.badge_http.setText(f"HTTP 服务: {'运行中' if http_ok else '未启动'}")
        self._style_badge(self.badge_ctrl, ctrl_ok); self._style_badge(self.badge_http, http_ok)

    def pick_license_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择授权文件 (license.json)", "", "License JSON (*.json)")
        if path:
            self.handle_license_file(path)

    def handle_license_file(self, file_path: str) -> None:
        if not is_json_license_path(file_path):
            self._toast("仅支持 .json 格式的授权文件", "error"); return
        self._selected_path = file_path
        self.drop_zone.title_lbl.setText(f"已选择: {Path(file_path).name}")
        run_in_background(lambda: parse_and_verify_license_op("", file_path, self._machine_id), on_done=self._on_verified)

    def _on_verified(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict):
            return
        if not res.get("success"):
            msg = str(res.get("msg") or "License 解析失败")
            self.lbl_lic_info.setText(f"校验失败: {msg}"); self._toast(msg, "error"); return
        parsed: Dict[str, Any] = res.get("parsed") or {}
        verif: Dict[str, Any] = res.get("verification") or {}
        valid = bool(verif.get("is_match", verif.get("valid", False)))
        reason = str(verif.get("msg") or verif.get("reason") or ("授权匹配通过" if valid else "机器码或有效期不匹配"))
        self.lbl_lic_info.setText(f"客户: {parsed.get('customer') or '--'} · 动作数: {parsed.get('dance_count') or 0} · 有效期: {parsed.get('expire_date') or parsed.get('expires_at') or '--'} · {reason}")
        if not valid:
            self._toast(reason, "error"); return
        self.deploy_license(auto_advance=True)

    def deploy_license(self, auto_advance: bool = True) -> None:
        if not is_json_license_path(self._selected_path):
            return
        self.lbl_proc_status.setText("正在部署 License 至下位机..."); tip = self._target_ip()
        run_in_background(lambda: deploy_license_op("", self._selected_path, robot_ip=tip, allow_ssh=True), on_done=lambda r: self._on_deployed(r, auto_advance), on_error=lambda e: self._on_deployed({"success": False, "msg": str(e)}, False))

    def _on_deployed(self, res: Any, auto_advance: bool) -> None:
        if self._closing:
            return
        if isinstance(res, dict) and res.get("success"):
            self._toast("License 部署成功，正在启动核心服务...", "success"); self.licenseDeployed.emit()
            self.start_robot_processes_with_progress(auto_advance=auto_advance)
        else:
            msg = (res.get("msg") if isinstance(res, dict) else None) or "License 部署失败"
            self.lbl_proc_status.setText(msg); self._toast(msg, "error")

    def start_robot_processes_with_progress(self, auto_advance: bool = False) -> None:
        self._auto_advance_pending = auto_advance; self.btn_start_svc.setEnabled(False)
        self.proc_bar.setValue(10); self.lbl_proc_pct.setText("10%"); self.lbl_proc_status.setText("正在拉起 g1_ctrl 与 HTTP 服务..."); tip = self._target_ip()
        run_in_background(lambda: start_robot_processes_op(self._emitter, robot_ip=tip, allow_ssh=True), on_done=self._on_start_dispatched, on_error=lambda e: self._on_start_dispatched({"success": False, "msg": str(e)}))

    def _on_start_dispatched(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict):
            return
        if tid := res.get("task_id"):
            self._active_proc_task = str(tid); return
        self._finish_process_start(bool(res.get("success")), str(res.get("msg") or ""))

    def parse_progress_line(self, line: str) -> Optional[int]:
        if m := _PROGRESS_RE.search(line or ""):
            pct = max(0, min(100, int(m.group(1))))
            self.proc_bar.setValue(pct); self.lbl_proc_pct.setText(f"{pct}%"); return pct
        return None

    def _on_proc_line(self, task_id: str, line: str, _is_err: bool) -> None:
        if not self._closing and task_id == self._active_proc_task:
            self.parse_progress_line(line)
            if clean := (line or "").strip():
                self.lbl_proc_status.setText(clean[:80])

    def _on_proc_finished(self, task_id: str, ok: bool, msg: str) -> None:
        if not self._closing and task_id == self._active_proc_task:
            self._active_proc_task = None; self._finish_process_start(ok, msg)

    def _finish_process_start(self, ok: bool, msg: str) -> None:
        self.btn_start_svc.setEnabled(True); self.refresh_process_status()
        if ok:
            self.proc_bar.setValue(100); self.lbl_proc_pct.setText("100%"); self.lbl_proc_status.setText("核心服务已就绪")
            if self._auto_advance_pending:
                QTimer.singleShot(1000, self._trigger_step5_jump)
        else:
            self._auto_advance_pending = False; self.lbl_proc_status.setText(f"服务启动异常: {msg or '请检查日志'}"); self._toast(msg or "核心服务启动失败", "error")

    def _trigger_step5_jump(self) -> None:
        if not self._closing and self._auto_advance_pending:
            self._auto_advance_pending = False; self.advanceToStepRequested.emit(4, True)

    def cleanup(self) -> None:
        self._closing = True; self._auto_advance_pending = False
