# @file: src/ui/home/ops_tab_logs.py
# @brief: Ops Center Tab 6 (Real-time Logs & Smart Diagnostics) with 5 sources, 3s active poll, export, and fullscreen.
# @exports: LOG_SOURCES, OpsTabLogs

from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Callable, Dict, Optional, Tuple

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLayout,
    QLineEdit, QPushButton, QTextBrowser, QVBoxLayout, QWidget,
)

from src.services.home_deploy_ops import list_containers_op
from src.services.home_license_dance_ops import fetch_logs_op
from src.ui.common.async_task import run_in_background
from src.ui.home.github_log_dialog import GitHubLogConfigDialog
from src.ui.home.home_theme import copy_text_to_clipboard
from src.ui.home.log_parser_diag import build_diag_alert_model, build_export_filename, parse_log_entries, render_logs_html

LOG_SOURCES: Tuple[Tuple[str, str], ...] = (
    ("container", "容器日志"),
    ("agent", "下位机服务"),
    ("g1_ctrl", "运控日志"),
    ("ros_nav", "ROS 导航"),
    ("dmesg", "内核日志"),
)


def _btn(text: str, parent: QWidget, variant: str = "", slot: Optional[Callable[[], Any]] = None) -> QPushButton:
    b = QPushButton(text, parent); b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if variant: b.setProperty("homeBtn", variant)
    if slot is not None: b.clicked.connect(slot)
    return b


def _chk(text: str, parent: QWidget, slot: Optional[Callable[[], Any]] = None) -> QCheckBox:
    c = QCheckBox(text, parent); c.setChecked(True); c.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if slot is not None: c.toggled.connect(lambda _v: slot())
    return c


def _clear_lay(lay: QLayout) -> None:
    while lay.count() > 0:
        if (w := lay.takeAt(0).widget()) is not None: w.hide(); w.deleteLater()


class OpsTabLogs(QWidget):
    """Tab 6 mirroring #tab-logs + LogViewer in web/js/log_viewer.js."""

    fixActionRequested = Signal(str)
    fullscreenToggled = Signal(bool)

    def __init__(self, toast_mgr: Optional[Any] = None, target_ip_getter: Optional[Callable[[], str]] = None, target_ctx_getter: Optional[Callable[[], Dict[str, Any]]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._toast_mgr, self._closing, self._is_active, self.is_fullscreen, self._target_ip_getter, self._target_ctx_getter = toast_mgr, False, False, False, target_ip_getter, target_ctx_getter
        self.current_log_type, self.current_container, self.current_lines = "container", "", 500
        self.last_raw_text, self._last_container_fetch_at, self._target_seq = "", 0.0, 0

        self._auto_timer = QTimer(self); self._auto_timer.setInterval(3000)
        self._auto_timer.timeout.connect(self._on_auto_tick)

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(10)
        self.diag_box = QWidget(self); self._diag_lay = QVBoxLayout(self.diag_box)
        self._diag_lay.setContentsMargins(0, 0, 0, 0); self._diag_lay.setSpacing(6)
        root.addWidget(self.diag_box)

        self.main_card = QFrame(self); self.main_card.setProperty("homeCard", True)
        vl = QVBoxLayout(self.main_card); vl.setContentsMargins(14, 10, 14, 10); vl.setSpacing(8)
        vl.addLayout(self._build_toolbar_row1())
        vl.addLayout(self._build_toolbar_row2())

        self.console = QTextBrowser(self.main_card); self.console.setOpenLinks(False)
        self.console.setStyleSheet("background: #0E1A19; border: 1px solid #293F3B; border-radius: 3px; padding: 8px; font-family: Consolas, monospace; font-size: 12px; color: #B2C4BC;")
        self.console.setHtml("<div style='color:#B2C4BC;'>正在监听日志输出...</div>")
        vl.addWidget(self.console, 1); root.addWidget(self.main_card, 1)
        self.render_diagnostics([]); self._sync_source_buttons()

    def _build_toolbar_row1(self) -> QHBoxLayout:
        r1 = QHBoxLayout(); r1.setSpacing(6)
        self._source_btns: Dict[str, QPushButton] = {}
        for key, label in LOG_SOURCES:
            b = _btn(label, self.main_card, slot=lambda _c=False, k=key: self.select_log_source(k))
            self._source_btns[key] = b; r1.addWidget(b)
            if key == "container":
                self.container_combo = QComboBox(self.main_card); self.container_combo.addItem("vsis_g1", "vsis_g1")
                self.container_combo.currentIndexChanged.connect(lambda _i: self._on_container_changed())
                r1.addWidget(self.container_combo)
        r1.addStretch(1)
        self.lines_combo = QComboBox(self.main_card)
        for n in (100, 300, 500, 1000, 2000): self.lines_combo.addItem(f"{n} 行", n)
        self.lines_combo.setCurrentIndex(2); self.lines_combo.currentIndexChanged.connect(lambda _i: self._on_lines_changed())
        r1.addWidget(self.lines_combo); r1.addWidget(_btn("刷新", self.main_card, "primary", lambda: self.fetch_current_logs(False)))
        return r1

    def _build_toolbar_row2(self) -> QHBoxLayout:
        r2 = QHBoxLayout(); r2.setSpacing(8)
        self.filter_input = QLineEdit(self.main_card); self.filter_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.filter_input.setPlaceholderText("搜索关键字"); self.filter_input.setFixedWidth(150)
        self.filter_input.textChanged.connect(lambda _t: self.render_logs(self.last_raw_text))
        self.chk_wordwrap = _chk("自动换行", self.main_card, self._apply_wordwrap)
        self.chk_timestamp = _chk("时间戳", self.main_card, lambda: self.render_logs(self.last_raw_text))
        self.chk_autoscroll = _chk("滚到底部", self.main_card)
        self.chk_autorefresh = _chk("自动刷新", self.main_card, self._sync_auto_timer)
        self.btn_fullscreen = _btn("全屏", self.main_card, slot=self.toggle_fullscreen)
        for w in (self.filter_input, self.chk_wordwrap, self.chk_timestamp, self.chk_autoscroll, self.chk_autorefresh):
            r2.addWidget(w)
        r2.addStretch(1)
        for b in (_btn("云日志配置", self.main_card, slot=self.open_cloud_log_config), _btn("复制全部", self.main_card, slot=self.copy_all_logs), _btn("导出", self.main_card, slot=self.download_logs), self.btn_fullscreen, _btn("清空", self.main_card, slot=self.clear_logs)):
            r2.addWidget(b)
        return r2

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)

    def _apply_wordwrap(self) -> None:
        mode = QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere if self.chk_wordwrap.isChecked() else QTextOption.WrapMode.NoWrap
        self.console.setWordWrapMode(mode)

    def _sync_source_buttons(self) -> None:
        for k, b in self._source_btns.items():
            b.setProperty("homeBtn", "primary" if k == self.current_log_type else "")
            b.style().polish(b)
        self.container_combo.setVisible(self.current_log_type == "container")

    def select_log_source(self, source_type: str) -> None:
        self.current_log_type = source_type; self._sync_source_buttons(); self.fetch_current_logs(False)

    def _on_container_changed(self) -> None:
        self.current_container = str(self.container_combo.currentData() or "vsis_g1"); self.fetch_current_logs(False)

    def _on_lines_changed(self) -> None:
        self.current_lines = int(self.lines_combo.currentData() or 500); self.fetch_current_logs(False)

    def update_container_dropdown(self, containers: Any, target_container: str = "") -> None:
        if not isinstance(containers, list) or not containers: return
        cur = self.current_container or target_container or str(self.container_combo.currentData() or "")
        self.container_combo.blockSignals(True); self.container_combo.clear()
        sel_idx = 0
        for idx, c in enumerate(containers):
            if not isinstance(c, dict): continue
            name = str(c.get("name") or ""); status = str(c.get("status") or "")
            self.container_combo.addItem(f"{name} ({status})" if status else name, name)
            if name == cur: sel_idx = idx
        self.container_combo.setCurrentIndex(sel_idx)
        self.current_container = str(self.container_combo.currentData() or "")
        self.container_combo.blockSignals(False)

    def _target_ip(self) -> str: return str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""

    def _is_lora_mode(self) -> bool:
        return bool(self._target_ctx_getter and str((self._target_ctx_getter() or {}).get("transport") or "") == "lora_serial")

    def reset_for_target_change(self) -> None:
        self._target_seq += 1; self._last_container_fetch_at = 0.0; self.last_raw_text = ""
        self.console.setHtml("<div style='color:#B2C4BC;'>已切换单机目标，等待加载日志...</div>")
        self.render_diagnostics([])

    def _refresh_container_fallback(self, target_container: str = "") -> None:
        now = time.monotonic()
        if now - self._last_container_fetch_at < 15.0: return
        self._last_container_fetch_at = now; tip, seq = self._target_ip(), self._target_seq
        run_in_background(lambda: list_containers_op(robot_ip=tip), on_done=lambda r, s=seq: (self.update_container_dropdown((r or {}).get("containers") or (r or {}).get("running_containers"), target_container) if s == self._target_seq else None))

    def fetch_current_logs(self, is_background: bool = False) -> None:
        if self._is_lora_mode():
            self._auto_timer.stop()
            self.last_raw_text = "当前通过 LingBridge 连接，仅支持「网络管理」配网；实时日志诊断需接入有线或无线网络。"
            self.console.setHtml(f"<div style='color:#F0B85A;padding:10px;'>{self.last_raw_text}</div>")
            self.render_diagnostics([]); return
        lt, c_name, lines, tip, seq = self.current_log_type, self.current_container or "vsis_g1", self.current_lines, self._target_ip(), self._target_seq
        run_in_background(lambda: fetch_logs_op(lt, c_name, lines, robot_ip=tip), on_done=lambda r, s=seq: self._on_logs_done(r, is_background, s), on_error=lambda e, s=seq: self._on_logs_err(e, is_background, s))

    def _on_logs_done(self, res: Any, _bg: bool, seq: int = 0) -> None:
        if self._closing or (seq and seq != self._target_seq) or not isinstance(res, dict): return
        if res.get("available_containers"): self.update_container_dropdown(res["available_containers"], str(res.get("target_container") or ""))
        elif self.current_log_type == "container": self._refresh_container_fallback(str(res.get("target_container") or ""))
        if res.get("success"):
            self.last_raw_text = str(res.get("raw_text") or ""); self.render_logs(self.last_raw_text); self.render_diagnostics(res.get("diagnostics"))
        else:
            self.last_raw_text = str(res.get("raw_text") or res.get("msg") or "拉取日志失败，请检查连接")
            self.render_logs(self.last_raw_text); self.render_diagnostics([])

    def _on_logs_err(self, err: Any, is_bg: bool, seq: int = 0) -> None:
        if self._closing or (seq and seq != self._target_seq): return
        self.last_raw_text = f"HTTP 请求失败: {err}"; self.render_logs(self.last_raw_text)
        if not is_bg: self._toast(f"拉取日志失败: {err}", "error")

    def render_logs(self, raw_text: str) -> None:
        entries = parse_log_entries(raw_text, self.filter_input.text())
        self.console.setHtml(render_logs_html(entries, show_timestamps=self.chk_timestamp.isChecked()))
        if self.chk_autoscroll.isChecked():
            bar = self.console.verticalScrollBar()
            if bar is not None: bar.setValue(bar.maximum())

    def render_diagnostics(self, diagnostics: Any) -> None:
        _clear_lay(self._diag_lay); alerts = build_diag_alert_model(diagnostics)
        if not alerts:
            ok_lbl = QLabel("智能诊断：未发现异常故障，各组件运行指标正常。", self.diag_box)
            ok_lbl.setStyleSheet("padding: 8px 12px; background: rgba(143, 225, 190, 28); border: 1px solid rgba(143, 225, 190, 90); border-radius: 3px; color: #8FE1BE; font-size: 12px;")
            self._diag_lay.addWidget(ok_lbl); return
        for a in alerts:
            is_danger = a["severity"] == "danger"
            border, bg = ("rgba(255, 150, 143, 140)", "rgba(255, 150, 143, 28)") if is_danger else ("rgba(240, 184, 90, 140)", "rgba(240, 184, 90, 26)")
            card = QFrame(self.diag_box); card.setStyleSheet(f"QFrame {{ background: {bg}; border: 1px solid {border}; border-radius: 3px; }}")
            hl = QHBoxLayout(card); hl.setContentsMargins(12, 8, 12, 8); hl.setSpacing(10)
            info = QVBoxLayout(); info.setSpacing(3)
            tl = QLabel(a["title"], card); tl.setStyleSheet("color:#F2F3EA;font-weight:700;font-size:13px;border:none;background:transparent;")
            dl = QLabel(a["description"], card); dl.setWordWrap(True); dl.setStyleSheet("color:#B2C4BC;font-size:12px;border:none;background:transparent;")
            ml = QLabel(f"匹配特征: {a['matched_text']}", card); ml.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            ml.setStyleSheet("color:#B2C4BC;font-family:Consolas,monospace;font-size:11px;background:rgba(0,0,0,76);padding:3px 6px;border-radius: 3px;border:none;")
            info.addWidget(tl); info.addWidget(dl); info.addWidget(ml); hl.addLayout(info, 1)
            btns = QVBoxLayout(); btns.setSpacing(4)
            btns.addWidget(_btn(a["fix_title"], card, "danger" if is_danger else "primary", lambda _c=False, act=a["fix_action"]: self.fixActionRequested.emit(act)))
            btns.addWidget(_btn("复制诊断", card, slot=lambda _c=False, txt=a["copy_text"]: copy_text_to_clipboard(txt, self._toast_mgr, "诊断故障信息已复制")))
            hl.addLayout(btns); self._diag_lay.addWidget(card)

    def toggle_fullscreen(self) -> None:
        self.is_fullscreen = not self.is_fullscreen
        self.btn_fullscreen.setText("还原" if self.is_fullscreen else "全屏")
        self.diag_box.setVisible(not self.is_fullscreen)
        self.fullscreenToggled.emit(self.is_fullscreen)

    def open_cloud_log_config(self) -> None:
        GitHubLogConfigDialog(toast_mgr=self._toast_mgr, parent=self).exec()

    def copy_all_logs(self) -> None:
        txt = self.last_raw_text or self.console.toPlainText()
        if not txt.strip(): self._toast("当前无可用日志内容", "warning"); return
        copy_text_to_clipboard(txt, self._toast_mgr, "全部日志内容已复制到剪贴板")

    def download_logs(self) -> None:
        txt = self.last_raw_text or self.console.toPlainText()
        if not txt.strip(): self._toast("当前无可用日志内容可供导出", "warning"); return
        default_name = build_export_filename(self.current_log_type)
        path, _ = QFileDialog.getSaveFileName(self, "导出日志文件", default_name, "Text Files (*.txt);;All (*.*)")
        if not path: return
        Path(path).write_text(txt, encoding="utf-8")
        self._toast(f"日志已导出为 {Path(path).name}", "success")

    def clear_logs(self) -> None:
        self.last_raw_text = ""; self.console.setHtml("<div style='color:#7F968C;'>（日志已清空）</div>")

    def _on_auto_tick(self) -> None:
        if self._is_active and not self._closing and self.chk_autorefresh.isChecked(): self.fetch_current_logs(True)

    def _sync_auto_timer(self) -> None:
        if self._is_active and self.chk_autorefresh.isChecked() and not self._is_lora_mode():
            if not self._auto_timer.isActive(): self._auto_timer.start()
        else:
            self._auto_timer.stop()

    def on_activated(self) -> None:
        self._is_active = True; self.fetch_current_logs(False); self._sync_auto_timer()

    def on_deactivated(self) -> None:
        self._is_active = False; self._auto_timer.stop()
        if self.is_fullscreen: self.toggle_fullscreen()

    def cleanup(self) -> None:
        self._closing = True; self._is_active = False; self._auto_timer.stop()
