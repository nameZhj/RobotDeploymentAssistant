# @file: src/ui/home/ops_docker_container_card.py
# @brief: Ops Center Tab 4 Card 4 managing Robot ID autostart, running containers, and vsis_dancer-first image start.
# @exports: sort_available_images, OpsContainerIdCard

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QLayout, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from backend.deployment_core import DEFAULT_DOCKER_IMAGE
from src.services.home_deploy_ops import (
    config_autostart_op, get_container_status_op, restart_container_op, run_start_container_stream_op, stop_container_op,
)
from src.services.home_task_stream import QtTaskStreamEmitter
from src.services.studio_launcher import notify_studio_fleet_updated
from src.ui.common.async_task import run_in_background
from src.ui.home.home_theme import validate_robot_id

_CHIPS = ("A", "B", "C", "D", "R1", "G1_02")


def _btn(text: str, parent: QWidget, variant: str = "", slot: Optional[Callable[[], Any]] = None) -> QPushButton:
    b = QPushButton(text, parent); b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if variant: b.setProperty("homeBtn", variant)
    if slot is not None: b.clicked.connect(slot)
    return b


def _clear_lay(lay: QLayout) -> None:
    while lay.count() > 0:
        if (w := lay.takeAt(0).widget()) is not None: w.hide(); w.deleteLater()


def _img_full_name(img: Dict[str, Any]) -> str:
    if img.get("repository") is not None and img.get("tag") is not None:
        return f"{img['repository']}:{img['tag']}"
    return str(img.get("name") or img.get("repository") or img.get("id") or "")


def sort_available_images(images: List[Dict[str, Any]], running_containers: List[Dict[str, Any]]) -> List[Tuple[str, str]]:
    """Exclude currently running container images and rank vsis_dancer first."""
    running = {str(c.get("image") or "").strip() for c in (running_containers or []) if isinstance(c, dict) and str(c.get("image") or "").strip()}
    avail = [img for img in (images or []) if isinstance(img, dict) and _img_full_name(img).strip() not in running]
    def _rank(img: Dict[str, Any]) -> int:
        n = _img_full_name(img).lower()
        return 0 if ("vsis_dancer" in n or ("vsis" in n and "dancer" in n)) else 1
    avail.sort(key=_rank)
    out: List[Tuple[str, str]] = []
    for img in avail:
        tag = _img_full_name(img)
        sz = img.get("size")
        out.append((tag, f"{tag} ({sz})" if sz else tag))
    return out


class OpsContainerIdCard(QFrame):
    """Bottom-right Card 4 in #tab-image mirroring Robot ID & vsis_g1 container controls."""

    logMessage = Signal(str, bool)
    refreshRequested = Signal()
    statusChanged = Signal()

    def __init__(self, toast_mgr: Optional[Any] = None, target_ip_getter: Optional[Callable[[], str]] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setProperty("homeCard", True)
        self._toast_mgr, self._closing, self.is_id_configured, self._target_ip_getter = toast_mgr, False, False, target_ip_getter
        self._active_task, self._target_seq = None, 0
        self._emitter = QtTaskStreamEmitter(self)
        self._emitter.lineReceived.connect(lambda tid, line, err: (self.logMessage.emit(line, err) if not self._closing and tid == self._active_task else None))
        self._emitter.taskFinished.connect(self._on_start_finished)

        vl = QVBoxLayout(self); vl.setContentsMargins(14, 10, 14, 10); vl.setSpacing(8)
        t = QLabel("Robot ID 与容器", self); t.setStyleSheet("font-size: 13px; font-weight: 700; color: #F2F3EA;")
        vl.addWidget(t)
        cw = QWidget(self); self._containers_lay = QVBoxLayout(cw); self._containers_lay.setContentsMargins(0, 0, 0, 0); self._containers_lay.setSpacing(4)
        vl.addWidget(cw)

        cr = QHBoxLayout(); cr.setSpacing(4); lb = QLabel("分配 Robot ID", self); lb.setStyleSheet("color: #B2C4BC; font-size: 11px; font-weight: 600;")
        cr.addWidget(lb); cr.addStretch(1)
        for v in _CHIPS:
            c = _btn(v, self, slot=lambda _c=False, x=v: self.set_robot_id(x))
            c.setStyleSheet("padding: 1px 6px; font-size: 11px; border-radius: 3px;"); cr.addWidget(c)
        vl.addLayout(cr)

        ir = QHBoxLayout(); self.robot_id_input = QLineEdit("A", self); self.robot_id_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.robot_id_input.setMaxLength(20); self.robot_id_input.setPlaceholderText("如 A、B")
        self.robot_id_input.textChanged.connect(lambda _t: self.update_write_id_button())
        self.btn_write_id = _btn("写入 ID [A]", self, "success", self.write_autostart)
        ir.addWidget(self.robot_id_input, 1); ir.addWidget(self.btn_write_id); vl.addLayout(ir)
        self.err_lbl = QLabel("", self); self.err_lbl.setStyleSheet("color: #FF968F; font-size: 11px;"); self.err_lbl.hide(); vl.addWidget(self.err_lbl)

        sr = QHBoxLayout(); self.image_combo = QComboBox(self); self.image_combo.addItem(DEFAULT_DOCKER_IMAGE, DEFAULT_DOCKER_IMAGE)
        self.btn_start_container = _btn("启动容器", self, "primary", self.start_container)
        sr.addWidget(self.image_combo, 1); sr.addWidget(self.btn_start_container); vl.addLayout(sr)
        self.set_images_and_containers([], []); self.update_write_id_button()

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None: self._toast_mgr.show_toast(msg, kind)

    def set_robot_id(self, rid: str) -> None:
        self.robot_id_input.setText(rid); self.validate_input_id(False); self.update_write_id_button()

    def validate_input_id(self, show_err: bool = False) -> Tuple[bool, str, str]:
        ok, clean, err = validate_robot_id(self.robot_id_input.text())
        if not ok and show_err: self.err_lbl.setText(err); self.err_lbl.show()
        elif ok: self.err_lbl.clear(); self.err_lbl.hide()
        return ok, clean, err

    def update_write_id_button(self) -> None:
        clean = self.robot_id_input.text().strip().upper()
        suffix = f" [{clean}]" if clean else ""
        self.btn_write_id.setText(("更新 ID" if self.is_id_configured else "写入 ID") + suffix)

    def set_images_and_containers(self, images: List[Dict[str, Any]], running_containers: List[Dict[str, Any]]) -> None:
        _clear_lay(self._containers_lay)
        if not running_containers:
            lb = QLabel("暂无运行中容器", self); lb.setStyleSheet("color: #B2C4BC; font-size: 11px;")
            self._containers_lay.addWidget(lb)
        else:
            for c in running_containers:
                name = str(c.get("name") or ""); is_up = bool(c["is_running"]) if "is_running" in c else str(c.get("status") or "").lower().startswith("up")
                row = QFrame(self); row.setStyleSheet("background: rgba(0,0,0,70); border: 1px solid rgba(255,255,255,18); border-radius: 3px;")
                rl = QHBoxLayout(row); rl.setContentsMargins(8, 4, 8, 4); rl.setSpacing(6)
                rl.addWidget(QLabel(f"{name} [{c.get('image') or ''}]", row), 1)
                st = QLabel("运行中" if is_up else str(c.get("status") or "已停止"), row)
                st.setStyleSheet("color: #8FE1BE; font-size: 11px;" if is_up else "color: #B2C4BC; font-size: 11px;")
                rl.addWidget(st)
                if is_up: rl.addWidget(_btn("关闭容器", row, "danger", lambda _c=False, n=name: self.stop_container(n)))
                self._containers_lay.addWidget(row)
        self.image_combo.clear()
        pairs = sort_available_images(images, running_containers)
        if not pairs: self.image_combo.addItem("(所有可用镜像均已在容器中运行)", "")
        else:
            for val, label in pairs: self.image_combo.addItem(label, val)

    def reset_for_target_change(self) -> None:
        self._target_seq += 1; self._active_task = None; self.is_id_configured = False
        self.btn_start_container.setText("启动容器"); self.set_images_and_containers([], []); self.update_write_id_button()

    def apply_container_status(self, res: Any) -> None:
        if self._closing or not isinstance(res, dict) or not res.get("success"): return
        d = res.get("data") or {}
        is_up = bool(d.get("running") or d.get("is_container_running"))
        self.btn_start_container.setText("重启 / 更新容器" if is_up else "启动容器")
        if d.get("robot_id"): self.robot_id_input.setText(str(d["robot_id"]))
        self.is_id_configured = bool(d.get("autostart_configured") or d.get("lower_autostart_configured"))
        self.update_write_id_button()

    def _target_ip(self) -> str: return str(self._target_ip_getter() or "").strip() if self._target_ip_getter else ""

    def write_autostart(self) -> None:
        ok, rid, err = self.validate_input_id(True)
        if not ok: self._toast(err, "error"); self.robot_id_input.setFocus(); return
        self.robot_id_input.setText(rid); self.btn_write_id.setEnabled(False); self.btn_write_id.setText(f"正在写入 ID [{rid}] ...")
        self.logMessage.emit(f"正在配置开机自启并写入 Robot ID [{rid}] ...", False); tip = self._target_ip()
        run_in_background(lambda: self._exec_write_and_check(rid, tip), on_done=lambda r: self._on_write_done(rid, r), on_error=lambda e: self._on_write_done(rid, {"success": False, "msg": str(e)}))

    @staticmethod
    def _exec_write_and_check(rid: str, tip: str = "") -> Dict[str, Any]:
        res = config_autostart_op(robot_id=rid, robot_ip=tip)
        if not res.get("success"): return res
        st = get_container_status_op(robot_ip=tip); d = st.get("data") or {}
        has_c = bool(st.get("success") and (d.get("running") or d.get("container_exists") or d.get("is_container_running") or any((c or {}).get("name") == "vsis_g1" for c in (d.get("containers") or []))))
        rst = restart_container_op("vsis_g1", robot_ip=tip) if has_c else None
        notify_studio_fleet_updated()
        return {"success": True, "has_container": has_c, "restart_ok": bool(rst and rst.get("success")), "restart_msg": (rst or {}).get("msg") or ""}

    def _on_write_done(self, rid: str, res: Any) -> None:
        if self._closing: return
        self.btn_write_id.setEnabled(True)
        if not isinstance(res, dict) or not res.get("success"):
            self.update_write_id_button(); self._toast(str((res or {}).get("msg") or "写入失败"), "error"); return
        self.is_id_configured = True; self.update_write_id_button()
        if res.get("has_container"):
            ok_r = bool(res.get("restart_ok"))
            self._toast(f"Robot ID [{rid}] 已写入，容器已重启就绪！" if ok_r else f"重启容器失败: {res.get('restart_msg')}", "success" if ok_r else "error")
        else:
            self._toast(f"Robot ID [{rid}] 写入成功！请启动容器", "success")
        self.statusChanged.emit()

    def start_container(self) -> None:
        ok, rid, err = self.validate_input_id(True)
        if not ok: self._toast(err, "error"); self.robot_id_input.setFocus(); return
        img = str(self.image_combo.currentData() or DEFAULT_DOCKER_IMAGE)
        self.robot_id_input.setText(rid); self.btn_start_container.setEnabled(False); self.btn_start_container.setText("正在启动容器..."); tip = self._target_ip()
        run_in_background(lambda: self._exec_start(rid, img, tip), on_done=self._on_start_dispatched, on_error=lambda e: self._on_start_dispatched({"success": False, "msg": str(e)}))

    def _exec_start(self, rid: str, img: str, tip: str = "") -> Dict[str, Any]:
        auto = config_autostart_op(robot_id=rid, robot_ip=tip)
        if not auto.get("success"): return auto
        tid = run_start_container_stream_op(self._emitter, img, robot_ip=tip)
        return {"success": True, "task_id": tid}

    def _on_start_dispatched(self, res: Any) -> None:
        if self._closing: return
        if isinstance(res, dict) and res.get("success") and res.get("task_id"):
            self.is_id_configured = True; self._active_task = str(res["task_id"]); return
        self.btn_start_container.setEnabled(True); self.btn_start_container.setText("启动容器")
        self._toast(str((res or {}).get("msg") or "启动失败"), "error")

    def _on_start_finished(self, tid: str, ok: bool, _summary: str) -> None:
        if self._closing or tid != self._active_task: return
        self._active_task = None; self.btn_start_container.setEnabled(True); self.btn_start_container.setText("重启 / 更新容器" if ok else "启动容器")
        self._toast("容器 vsis_g1 已启动就绪！" if ok else "容器启动失败，请查看执行日志", "success" if ok else "error")
        if ok: self.refreshRequested.emit(); self.statusChanged.emit()

    def stop_container(self, name: str) -> None:
        if not name: return
        ans = QMessageBox.question(self, "关闭容器确认", f"确定要关闭/停止正在运行的容器 [{name}] 吗？\n停止后该容器内的运控程序将退出，且该镜像将重新在待启动镜像列表中可选。")
        if ans != QMessageBox.StandardButton.Yes: return
        tip = self._target_ip()
        run_in_background(lambda: stop_container_op(name, robot_ip=tip), on_done=lambda r: (self.logMessage.emit(str(r.get("msg") or ""), not r.get("success")), self._toast(str(r.get("msg") or ""), "success" if r.get("success") else "error"), self.refreshRequested.emit() if r.get("success") else None))

    def cleanup(self) -> None: self._closing = True
