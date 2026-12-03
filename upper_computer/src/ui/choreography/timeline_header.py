# @file: src/ui/choreography/timeline_header.py
# @brief: 38px stage task-chain top control bar with track/task dialogs, precheck, and HTTP deploy.
# @exports: TimelineHeader

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMenu, QWidget

from src.core.event_bus import StudioEvent
from src.network.fleet_selection_store import get_fleet_selection_store
from src.services.studio_state_service import StudioStateService
from src.ui.design_system.tokens import C_CARD, C_TEXT_2, FONT_MONO, H_BTN_XS, LINE
from src.ui.design_system.u_buttons import UBadge, UButton
from src.ui.design_system.u_inputs import USelect


class TimelineHeader(QFrame):
    """Top toolbar above task-chain lanes housing core save/track/task/deploy and Group/Solo teleop controls."""

    addTrackClicked = Signal()
    saveClicked = Signal()
    switchTaskClicked = Signal()
    saveFragmentClicked = Signal()
    preCheckClicked = Signal()
    jsonViewClicked = Signal()
    httpDeployClicked = Signal()
    initPointsClicked = Signal()

    def __init__(self, state: StudioStateService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._syncing_teleop = False
        self.setFixedHeight(38)
        self.setStyleSheet(f"TimelineHeader {{ background: {C_CARD}; border-bottom: 1px solid {LINE}; }}")

        hl = QHBoxLayout(self)
        hl.setContentsMargins(8, 0, 8, 0)
        hl.setSpacing(6)

        specs = (
            ("保存", "default", "save", "保存当前工程", self.saveClicked),
            ("轨道", "primary", "plus", "添加真实机器人轨道", self.addTrackClicked),
            ("任务", "default", "folder", "切换或新建编排任务", self.switchTaskClicked),
            ("站位", "default", "target", "配置机器人初始原点站位", self.initPointsClicked),
            ("预检", "default", "check", "演出前安全与在线设备预检", self.preCheckClicked),
            ("下发", "default", "upload", "发送任务链到机器人", self.httpDeployClicked),
        )
        for text, var, icon, tip, sig in specs:
            b = UButton(text, variant=var, size="xs", icon_name=icon, tooltip=tip, parent=self)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setFixedHeight(H_BTN_XS)
            b.clicked.connect(sig.emit)
            hl.addWidget(b)

        more_btn = UButton("更多", variant="ghost", size="xs", tooltip="任务片段与工程导出工具", parent=self)
        more_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        more_btn.setFixedHeight(H_BTN_XS)
        more_menu = QMenu(more_btn)
        more_menu.addAction("任务片段管理", self.saveFragmentClicked.emit)
        more_menu.addAction("查看 / 导出工程文件", self.jsonViewClicked.emit)
        more_btn.setMenu(more_menu)
        hl.addWidget(more_btn)

        self.teleop_mode_sel = USelect([], self)
        self.teleop_mode_sel.setFixedHeight(H_BTN_XS)
        self.teleop_mode_sel.setMinimumWidth(136)
        self.teleop_mode_sel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.teleop_mode_sel.setToolTip("切换舞台遥控模式：群控同步首页勾选；单控仅遥控单台机器人且不影响首页勾选")
        self.teleop_mode_sel.currentIndexChanged.connect(self._on_teleop_mode_changed)
        hl.addWidget(self.teleop_mode_sel)

        hl.addStretch(1)
        self.task_lbl = QLabel("", self)
        self.task_lbl.setStyleSheet(f"color: {C_TEXT_2}; font-size: 11px;")
        self.task_lbl.setMaximumWidth(140)
        hl.addWidget(self.task_lbl)

        self.dur_badge = UBadge("任务链 0 项", tone="neutral", parent=self)
        self.dur_badge.setStyleSheet(f"font-family: {FONT_MONO}; font-size: 11px;")
        hl.addWidget(self.dur_badge)

        state.bus.subscribe(StudioEvent.SCENE_CHANGED, lambda _p: self.refresh())
        state.bus.subscribe(StudioEvent.TASK_SWITCHED, lambda _p: self.refresh())
        state.bus.subscribe(StudioEvent.TIMELINE_UPDATED, lambda _p: self.refresh())
        state.bus.subscribe(StudioEvent.TRACKS_UPDATED, lambda _p: self.refresh_teleop_modes())
        self.refresh()
        self.refresh_teleop_modes()

    def refresh(self) -> None:
        self.task_lbl.setText(f"当前: {self.state.task.name}")
        active_cnt = sum(1 for b in self.state.blocks if not b.is_ignored)
        self.dur_badge.setText(f"任务链 {active_cnt} 项")

    def refresh_teleop_modes(self) -> None:
        gt = getattr(self.state, "global_teleop", None)
        cur_solo = gt.get_solo_target() if gt is not None and hasattr(gt, "get_solo_target") else ""
        tids: list[str] = []
        seen: set[str] = set()
        for tr in self.state.tracks:
            tid = str(getattr(tr, "target_id", "") or "").strip().upper()
            if tid and tid not in seen:
                seen.add(tid)
                tids.append(tid)
        if not tids:
            for r in get_fleet_selection_store().get_robots():
                tid = str(r.get("id") or "").strip().upper()
                if tid and tid not in seen:
                    seen.add(tid)
                    tids.append(tid)

        self._syncing_teleop = True
        self.teleop_mode_sel.blockSignals(True)
        try:
            self.teleop_mode_sel.clear()
            self.teleop_mode_sel.addItem("遥控: 群控(首页)", "")
            for tid in tids:
                self.teleop_mode_sel.addItem(f"遥控: 单控 {tid}", tid)
            if cur_solo and cur_solo in seen:
                self.teleop_mode_sel.set_current_data(cur_solo)
            else:
                self.teleop_mode_sel.setCurrentIndex(0)
                if cur_solo and gt is not None and hasattr(gt, "clear_solo_target"):
                    gt.clear_solo_target()
        finally:
            self.teleop_mode_sel.blockSignals(False)
            self._syncing_teleop = False

    def _on_teleop_mode_changed(self) -> None:
        if self._syncing_teleop:
            return
        gt = getattr(self.state, "global_teleop", None)
        if gt is None:
            return
        tid = str(self.teleop_mode_sel.current_data() or "").strip().upper()
        if tid:
            gt.set_solo_target(tid)
            self.state.notify(f"舞台遥控已切换为单控 [{tid}]（不影响首页群控勾选）", "info")
        else:
            gt.clear_solo_target()
            self.state.notify("舞台遥控已恢复群控模式（同步首页勾选）", "ok")
