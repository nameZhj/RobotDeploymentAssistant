# @file: src/ui/home/ops_tab_precheck.py
# @brief: Ops Center Tab 5 (Environment Precheck) with 2-col card grid, conditional SSH CH341 fix, and FixStreamModal.
# @exports: OpsTabPrecheck

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from src.services.home_deploy_ops import run_precheck_op
from src.ui.common.async_task import run_in_background
from src.ui.home.home_theme import copy_text_to_clipboard

_STATUS_MAP = {
    "ok": ("[正常]", "#34d399"),
    "error": ("[异常]", "#f87171"),
    "warning": ("[警告]", "#fbbf24"),
    "info": ("[可选]", "#94a3b8"),
}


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
        self._target_seq = 0

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(10)
        card = QFrame(self); card.setProperty("homeCard", True)
        vl = QVBoxLayout(card); vl.setContentsMargins(16, 12, 16, 12); vl.setSpacing(10)

        hdr = QHBoxLayout()
        title = QLabel("运行环境预检", card); title.setStyleSheet("font-size: 14px; font-weight: 700; color: #f9fafb;")
        self.btn_refresh = _btn("刷新预检", card, slot=self.run_precheck)
        hdr.addWidget(title); hdr.addStretch(1); hdr.addWidget(self.btn_refresh)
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
        self._target_seq += 1; _clear_grid(self._grid)
        lbl = QLabel("已切换单机目标，点击「刷新预检」或等待加载...", self._grid_host)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter); lbl.setStyleSheet("color: #9ca3af; font-size: 13px; padding: 20px;")
        self._grid.addWidget(lbl, 0, 0, 1, 2)

    def run_precheck(self) -> None:
        self._target_seq += 1; seq = self._target_seq
        if self._is_lora_mode():
            _clear_grid(self._grid)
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
        if item.get("can_fix") and key == "docker":
            bf = _btn("修复提示", box, "primary", lambda _c=False, k=key: self.fix_item(k))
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

    def fix_item(self, _key: str) -> None:
        self._toast("运维中心全程走 HTTP (:8090)；如需重装系统级 Docker 依赖请使用「一键部署向导」", "info")

    def on_activated(self) -> None: self.run_precheck()
    def on_deactivated(self) -> None: pass

    def cleanup(self) -> None:
        self._closing = True
