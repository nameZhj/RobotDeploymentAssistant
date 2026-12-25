# @file: src/ui/home/dance_library_card.py
# @brief: Dance library panel with 200ms selection debounce, multi-robot common intersection, compatibility badges, and stale-response drop.
# @exports: format_dance_label, DanceLibraryCard

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QPoint, QRect, QSize, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLayout, QLayoutItem,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from backend.http_lower_bridge import http_lower_bridge
from src.ui.common.async_task import run_in_background

_ZH_RE = re.compile(r"[\u4e00-\u9fff]")
_TRAIL_CODE_RE = re.compile(r"\s*[（(][A-Za-z0-9_,\-\s]+[)）]\s*$")


def format_dance_label(item: Dict[str, Any]) -> str:
    """Mirror robot_control.js _formatDanceLabel formatting."""
    raw = str((item or {}).get("name") or "").strip()
    if _ZH_RE.search(raw):
        return _TRAIL_CODE_RE.sub("", raw).strip() or raw
    return raw or str((item or {}).get("short_code") or (item or {}).get("alias") or "").strip()


class _FlowLayout(QLayout):
    """Compact wrapping flow layout matching CSS flex-wrap: wrap."""

    def __init__(self, parent: Optional[QWidget] = None, spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: List[QLayoutItem] = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None: self._items.append(item)
    def count(self) -> int: return len(self._items)
    def itemAt(self, index: int) -> Optional[QLayoutItem]: return self._items[index] if 0 <= index < len(self._items) else None
    def takeAt(self, index: int) -> Optional[QLayoutItem]: return self._items.pop(index) if 0 <= index < len(self._items) else None
    def hasHeightForWidth(self) -> bool: return True
    def heightForWidth(self, width: int) -> int: return self._do_layout(QRect(0, 0, width, 0), True)
    def setGeometry(self, rect: QRect) -> None: super().setGeometry(rect); self._do_layout(rect, False)
    def minimumSize(self) -> QSize: return self.sizeHint()

    def sizeHint(self) -> QSize:
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        return s + QSize(4, 4)

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        x, y, line_h = rect.x(), rect.y(), 0
        for it in self._items:
            sz = it.sizeHint()
            next_x = x + sz.width() + self._spacing
            if next_x - self._spacing > rect.right() and line_h > 0:
                x, y, line_h = rect.x(), y + line_h + self._spacing, 0
                next_x = x + sz.width() + self._spacing
            if not test_only:
                it.setGeometry(QRect(QPoint(x, y), sz))
            x, line_h = next_x, max(line_h, sz.height())
        return y + line_h - rect.y()


class DanceLibraryCard(QWidget):
    """Upper-right dance library panel mirroring .dance-scroll-container & header."""

    danceTriggered = Signal(str, str, str)
    terminalLog = Signal(str, str)
    backendFleetSyncReceived = Signal(object, object)

    def __init__(
        self,
        target_resolver: Optional[Callable[[], tuple[List[str], Dict[str, Any]]]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._target_resolver = target_resolver
        self._closing = False
        self._dance_request_id = 0
        self.current_dance_groups: List[Dict[str, Any]] = []
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(200)
        self._debounce.timeout.connect(self._run_pending_sync)
        self._pending_targets: List[str] = []
        self._pending_map: Dict[str, Any] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        title = QLabel("动作库", self)
        title.setStyleSheet("font-size: 14px; font-weight: 700; color: #F2F3EA;")
        self.count_tag = QLabel("待同步", self)
        self.count_tag.setStyleSheet(
            "color: #FFBE8C; background: rgba(255, 190, 140, 31); border: 1px solid rgba(255, 190, 140, 64); "
            "border-radius: 3px; padding: 2px 7px; font-size: 11px;"
        )
        self.btn_refresh = QPushButton("刷新", self)
        self.btn_refresh.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_refresh.setToolTip("重新同步动作列表")
        self.btn_refresh.setStyleSheet("padding: 2px 8px; font-size: 12px;")
        self.btn_refresh.clicked.connect(self.refresh_now)
        hdr.addWidget(title)
        hdr.addStretch(1)
        hdr.addWidget(self.count_tag)
        hdr.addWidget(self.btn_refresh)
        root.addLayout(hdr)

        self._scroll = QScrollArea(self); self._scroll.setWidgetResizable(True)
        self._scroll.setMinimumHeight(110); self._scroll.setMaximumHeight(210)
        self._scroll.setStyleSheet(
            "QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }"
            "QScrollBar:vertical { width: 4px; background: transparent; }"
            "QScrollBar::handle:vertical { background: rgba(167, 148, 116, 100); border-radius: 2px; }"
            "QScrollBar::handle:vertical:hover { background: #a855f7; }"
        )
        self._host = QWidget(self._scroll)
        self._lay = QVBoxLayout(self._host); self._lay.setContentsMargins(0, 0, 4, 0); self._lay.setSpacing(8)
        self._scroll.setWidget(self._host)
        root.addWidget(self._scroll)
        self._set_status_card("添加并选择机器人后自动同步动作列表")
        self.destroyed.connect(self.cleanup)

    def _clear_cards(self) -> None:
        while self._lay.count() > 0:
            item = self._lay.takeAt(0)
            if (w := item.widget()) is not None:
                w.hide(); w.deleteLater()

    def _set_status_card(self, title_txt: str, desc_txt: str = "") -> None:
        self._clear_cards()
        box = QFrame(self._host)
        box.setStyleSheet("QFrame { background: rgba(29, 48, 46, 102); border: 1px dashed rgba(148,163,184,51); border-radius: 3px; }")
        bl = QVBoxLayout(box); bl.setContentsMargins(16, 18, 16, 18); bl.setSpacing(6); bl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tl = QLabel(title_txt, box); tl.setWordWrap(True); tl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tl.setStyleSheet("color: #B2C4BC; font-size: 13px; font-weight: 600; background: transparent; border: none;")
        bl.addWidget(tl)
        if desc_txt:
            dl = QLabel(desc_txt, box); dl.setTextFormat(Qt.TextFormat.RichText); dl.setWordWrap(True); dl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            dl.setStyleSheet("color: #B2C4BC; font-size: 12px; background: transparent; border: none;")
            bl.addWidget(dl)
        self._lay.addWidget(box)

    def schedule_sync(self, selected_ids: List[str], targets_map: Dict[str, Any]) -> None:
        if self._closing:
            return
        self._pending_targets = list(selected_ids or [])
        self._pending_map = dict(targets_map or {})
        self._debounce.start()

    def refresh_now(self) -> None:
        if self._target_resolver is not None:
            ids, tmap = self._target_resolver()
            self.fetch_and_render(ids, tmap)
        else:
            self.fetch_and_render(self._pending_targets, self._pending_map)

    def _run_pending_sync(self) -> None:
        self.fetch_and_render(self._pending_targets, self._pending_map)

    def fetch_and_render(self, selected_ids: List[str], targets_map: Dict[str, Any]) -> None:
        if self._closing:
            return
        eff = [str(x).strip().upper() for x in (selected_ids or []) if str(x).strip()]
        if not eff:
            self.current_dance_groups = []
            return self.render_unselected_state()
        target_str = ",".join(eff)
        self._dance_request_id += 1
        req_id = self._dance_request_id
        tmap = dict(targets_map or {})
        self.render_loading_state(target_str)
        run_in_background(
            lambda: http_lower_bridge.fetch_dance_list_multi(target_str=target_str, targets_map=tmap),
            on_done=lambda res: self._on_fetch_done(req_id, target_str, res),
            on_error=lambda err: self._on_fetch_err(req_id, target_str, err),
        )

    def _on_fetch_done(self, req_id: int, target_str: str, res: Any) -> None:
        if self._closing or req_id != self._dance_request_id:
            return
        if isinstance(res, dict) and (res.get("fleet") is not None or res.get("rebound") is not None):
            self.backendFleetSyncReceived.emit(res.get("fleet"), res.get("rebound"))
        groups = res.get("groups") if isinstance(res, dict) and isinstance(res.get("groups"), list) else []
        if isinstance(res, dict) and res.get("success") and groups:
            self.current_dance_groups = groups
            total = int(res.get("total_count") or sum(len(g.get("items") or []) for g in groups))
            self.render_dance_groups(groups, target_str)
            cached = res.get("offline_cached_robots") or []
            cn = f" [含离线缓存: {','.join(cached)}]" if cached else ""
            wc = int(res.get("compatibility_warnings_count") or 0)
            wn = f" [{wc}项版本/时长差异]" if wc else ""
            self.terminalLog.emit("rx", f"[HTTP DANCE] 成功从 [{target_str}] 同步 {total} 项{'公有' if ',' in target_str else ''}动作{cn}{wn}")
            return
        uncached = res.get("offline_uncached_robots") if isinstance(res, dict) else []
        if isinstance(res, dict) and (res.get("success") or uncached) and "," in target_str:
            self.current_dance_groups = []
            self.render_no_common_dances(target_str, res.get("per_robot_counts"))
            if res.get("msg"):
                self.terminalLog.emit("error", f"[动作库] {res['msg']}")
            return
        msg = (res.get("msg") if isinstance(res, dict) else "") or "网络连接失败"
        self.terminalLog.emit("error", f"[动作同步] [{target_str}] {msg}")
        self.render_no_data_state()

    def _on_fetch_err(self, req_id: int, target_str: str, err: str) -> None:
        if self._closing or req_id != self._dance_request_id:
            return
        self.terminalLog.emit("error", f"[HTTP DANCE] 动作列表拉取异常: {err}")
        self.render_no_data_state()

    def render_loading_state(self, target_str: str) -> None:
        self.count_tag.setText(f"正在同步 [{target_str}] 动作...")
        self._set_status_card(f"正在同步 [{target_str}] 动作列表...")

    def render_unselected_state(self) -> None:
        self.count_tag.setText("请选择目标")
        self._set_status_card("未选择控制目标", "请在上方添加或勾选机器人后自动同步动作。")

    def render_no_common_dances(self, target_str: str, per_robot_counts: Optional[Dict[str, Any]] = None) -> None:
        self.count_tag.setText(f"[{target_str}] 无共有动作")
        extra = ""
        if isinstance(per_robot_counts, dict) and per_robot_counts:
            parts = [f"<b>Robot {k}</b>: {v} 首" for k, v in per_robot_counts.items()]
            extra = f"<div style='color:#FFBE8C;margin-top:6px;'>{' &nbsp;|&nbsp; '.join(parts)}</div>"
        self._set_status_card(f"[{target_str}] 无共有动作", f"所选设备动作交集为空。{extra}")

    def render_no_data_state(self) -> None:
        self.count_tag.setText("网络连接失败")
        self._set_status_card("网络连接失败")

    def render_dance_groups(self, groups: List[Dict[str, Any]], target_str: str) -> None:
        self._clear_cards()
        count = 0
        for group in groups:
            cat = QWidget(self._host); cl = QVBoxLayout(cat); cl.setContentsMargins(0, 0, 0, 0); cl.setSpacing(4)
            title = QLabel(str(group.get("title") or f"{group.get('group_id', '')} 动作组"), cat)
            title.setStyleSheet("color: #B2C4BC; font-size: 11px; font-weight: 700; padding-left: 2px;")
            cl.addWidget(title)
            grid_host = QWidget(cat); flow = _FlowLayout(grid_host, spacing=6)
            for item in (group.get("items") or []):
                count += 1
                alias = str(item.get("alias") or "")
                cmd = str(item.get("cmd") or f"DANCE,{alias}")
                label = format_dance_label(item)
                warn = bool(item.get("compatibility_warning"))
                btn = QPushButton(f"{label} [差异]" if warn else label, grid_host)
                btn.setFocusPolicy(Qt.FocusPolicy.NoFocus); btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setToolTip(f"{label} ({item.get('compatibility_detail') or '跨机版本差异'})" if warn else label)
                btn.setProperty("keyActive", False)
                btn.setStyleSheet(
                    "QPushButton { background: rgba(167, 148, 116, 38); border: 1px solid rgba(167, 148, 116, 96); "
                    "border-radius: 3px; padding: 6px 12px; min-height: 22px; color: #f1f5f9; font-size: 12px; font-weight: 600; }"
                    "QPushButton:hover { background: rgba(167, 148, 116, 72); border-color: #a855f7; }"
                    "QPushButton[keyActive=\"true\"] { background: rgba(167, 148, 116, 115); border-color: #c084fc; }"
                )
                btn.clicked.connect(lambda _=False, c=cmd, a=alias, lb=label, b=btn: self._on_dance_clicked(b, c, a, lb))
                flow.addWidget(btn)
            cl.addWidget(grid_host); self._lay.addWidget(cat)
        self._lay.addStretch(1)
        self.count_tag.setText(f"共有动作 ({count} 项)" if "," in target_str else f"[{target_str}] 动作 ({count} 项)")

    def _on_dance_clicked(self, btn: QPushButton, cmd: str, alias: str, label: str) -> None:
        self.danceTriggered.emit(cmd, alias, label)
        btn.setProperty("keyActive", True)
        btn.style().polish(btn)
        QTimer.singleShot(200, lambda: self._reset_btn_flash(btn))

    def _reset_btn_flash(self, btn: QPushButton) -> None:
        if not self._closing:
            try:
                btn.setProperty("keyActive", False)
                btn.style().polish(btn)
            except RuntimeError:
                pass

    def cleanup(self) -> None:
        self._closing = True
        self._debounce.stop()
