# @file: src/ui/home/wizard_step3_image.py
# @brief: Deployment Wizard Step 3 container self-heal, SFTP upload, 5-stage docker load, and Robot ID autostart.
# @exports: WizardStep3Image

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLineEdit, QPlainTextEdit, QScrollArea, QVBoxLayout, QWidget

from backend.ssh_client import ssh_manager
from src.services.base_image_pipeline import run_base_image_pipeline_stream_op, start_sftp_image_upload
from src.services.home_conn_ops import pick_local_file_qt
from src.services.home_deploy_ops import (
    cancel_upload_op, config_autostart_op, ensure_autostart_and_start_op, get_container_status_op,
    get_upload_progress_op, list_images_op, restart_container_op,
)
from src.services.home_task_stream import QtTaskStreamEmitter
from src.services.studio_launcher import notify_studio_fleet_updated
from src.ui.common.async_task import run_in_background
from src.ui.home.home_theme import copy_text_to_clipboard, validate_robot_id
from src.ui.home.wizard_step2_precheck import WizardStep2Precheck
from src.ui.home.wizard_step3_widgets import (
    DEFAULT_REMOTE_TAR as _DEFAULT_REMOTE_TAR, LOAD_STAGES as _LOAD_STAGES, ROBOT_ID_CHIPS as _ROBOT_ID_CHIPS,
    mk_progress_box as _progress_box, mk_wiz_btn as _btn, mk_wiz_card as _card, mk_wiz_lbl as _lbl,
)


class WizardStep3Image(QWidget):
    """Step 2 pane mirroring #wizard-step-3 image load, Robot ID autostart, and embedded environment precheck."""

    prevRequested, nextRequested, statusChanged = Signal(), Signal(), Signal()

    def __init__(self, toast_mgr: Optional[Any] = None, target_ip_getter: Optional[Callable[[], str]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._toast_mgr, self._target_ip_getter, self.__closing = toast_mgr, target_ip_getter, False
        self._selected_local_path, self._active_load_task, self._pending_step3_after_precheck = "", None, False
        self._upload_poll_inflight, self._load_triggered_on_done, self._load_pct = False, False, 0.0

        self._emitter = QtTaskStreamEmitter(self)
        self._emitter.lineReceived.connect(self._on_stream_line)
        self._emitter.taskFinished.connect(self._on_load_finished)
        self._upload_timer = QTimer(self); self._upload_timer.setInterval(500); self._upload_timer.timeout.connect(self._poll_upload_progress)
        self._load_ticker = QTimer(self); self._load_ticker.setInterval(800); self._load_ticker.timeout.connect(self._tick_load_progress)

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(10)
        cols = QHBoxLayout(); cols.setSpacing(12)
        cols.addWidget(self._build_left_scroll(), 1); cols.addWidget(self._build_console_panel())
        root.addLayout(cols, 1)

        footer = QHBoxLayout()
        footer.addWidget(_btn("上一步", self, on_click=self.prevRequested.emit)); footer.addStretch(1)
        footer.addWidget(_btn("下一步：机器码与License", self, "primary", self.nextRequested.emit))
        root.addLayout(footer)

    def _build_left_scroll(self) -> QScrollArea:
        scroll = QScrollArea(self); scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }")
        host = QWidget(scroll); col = QVBoxLayout(host); col.setContentsMargins(0, 0, 4, 0); col.setSpacing(10)

        self._hint_banner = _lbl("", host); self._hint_banner.setWordWrap(True); self._hint_banner.hide()
        self._set_banner("#8FE1BE", "rgba(143, 225, 190, 28)", "#8FE1BE", ""); col.addWidget(self._hint_banner)

        ca, la, self._lbl_image_badge = _card(host, "镜像管理", "检测中...", "font-size: 11px; color: #B2C4BC;")
        pr = QHBoxLayout()
        self.btn_pick_file = _btn("选择镜像文件", ca, on_click=self.pick_image_file)
        self.lbl_picked_file = _lbl("尚未选择文件", ca)
        self.btn_start_upload = _btn("开始上传", ca, "primary", self.start_image_upload); self.btn_start_upload.setEnabled(False)
        self.btn_cancel_upload = _btn("取消上传", ca, "danger", self.cancel_image_upload); self.btn_cancel_upload.hide()
        for w, st in ((self.btn_pick_file, 0), (self.lbl_picked_file, 1), (self.btn_start_upload, 0), (self.btn_cancel_upload, 0)): pr.addWidget(w, st)
        la.addLayout(pr)

        self.upload_wrap, self.lbl_upload_status, self.lbl_upload_pct, self.upload_bar = _progress_box(ca, "准备上传...", "#FFD3B0")
        ub = QHBoxLayout()
        self.lbl_upload_detail = _lbl("0 MB / 0 MB", self.upload_wrap, "color: #7F968C; font-size: 10px;")
        self.lbl_upload_speed = _lbl("0.0 MB/s · 剩余 --", self.upload_wrap, "color: #7F968C; font-size: 10px;")
        ub.addWidget(self.lbl_upload_detail); ub.addStretch(1); ub.addWidget(self.lbl_upload_speed)
        self.upload_wrap.layout().addLayout(ub); la.addWidget(self.upload_wrap)

        lr = QHBoxLayout(); lr.addWidget(_lbl("板载路径:", ca))
        self.remote_path_input = QLineEdit(_DEFAULT_REMOTE_TAR, ca); self.remote_path_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.btn_load_image = _btn("导入并启动", ca, "primary", self.start_docker_load)
        lr.addWidget(self.remote_path_input, 1); lr.addWidget(self.btn_load_image); la.addLayout(lr)
        self.load_wrap, self.lbl_load_stage, self.lbl_load_pct, self.load_bar = _progress_box(ca, "准备解压加载镜像...", "#FFBE8C")
        la.addWidget(self.load_wrap); col.addWidget(ca)

        cb, lb, self.lbl_autostart_state = _card(host, "机器人编号与自启", "未配置", "font-size: 11px; color: #F0B85A;")
        hint_b = _lbl("设置本机编号，并配置开机自启。", cb); hint_b.setWordWrap(True); lb.addWidget(hint_b)
        ir = QHBoxLayout(); ir.addWidget(_lbl("机器人 ID:", cb, "color: #F2F3EA; font-size: 12px;"))
        self.robot_id_input = QLineEdit("A", cb); self.robot_id_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus); self.robot_id_input.setMaxLength(32); self.robot_id_input.setFixedWidth(120)
        self.btn_write_id = _btn("写入并配置自启", cb, "primary", self.write_autostart_and_id)
        ir.addWidget(self.robot_id_input); ir.addWidget(self.btn_write_id); ir.addStretch(1); lb.addLayout(ir)
        cr = QHBoxLayout(); cr.setSpacing(6); cr.addWidget(_lbl("快捷编号:", cb))
        self._id_chips = []
        for val in _ROBOT_ID_CHIPS:
            chip = _btn(val, cb, on_click=lambda _c=False, v=val: self.robot_id_input.setText(v))
            chip.setStyleSheet("padding: 3px 9px; font-size: 11px; border-radius: 3px;")
            self._id_chips.append(chip); cr.addWidget(chip)
        cr.addStretch(1); lb.addLayout(cr); col.addWidget(cb)
        self.precheck_panel = WizardStep2Precheck(self._toast_mgr, self._target_ip_getter, embedded=True, allow_auto_advance=False, parent=host)
        self.precheck_panel.precheckCompleted.connect(self._on_precheck_completed)
        self.precheck_panel.setMinimumHeight(210); col.addWidget(self.precheck_panel, 1)
        scroll.setWidget(host); return scroll

    @property
    def _closing(self) -> bool:
        return self.__closing

    @_closing.setter
    def _closing(self, value: bool) -> None:
        flag = bool(value)
        self.__closing = flag
        if hasattr(self, "precheck_panel"):
            self.precheck_panel._closing = flag

    def _build_console_panel(self) -> QFrame:
        box = QFrame(self); box.setProperty("homeCard", True); box.setFixedWidth(320)
        vl = QVBoxLayout(box); vl.setContentsMargins(10, 10, 10, 10); vl.setSpacing(8)
        top = QHBoxLayout(); top.addWidget(_lbl("实时输出", box, "font-size: 12px; font-weight: 700; color: #F2F3EA;")); top.addStretch(1)
        top.addWidget(_btn("Copy", box, on_click=lambda: (copy_text_to_clipboard(self.console.toPlainText()), self._toast("日志已复制", "success"))))
        top.addWidget(_btn("Clear", box, on_click=lambda: self.console.setPlainText("")))
        self.console = QPlainTextEdit(box); self.console.setReadOnly(True); self.console.setMaximumBlockCount(400)
        self.console.setStyleSheet("background: #0E1A19; color: #8FE1BE; border: 1px solid #3D514D; border-radius: 3px; font-family: Consolas, monospace; font-size: 11px;")
        vl.addLayout(top); vl.addWidget(self.console, 1); return box

    def _set_banner(self, border: str, bg: str, fg: str, text: str) -> None:
        self._hint_banner.setStyleSheet(f"border: 1px solid {border}; background: {bg}; color: {fg}; border-radius: 3px; padding: 8px 10px; font-size: 12px;")
        if text: self._hint_banner.setText(text); self._hint_banner.show()
    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)
    def _append_log(self, text: str) -> None:
        if not self._closing: self.console.appendPlainText(text)
    def _is_lora(self) -> bool: return bool(ssh_manager.is_connected() and not ssh_manager.is_high_speed)
    def _block_step(self, msg: str) -> None:
        self._pending_step3_after_precheck = False; self.btn_start_upload.setEnabled(False); self.btn_load_image.setEnabled(False)
        self._set_banner("#F0B85A", "rgba(240, 184, 90, 28)", "#F3DCB2", msg)
    def on_enter(self, auto_trigger: bool = True) -> None:
        if not auto_trigger: return
        if self._is_lora(): self._block_step("当前为 LingBridge 连接，禁止上传镜像；请先配置 Wi-Fi 或接入网线。"); self.precheck_panel.show_lora_only_hint(); return
        if not (tip := self._target_ip()) and not ssh_manager.is_connected():
            self._block_step("请先在「1 连接与配网」连接机器人。"); self.precheck_panel.reset_idle_hint(); return
        self._pending_step3_after_precheck = True; self.btn_load_image.setEnabled(True); self.btn_start_upload.setEnabled(bool(self._selected_local_path))
        self._set_banner("#FFD3B0", "rgba(255, 190, 140, 25)", "#F3DCB2", "正在执行环境预检，完成后自动检查镜像与容器状态...")
        self.precheck_panel.run_precheck(auto_advance=False, robot_ip=tip)
    def _on_precheck_completed(self, _passed: bool) -> None:
        if not self._closing and self._pending_step3_after_precheck:
            self._pending_step3_after_precheck = False
            if self._target_ip(): self.auto_check_step3()
    def stop_timers(self) -> None: self._upload_timer.stop(); self._load_ticker.stop()
    def cleanup(self) -> None:
        was_up = self._upload_timer.isActive(); self._closing = True; self.stop_timers(); self.precheck_panel.cleanup()
        if was_up: run_in_background(cancel_upload_op)
    def _target_ip(self) -> str:
        if self._is_lora(): return ""
        ip = str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""
        return ip if (ip and ip.upper() != "LORA") else (str(ssh_manager.host or "").strip() if ssh_manager.is_connected() and ssh_manager.is_high_speed else "")
    def auto_check_step3(self) -> None:
        if self._is_lora(): return self._block_step("当前为 LingBridge 连接，禁止上传镜像；请先配置 Wi-Fi 或接入网线。")
        if not (tip := self._target_ip()): return self._block_step("请先在「1 连接与配网」连接机器人。")
        self.btn_load_image.setEnabled(True); self.btn_start_upload.setEnabled(bool(self._selected_local_path))
        self._set_banner("#FFD3B0", "rgba(255, 190, 140, 25)", "#F3DCB2", "正在核对板载镜像与 vsis_g1 容器状态...")
        run_in_background(lambda: list_images_op(robot_ip=tip, allow_ssh=True), on_done=self._on_images_listed)
        run_in_background(lambda: get_container_status_op(robot_ip=tip, allow_ssh=True), on_done=self._on_container_checked)

    def _on_images_listed(self, res: Any) -> None:
        if not self._closing and isinstance(res, dict):
            imgs = res.get("all_images") or res.get("available_images") or res.get("images") or []
            self._lbl_image_badge.setText(f"已检测到 {len(imgs)} 个镜像" if imgs else "未检测到可用镜像")
    def _on_container_checked(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict): return
        if res.get("success") is False:
            msg = str(res.get("msg") or "无法获取容器状态"); self._set_banner("#F0B85A", "rgba(240, 184, 90, 28)", "#F3DCB2", msg)
            self._append_log(f"容器状态核对未就绪: {msg}"); return
        data = res.get("data") if isinstance(res.get("data"), dict) else res
        if rid := str(data.get("robot_id") or "").strip(): self.robot_id_input.setText(rid)
        self.lbl_autostart_state.setText("已配置" if (data.get("autostart_configured") or data.get("lower_autostart_configured")) else "未配置")
        tip = self._target_ip()
        if data.get("is_container_running") or data.get("running"):
            if data.get("lower_http_running", True): self._set_banner("#8FE1BE", "rgba(143, 225, 190, 28)", "#8FE1BE", "容器环境已就绪，可直接进入下一步。")
            else:
                self._set_banner("#FFD3B0", "rgba(255, 190, 140, 25)", "#F3DCB2", "检测到运行中容器，正在初始化主控程序...")
                self._append_log("初始化主控程序"); run_in_background(lambda: ensure_autostart_and_start_op(robot_ip=tip, allow_ssh=True), on_done=self._on_autostart_healed)
        elif data.get("container_exists") is False: self._set_banner("#F0B85A", "rgba(240, 184, 90, 28)", "#F3DCB2", "尚未创建 vsis_g1 容器，请在下方选择镜像上传并导入。")
        else:
            self._set_banner("#F0B85A", "rgba(240, 184, 90, 28)", "#F3DCB2", "容器未运行，正在尝试自动启动。")
            self._append_log("未检测到运行中容器，正在后台核对并尝试拉起容器...")
            run_in_background(lambda: ensure_autostart_and_start_op(robot_ip=tip, allow_ssh=True), on_done=self._on_autostart_healed)
    def _on_autostart_healed(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict): return
        self._append_log(f"容器自启自检结果: {res.get('msg') or ('成功' if res.get('success') else '待导入镜像')}")
        if res.get("success"): self._set_banner("#8FE1BE", "rgba(143, 225, 190, 28)", "#8FE1BE", "容器环境已就绪，请核对下方环境与镜像状态。"); self.statusChanged.emit()
    def pick_image_file(self) -> None:
        res = pick_local_file_qt(self, "选择机器人 Docker 镜像文件 (.tar / .tar.gz)", "Docker Image (*.tar.gz *.tar *.gz *.tgz);;All (*.*)")
        if res.get("success"):
            self._selected_local_path = str(res.get("file_path") or "")
            if fn := str(res.get("filename") or "").strip():
                cur = self.remote_path_input.text().strip() or _DEFAULT_REMOTE_TAR
                self.remote_path_input.setText(f"{(cur.rsplit('/', 1)[0] or '/home/ubuntu') if '/' in cur else '/home/ubuntu'}/{fn}")
            self.lbl_picked_file.setText(f"{res.get('filename') or self._selected_local_path} ({res.get('size_gb') or 0} GB)")
            self.btn_start_upload.setEnabled(bool(self._selected_local_path) and not (ssh_manager.is_connected() and not ssh_manager.is_high_speed))

    def start_image_upload(self) -> None:
        if ssh_manager.is_connected() and not ssh_manager.is_high_speed:
            self._toast("当前为 LingBridge 连接，禁止上传大镜像；请先配置 Wi-Fi 或接入有线网线！", "warning"); return
        if not self._selected_local_path: self._toast("请先选择镜像文件", "warning"); return
        self._load_triggered_on_done = False; self.btn_start_upload.setEnabled(False); self.btn_cancel_upload.show(); self.upload_wrap.show()
        self.lbl_upload_status.setText("正在准备 SFTP 上传..."); self.lbl_upload_pct.setText("0%"); self.upload_bar.setValue(0)
        remote, tip = self.remote_path_input.text().strip() or _DEFAULT_REMOTE_TAR, self._target_ip()
        run_in_background(lambda: start_sftp_image_upload(self._selected_local_path, remote, robot_ip=tip, reuse_existing=True), on_done=self._on_upload_started, on_error=lambda e: self._on_upload_started({"success": False, "msg": str(e)}))

    def _finish_upload_ui(self, msg: str, kind: str = "", pct: Optional[int] = None) -> None:
        self._upload_timer.stop(); self.btn_start_upload.setEnabled(True); self.btn_cancel_upload.hide()
        if pct is not None: self.upload_bar.setValue(pct); self.lbl_upload_pct.setText(f"{pct}%")
        self.lbl_upload_status.setText(msg)
        if kind: self._toast(msg, kind)

    def _on_upload_started(self, res: Any) -> None:
        if self._closing: return
        if not isinstance(res, dict) or not res.get("success"):
            return self._finish_upload_ui((res.get("msg") if isinstance(res, dict) else None) or "上传启动失败", "error")
        if rp := str(res.get("remote_path") or "").strip(): self.remote_path_input.setText(rp)
        if res.get("skipped"):
            self._finish_upload_ui("板载文件校验一致，跳过重传", pct=100)
            self._append_log("板载文件完整，正在自动触发镜像导入流程...")
            if not self._load_triggered_on_done: self._load_triggered_on_done = True; self.start_docker_load()
            return
        self._upload_timer.start()

    def cancel_image_upload(self) -> None:
        self._upload_timer.stop(); self.btn_cancel_upload.hide(); self.btn_start_upload.setEnabled(True)
        run_in_background(cancel_upload_op, on_done=lambda _r: self._append_log("已取消镜像上传"))
    def _poll_upload_progress(self) -> None:
        if not self._closing and not self._upload_poll_inflight:
            self._upload_poll_inflight = True
            run_in_background(get_upload_progress_op, on_done=self._on_upload_progress, on_error=lambda _e: setattr(self, "_upload_poll_inflight", False))
    def _on_upload_progress(self, p: Any) -> None:
        self._upload_poll_inflight = False
        if self._closing or not isinstance(p, dict): return
        pct = max(0, min(100, int(round(float(p.get("percent") or 0)))))
        self.upload_bar.setValue(pct); self.lbl_upload_pct.setText(f"{pct}%")
        eta = p.get("eta_seconds"); eta_str = f"{int(eta)}s" if isinstance(eta, (int, float)) and eta >= 0 else "--"
        self.lbl_upload_detail.setText(f"{round((p.get('transferred_bytes') or 0) / 1048576, 1)} MB / {round((p.get('total_bytes') or 0) / 1048576, 1)} MB")
        self.lbl_upload_speed.setText(f"{float(p.get('speed_mbps') or 0):.1f} MB/s · 剩余 {eta_str}")
        st = str(p.get("status") or "")
        if st == "uploading": self.lbl_upload_status.setText(f"正在上传 {p.get('filename') or ''}...")
        elif st == "completed":
            self._finish_upload_ui("上传完成", pct=100); self._append_log("SFTP 传输完成，正在自动触发镜像导入与容器启动流程...")
            if not self._load_triggered_on_done: self._load_triggered_on_done = True; self.start_docker_load()
        elif st in ("error", "canceled"):
            self._finish_upload_ui(str(p.get("error_msg") or ("上传已取消" if st == "canceled" else "SFTP 上传失败")), "warning" if st == "canceled" else "error")

    def _set_load_progress(self, pct: float, stage: Optional[str] = None) -> None:
        self._load_pct = pct; val = int(pct); self.load_bar.setValue(val); self.lbl_load_pct.setText(f"{val}%")
        if stage is not None: self.lbl_load_stage.setText(stage)
    def start_docker_load(self) -> None:
        if self._is_lora(): return self._toast("当前为 LingBridge 连接，禁止导入镜像，请先配置 Wi-Fi 或接入网线", "warning")
        if not (tip := self._target_ip()): return self._toast("请先在「1 连接与配网」连接机器人", "warning")
        rp = self.remote_path_input.text().strip() or _DEFAULT_REMOTE_TAR
        self.btn_load_image.setEnabled(False); self.load_wrap.show(); self._set_load_progress(5.0, "准备导入镜像并启动容器..."); self._load_ticker.start()
        self._active_load_task = run_base_image_pipeline_stream_op(self._emitter, remote_tar_path=rp, robot_ip=tip, skip_upload=True, auto_start_container=True, reuse_existing_ssh=True)
    def _tick_load_progress(self) -> None:
        if 5.0 <= self._load_pct < 92.0: self._set_load_progress(min(92.0, self._load_pct + 0.5))
    def parse_load_stage_line(self, line: str) -> None:
        for tag, pct, msg in _LOAD_STAGES:
            if tag in line: self._set_load_progress(max(self._load_pct, pct), msg); break
    def _on_stream_line(self, task_id: str, line: str, _is_err: bool) -> None:
        if not self._closing and task_id == self._active_load_task: self._append_log(line); self.parse_load_stage_line(line)
    def _on_load_finished(self, task_id: str, ok: bool, msg: str) -> None:
        if self._closing or task_id != self._active_load_task: return
        self._load_ticker.stop(); self.btn_load_image.setEnabled(True)
        if ok: self._set_load_progress(100.0, "镜像导入与容器启动完成"); self._toast("镜像导入并启动成功", "success"); self.auto_check_step3(); self.statusChanged.emit()
        else: self.lbl_load_stage.setText(f"导入失败: {msg or '请检查日志'}"); self._toast(msg or "镜像导入失败", "error")

    def write_autostart_and_id(self) -> None:
        ok_id, rid, err_msg = validate_robot_id(self.robot_id_input.text())
        if not ok_id: self._toast(err_msg or "Robot ID 格式不合法", "warning"); return
        self.robot_id_input.setText(rid); self.btn_write_id.setEnabled(False); self._append_log(f"正在写入机器人 ID [{rid}] 并配置开机自启..."); tip = self._target_ip()
        run_in_background(lambda: self._exec_write_and_restart(rid, tip), on_done=self._on_write_done, on_error=lambda e: self._on_write_done({"success": False, "msg": str(e)}))

    @staticmethod
    def _exec_write_and_restart(rid: str, tip: str = "") -> Dict[str, Any]:
        res = config_autostart_op(robot_id=rid, robot_ip=tip, allow_ssh=True)
        if not res.get("success"): return res
        rst = restart_container_op("vsis_g1", robot_ip=tip, allow_ssh=True); notify_studio_fleet_updated()
        return {"success": True, "rid": rid, "restart_ok": bool(rst.get("success")), "msg": rst.get("msg") or ""}

    def _on_write_done(self, res: Any) -> None:
        if self._closing: return
        self.btn_write_id.setEnabled(True)
        if isinstance(res, dict) and res.get("success"):
            rid = res.get("rid") or self.robot_id_input.text().strip(); self.lbl_autostart_state.setText(f"已配置 · ID={rid}")
            rst_ok = bool(res.get("restart_ok", True))
            self._append_log(f"Robot ID={rid} 已写入" + ("并重启容器完成" if rst_ok else f"，但容器重启告警: {res.get('msg') or ''}"))
            self._toast(f"Robot ID [{rid}] 自启配置成功" if rst_ok else f"Robot ID [{rid}] 已写入，容器重启需检查", "success" if rst_ok else "warning"); self.statusChanged.emit()
        else: self._toast((res.get("msg") if isinstance(res, dict) else None) or "写入失败", "error")
