# @file: src/ui/home/ops_target_bar.py
# @brief: Isolated single-robot target selector & probe bar (Wired > Serial > Wireless) decoupled from Home/Studio.
# @exports: OpsTargetBar

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QWidget

from src.network.network_constants import WIRED_DEFAULT_ROBOT_IP, get_default_http_port
from src.protocol.http_keepalive_pool import get_http_keepalive_pool
from src.services.home_conn_ops import get_fleet_snapshot_op
from src.services.ops_target_session import (
    OPS_MODE_AUTO,
    OPS_MODE_CUSTOM,
    OPS_MODE_FLEET,
    format_target_badge,
    resolve_ops_target_op,
)
from src.ui.common.async_task import run_in_background


class OpsTargetBar(QWidget):
    """Single-robot selector isolating Ops/Wizard operations from Home/Studio multi-select."""

    targetChanged = Signal(str, str, int)

    def __init__(
        self,
        toast_mgr: Optional[Any] = None,
        allow_ssh: bool = False,
        label_text: str = "运维目标(单控):",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._toast_mgr, self._closing, self._probe_seq = toast_mgr, False, 0
        self._allow_ssh = bool(allow_ssh)
        self._def_port = get_default_http_port()
        self._resolved: Dict[str, Any] = {"online": False, "transport": "none", "host": "", "port": 0, "robot_id": ""}
        self._conflict_ip: str = ""

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        lbl = QLabel(label_text, self)
        lbl.setToolTip("每次仅面向单台机器人操作，与主页/舞台编导多选状态完全隔离")
        lbl.setStyleSheet("color: #94a3b8; font-size: 12px; font-weight: 600; border: none; background: transparent;")
        lay.addWidget(lbl)

        self.target_combo = QComboBox(self)
        self.target_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.target_combo.setMinimumWidth(230)
        self.target_combo.currentIndexChanged.connect(self._on_combo_changed)
        lay.addWidget(self.target_combo)

        self.custom_ip_input = QLineEdit(self)
        self.custom_ip_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.custom_ip_input.setPlaceholderText("输入单机 IP (如 192.168.123.164)")
        self.custom_ip_input.setFixedWidth(170)
        self.custom_ip_input.hide()
        self.custom_ip_input.returnPressed.connect(self._on_custom_commit)
        lay.addWidget(self.custom_ip_input)

        self.btn_probe = QPushButton("检测", self)
        self.btn_probe.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_probe.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_probe.clicked.connect(self._on_probe_clicked)
        lay.addWidget(self.btn_probe)

        self.status_badge = QLabel("未检测", self)
        self._set_badge("idle", "未检测")
        lay.addWidget(self.status_badge)

        self.btn_switch_wired = QPushButton("", self)
        self.btn_switch_wired.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_switch_wired.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_switch_wired.setStyleSheet(
            "QPushButton { background: rgba(245,158,11,38); color: #fbbf24; border: 1px solid rgba(245,158,11,120); "
            "border-radius: 6px; padding: 3px 8px; font-size: 11px; font-weight: 700; }"
        )
        self.btn_switch_wired.hide()
        self.btn_switch_wired.clicked.connect(self._on_switch_wired_clicked)
        lay.addWidget(self.btn_switch_wired)

        self.reload_options()

    def _set_badge(self, state: str, text: str) -> None:
        styles = {
            "online": ("rgba(16,185,129,38)", "#34d399", "rgba(16,185,129,115)"),
            "lora": ("rgba(245,158,11,38)", "#fbbf24", "rgba(245,158,11,125)"),
            "offline": ("rgba(239,68,68,38)", "#f87171", "rgba(239,68,68,115)"),
            "checking": ("rgba(245,158,11,34)", "#fbbf24", "rgba(245,158,11,115)"),
            "idle": ("rgba(148,163,184,30)", "#94a3b8", "rgba(148,163,184,70)"),
        }
        bg, fg, bd = styles.get(state, styles["idle"])
        self.status_badge.setText(text)
        self.status_badge.setStyleSheet(
            f"background: {bg}; color: {fg}; border: 1px solid {bd}; "
            "border-radius: 6px; padding: 3px 9px; font-size: 11px; font-weight: 600;"
        )

    def _selection_meta(self) -> Dict[str, Any]:
        data = self.target_combo.currentData()
        if not isinstance(data, dict):
            return {"mode": OPS_MODE_AUTO, "id": "AUTO", "ip": "", "port": self._def_port, "custom": False}
        if data.get("custom"):
            return {"mode": OPS_MODE_CUSTOM, "id": "CUSTOM", "ip": self.custom_ip_input.text().strip(), "port": int(data.get("port") or self._def_port), "custom": True}
        return {
            "mode": str(data.get("mode") or OPS_MODE_AUTO),
            "id": str(data.get("id") or "AUTO"),
            "ip": str(data.get("ip") or "").strip(),
            "port": int(data.get("port") or self._def_port),
            "custom": False,
        }

    def current_context(self) -> Dict[str, Any]:
        """Return full isolated target & resolved transport snapshot (serial returns active_ip='')."""
        sel = self._selection_meta()
        mode = sel["mode"]
        cfg_ip = sel["ip"]
        expected_rid = sel["id"] if mode == OPS_MODE_FLEET else ""
        res = self._resolved if isinstance(self._resolved, dict) else {}
        tr = str(res.get("transport") or "none")
        if tr == "lora_serial":
            active_ip = ""
        elif res.get("online") and res.get("host"):
            active_ip = str(res["host"]).strip()
        else:
            active_ip = cfg_ip
        return {
            "mode": mode,
            "expected_robot_id": expected_rid,
            "configured_ip": cfg_ip,
            "active_ip": active_ip,
            "port": int(res.get("port") or sel["port"] or self._def_port),
            "transport": tr,
            "online": bool(res.get("online")),
            "ssh_connected": bool(res.get("ssh_connected")),
            "robot_id": str(res.get("robot_id") or expected_rid).strip().upper(),
            "lora_port": str(res.get("lora_port") or ""),
            "wired_conflict_id": str(res.get("wired_conflict_id") or ""),
            "wired_conflict_ip": str(res.get("wired_conflict_ip") or ""),
            "message": str(res.get("message") or ""),
        }

    def current_target(self) -> Tuple[str, str, int]:
        """Return (effective_id, active_ip, port) for the single Ops/Wizard target."""
        ctx = self.current_context()
        return str(ctx["robot_id"] or ctx["expected_robot_id"] or ("CUSTOM" if ctx["mode"] == OPS_MODE_CUSTOM else "AUTO")), ctx["active_ip"], int(ctx["port"])

    def current_ip(self) -> str:
        return self.current_context()["active_ip"]

    def current_transport(self) -> str:
        return self.current_context()["transport"]

    def _reset_resolved(self) -> None:
        self._resolved = {"online": False, "transport": "none", "host": "", "port": self._def_port, "robot_id": ""}
        self._conflict_ip = ""
        self.btn_switch_wired.hide()

    def reload_options(self, preferred_id: str = "", preferred_ip: str = "") -> None:
        """Refresh single-robot dropdown from fleet snapshot without reading Home/Studio selection."""
        snap = get_fleet_snapshot_op()
        self._def_port = int(snap.get("default_port") or get_default_http_port())
        robots = [r for r in (snap.get("robots") or []) if isinstance(r, dict) and r.get("id")]
        cur_sel = self._selection_meta()

        want_id = (preferred_id or "").strip().upper()
        want_ip = (preferred_ip or "").strip()
        if not want_id and not want_ip:
            want_id, want_ip = cur_sel["id"], cur_sel["ip"]
        if want_id == "WIRED":
            want_id, want_ip = "AUTO", ""

        self.target_combo.blockSignals(True)
        self.target_combo.clear()
        self.target_combo.addItem(
            "自动单机 (有线 > 串口 > 无线)",
            {"mode": OPS_MODE_AUTO, "id": "AUTO", "ip": "", "port": self._def_port, "custom": False},
        )
        for r in robots:
            rid = str(r["id"]).strip().upper()
            rip = str(r.get("ip") or "").strip()
            rport = int(r.get("port") or self._def_port)
            self.target_combo.addItem(
                f"Robot {rid} ({rip or '未配IP'})",
                {"mode": OPS_MODE_FLEET, "id": rid, "ip": rip, "port": rport, "custom": False},
            )
        self.target_combo.addItem("自定义单机 IP...", {"mode": OPS_MODE_CUSTOM, "id": "CUSTOM", "ip": "", "port": self._def_port, "custom": True})

        pick = 0
        if want_id == "CUSTOM" or (want_ip and not any(str(r.get("ip") or "").strip() == want_ip for r in robots)):
            pick = self.target_combo.count() - 1
            if want_ip:
                self.custom_ip_input.setText(want_ip)
        elif want_id and want_id not in ("AUTO", ""):
            for i in range(self.target_combo.count()):
                d = self.target_combo.itemData(i)
                if isinstance(d, dict) and d.get("mode") == OPS_MODE_FLEET and d.get("id") == want_id:
                    pick = i
                    break
        elif want_ip:
            for i in range(self.target_combo.count()):
                d = self.target_combo.itemData(i)
                if isinstance(d, dict) and d.get("mode") == OPS_MODE_FLEET and d.get("ip") == want_ip:
                    pick = i
                    break

        self.target_combo.setCurrentIndex(pick)
        self.target_combo.blockSignals(False)
        cur_data = self.target_combo.currentData()
        self.custom_ip_input.setVisible(isinstance(cur_data, dict) and bool(cur_data.get("custom")))

    def select_target(self, robot_id: str, ip: str = "", port: int = 8090) -> None:
        self._reset_resolved()
        self.reload_options(preferred_id=robot_id, preferred_ip=ip)
        self._emit_and_probe()

    def _on_combo_changed(self, _idx: int) -> None:
        self._reset_resolved()
        sel = self._selection_meta()
        self.custom_ip_input.setVisible(bool(sel["custom"]))
        if sel["custom"] and not self.custom_ip_input.text().strip():
            self.custom_ip_input.setFocus()
            self._set_badge("idle", "请输入 IP")
            self.targetChanged.emit("CUSTOM", "", self._def_port)
            return
        self._emit_and_probe()

    def _on_custom_commit(self) -> None:
        self._reset_resolved()
        self._emit_and_probe()

    def _on_switch_wired_clicked(self) -> None:
        ip = self._conflict_ip or WIRED_DEFAULT_ROBOT_IP
        self.select_target("AUTO" if ip == WIRED_DEFAULT_ROBOT_IP else "CUSTOM", "" if ip == WIRED_DEFAULT_ROBOT_IP else ip)

    def _on_probe_clicked(self) -> None:
        get_http_keepalive_pool().close_all()
        self.probe_current(emit_on_resolve=True)

    def _emit_and_probe(self) -> None:
        get_http_keepalive_pool().close_all()
        rid, ip, port = self.current_target()
        self.targetChanged.emit(rid, ip, port)
        self.probe_current(emit_on_resolve=True)

    def probe_current(self, emit_on_resolve: bool = False) -> None:
        sel = self._selection_meta()
        if sel["mode"] == OPS_MODE_CUSTOM and not sel["ip"]:
            self._probe_seq += 1
            self._set_badge("idle", "请输入 IP")
            return
        self._probe_seq += 1
        seq = self._probe_seq
        self._set_badge("checking", "检测通道中...")
        expected_rid = sel["id"] if sel["mode"] == OPS_MODE_FLEET else ""
        prev_ep = (self.current_transport(), self.current_ip())
        run_in_background(
            lambda: resolve_ops_target_op(
                mode=sel["mode"], expected_robot_id=expected_rid,
                target_ip=sel["ip"], target_port=sel["port"], allow_ssh=self._allow_ssh,
            ),
            on_done=lambda res, s=seq, pe=prev_ep, em=emit_on_resolve: self._on_probe_done(s, res, pe, em),
            on_error=lambda _e, s=seq: self._on_probe_done(s, {"online": False, "transport": "none", "host": "", "port": 0}, ("none", ""), False),
        )

    def _on_probe_done(self, seq: int, res: Any, prev_ep: Tuple[str, str], emit_on_resolve: bool) -> None:
        if self._closing or seq != self._probe_seq or not isinstance(res, dict):
            return
        self._resolved = dict(res)
        state, text = format_target_badge(res)
        self._set_badge(state, text)
        if msg := str(res.get("message") or "").strip():
            self.status_badge.setToolTip(msg)
        cid, cip = str(res.get("wired_conflict_id") or "").strip(), str(res.get("wired_conflict_ip") or "").strip()
        if cid and cip:
            self._conflict_ip = cip
            self.btn_switch_wired.setText(f"切至有线 {cid}")
            self.btn_switch_wired.setToolTip(f"有线网口检测到实机 Robot {cid} ({cip})，点击切换操作此机")
            self.btn_switch_wired.show()
        else:
            self._conflict_ip = ""
            self.btn_switch_wired.hide()

        new_ep = (self.current_transport(), self.current_ip())
        if emit_on_resolve and new_ep != prev_ep:
            rid, ip, port = self.current_target()
            self.targetChanged.emit(rid, ip, port)

    def cleanup(self) -> None:
        self._closing = True
        self._probe_seq += 1
