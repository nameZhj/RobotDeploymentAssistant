# @file: src/ui/home/ops_docker_cards.py
# @brief: Process status card, SFTP/docker load card with 5-fail circuit breaker, and load stage parser.
# @exports: parse_docker_load_stage, OpsProcessStatusCard, OpsDockerImageCard, OpsContainerIdCard

from __future__ import annotations

import os
from typing import Any, Callable, Optional, Tuple

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QWidget

from backend.ssh_client import ssh_manager
from src.services.base_image_pipeline import run_base_image_pipeline_stream_op, start_sftp_image_upload
from src.services.home_conn_ops import pick_local_file_qt
from src.services.home_deploy_ops import (
    cancel_upload_op, get_robot_process_status_op, get_upload_progress_op,
    start_robot_processes_op, stop_robot_processes_op,
)
from src.services.home_task_stream import QtTaskStreamEmitter
from src.ui.common.async_task import run_in_background
from src.ui.home.ops_docker_container_card import OpsContainerIdCard
from src.ui.home.ops_ssh_prompt import prompt_temp_ssh_credentials

_DEFAULT_TAR = "/home/ubuntu/vsis_dancer_cpu_1.0.tar.gz"


def _btn(text: str, parent: QWidget, variant: str = "", slot: Optional[Callable[[], Any]] = None) -> QPushButton:
    b = QPushButton(text, parent); b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if variant: b.setProperty("homeBtn", variant)
    if slot is not None: b.clicked.connect(slot)
    return b


def parse_docker_load_stage(line: str) -> Optional[Tuple[float, str, str]]:
    """Map streaming docker-load output lines to (percent, stage_text, sub_text)."""
    t = str(line or "")
    if "[STEP 1/" in t: return (15.0, "步骤 1/5: 检查镜像包格式与磁盘...", "检测 GZIP / TAR 压缩状态与 NVMe 剩余空间")
    if "[STEP 2/" in t or any(k in t for k in ("解压", "pigz", "gzip")): return (35.0, "步骤 2/5: 正在解压镜像 TAR 归档...", "利用多核 pigz/gzip 解压缩 (预计 30~60 秒)")
    if "解压完成" in t: return (50.0, "TAR 归档解压完成，准备导入 Docker...", "已落盘，正在调用 docker load")
    if "[STEP 3/" in t or "docker load" in t: return (65.0, "步骤 3/5: 正在向 Docker 引擎加载镜像层...", "写入 Layer 分层数据与元数据")
    if "[STEP 4/" in t or "固化" in t: return (80.0, "步骤 4/5: 镜像导入成功，正在启动容器 vsis_g1...", "配置宿主网络、共享内存与硬件直通")
    if "[STEP 5/" in t or "自动编译" in t or "编译" in t: return (90.0, "步骤 5/5: 容器已启动，正在自动编译运控与通信程序...", "执行 make.sh / cmake 编译")
    if "[READY]" in t: return (98.0, "基础镜像重刷与下位机 (:8090) 注入就绪！", "vsis_g1 容器已启动并健康")
    return None


class OpsProcessStatusCard(QFrame):
    """Bottom-left Card 2 in #tab-image mirroring onboard process health & start/stop."""

    logMessage = Signal(str, bool)

    def __init__(self, toast_mgr: Optional[Any] = None, target_ip_getter: Optional[Callable[[], str]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setProperty("homeCard", True); self._toast_mgr, self._closing, self._active_task, self._target_ip_getter, self._target_seq = toast_mgr, False, None, target_ip_getter, 0
        self._emitter = QtTaskStreamEmitter(self)
        self._emitter.lineReceived.connect(lambda tid, line, err: (self.logMessage.emit(line, err) if not self._closing and tid == self._active_task else None))
        self._emitter.taskFinished.connect(self._on_start_finished)
        self._stop_refresh_timer = QTimer(self); self._stop_refresh_timer.setSingleShot(True); self._stop_refresh_timer.timeout.connect(self.check_process_status)

        vl = QVBoxLayout(self); vl.setContentsMargins(14, 10, 14, 10); vl.setSpacing(8)
        hdr = QHBoxLayout(); t = QLabel("机载服务状态", self); t.setStyleSheet("font-size: 13px; font-weight: 700; color: #f9fafb;")
        self.dot_lbl = QLabel("●", self); self.dot_lbl.setStyleSheet("color: #94a3b8; font-size: 10px;")
        self.lbl_status_text = QLabel("检测中...", self); self.lbl_status_text.setStyleSheet("color: #94a3b8; font-size: 11px; font-weight: 600;")
        hdr.addWidget(t); hdr.addStretch(1); hdr.addWidget(self.dot_lbl); hdr.addWidget(self.lbl_status_text)
        hdr.addWidget(_btn("刷新", self, slot=self.check_process_status)); vl.addLayout(hdr)

        br = QHBoxLayout(); br.setSpacing(8)
        self.badge_ctrl = QLabel("运控：未运行", self); self.badge_http = QLabel("HTTP：未运行", self)
        self._style_sub(self.badge_ctrl, False); self._style_sub(self.badge_http, False)
        br.addWidget(self.badge_ctrl, 1); br.addWidget(self.badge_http, 1); vl.addLayout(br)

        ar = QHBoxLayout(); self.btn_start = _btn("启动服务", self, "primary", self.start_processes); self.btn_stop = _btn("停止服务", self, "danger", self.stop_processes)
        ar.addWidget(self.btn_start, 1); ar.addWidget(self.btn_stop, 1); vl.addLayout(ar)

    @staticmethod
    def _style_sub(lbl: QLabel, on: bool) -> None:
        bg, fg = ("rgba(16,185,129,36)", "#34d399") if on else ("rgba(15,23,42,150)", "#94a3b8")
        lbl.setStyleSheet(f"background: {bg}; color: {fg}; border: 1px solid rgba(255,255,255,20); border-radius: 6px; padding: 5px 8px; font-size: 11px; font-weight: 600;")

    def _target_ip(self) -> str: return str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""

    def reset_for_target_change(self) -> None:
        self._target_seq += 1; self._active_task = None; self._stop_refresh_timer.stop()
        self.apply_process_status({"connected": False})

    def check_process_status(self) -> None:
        tip, seq = self._target_ip(), self._target_seq
        run_in_background(lambda: get_robot_process_status_op(robot_ip=tip), on_done=lambda r, s=seq: self.apply_process_status(r, s))

    def apply_process_status(self, res: Any, seq: int = 0) -> None:
        if self._closing or (seq and seq != self._target_seq): return
        if not isinstance(res, dict) or not res.get("connected"):
            self.dot_lbl.setStyleSheet("color: #94a3b8; font-size: 10px;"); self.lbl_status_text.setText("未连接")
            self.badge_ctrl.setText("运控：未连接"); self.badge_http.setText("HTTP：未连接")
            self._style_sub(self.badge_ctrl, False); self._style_sub(self.badge_http, False); return
        ctrl_on = bool(res.get("g1_ctrl_running"))
        http_on = bool(res["http_agent_running"]) if res.get("http_agent_running") is not None else bool(res.get("http_used") or res.get("lora_recv_running"))
        self.badge_ctrl.setText(f"运控：{'运行中' if ctrl_on else '未运行'}"); self._style_sub(self.badge_ctrl, ctrl_on)
        self.badge_http.setText(f"HTTP：{'运行中' if http_on else '未运行'}"); self._style_sub(self.badge_http, http_on)
        if res.get("all_running") or (ctrl_on and http_on): col, txt = "#34d399", "运行中"
        elif ctrl_on: col, txt = "#fbbf24", "仅运控"
        elif http_on: col, txt = "#fbbf24", "仅通信"
        else: col, txt = "#f87171", "未运行"
        self.dot_lbl.setStyleSheet(f"color: {col}; font-size: 10px;"); self.lbl_status_text.setText(txt); self.lbl_status_text.setStyleSheet(f"color: {col}; font-size: 11px; font-weight: 700;")

    def start_processes(self) -> None:
        self.btn_start.setEnabled(False); self.btn_start.setText("正在启动服务...")
        self.logMessage.emit("正在启动机器人机载运控服务...", False); tip = self._target_ip()
        run_in_background(lambda: start_robot_processes_op(self._emitter, robot_ip=tip), on_done=self._on_start_dispatched, on_error=lambda e: self._on_start_dispatched({"success": False, "msg": str(e)}))

    def _on_start_dispatched(self, res: Any) -> None:
        if self._closing: return
        if isinstance(res, dict) and res.get("success") and res.get("task_id"): self._active_task = str(res["task_id"]); return
        self.btn_start.setEnabled(True); self.btn_start.setText("启动服务")
        ok = isinstance(res, dict) and bool(res.get("success"))
        self.logMessage.emit(str((res or {}).get("msg") or ("启动指令已下发" if ok else "启动失败")), not ok); self.check_process_status()

    def _on_start_finished(self, tid: str, ok: bool, _summary: str) -> None:
        if self._closing or tid != self._active_task: return
        self._active_task = None; self.btn_start.setEnabled(True); self.btn_start.setText("启动服务")
        self.logMessage.emit("机载服务启动完成，正在后台运行。" if ok else "机载服务启动遇到异常，请检查上方日志输出。", not ok); self.check_process_status()

    def stop_processes(self) -> None:
        if QMessageBox.question(self, "停止服务确认", "确定要停止机器人机载运控服务吗？") != QMessageBox.StandardButton.Yes: return
        self.logMessage.emit("正在停止机载运控进程...", False); tip = self._target_ip()
        run_in_background(lambda: stop_robot_processes_op(robot_ip=tip), on_done=lambda r: (self.logMessage.emit("机器人机载运控进程已停止。" if r.get("success") else f"停止失败: {r.get('msg')}", not r.get("success")), self._stop_refresh_timer.start(1000) if r.get("success") else None))

    def stop_timers(self) -> None: self._stop_refresh_timer.stop()
    def cleanup(self) -> None: self._closing = True; self.stop_timers()


class OpsDockerImageCard(QFrame):
    """Top-right Card 3 in #tab-image with SFTP 5-fail circuit breaker and 800ms docker load ticker."""

    logMessage, refreshRequested, loadCompleted = Signal(str, bool), Signal(), Signal()

    def __init__(self, toast_mgr: Optional[Any] = None, target_ip_getter: Optional[Callable[[], str]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setProperty("homeCard", True); self._toast_mgr, self._closing, self._target_ip_getter = toast_mgr, False, target_ip_getter
        self.remote_tar_path, self._poll_fail_count, self._upload_poll_inflight = _DEFAULT_TAR, 0, False
        self._load_pct, self._active_load_task = 15.0, None
        self._emitter = QtTaskStreamEmitter(self)
        self._emitter.lineReceived.connect(self._on_load_line); self._emitter.taskFinished.connect(self._on_load_finished)
        self._upload_timer = QTimer(self); self._upload_timer.setInterval(500); self._upload_timer.timeout.connect(self._poll_upload)
        self._load_ticker = QTimer(self); self._load_ticker.setInterval(800); self._load_ticker.timeout.connect(self._tick_load)
        self._chain_timer = QTimer(self); self._chain_timer.setSingleShot(True); self._chain_timer.timeout.connect(self.docker_load)

        vl = QVBoxLayout(self); vl.setContentsMargins(14, 10, 14, 10); vl.setSpacing(6)
        hdr = QHBoxLayout(); t = QLabel("基础 Docker 镜像", self); t.setStyleSheet("font-size: 13px; font-weight: 700; color: #f9fafb;")
        b = QLabel("临时 SSH", self); b.setStyleSheet("background: rgba(56,189,248,30); color: #38bdf8; border-radius: 9px; padding: 1px 7px; font-size: 10px;")
        hdr.addWidget(t); hdr.addWidget(b); hdr.addStretch(1); hdr.addWidget(_btn("刷新列表", self, slot=self.refreshRequested.emit)); vl.addLayout(hdr)

        self.lbl_file = QLabel("未选择文件", self); self.lbl_file.setStyleSheet("color: #38bdf8; font-size: 11px;"); vl.addWidget(self.lbl_file)
        pr = QHBoxLayout()
        self.local_tar_input = QLineEdit(self); self.local_tar_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus); self.local_tar_input.setPlaceholderText("选择 .tar / .tar.gz 镜像文件")
        self.btn_upload = _btn("上传", self, "primary", self.upload_image); self.btn_cancel = _btn("取消", self, "danger", self.cancel_upload); self.btn_cancel.hide()
        pr.addWidget(self.local_tar_input, 1); pr.addWidget(_btn("浏览", self, slot=self.browse_tar)); pr.addWidget(self.btn_upload); pr.addWidget(self.btn_cancel); vl.addLayout(pr)

        self.upload_box, self.upload_bar, self.lbl_upload = self._mk_prog_box("#38bdf8", "等待上传..."); vl.addWidget(self.upload_box)
        self.load_box, self.load_bar, self.lbl_load = self._mk_prog_box("#10b981", "准备解压与导入..."); vl.addWidget(self.load_box)
        self.btn_load = _btn("执行 docker load", self, slot=self.docker_load); vl.addWidget(self.btn_load)

    def _mk_prog_box(self, color: str, text: str) -> Tuple[QFrame, QProgressBar, QLabel]:
        f = QFrame(self); f.hide(); f.setStyleSheet("background: rgba(0,0,0,76); border: 1px solid rgba(56,189,248,60); border-radius: 6px;")
        fl = QVBoxLayout(f); fl.setContentsMargins(8, 5, 8, 5); fl.setSpacing(3)
        bar = QProgressBar(f); bar.setRange(0, 100); bar.setTextVisible(False); bar.setFixedHeight(5)
        bar.setStyleSheet(f"QProgressBar::chunk {{ background: {color}; }}")
        lb = QLabel(text, f); lb.setStyleSheet("color: #cbd5e1; font-size: 10px;"); fl.addWidget(bar); fl.addWidget(lb); return f, bar, lb

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)

    def browse_tar(self) -> None:
        res = pick_local_file_qt(self)
        if res.get("success") and res.get("file_path"):
            fp, fn = str(res["file_path"]), str(res.get("filename") or "")
            self.local_tar_input.setText(fp); self.lbl_file.setText(f"已选: {fn} ({res.get('size_gb')} GB)")
            self.remote_tar_path = f"{self.remote_tar_path.rsplit('/', 1)[0] or '/home/ubuntu'}/{fn}" if "/" in self.remote_tar_path else f"/home/ubuntu/{fn}"

    def upload_image(self) -> None:
        lp = self.local_tar_input.text().strip()
        if not lp: self._toast("请点击「浏览」选取镜像文件，或输入本机文件绝对路径", "warning"); return
        tip = str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""
        if not tip: self._toast("禁止通过 LoRa 上传基础镜像，请连接有线或 Wi-Fi", "warning"); return
        creds = prompt_temp_ssh_credentials(self, default_ip=tip, action_label="基础镜像重刷")
        if creds is None: return
        ssh_ip, ssh_port, ssh_user, ssh_pw, auto_restart = creds
        self._pending_ssh_ctx = (ssh_ip, ssh_port, ssh_user, ssh_pw, auto_restart)
        self._last_auto_restart = auto_restart
        self._poll_fail_count = 0; self.upload_box.show(); self.btn_upload.setEnabled(False); self.btn_cancel.show()
        run_in_background(
            lambda: start_sftp_image_upload(lp, self.remote_tar_path, robot_ip=ssh_ip, ssh_port=ssh_port, ssh_user=ssh_user, ssh_password=ssh_pw, reuse_existing=False, auto_disconnect_on_fail=True),
            on_done=self._on_upload_started, on_error=lambda e: self._on_upload_started({"success": False, "msg": str(e)}),
        )

    def _release_temp_ssh(self) -> None:
        self._pending_ssh_ctx = None
        run_in_background(ssh_manager.disconnect)

    def _on_upload_started(self, res: Any) -> None:
        if self._closing: return
        if not isinstance(res, dict) or not res.get("success"):
            msg = str((res or {}).get("msg") or "上传失败"); self._reset_upload_btns(); self._release_temp_ssh(); self._toast(msg, "error"); self.logMessage.emit(msg, True); return
        if res.get("remote_path"): self.remote_tar_path = str(res["remote_path"])
        if res.get("skipped"):
            self._reset_upload_btns(); self.upload_bar.setValue(100); self.lbl_upload.setText("远端一致，跳过上传 (100%)")
            self._chain_timer.start(500); return
        self._upload_timer.start()

    def _reset_upload_btns(self) -> None:
        self.btn_upload.setEnabled(True); self.btn_cancel.hide()

    def cancel_upload(self) -> None:
        self._upload_timer.stop(); self._reset_upload_btns(); self._pending_ssh_ctx = None
        run_in_background(cancel_upload_op, on_done=lambda _r: self.logMessage.emit("上传已被用户取消，临时 SSH 将自动断开。", True))

    def _poll_upload(self) -> None:
        if not self._closing and not self._upload_poll_inflight:
            self._upload_poll_inflight = True
            run_in_background(get_upload_progress_op, on_done=self._on_upload_prog, on_error=self.handle_upload_poll_error)

    def handle_upload_poll_error(self, err_msg: Any) -> None:
        self._upload_poll_inflight = False; self._poll_fail_count += 1
        if self._poll_fail_count >= 5:
            self._upload_timer.stop(); self._reset_upload_btns(); self._release_temp_ssh()
            msg = f"上传进度查询连续失败 {self._poll_fail_count} 次，已停止轮询: {err_msg}"
            self._toast(msg, "error"); self.logMessage.emit(msg, True)

    def _on_upload_prog(self, p: Any) -> None:
        self._upload_poll_inflight = False
        if self._closing or not isinstance(p, dict): return
        self._poll_fail_count = 0
        pct = max(0, min(100, int(round(float(p.get("percent") or 0)))))
        self.upload_bar.setValue(pct); self.lbl_upload.setText(f"{pct}% · {float(p.get('speed_mbps') or 0):.1f} MB/s")
        st = p.get("status")
        if st == "completed":
            self._upload_timer.stop(); self._reset_upload_btns(); self._toast("镜像上传成功，自动执行 docker load...", "success"); self._chain_timer.start(600)
        elif st in ("error", "canceled"):
            self._upload_timer.stop(); self._reset_upload_btns(); self._release_temp_ssh(); self.logMessage.emit(str(p.get("error_msg") or "上传终止"), True)

    def docker_load(self) -> None:
        if not self.btn_load.isEnabled() or not self.remote_tar_path:
            if getattr(self, "_pending_ssh_ctx", None) is not None: self._release_temp_ssh()
            return
        tip = str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""
        if not tip: self._release_temp_ssh(); self._toast("严禁通过 LoRa 串口重刷基础镜像！请先选择高速 IP 目标（有线/Wi-Fi）", "warning"); return
        ctx = getattr(self, "_pending_ssh_ctx", None)
        if ctx is None:
            ctx = prompt_temp_ssh_credentials(self, default_ip=tip, action_label="执行 docker load 与镜像重刷")
            if ctx is None: return
        ssh_ip, ssh_port, ssh_user, ssh_pw, auto_restart = ctx
        self._pending_ssh_ctx = None; self._last_auto_restart = auto_restart
        self.btn_load.setEnabled(False); self.btn_load.setText("重刷与注入中 (1~3分钟)..."); self.load_box.show()
        self._load_pct = 15.0; self.load_bar.setValue(15); self.lbl_load.setText("15% · 检查镜像包压缩状态...")
        self._load_ticker.start()
        self._active_load_task = run_base_image_pipeline_stream_op(
            self._emitter, remote_tar_path=self.remote_tar_path, robot_ip=ssh_ip, ssh_port=ssh_port,
            ssh_user=ssh_user, ssh_password=ssh_pw, skip_upload=True, auto_start_container=auto_restart,
            reuse_existing_ssh=False, auto_disconnect_ssh=True,
        )

    def _tick_load(self) -> None:
        if self._load_pct < 92.0:
            self._load_pct = min(92.0, self._load_pct + 0.6); self.load_bar.setValue(int(self._load_pct))

    def _on_load_line(self, tid: str, line: str, is_err: bool) -> None:
        if self._closing or tid != self._active_load_task: return
        self.logMessage.emit(line, is_err)
        if parsed := parse_docker_load_stage(line):
            pct, stage, _sub = parsed; self._load_pct = max(self._load_pct, pct)
            self.load_bar.setValue(int(self._load_pct)); self.lbl_load.setText(f"{int(self._load_pct)}% · {stage}")

    def _on_load_finished(self, tid: str, ok: bool, _summary: str) -> None:
        if self._closing or tid != self._active_load_task: return
        self._active_load_task = None; self._pending_ssh_ctx = None; self._load_ticker.stop(); self.btn_load.setEnabled(True); self.btn_load.setText("执行 docker load")
        if ok:
            self._load_pct = 100.0; self.load_bar.setValue(100)
            done_msg = "100% · 镜像重刷、容器启动与下位机注入完成 (临时 SSH 已断开)" if getattr(self, "_last_auto_restart", True) else "100% · 镜像加载完成 (未重启容器，临时 SSH 已断开)"
            self.lbl_load.setText(done_msg)
            self._toast("基础镜像重刷与下位机 (:8090) 自动注入成功！" if getattr(self, "_last_auto_restart", True) else "Docker 镜像导入成功！", "success"); self.loadCompleted.emit()
        else:
            self._toast("镜像导入异常，请查看执行日志", "error")

    def stop_timers(self) -> None: self._upload_timer.stop(); self._load_ticker.stop(); self._chain_timer.stop()
    def cleanup(self) -> None:
        was_uploading = self._upload_timer.isActive()
        self._closing = True; self.stop_timers()
        if was_uploading:
            self._pending_ssh_ctx = None; run_in_background(cancel_upload_op)
        elif getattr(self, "_pending_ssh_ctx", None) is not None:
            self._release_temp_ssh()
