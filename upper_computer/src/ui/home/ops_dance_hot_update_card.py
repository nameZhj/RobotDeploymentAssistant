# @file: src/ui/home/ops_dance_hot_update_card.py
# @brief: Ops Center Tab 4 Card 1 supporting directory/ZIP drop or browse and streaming hot dance update.
# @exports: OpsDanceHotUpdateCard

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QMouseEvent
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from src.services.home_conn_ops import pick_local_file_qt, pick_local_folder_qt
from src.services.home_license_dance_ops import run_dance_update_stream_op
from src.services.home_task_stream import QtTaskStreamEmitter
from src.ui.common.async_task import run_in_background
from src.ui.home.home_overlays import HelpBubbleIcon

_DEST_PATH = "/secure/config_vsis"


class _DanceDropZone(QFrame):
    """Dropzone accepting either a .zip package or local dance folder(s)."""

    pathsDropped, clicked = Signal(list), Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True); self.setCursor(Qt.CursorShape.PointingHandCursor); self.setMinimumHeight(70)
        self.setStyleSheet("QFrame { border: 1.5px dashed rgba(56,189,248,110); border-radius: 6px; background: rgba(14,165,233,12); } QFrame:hover { border-color: #00f0ff; background: rgba(14,165,233,30); }")
        hl = QHBoxLayout(self); hl.setContentsMargins(12, 8, 10, 8); hl.setSpacing(8)
        tl = QVBoxLayout(); tl.setSpacing(2)
        self.lbl_name = QLabel("点击选择或拖拽动作包", self); self.lbl_name.setStyleSheet("border:none;background:transparent;color:#f1f5f9;font-size:12px;font-weight:600;")
        self.lbl_size = QLabel("支持文件夹或 .zip", self); self.lbl_size.setStyleSheet("border:none;background:transparent;color:#94a3b8;font-size:11px;")
        tl.addWidget(self.lbl_name); tl.addWidget(self.lbl_size); hl.addLayout(tl, 1)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        event.acceptProposedAction() if any(u.toLocalFile() for u in urls) else event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [u.toLocalFile() for u in (event.mimeData().urls() if event.mimeData().hasUrls() else []) if u.toLocalFile()]
        if paths:
            event.acceptProposedAction(); self.pathsDropped.emit(paths)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton: self.clicked.emit()
        super().mouseReleaseEvent(event)


class OpsDanceHotUpdateCard(QFrame):
    """Top-left Card 1 in #tab-image mirroring #tab-dance-update."""

    logMessage = Signal(str, bool)
    danceUpdated = Signal()
    processRefreshRequested = Signal()

    def __init__(self, toast_mgr: Optional[Any] = None, target_ip_getter: Optional[Callable[[], str]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setProperty("homeCard", True)
        self._toast_mgr, self._closing, self._target_ip_getter = toast_mgr, False, target_ip_getter
        self._source_path, self._file_paths, self._display_name = "", [], ""
        self._active_task: Optional[str] = None
        self._emitter = QtTaskStreamEmitter(self)
        self._emitter.lineReceived.connect(self._on_stream_line)
        self._emitter.taskFinished.connect(self._on_stream_finished)

        vl = QVBoxLayout(self); vl.setContentsMargins(14, 10, 14, 10); vl.setSpacing(8)
        hdr = QHBoxLayout(); hdr.setSpacing(6)
        t = QLabel("动作导入与热更新", self); t.setStyleSheet("font-size: 13px; font-weight: 700; color: #f9fafb;")
        badge = QLabel("热生效", self); badge.setStyleSheet("background: rgba(56,189,248,30); color: #38bdf8; border-radius: 9px; padding: 2px 7px; font-size: 11px;")
        hdr.addWidget(t); hdr.addStretch(1); hdr.addWidget(badge)
        hdr.addWidget(HelpBubbleIcon("动作包导入说明\n选择动作文件夹或 .zip 包上传后，将自动解压并重启运控程序。", align_right=True, parent=self))
        vl.addLayout(hdr)

        self.drop_zone = _DanceDropZone(self)
        self.drop_zone.clicked.connect(self.browse_folder)
        self.drop_zone.pathsDropped.connect(self.set_dropped_paths)
        self.btn_browse_folder = self._mk_btn("浏览文件夹", "", self.browse_folder)
        self.btn_browse_zip = self._mk_btn("选择 .zip", "", self.browse_zip)
        btn_col = QVBoxLayout(); btn_col.setSpacing(4); btn_col.addWidget(self.btn_browse_folder); btn_col.addWidget(self.btn_browse_zip)
        self.drop_zone.layout().addLayout(btn_col)
        vl.addWidget(self.drop_zone)

        self.btn_submit = self._mk_btn("上传并导入", "primary", self.submit_update)
        vl.addWidget(self.btn_submit)

    def _mk_btn(self, text: str, variant: str, slot: Any) -> QPushButton:
        b = QPushButton(text, self); b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if variant: b.setProperty("homeBtn", variant)
        b.clicked.connect(slot); return b

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)

    def set_dropped_paths(self, paths: List[str]) -> None:
        clean = [p for p in paths if p and os.path.exists(p)]
        if not clean: return
        if len(clean) == 1 and os.path.isdir(clean[0]):
            self._set_folder_stats(clean[0]); return
        if len(clean) == 1 and clean[0].lower().endswith(".zip"):
            p = Path(clean[0]); mb = round(p.stat().st_size / 1048576, 2)
            self._source_path, self._file_paths, self._display_name = str(p), [], p.name
            self.drop_zone.lbl_name.setText(p.name)
            self.drop_zone.lbl_size.setText(f"文件大小: {mb} MB | 格式: .zip 压缩包"); return
        total_b = sum(os.path.getsize(f) for f in clean if os.path.isfile(f))
        name = Path(clean[0]).parent.name or "动作文件夹"
        self._source_path, self._file_paths = "", [f for f in clean if os.path.isfile(f)]
        self._display_name = f"{name} ({len(self._file_paths)} 个文件)"
        self.drop_zone.lbl_name.setText(f"动作文件夹: {self._display_name}")
        self.drop_zone.lbl_size.setText(f"总大小: {round(total_b / 1048576, 2)} MB | 将自动打包并同步至机器人")

    def _set_folder_stats(self, folder: str) -> None:
        cnt, total_b = 0, 0
        for root_dir, _, files in os.walk(folder):
            for fn in files:
                total_b += os.path.getsize(os.path.join(root_dir, fn)); cnt += 1
        name = os.path.basename(os.path.normpath(folder))
        self._source_path, self._file_paths = folder, []
        self._display_name = f"{name} ({cnt} 个文件)"
        self.drop_zone.lbl_name.setText(f"动作文件夹: {self._display_name}")
        self.drop_zone.lbl_size.setText(f"大小: {round(total_b / 1048576, 2)} MB | 将自动导入并同步至机器人")

    def browse_folder(self) -> None:
        res = pick_local_folder_qt(self, "选择动作文件夹")
        if res.get("success") and res.get("folder_path"):
            self._source_path, self._file_paths = str(res["folder_path"]), []
            self._display_name = f"{res.get('folder_name')} ({res.get('files_count')} 个文件)"
            self.drop_zone.lbl_name.setText(f"动作文件夹: {self._display_name}")
            self.drop_zone.lbl_size.setText(f"大小: {res.get('size_mb')} MB | 将自动导入并同步至机器人")
            self._toast(f"已选择动作文件夹: {res.get('folder_name')}", "success")

    def browse_zip(self) -> None:
        res = pick_local_file_qt(self, "选择动作包 (.zip)", "ZIP Archive (*.zip)")
        if res.get("success") and res.get("file_path"):
            self.set_dropped_paths([str(res["file_path"])])

    def submit_update(self) -> None:
        if not self._source_path and not self._file_paths:
            self._toast("请先选择动作文件夹或拖拽动作包 (.zip / 文件夹)", "warning"); return
        self.btn_submit.setEnabled(False); self.btn_submit.setText("正在上传并导入...")
        self.logMessage.emit(f"正在准备上传动作包 [{self._display_name}] ...", False)
        self._toast(f"正在上传动作包 [{self._display_name}] 并解压至 {_DEST_PATH} ...", "info")
        src, fps, tip = self._source_path, list(self._file_paths), (str(self._target_ip_getter() or "").strip() if self._target_ip_getter else "")
        run_in_background(lambda: run_dance_update_stream_op(self._emitter, src, fps, _DEST_PATH, robot_ip=tip), on_done=self._on_dispatched, on_error=lambda e: self._on_dispatched({"success": False, "msg": str(e)}))

    def _on_dispatched(self, res: Any) -> None:
        if self._closing: return
        if isinstance(res, dict) and res.get("success") and res.get("task_id"):
            self._active_task = str(res["task_id"]); return
        self.btn_submit.setEnabled(True); self.btn_submit.setText("上传并导入")
        msg = (res.get("msg") if isinstance(res, dict) else None) or "更新失败"
        self._toast(msg, "error"); self.logMessage.emit(msg, True)

    def _on_stream_line(self, tid: str, line: str, is_err: bool) -> None:
        if not self._closing and tid == self._active_task: self.logMessage.emit(line, is_err)

    def _on_stream_finished(self, tid: str, ok: bool, _summary: str) -> None:
        if self._closing or tid != self._active_task: return
        self._active_task = None; self.btn_submit.setEnabled(True); self.btn_submit.setText("上传并导入")
        if ok:
            self.logMessage.emit(f"动作包 [{self._display_name}] 导入与自动热重启已完成！", False)
            self._toast(f"动作包 [{self._display_name}] 导入已完成！", "success")
            self.processRefreshRequested.emit(); self.danceUpdated.emit()
        else:
            self.logMessage.emit("舞蹈动作包导入遇到异常，请查看执行日志", True)
            self._toast("舞蹈动作包导入遇到异常，请查看执行日志", "error")

    def cleanup(self) -> None: self._closing = True
