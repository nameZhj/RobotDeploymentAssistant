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

from src.ui.home.home_overlays import HelpBubbleIcon
from src.ui.home.home_theme import build_home_stylesheet, copy_text_to_clipboard, validate_robot_id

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
    """520px dialog mirroring #modal-add-robot with chip suggestions and IPv4/ID validation."""

    def __init__(self, toast_mgr: Optional[Any] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._toast_mgr, self._existing_ids, self._existing_ips = toast_mgr, set(), {}
        self.result_robot: Optional[Dict[str, Any]] = None
        root, hdr, _ = _setup_modal(self, "添加机器人", 520, spacing=10)
        hdr.addWidget(HelpBubbleIcon("连接说明\n机器人编号需与设备保持一致，添加后即可在局域网内直接控制。", parent=self))
        hdr.addWidget(_make_close_btn(self, self.reject))

        _add_label_row(root, self, "机器人 ID (唯一标识):", "与下位机一致")
        self.id_edit = QLineEdit(self)
        self.id_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus); self.id_edit.setMaxLength(20); self.id_edit.setPlaceholderText("如 A、B、R1")
        self.id_edit.textChanged.connect(lambda: self.validate_id(False)); self.id_edit.returnPressed.connect(self.submit)
        root.addWidget(self.id_edit)

        self._err_lbl = QLabel("", self)
        self._err_lbl.setWordWrap(True); self._err_lbl.setStyleSheet("color: #f87171; font-size: 12px;"); self._err_lbl.setVisible(False)
        root.addWidget(self._err_lbl)

        chips_bar = QHBoxLayout()
        sug = QLabel("快捷推荐:", self); sug.setProperty("homeMuted", True)
        self._chips_wrap = QHBoxLayout(); self._chips_wrap.setSpacing(6)
        chips_bar.addWidget(sug); chips_bar.addLayout(self._chips_wrap); chips_bar.addStretch(1)
        root.addLayout(chips_bar)

        _add_label_row(root, self, "设备地址与端口:", "默认 8090")
        ip_row = QHBoxLayout(); ip_row.setSpacing(8)
        self.ip_edit = QLineEdit(self)
        self.ip_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus); self.ip_edit.setPlaceholderText("输入机器人 IP"); self.ip_edit.returnPressed.connect(self.submit)
        self.port_spin = QSpinBox(self)
        self.port_spin.setFocusPolicy(Qt.FocusPolicy.ClickFocus); self.port_spin.setRange(80, 65535); self.port_spin.setFixedWidth(92); self.port_spin.setValue(8090)
        btn_ok = _mk_btn(self, "确认添加", self.submit, home_btn="primary")
        for w, st in ((self.ip_edit, 1), (self.port_spin, 0), (btn_ok, 0)):
            ip_row.addWidget(w, st)
        root.addLayout(ip_row)

        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(_mk_btn(self, "取消", self.reject))
        root.addLayout(footer)

    def prepare_for_fleet(self, existing_robots: Iterable[Dict[str, Any]], default_port: int = 8090) -> None:
        robots = [r for r in existing_robots if isinstance(r, dict) and r.get("id")]
        self._existing_ids = {str(r["id"]).strip().upper() for r in robots}
        self._existing_ips = {str(r.get("ip") or "").strip(): str(r["id"]).strip().upper() for r in robots if str(r.get("ip") or "").strip()}
        self.result_robot = None
        self.ip_edit.clear()
        self.port_spin.setValue(int(default_port or 8090))
        while self._chips_wrap.count() > 0:
            item = self._chips_wrap.takeAt(0)
            if (w := item.widget()) is not None:
                w.setParent(None)
                w.deleteLater()
        sug = [chr(65 + i) for i in range(26) if chr(65 + i) not in self._existing_ids][:4]
        next_id = sug[0] if sug else f"R{len(robots) + 1}"
        for cand in [*sug, f"R{len(robots) + 1}", "G1_02"]:
            chip = _mk_btn(
                self, f"+{cand}",
                lambda _=False, v=cand: (self.id_edit.setText(v), self.validate_id(False), self.id_edit.setFocus()),
                css="QPushButton { padding: 2px 8px; font-size: 12px; }",
            )
            self._chips_wrap.addWidget(chip)
        self.id_edit.setText(next_id)
        self.validate_id(False)

    def validate_id(self, show_error: bool = True) -> tuple[bool, str, str]:
        ok, clean_id, err = validate_robot_id(self.id_edit.text())
        if ok and clean_id in self._existing_ids:
            ok, err = False, f"机器人 ID [{clean_id}] 已存在于受控列表中！"
        invalid = (not ok) and (show_error or bool(self.id_edit.text().strip()))
        self._err_lbl.setText(err if invalid else "")
        self._err_lbl.setVisible(invalid)
        self.id_edit.setProperty("invalid", invalid)
        self.id_edit.style().polish(self.id_edit)
        return ok, clean_id, err

    def _warn(self, msg: str, kind: str, target: QWidget) -> None:
        if self._toast_mgr is not None:
            self._toast_mgr.show_toast(msg, kind)
        target.setFocus()

    def submit(self) -> None:
        ok, clean_id, err = self.validate_id(True)
        if not ok:
            return self._warn(err, "error", self.id_edit)
        ip = self.ip_edit.text().strip()
        if not ip:
            return self._warn("请输入机器人 Wi-Fi 局域网 IP 地址", "warning", self.ip_edit)
        if not _is_valid_ipv4(ip):
            return self._warn("请输入有效的 IPv4 地址，例如 192.168.50.102", "error", self.ip_edit)
        if (owner := self._existing_ips.get(ip)) is not None:
            return self._warn(f"IP {ip} 已被机器人 [{owner}] 占用，禁止重复录入", "error", self.ip_edit)
        self.result_robot = {"id": clean_id, "ip": ip, "port": int(self.port_spin.value())}
        self.accept()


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
