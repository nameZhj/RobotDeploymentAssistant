# @file: src/ui/home/ops_target_bar.py
# @brief: Isolated single-robot target selector and probe bar for OpsCenterModal (decoupled from Home/Studio multi-select).
# @exports: OpsTargetBar

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QWidget

from src.network.network_constants import WIRED_DEFAULT_ROBOT_IP, get_default_http_port
from src.protocol.http_keepalive_pool import get_http_keepalive_pool
from src.services.home_conn_ops import get_fleet_snapshot_op, get_single_robot_status_op
from src.ui.common.async_task import run_in_background


class OpsTargetBar(QWidget):
    """Single-robot selector isolating OpsCenterModal operations from Home/Studio multi-select."""

    targetChanged = Signal(str, str, int)

    def __init__(self, toast_mgr: Optional[Any] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._toast_mgr, self._closing, self._probe_seq = toast_mgr, False, 0
        self._def_port = get_default_http_port()

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        lbl = QLabel("运维目标(单控):", self)
        lbl.setToolTip("运维中心每次仅面向单台机器人操作，与主页/舞台编导多选状态完全隔离")
        lbl.setStyleSheet("color: #94a3b8; font-size: 12px; font-weight: 600; border: none; background: transparent;")
        lay.addWidget(lbl)

        self.target_combo = QComboBox(self)
        self.target_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.target_combo.setMinimumWidth(220)
        self.target_combo.currentIndexChanged.connect(self._on_combo_changed)
        lay.addWidget(self.target_combo)

        self.custom_ip_input = QLineEdit(self)
        self.custom_ip_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.custom_ip_input.setPlaceholderText("输入单机 IP (如 192.168.123.164)")
        self.custom_ip_input.setFixedWidth(165)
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

        self.reload_options()

    def _set_badge(self, state: str, text: str) -> None:
        styles = {
            "online": ("rgba(16,185,129,38)", "#34d399", "rgba(16,185,129,115)"),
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

    def current_target(self) -> Tuple[str, str, int]:
        """Return (robot_id, ip, port) for the single selected Ops robot."""
        data = self.target_combo.currentData()
        if not isinstance(data, dict):
            return "WIRED", WIRED_DEFAULT_ROBOT_IP, self._def_port
        if data.get("custom"):
            return "CUSTOM", self.custom_ip_input.text().strip(), int(data.get("port") or self._def_port)
        return str(data.get("id") or "WIRED"), str(data.get("ip") or "").strip(), int(data.get("port") or self._def_port)

    def current_ip(self) -> str:
        return self.current_target()[1]

    def reload_options(
        self,
        preferred_id: str = "",
        preferred_ip: str = "",
        auto_from_home_selected: Optional[List[str]] = None,
    ) -> None:
        """Refresh single-robot dropdown from fleet snapshot without modifying Home/Studio selection."""
        snap = get_fleet_snapshot_op()
        self._def_port = int(snap.get("default_port") or get_default_http_port())
        robots = [r for r in (snap.get("robots") or []) if isinstance(r, dict) and r.get("id")]
        cur_id, cur_ip, _ = self.current_target()

        want_id = (preferred_id or "").strip().upper()
        want_ip = (preferred_ip or "").strip()
        if not want_id and not want_ip and auto_from_home_selected is not None:
            clean_sel = [str(x or "").strip().upper() for x in auto_from_home_selected if str(x or "").strip() and str(x).strip().upper() != "ALL"]
            if len(clean_sel) == 1:
                want_id = clean_sel[0]
            else:
                want_id, want_ip = "WIRED", WIRED_DEFAULT_ROBOT_IP
        elif not want_id and not want_ip:
            want_id, want_ip = cur_id, cur_ip

        self.target_combo.blockSignals(True)
        self.target_combo.clear()
        self.target_combo.addItem(
            f"有线直连 ({WIRED_DEFAULT_ROBOT_IP})",
            {"id": "WIRED", "ip": WIRED_DEFAULT_ROBOT_IP, "port": self._def_port, "custom": False},
        )
        for r in robots:
            rid = str(r["id"]).strip().upper()
            rip = str(r.get("ip") or "").strip()
            rport = int(r.get("port") or self._def_port)
            self.target_combo.addItem(
                f"Robot {rid} ({rip or '未配IP'})",
                {"id": rid, "ip": rip, "port": rport, "custom": False},
            )
        self.target_combo.addItem("LoRa 串口 (备用通道)", {"id": "LORA", "ip": "LORA", "port": 0, "custom": False})
        self.target_combo.addItem("自定义单机 IP...", {"id": "CUSTOM", "ip": "", "port": self._def_port, "custom": True})

        pick = 0
        if want_id == "LORA":
            pick = self.target_combo.count() - 2
        elif want_id == "CUSTOM" or (want_ip and want_ip != WIRED_DEFAULT_ROBOT_IP and not any(str(r.get("ip") or "").strip() == want_ip for r in robots)):
            pick = self.target_combo.count() - 1
            if want_ip:
                self.custom_ip_input.setText(want_ip)
        elif want_id and want_id != "WIRED":
            for i in range(self.target_combo.count()):
                d = self.target_combo.itemData(i)
                if isinstance(d, dict) and d.get("id") == want_id:
                    pick = i
                    break
        elif want_ip and want_ip != WIRED_DEFAULT_ROBOT_IP:
            for i in range(self.target_combo.count()):
                d = self.target_combo.itemData(i)
                if isinstance(d, dict) and d.get("ip") == want_ip:
                    pick = i
                    break
        self.target_combo.setCurrentIndex(pick)
        self.target_combo.blockSignals(False)
        cur_data = self.target_combo.currentData()
        self.custom_ip_input.setVisible(isinstance(cur_data, dict) and bool(cur_data.get("custom")))

    def select_target(self, robot_id: str, ip: str = "", port: int = 8090) -> None:
        self.reload_options(preferred_id=robot_id, preferred_ip=ip)
        self._emit_and_probe()

    def _on_combo_changed(self, _idx: int) -> None:
        data = self.target_combo.currentData()
        is_custom = isinstance(data, dict) and bool(data.get("custom"))
        self.custom_ip_input.setVisible(is_custom)
        if is_custom and not self.custom_ip_input.text().strip():
            self.custom_ip_input.setFocus()
            self._set_badge("idle", "请输入 IP")
            return
        self._emit_and_probe()

    def _on_custom_commit(self) -> None:
        self._emit_and_probe()

    def _on_probe_clicked(self) -> None:
        get_http_keepalive_pool().close_all()
        rid, ip, _ = self.current_target()
        if rid == "CUSTOM" and not ip:
            self.probe_current()
            return
        self._emit_and_probe()

    def _emit_and_probe(self) -> None:
        get_http_keepalive_pool().close_all()
        rid, ip, port = self.current_target()
        self.probe_current()
        self.targetChanged.emit(rid, ip, port)

    def probe_current(self) -> None:
        rid, ip, port = self.current_target()
        if rid == "LORA" or ip.upper() == "LORA":
            self._probe_seq += 1
            self._set_badge("idle", "LoRa 串口模式")
            return
        if not ip:
            self._set_badge("offline", f"{rid}: 无 IP")
            return
        self._probe_seq += 1
        seq = self._probe_seq
        self._set_badge("checking", "检测中...")
        run_in_background(
            lambda: get_single_robot_status_op(ip, port),
            on_done=lambda res, s=seq: self._on_probe_done(s, res),
            on_error=lambda _e, s=seq: self._on_probe_done(s, {"connected": False}),
        )

    def _on_probe_done(self, seq: int, res: Any) -> None:
        if self._closing or seq != self._probe_seq or not isinstance(res, dict):
            return
        if res.get("connected"):
            ms = int(round(float(res.get("latency_ms") or 0.0)))
            self._set_badge("online", f"单控在线 · {ms}ms")
        else:
            self._set_badge("offline", "单控未连接")

    def cleanup(self) -> None:
        self._closing = True
        self._probe_seq += 1
