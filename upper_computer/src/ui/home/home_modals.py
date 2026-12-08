# @file: src/ui/home/home_modals.py
# @brief: Pure-Python Qt modals mirroring modals.html: FixStreamModal, HomeAddRobotModal, and PassiveConfirmModal.
# @exports: FixStreamModal, HomeAddRobotModal, PassiveConfirmModal

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from src.services.robot_ip_discovery_service import discover_robot_by_ip_op
from src.ui.common.async_task import run_in_background
from src.ui.home.home_overlays import HelpBubbleIcon
from src.ui.home.home_theme import build_home_stylesheet, copy_text_to_clipboard

_IPV4_PART_RE = re.compile(r"^\d{1,3}$")


def _is_valid_ipv4(ip: str) -> bool:
    parts = str(ip or "").strip().split(".")
    return len(parts) == 4 and all(_IPV4_PART_RE.fullmatch(p) and 0 <= int(p) <= 255 for p in parts)


def _mk_btn(parent: QWidget, text: str, slot: Any, home_btn: str = "", css: str = "") -> QPushButton:
    btn = QPushButton(text, parent)
    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if home_btn:
        btn.setProperty("homeBtn", home_btn)
    if css:
        btn.setStyleSheet(css)
    btn.clicked.connect(slot)
    return btn


def _setup_modal(dlg: QDialog, title: str, width: int, spacing: int = 12) -> Tuple[QVBoxLayout, QHBoxLayout, QLabel]:
    dlg.setObjectName("HomeDialog")
    dlg.setWindowTitle(title)
    dlg.setModal(True)
    dlg.setFixedWidth(width)
    dlg.setStyleSheet(build_home_stylesheet())
    root = QVBoxLayout(dlg)
    root.setContentsMargins(18, 16, 18, 16)
    root.setSpacing(spacing)
    hdr = QHBoxLayout()
    lbl = QLabel(title, dlg)
    lbl.setStyleSheet("font-size: 16px; font-weight: 700; color: #f9fafb;")
    hdr.addWidget(lbl)
    hdr.addStretch(1)
    root.addLayout(hdr)
    return root, hdr, lbl


def _make_close_btn(parent: QWidget, slot: Any) -> QPushButton:
    btn = _mk_btn(
        parent, "✕", slot,
        css="QPushButton { background: transparent; border: none; color: #9ca3af; font-size: 14px; border-radius: 6px; padding: 0; } QPushButton:hover { background: rgba(255,255,255,24); color: #ffffff; }",
    )
    btn.setFixedSize(28, 28)
    btn.setToolTip("关闭 (Esc)")
    return btn


def _add_label_row(root: QVBoxLayout, parent: QWidget, left_txt: str, right_txt: str) -> None:
    row = QHBoxLayout()
    row.addWidget(QLabel(left_txt, parent))
    row.addStretch(1)
    hint = QLabel(right_txt, parent)
    hint.setProperty("homeMuted", True)
    row.addWidget(hint)
    root.addLayout(row)


class FixStreamModal(QDialog):
    """720px streaming progress and terminal echo dialog mirroring #fix-stream-modal."""

    def __init__(self, toast_mgr: Optional[Any] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._toast_mgr, self._bound_emitter, self._bound_task_id = toast_mgr, None, None
        root, hdr, self._title_lbl = _setup_modal(self, "正在执行机器人端驱动编译与修复", 720, spacing=12)
        self.setWindowTitle("实时执行日志")
        self._title_lbl.setStyleSheet("font-size: 15px; font-weight: 700; color: #f9fafb;")
        hdr.addWidget(_mk_btn(self, "复制日志", lambda: copy_text_to_clipboard(self._console.toPlainText(), self._toast_mgr, "任务执行日志已复制")))
        hdr.addWidget(_mk_btn(self, "关闭", self.close))

        prog_card = QFrame(self)
        prog_card.setStyleSheet("QFrame { background: rgba(0, 0, 0, 76); border: 1px solid rgba(255, 255, 255, 16); border-radius: 8px; }")
        p_lay = QVBoxLayout(prog_card)
        p_lay.setContentsMargins(14, 12, 14, 12)
        p_lay.setSpacing(6)
        top_p = QHBoxLayout()
        self._step_lbl = QLabel("正在初始化编译环境...", prog_card)
        self._step_lbl.setStyleSheet("color: #00f0ff; font-size: 13px; font-weight: 600; background: transparent; border: none;")
        self._pct_lbl = QLabel("10%", prog_card)
        self._pct_lbl.setStyleSheet("color: #ffffff; font-size: 13px; font-weight: 700; font-family: Consolas, monospace; background: transparent; border: none;")
        top_p.addWidget(self._step_lbl); top_p.addStretch(1); top_p.addWidget(self._pct_lbl)
        p_lay.addLayout(top_p)

        self._bar = QProgressBar(prog_card)
        self._bar.setRange(0, 100); self._bar.setValue(10); self._bar.setTextVisible(False); self._bar.setFixedHeight(8)
        self._bar.setStyleSheet("QProgressBar { background: rgba(255,255,255,20); border: none; border-radius: 4px; } QProgressBar::chunk { background: qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #00d2ff,stop:1 #00ff88); border-radius: 4px; }")
        p_lay.addWidget(self._bar)
        root.addWidget(prog_card)

        self._console = QPlainTextEdit(self)
        self._console.setProperty("homeConsole", True); self._console.setReadOnly(True); self._console.setFixedHeight(320)
        self._console.setPlainText("正在与机器人建立安全通道并下发修复指令...")
        root.addWidget(self._console)

    def reset_for_task(self, title: str = "正在执行机器人端驱动编译与修复", status: str = "正在初始化编译环境...") -> None:
        self._title_lbl.setText(title)
        self.set_progress(status, 10)
        self._console.setPlainText("正在与机器人建立安全通道并下发修复指令...")

    def set_progress(self, status_text: str, percent: int) -> None:
        pct = max(0, min(100, int(percent)))
        self._step_lbl.setText(str(status_text))
        self._pct_lbl.setText(f"{pct}%")
        self._bar.setValue(pct)

    def append_log(self, line: str, is_error: bool = False) -> None:
        if clean := str(line or "").rstrip("\r\n"):
            self._console.appendPlainText(f"[ERR] {clean}" if is_error else clean)

    def bind_stream(self, emitter: Any, task_id: Optional[str] = None) -> None:
        self._unbind_stream()
        self._bound_emitter, self._bound_task_id = emitter, task_id
        emitter.lineReceived.connect(self._on_line)
        emitter.taskFinished.connect(self._on_finished)

    def _unbind_stream(self) -> None:
        if self._bound_emitter is None:
            return
        for sig, slot in ((self._bound_emitter.lineReceived, self._on_line), (self._bound_emitter.taskFinished, self._on_finished)):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._bound_emitter, self._bound_task_id = None, None

    def _on_line(self, tid: str, text: str, is_err: bool) -> None:
        if self._bound_task_id is None or tid == self._bound_task_id:
            self.append_log(text, is_err)

    def _on_finished(self, tid: str, ok: bool, summary: str) -> None:
        if self._bound_task_id is None or tid == self._bound_task_id:
            self.set_progress("执行完成" if ok else (summary or "执行失败"), 100 if ok else self._bar.value())

    def closeEvent(self, event: Any) -> None:
        self._unbind_stream()
        super().closeEvent(event)


class HomeAddRobotModal(QDialog):
    """520px dialog accepting only robot IP/port, probing connectivity and onboard ID automatically."""

    def __init__(self, toast_mgr: Optional[Any] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._toast_mgr, self._probing, self._closed, self._probe_seq = toast_mgr, False, False, 0
        self.result_robot: Optional[Dict[str, Any]] = None
        root, hdr, _ = _setup_modal(self, "添加机器人", 520, spacing=10)
        hdr.addWidget(HelpBubbleIcon(
            "连接说明\n仅需输入机器人局域网 IP（及默认端口 8090），系统会自动校验连通性并读取机器人 ID；\n"
            "若该 ID 此前绑定了其他 IP，将自动替换为新 IP。", parent=self,
        ))
        hdr.addWidget(_make_close_btn(self, self.reject))

        _add_label_row(root, self, "设备 IP 地址与端口:", "自动识别机器人 ID · 默认 8090")
        ip_row = QHBoxLayout(); ip_row.setSpacing(8)
        self.ip_edit = QLineEdit(self)
        self.ip_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus); self.ip_edit.setPlaceholderText("例如 192.168.50.102")
        self.ip_edit.textChanged.connect(lambda: self._clear_error_state()); self.ip_edit.returnPressed.connect(self.submit)

        self.port_spin = QSpinBox(self); self.port_spin.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        if self.port_spin.lineEdit() is not None:
            self.port_spin.lineEdit().setFocusPolicy(Qt.FocusPolicy.ClickFocus)
            self.port_spin.lineEdit().returnPressed.connect(self.submit)
        self.port_spin.setRange(80, 65535); self.port_spin.setFixedWidth(92); self.port_spin.setValue(8090)

        self._btn_ok = _mk_btn(self, "确认添加", self.submit, home_btn="primary")
        for w, st in ((self.ip_edit, 1), (self.port_spin, 0), (self._btn_ok, 0)):
            ip_row.addWidget(w, st)
        root.addLayout(ip_row)

        self._status_lbl = QLabel("", self); self._status_lbl.setWordWrap(True); self._status_lbl.setVisible(False)
        root.addWidget(self._status_lbl)

        footer = QHBoxLayout(); footer.addStretch(1)
        self._btn_cancel = _mk_btn(self, "取消", self.reject); footer.addWidget(self._btn_cancel)
        root.addLayout(footer)

    def prepare_for_fleet(self, existing_robots: Iterable[Dict[str, Any]], default_port: int = 8090) -> None:
        del existing_robots
        self._probing, self._closed = False, False; self._probe_seq += 1; self.result_robot = None
        self.ip_edit.clear(); self.port_spin.setValue(int(default_port or 8090))
        self._set_busy(False); self._clear_error_state(); self.ip_edit.setFocus()

    def _clear_error_state(self) -> None:
        if not self._probing:
            self._status_lbl.setVisible(False); self._status_lbl.clear()
        self.ip_edit.setProperty("invalid", False); self.ip_edit.style().polish(self.ip_edit)

    def _set_status(self, msg: str, is_error: bool = False) -> None:
        self._status_lbl.setStyleSheet(f"color: {'#f87171' if is_error else '#38bdf8'}; font-size: 12px;")
        self._status_lbl.setText(msg); self._status_lbl.setVisible(bool(msg))
        self.ip_edit.setProperty("invalid", is_error); self.ip_edit.style().polish(self.ip_edit)

    def _set_busy(self, busy: bool) -> None:
        self._probing = busy
        for w in (self.ip_edit, self.port_spin, self._btn_ok):
            w.setEnabled(not busy)
        self._btn_ok.setText("校验中..." if busy else "确认添加")

    def _warn(self, msg: str, kind: str, target: QWidget) -> None:
        self._set_status(msg, is_error=True)
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)
        target.setFocus()

    def submit(self) -> None:
        if self._probing: return
        ip = self.ip_edit.text().strip()
        if not ip: return self._warn("请输入机器人 Wi-Fi 局域网 IP 地址", "warning", self.ip_edit)
        if not _is_valid_ipv4(ip): return self._warn("请输入有效的 IPv4 地址，例如 192.168.50.102", "error", self.ip_edit)
        port = int(self.port_spin.value())
        self._probe_seq += 1; seq = self._probe_seq
        self._set_busy(True); self._set_status(f"正在校验 {ip}:{port} 连通性并查询机器人 ID...", is_error=False)
        run_in_background(
            lambda: discover_robot_by_ip_op(ip, port),
            on_done=lambda r, s=seq: self._on_probe_done(s, r),
            on_error=lambda e, s=seq: self._on_probe_err(s, e),
        )

    def _on_probe_done(self, seq: int, res: Any) -> None:
        if self._closed or seq != self._probe_seq: return
        self._set_busy(False)
        if not isinstance(res, dict) or not res.get("ok"):
            err = (res or {}).get("msg") if isinstance(res, dict) else "校验失败，请检查机器人连接"
            return self._warn(str(err or "校验失败"), "error", self.ip_edit)
        self.result_robot = {
            "id": res["robot_id"], "ip": res["ip"], "port": res["port"],
            "uuid": res.get("robot_uuid", ""), "health": res.get("health"),
        }
        self.accept()

    def _on_probe_err(self, seq: int, err: str) -> None:
        if self._closed or seq != self._probe_seq: return
        self._set_busy(False); self._warn(f"校验异常: {str(err or '').splitlines()[0]}", "error", self.ip_edit)

    def reject(self) -> None:
        self._closed = True; self._probe_seq += 1; self._set_busy(False); super().reject()

    def closeEvent(self, event: Any) -> None:
        self._closed = True; self._probe_seq += 1; self._set_busy(False); super().closeEvent(event)


class PassiveConfirmModal(QDialog):
    """440px dangerous PASSIVE confirmation modal mirroring #modal-confirm-passive."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        root, hdr, _ = _setup_modal(self, "危险操作确认", 440, spacing=14)
        hdr.addWidget(_make_close_btn(self, self.reject))
        body = QLabel("请确保机器人处于可以卸力的状态。是否卸力？", self)
        body.setWordWrap(True)
        body.setStyleSheet("font-size: 14px; color: #f9fafb;")
        root.addWidget(body)
        footer = QHBoxLayout()
        footer.setSpacing(10)
        footer.addStretch(1)
        footer.addWidget(_mk_btn(self, "取消", self.reject))
        footer.addWidget(_mk_btn(
            self, "确认卸力", self.accept,
            css="QPushButton { background-color: #e53935; border: 1px solid #e53935; color: #ffffff; font-weight: 600; } QPushButton:hover { background-color: #dc2626; }",
        ))
        root.addLayout(footer)
