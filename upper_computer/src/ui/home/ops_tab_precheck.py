# @file: src/ui/home/ops_tab_precheck.py
# @brief: Ops Center Tab 5 (Environment Precheck) with 2-col card grid, conditional SSH CH341 fix, and FixStreamModal.
# @exports: OpsTabPrecheck

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from src.services.home_deploy_ops import run_fix_docker_stream_op, run_fix_lora_stream_op, run_precheck_op
from src.services.home_task_stream import QtTaskStreamEmitter
from src.ui.common.async_task import run_in_background
from src.ui.home.home_modals import FixStreamModal
from src.ui.home.home_theme import copy_text_to_clipboard

_STATUS_MAP = {
    "ok": ("[正常]", "#34d399"),
    "error": ("[异常]", "#f87171"),
    "warning": ("[警告]", "#fbbf24"),
    "info": ("[可选]", "#94a3b8"),
}
_CH341_STEPS = (
    (("step 1", "检查 ch341 内核驱动"), 20, "[1/6] 检查与加载 CH341 Linux 内核驱动模块..."),
    (("step 2", "配置 udev", "权限"), 35, "[2/6] 配置 udev 规则并放行 0666 设备读写权限..."),
    (("step 3", "lora_recv_group.yaml"), 50, "[3/6] 优化 lora_recv_group.yaml 串口稳定参数..."),
    (("step 4", "热补丁", "make.sh"), 70, "[4/6] 注入多端口自适应热补丁并编译 lora_recv_group..."),
    (("step 5", "run_bg.sh"), 85, "[5/6] 写入自适应多节点扫描 run_bg.sh 启动与守护脚本..."),
    (("step 6", "拉起 lora"), 95, "[6/6] 校验并守护拉起机载 LoRa 接收程序..."),
)


def _btn(text: str, parent: QWidget, variant: str = "", slot: Optional[Callable[[], Any]] = None) -> QPushButton:
    b = QPushButton(text, parent); b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if variant: b.setProperty("homeBtn", variant)
    if slot is not None: b.clicked.connect(slot)
    return b


def _clear_grid(lay: QGridLayout) -> None:
    for r in range(lay.rowCount()):
        lay.setRowStretch(r, 0)
    while lay.count() > 0:
        if (w := lay.takeAt(0).widget()) is not None:
            w.setParent(None); w.deleteLater()


class OpsTabPrecheck(QWidget):
    """Tab 5 mirroring #tab-precheck + TabPrecheck in js/tab_panels.js."""

    def __init__(self, toast_mgr: Optional[Any] = None, embedded: bool = False, target_ip_getter: Optional[Callable[[], str]] = None, target_ctx_getter: Optional[Callable[[], Dict[str, Any]]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._toast_mgr, self._closing, self._embedded, self._target_ip_getter, self._target_ctx_getter = toast_mgr, False, embedded, target_ip_getter, target_ctx_getter
        self._fix_modal: Optional[FixStreamModal] = None
        self._active_task_id: Optional[str] = None
        self._target_seq = 0
        self._emitter = QtTaskStreamEmitter(self)
        self._emitter.lineReceived.connect(self._on_fix_line)
        self._emitter.taskFinished.connect(self._on_fix_finished)

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(10)
        card = QFrame(self); card.setProperty("homeCard", True)
        vl = QVBoxLayout(card); vl.setContentsMargins(16, 12, 16, 12); vl.setSpacing(10)

        hdr = QHBoxLayout()
        title = QLabel("运行环境预检", card); title.setStyleSheet("font-size: 14px; font-weight: 700; color: #f9fafb;")
        self.btn_refresh = _btn("刷新预检", card, slot=self.run_precheck)
        self.btn_fix_ch341 = _btn("安装下位机 LoRa 驱动 (SSH)", card, "primary", lambda: self.fix_item("serial_ch341"))
        self.btn_fix_ch341.setToolTip("在线编译安装机器人机载 Linux CH341 串口驱动（需有线 SSH 维护连接）")
        self.btn_fix_ch341.hide()
        hdr.addWidget(title); hdr.addStretch(1); hdr.addWidget(self.btn_refresh); hdr.addWidget(self.btn_fix_ch341)
        vl.addLayout(hdr)

        if embedded:
            self._grid_host = QWidget(card)
        else:
            scroll = QScrollArea(card); scroll.setWidgetResizable(True)
            scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
            self._grid_host = QWidget(scroll)
        self._grid_host.setStyleSheet("background: transparent;")
        self._grid = QGridLayout(self._grid_host); self._grid.setContentsMargins(0, 0, 0, 0); self._grid.setSpacing(10)
        hint = QLabel("点击「刷新预检」开始检测", self._grid_host); hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setStyleSheet("color: #9ca3af; font-size: 13px; padding: 20px;")
        self._grid.addWidget(hint, 0, 0, 1, 2)
        if embedded:
            vl.addWidget(self._grid_host)
            root.addWidget(card)
        else:
            scroll.setWidget(self._grid_host); vl.addWidget(scroll, 1)
            root.addWidget(card, 1)

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)

    def _target_ip(self) -> str: return str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""

    def _is_lora_mode(self) -> bool:
        return bool(self._target_ctx_getter and str((self._target_ctx_getter() or {}).get("transport") or "") == "lora_serial")

    def reset_for_target_change(self) -> None:
        self._target_seq += 1; self.btn_fix_ch341.hide(); _clear_grid(self._grid)
        lbl = QLabel("已切换单机目标，点击「刷新预检」或等待加载...", self._grid_host)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter); lbl.setStyleSheet("color: #9ca3af; font-size: 13px; padding: 20px;")
        self._grid.addWidget(lbl, 0, 0, 1, 2)

    def run_precheck(self) -> None:
        self._target_seq += 1; seq = self._target_seq
        if self._is_lora_mode():
            _clear_grid(self._grid); self.btn_fix_ch341.hide()
            lbl = QLabel("当前通过 LoRa 串口连接，仅支持「网络管理」配网；请接入有线网线或先配置 Wi-Fi 后再做环境预检。", self._grid_host)
            lbl.setWordWrap(True); lbl.setAlignment(Qt.AlignmentFlag.AlignCenter); lbl.setStyleSheet("color: #fbbf24; font-size: 13px; padding: 20px;")
            self._grid.addWidget(lbl, 0, 0, 1, 2); return
        _clear_grid(self._grid)
        lbl = QLabel("正在执行环境预检，请稍候...", self._grid_host)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter); lbl.setStyleSheet("color: #00f0ff; font-size: 13px; padding: 20px;")
        self._grid.addWidget(lbl, 0, 0, 1, 2)
        tip = self._target_ip()
        run_in_background(lambda: run_precheck_op(robot_ip=tip), busy_widgets=[self.btn_refresh], on_done=lambda r, s=seq: self.render_precheck_result(r, s), on_error=lambda e, s=seq: self._show_error(f"预检异常: {e}", s))

    def _show_error(self, msg: str, seq: int = 0) -> None:
        if self._closing or (seq and seq != self._target_seq): return
        _clear_grid(self._grid)
        lbl = QLabel(msg, self._grid_host); lbl.setWordWrap(True); lbl.setStyleSheet("color: #f87171; padding: 18px;")
        self._grid.addWidget(lbl, 0, 0, 1, 2)

    def render_precheck_result(self, res: Any, seq: int = 0) -> None:
        if self._closing or (seq and seq != self._target_seq): return
        if not isinstance(res, dict) or not res.get("success") or not isinstance(res.get("data"), dict):
            msg = res.get("msg") if isinstance(res, dict) else "未知错误"
            return self._show_error(f"预检失败: {msg}", seq)
        data: Dict[str, Any] = res["data"]
        items: Dict[str, Any] = data.get("items") or {}
        self.btn_fix_ch341.setVisible(bool((items.get("serial_ch341") or {}).get("can_fix")))
        _clear_grid(self._grid)
        valid_items = [(k, v) for k, v in items.items() if isinstance(v, dict)]
        if not valid_items:
            empty = QLabel("没有预检数据", self._grid_host); empty.setStyleSheet("color: #9ca3af; padding: 20px;")
            self._grid.addWidget(empty, 0, 0, 1, 2); return
        for idx, (key, item) in enumerate(valid_items):
            self._grid.addWidget(self._build_item_card(key, item), idx // 2, idx % 2)
        self._grid.setRowStretch((len(valid_items) + 1) // 2, 1)
        if not data.get("all_passed"):
            self._toast("检测到部分环境指标异常，请检查对应预检项", "warning")

    def _build_item_card(self, key: str, item: Dict[str, Any]) -> QFrame:
        box = QFrame(self._grid_host)
        box.setStyleSheet("QFrame { background: rgba(15,23,42,166); border: 1px solid rgba(255,255,255,20); border-radius: 8px; }")
        bl = QVBoxLayout(box); bl.setContentsMargins(12, 10, 12, 10); bl.setSpacing(4)
        top = QHBoxLayout(); top.setSpacing(6)
        s_txt, s_fg = _STATUS_MAP.get(str(item.get("status") or ""), _STATUS_MAP["ok"])
        slbl = QLabel(s_txt, box); slbl.setStyleSheet(f"color:{s_fg};font-size:11px;font-weight:700;background:transparent;border:none;")
        name = str(item.get("name") or key)
        nlbl = QLabel(name, box); nlbl.setStyleSheet("font-size:13px;font-weight:700;color:#f8fafc;background:transparent;border:none;")
        copy_txt = f"【{name}】状态: {item.get('status')}\n指标/版本: {item.get('version')}\n说明: {item.get('msg')}"
        b_cp = _btn("复制", box, slot=lambda _c=False, t=copy_txt: copy_text_to_clipboard(t, self._toast_mgr, "指标信息已复制"))
        b_cp.setStyleSheet("padding: 1px 6px; font-size: 11px;")
        top.addWidget(slbl); top.addWidget(nlbl); top.addStretch(1); top.addWidget(b_cp)
        if item.get("can_fix"):
            bf = _btn("修复", box, "primary", lambda _c=False, k=key: self.fix_item(k))
            bf.setStyleSheet("padding: 2px 7px; font-size: 11px; font-weight: 700;"); top.addWidget(bf)
        bl.addLayout(top)

        ver = QLabel(str(item.get("version") or "已就绪"), box); ver.setToolTip(str(item.get("version") or ""))
        ver.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ver.setStyleSheet("color: #00f0ff; font-family: Consolas, monospace; font-size: 12px; background: transparent; border: none;")
        msg = QLabel(str(item.get("msg") or ""), box); msg.setWordWrap(True); msg.setToolTip(str(item.get("msg") or ""))
        msg.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse); msg.setMaximumHeight(38)
        msg.setStyleSheet("color: #9ca3af; font-size: 11px; background: transparent; border: none;")
        bl.addWidget(ver); bl.addWidget(msg)
        return box

    def fix_item(self, key: str) -> None:
        if key not in ("serial_ch341", "docker"): return
        if self._is_lora_mode():
            self._toast("当前通过 LoRa 串口连接，环境修复需接入有线 SSH", "warning"); return
        if self._fix_modal is None: self._fix_modal = FixStreamModal(self._toast_mgr, self)
        is_lora = key == "serial_ch341"
        if is_lora: self.btn_fix_ch341.setEnabled(False); self.btn_fix_ch341.setText("正在修复 LoRa 通信环境...")
        self._fix_modal.reset_for_task("正在执行 LoRa 串口驱动与群控通信环境深度自愈修复" if is_lora else "正在自动修复 Docker 运行环境", "正在连接机器人并初始化修复环境...")
        fn = run_fix_lora_stream_op if is_lora else run_fix_docker_stream_op
        self._active_task_id = fn(self._emitter, robot_ip=self._target_ip())
        self._fix_modal.bind_stream(self._emitter, task_id=self._active_task_id)
        self._fix_modal.show(); self._fix_modal.raise_()

    def _on_fix_line(self, tid: str, line: str, _is_err: bool) -> None:
        if self._closing or tid != self._active_task_id or self._fix_modal is None: return
        low = (line or "").lower()
        for keys, pct, msg in _CH341_STEPS:
            if any(k in low for k in keys):
                self._fix_modal.set_progress(msg, pct); break

    def _on_fix_finished(self, tid: str, ok: bool, _summary: str) -> None:
        if self._closing or tid != self._active_task_id: return
        self._active_task_id = None
        self.btn_fix_ch341.setEnabled(True); self.btn_fix_ch341.setText("安装下位机 LoRa 驱动 (SSH)")
        if ok:
            self._toast("环境修复完成！", "success")
            QTimer.singleShot(1200, lambda: (None if self._closing else (self._fix_modal.hide() if self._fix_modal else None, self.run_precheck())))
        else:
            self._toast("修复遇到问题，请检查日志", "error"); self.run_precheck()

    def on_activated(self) -> None: self.run_precheck()
    def on_deactivated(self) -> None: pass

    def cleanup(self) -> None:
        self._closing = True
        if self._fix_modal is not None: self._fix_modal.close()
