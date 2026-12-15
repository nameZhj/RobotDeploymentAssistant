# @file: src/ui/home/ops_tab_license.py
# @brief: Ops Center Tab 3 (License Management) with Machine ID fetch/copy, manual-deploy preview, and process status.
# @exports: OpsTabLicense

from __future__ import annotations

from html import escape
from pathlib import Path
import re
from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QMouseEvent
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QTextBrowser, QVBoxLayout, QWidget,
)

from src.services.home_deploy_ops import get_robot_process_status_op, start_robot_processes_op
from src.services.home_license_dance_ops import deploy_license_op, get_machine_id_op, parse_and_verify_license_op
from src.services.home_task_stream import QtTaskStreamEmitter
from src.ui.common.async_task import run_in_background
from src.ui.home.home_theme import copy_text_to_clipboard
from src.ui.home.wizard_step4_license import is_json_license_path

_PROGRESS_RE = re.compile(r"\[PROGRESS\s+(\d+)%\]\s*(.*)", re.IGNORECASE)
_EMPTY_HTML = "<div style='color:#94a3b8;padding:10px;'>导入 <code>license.json</code> 后显示授权与校验结果。</div>"


def _btn(text: str, parent: QWidget, variant: str = "", slot: Optional[Callable[[], Any]] = None) -> QPushButton:
    b = QPushButton(text, parent); b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if variant: b.setProperty("homeBtn", variant)
    if slot is not None: b.clicked.connect(slot)
    return b


class _OpsLicenseDropZone(QFrame):
    """Click or drop zone accepting strictly .json license files without auto-deploying."""

    fileDropped, invalidDropped, clicked = Signal(str), Signal(str), Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True); self.setCursor(Qt.CursorShape.PointingHandCursor); self.setMinimumHeight(96)
        self.setStyleSheet("QFrame { border: 1.5px dashed #334155; border-radius: 8px; background: rgba(15,23,42,140); } QFrame:hover { border-color: #00f0ff; background: rgba(0,240,255,14); }")
        vl = QVBoxLayout(self); vl.setAlignment(Qt.AlignmentFlag.AlignCenter); vl.setSpacing(4)
        t = QLabel("点击选择或拖入 license.json", self); t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        t.setStyleSheet("border:none;background:transparent;color:#e2e8f0;font-size:13px;font-weight:600;")
        self.lbl_filename = QLabel("未选择文件", self); self.lbl_filename.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_filename.setStyleSheet("border:none;background:transparent;color:#94a3b8;font-size:11px;")
        vl.addWidget(t); vl.addWidget(self.lbl_filename)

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
        if event.button() == Qt.MouseButton.LeftButton: self.clicked.emit()
        super().mouseReleaseEvent(event)


class OpsTabLicense(QWidget):
    """Tab 3 mirroring #tab-license + TabLicense in js/tab_panels.js."""

    licenseDeployed = Signal()

    def __init__(
        self,
        toast_mgr: Optional[Any] = None,
        embedded: bool = False,
        target_ip_getter: Optional[Callable[[], str]] = None,
        target_ctx_getter: Optional[Callable[[], Dict[str, Any]]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._toast_mgr, self._closing, self._embedded, self._target_ip_getter, self._target_ctx_getter = toast_mgr, False, embedded, target_ip_getter, target_ctx_getter
        self._machine_id, self._license_content, self._active_task, self._target_seq = "", "", None, 0
        self._emitter = QtTaskStreamEmitter(self)
        self._emitter.lineReceived.connect(self._on_proc_line)
        self._emitter.taskFinished.connect(self._on_proc_finished)

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(10 if embedded else 12)
        top = QHBoxLayout(); top.setSpacing(12)

        # Card 1: Machine ID
        c1 = QFrame(self); c1.setProperty("homeCard", True); l1 = QVBoxLayout(c1); l1.setContentsMargins(16, 12, 16, 12); l1.setSpacing(10)
        h1 = QHBoxLayout(); h1.addWidget(self._title("硬件机器码 (Machine ID)", c1)); h1.addStretch(1)
        h1.addWidget(_btn("复制", c1, "primary", self.copy_machine_id))
        h1.addWidget(_btn("重新读取", c1, slot=self.fetch_machine_id)); l1.addLayout(h1)
        self.lbl_machine_id = QLabel("未读取", c1); self.lbl_machine_id.setWordWrap(True)
        self.lbl_machine_id.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_machine_id.setStyleSheet("background: rgba(15,23,42,160); border: 1px solid #1e293b; border-radius: 6px; padding: 10px; color: #38bdf8; font-family: Consolas, monospace; font-size: 12px;")
        l1.addWidget(self.lbl_machine_id); l1.addStretch(1); top.addWidget(c1, 1)

        # Card 2: Dropzone & manual Deploy button
        c2 = QFrame(self); c2.setProperty("homeCard", True); l2 = QVBoxLayout(c2); l2.setContentsMargins(16, 12, 16, 12); l2.setSpacing(8)
        h2 = QHBoxLayout(); h2.addWidget(self._title("导入 License", c2)); h2.addStretch(1)
        b2 = QLabel("license.json", c2); b2.setStyleSheet("background: rgba(56,189,248,30); color: #38bdf8; border-radius: 10px; padding: 2px 8px; font-size: 11px;")
        h2.addWidget(b2); l2.addLayout(h2)
        self.drop_zone = _OpsLicenseDropZone(c2)
        if embedded:
            self.drop_zone.setMinimumHeight(76)
        self.drop_zone.clicked.connect(self.pick_license_file)
        self.drop_zone.fileDropped.connect(self.handle_license_file)
        self.drop_zone.invalidDropped.connect(lambda m: self._toast(m, "error"))
        self.btn_deploy = _btn("部署 License", c2, "primary", self.deploy); self.btn_deploy.setEnabled(False)
        l2.addWidget(self.drop_zone); l2.addWidget(self.btn_deploy); top.addWidget(c2, 1)
        root.addLayout(top)

        # Card 3: License result + runtime badges
        c3 = QFrame(self); c3.setProperty("homeCard", True); l3 = QVBoxLayout(c3); l3.setContentsMargins(16, 12, 16, 12); l3.setSpacing(8)
        h3 = QHBoxLayout(); h3.addWidget(self._title("授权状态", c3)); h3.addStretch(1)
        h3.addWidget(_btn("清空", c3, slot=self.clear_result)); l3.addLayout(h3)
        self.result_view = QTextBrowser(c3); self.result_view.setOpenLinks(False)
        if embedded:
            self.result_view.setMinimumHeight(80); self.result_view.setMaximumHeight(120)
        else:
            self.result_view.setMinimumHeight(130)
        self.result_view.setStyleSheet("background: rgba(15,23,42,150); border: 1px solid #1e293b; border-radius: 6px; color: #e2e8f0; padding: 6px;")
        self.result_view.setHtml(_EMPTY_HTML); l3.addWidget(self.result_view, 1)

        self.proc_box = QFrame(c3); self.proc_box.hide()
        self.proc_box.setStyleSheet("background: rgba(14,165,233,22); border: 1px solid rgba(56,189,248,90); border-radius: 8px;")
        pl = QVBoxLayout(self.proc_box); pl.setContentsMargins(12, 8, 12, 8); pl.setSpacing(4)
        self.lbl_proc_title = QLabel("正在启动机载服务...", self.proc_box); self.lbl_proc_title.setStyleSheet("color: #38bdf8; font-weight: 700; font-size: 12px;")
        self.lbl_proc_desc = QLabel("正在启动运控服务，请稍候...", self.proc_box); self.lbl_proc_desc.setStyleSheet("color: #94a3b8; font-size: 11px;")
        br = QHBoxLayout(); self.badge_ctrl = QLabel("运控: 启动中", self.proc_box); self.badge_http = QLabel("HTTP: 检测中", self.proc_box)
        self._style_badge(self.badge_ctrl, False); self._style_badge(self.badge_http, False)
        br.addWidget(self.badge_ctrl); br.addWidget(self.badge_http); br.addStretch(1)
        pl.addWidget(self.lbl_proc_title); pl.addWidget(self.lbl_proc_desc); pl.addLayout(br); l3.addWidget(self.proc_box)
        root.addWidget(c3, 0 if embedded else 1)

    @staticmethod
    def _title(text: str, parent: QWidget) -> QLabel:
        lbl = QLabel(text, parent); lbl.setStyleSheet("font-size: 14px; font-weight: 700; color: #f9fafb;"); return lbl

    @staticmethod
    def _style_badge(badge: QLabel, on: bool) -> None:
        bg, fg = ("rgba(16,185,129,40)", "#34d399") if on else ("rgba(100,116,139,35)", "#94a3b8")
        badge.setStyleSheet(f"background:{bg};color:{fg};border-radius:9px;padding:2px 8px;font-size:11px;font-weight:600;")

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)

    def _target_ip(self) -> str: return str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""

    def _is_lora_mode(self) -> bool:
        return bool(self._target_ctx_getter and str((self._target_ctx_getter() or {}).get("transport") or "") == "lora_serial")

    def reset_for_target_change(self) -> None:
        self._target_seq += 1; self._machine_id = ""; self._active_task = None
        self.lbl_machine_id.setText("未读取"); self.clear_result()

    def fetch_machine_id(self) -> None:
        if self._is_lora_mode():
            self.lbl_machine_id.setText("当前通过 LoRa 串口连接，仅支持「网络管理」配网；请接有线网线或先配置 Wi-Fi")
            return
        self.lbl_machine_id.setText("正在读取硬件机器码...")
        tip, seq = self._target_ip(), self._target_seq
        run_in_background(lambda: get_machine_id_op(robot_ip=tip), on_done=lambda r, s=seq: self._on_machine_id_done(r, s), on_error=lambda e, s=seq: self._on_machine_id_done({"success": False, "msg": str(e)}, s))

    def _on_machine_id_done(self, res: Any, seq: int = 0) -> None:
        if self._closing or (seq and seq != self._target_seq) or not isinstance(res, dict): return
        mid = str(res.get("machine_id") or "").strip()
        if res.get("success") and mid:
            self._machine_id = mid; self.lbl_machine_id.setText(mid)
        else:
            self.lbl_machine_id.setText("未能读取到机器码（请先确保容器已启动）")
            if msg := res.get("msg"): self._toast(f"读取失败: {msg}", "warning")

    def copy_machine_id(self) -> None:
        if not self._machine_id: self._toast("暂无机器码可复制", "warning"); return
        copy_text_to_clipboard(self._machine_id, self._toast_mgr, "64位机器码已复制到剪贴板！")

    def pick_license_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择授权文件 (license.json)", "", "License JSON (*.json)")
        if path: self.handle_license_file(path)

    def handle_license_file(self, file_path: str) -> None:
        if not is_json_license_path(file_path):
            self._toast("仅支持 .json 格式的授权文件", "error"); return
        try:
            content = Path(file_path).read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            self._toast(f"读取授权文件失败: {exc}", "error"); return
        self._license_content = content
        self.drop_zone.lbl_filename.setText(f"已选择: {Path(file_path).name}")
        self.btn_deploy.setEnabled(True); self.btn_deploy.setText("部署 License")
        run_in_background(lambda: parse_and_verify_license_op(content, "", self._machine_id), on_done=lambda r: self._on_preview_parsed(Path(file_path).name, r))
        self._toast("License 文件已读取，点击「部署 License」开始校验", "info")

    def _on_preview_parsed(self, fname: str, res: Any) -> None:
        if self._closing: return
        p = (res or {}).get("parsed") if isinstance(res, dict) else None
        if isinstance(res, dict) and res.get("success") and isinstance(p, dict):
            dances = "".join(f"<span style='background:#1e293b;padding:2px 6px;border-radius:4px;margin:2px;'>{escape(str(d))}</span> " for d in (p.get("dances") or []))
            dcnt = int(p.get("dance_count") or len(p.get("dances") or []))
            self.result_view.setHtml(
                "<div style='background:rgba(56,189,248,0.1);border:1px solid rgba(56,189,248,0.3);padding:10px;border-radius:6px;color:#38bdf8;font-weight:600;margin-bottom:8px;'>"
                "License 文件已加载，点击上方「部署 License」开始写入并校验。</div>"
                f"<div style='font-size:13px;line-height:1.6;'><b>授权客户:</b> {escape(str(p.get('customer') or '商业客户'))} | <b>适用机型:</b> {escape(str(p.get('model') or 'G1'))}<br>"
                f"<b>有效期至:</b> <span style='color:#00f0ff;font-weight:600;'>{escape(str(p.get('expire_date') or p.get('expires_at') or '永久授权'))}</span><br>"
                + (f"<b>包含舞蹈清单 ({dcnt} 支):</b><div style='margin-top:4px;'>{dances}</div>" if dcnt > 0 else "") + "</div>"
            )
        else:
            self.result_view.setHtml(f"<div style='color:#38bdf8;padding:10px;'><b>{escape(fname)}</b> 已就绪，点击「部署 License」写入并校验。</div>")

    def clear_result(self) -> None:
        self.proc_box.hide(); self.result_view.setHtml(_EMPTY_HTML)

    def deploy(self) -> None:
        if self._is_lora_mode():
            self._toast("当前通过 LoRa 串口连接，仅支持「网络管理」配网，请接有线网线或先配置 Wi-Fi", "warning"); return
        if not self._license_content.strip(): self._toast("请先选择或拖入 license.json 文件", "warning"); return
        self.btn_deploy.setEnabled(False); self.btn_deploy.setText("正在部署 License...")
        self._toast("正在写入 License 并校验授权...", "info")
        tip, seq = self._target_ip(), self._target_seq
        run_in_background(lambda: deploy_license_op(self._license_content, robot_ip=tip), on_done=lambda r, s=seq: self._on_deploy_done(r, s), on_error=lambda e, s=seq: self._on_deploy_done({"success": False, "msg": str(e)}, s))

    def _on_deploy_done(self, res: Any, seq: int = 0) -> None:
        if self._closing or (seq and seq != self._target_seq): return
        self.btn_deploy.setEnabled(True); self.btn_deploy.setText("重新部署 License")
        ok = isinstance(res, dict) and bool(res.get("success"))
        msg = escape(str((res or {}).get("msg") or ("部署成功" if ok else "部署失败")))
        snip = escape(str((res or {}).get("log_snippet") or ""))
        if ok:
            self._toast("License 部署成功，正在检查并启动机载服务...", "success"); self.licenseDeployed.emit()
            self.result_view.setHtml(f"<div style='background:rgba(16,185,129,0.1);border:1px solid rgba(16,185,129,0.3);border-radius:8px;padding:12px;'><div style='color:#34d399;font-weight:700;'>授权与生效校验成功</div><div style='color:#a7f3d0;margin-top:4px;'>{msg}</div>" + (f"<pre style='color:#a7f3d0;'>{snip}</pre>" if snip else "") + "</div>")
            self.proc_box.show(); self.lbl_proc_title.setText("正在启动机载服务..."); self.lbl_proc_desc.setText("正在启动运控服务，请稍候...")
            tip = self._target_ip()
            run_in_background(lambda: start_robot_processes_op(self._emitter, robot_ip=tip), on_done=lambda r, s=seq: (self._on_proc_started(r) if s == self._target_seq else None), on_error=lambda _e, s=seq: (self._refresh_proc_badges(False) if s == self._target_seq else None))
        else:
            self._toast(f"机器端校验失败: {msg}", "error"); self.proc_box.hide()
            self.result_view.setHtml(f"<div style='background:rgba(239,68,68,0.1);border:1px solid rgba(239,68,68,0.3);border-radius:8px;padding:12px;'><div style='color:#f87171;font-weight:700;'>校验失败: {msg}</div>" + (f"<pre style='color:#fca5a5;'>{snip}</pre>" if snip else "") + "</div>")

    def _on_proc_started(self, res: Any) -> None:
        if self._closing: return
        if isinstance(res, dict) and res.get("task_id"): self._active_task = str(res["task_id"]); return
        self._refresh_proc_badges(bool(isinstance(res, dict) and res.get("success")))

    def _on_proc_line(self, tid: str, line: str, _is_err: bool) -> None:
        if self._closing or tid != self._active_task: return
        if m := _PROGRESS_RE.search(line or ""): self.lbl_proc_title.setText(f"启动进度 [{m.group(1)}%]: {m.group(2) or ''}")
        elif "[运控日志]" in line: self.lbl_proc_desc.setText(f"[运控] {line.replace('[运控日志]', '').strip()}")
        elif "[LoRa日志]" in line: self.lbl_proc_desc.setText(f"[LoRa] {line.replace('[LoRa日志]', '').strip()}")

    def _on_proc_finished(self, tid: str, ok: bool, _msg: str) -> None:
        if self._closing or tid != self._active_task: return
        self._active_task = None; self._refresh_proc_badges(ok)

    def _refresh_proc_badges(self, ok: bool) -> None:
        tip, seq = self._target_ip(), self._target_seq
        run_in_background(lambda: get_robot_process_status_op(robot_ip=tip), on_done=lambda st, s=seq: (self._apply_proc_badges(st, ok) if s == self._target_seq else None))

    def _apply_proc_badges(self, st: Any, ok: bool) -> None:
        if self._closing or not isinstance(st, dict): return
        if not st.get("connected"):
            ctrl_on, http_on = False, False
        else:
            ctrl_on, http_on = bool(st.get("g1_ctrl_running")), bool(st.get("http_agent_running") or st.get("lora_recv_running"))
        self.badge_ctrl.setText("运控: 运行中" if ctrl_on else "运控: 未运行"); self._style_badge(self.badge_ctrl, ctrl_on)
        self.badge_http.setText("HTTP: 运行中" if http_on else "HTTP: 未运行"); self._style_badge(self.badge_http, http_on)
        self.lbl_proc_title.setText("机载程序已启动就绪" if (ok and (st.get("all_running") or ctrl_on)) else "启动指令已完成")
        self.lbl_proc_desc.setText("运控与通信服务运行正常。" if (ok and (st.get("all_running") or ctrl_on)) else "服务已在后台处理，可刷新查看最新状态。")

    def on_activated(self) -> None: self.fetch_machine_id()
    def on_deactivated(self) -> None: pass
    def cleanup(self) -> None: self._closing = True
