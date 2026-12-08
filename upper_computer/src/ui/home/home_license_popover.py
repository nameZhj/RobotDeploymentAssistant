# @file: src/ui/home/home_license_popover.py
# @brief: Settings dropdown popup rendering 4-state License authorization card and Ops Center entry.
# @exports: SettingsLicensePopover

from __future__ import annotations

import html
import time
from typing import Any, Dict, Optional

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class SettingsLicensePopover(QFrame):
    """330px glassmorphic dropdown popover mirroring #settings-menu-content."""

    importLicenseRequested = Signal()
    openOpsTabRequested = Signal(str)

    _POPOVER_QSS = """
    QFrame#SettingsLicensePopover {
        background-color: rgba(17, 24, 39, 245);
        border: 1px solid rgba(0, 210, 255, 64);
        border-radius: 12px;
    }
    QFrame#SettingsLicenseCard {
        background-color: rgba(15, 23, 42, 191);
        border: 1px solid rgba(255, 255, 255, 20);
        border-radius: 8px;
    }
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("SettingsLicensePopover")
        self.setFixedWidth(330)
        self.setStyleSheet(self._POPOVER_QSS)
        self._last_hidden_ts = 0.0

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        lic_card = QFrame(self)
        lic_card.setObjectName("SettingsLicenseCard")
        lic_lay = QVBoxLayout(lic_card)
        lic_lay.setContentsMargins(12, 10, 12, 10)
        lic_lay.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        title = QLabel("License 授权状态", lic_card)
        title.setStyleSheet("color: #f9fafb; font-size: 13px; font-weight: 600; background: transparent; border: none;")
        hdr.addWidget(title)
        hdr.addStretch(1)

        btn_import = QPushButton("导入 License", lic_card)
        btn_import.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_import.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_import.setStyleSheet(
            "QPushButton { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0070f3, stop:1 #00d2ff); "
            "border: none; border-radius: 6px; color: #ffffff; padding: 2px 8px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0060df, stop:1 #00e0ff); }"
        )
        btn_import.clicked.connect(self._on_import_clicked)
        hdr.addWidget(btn_import)
        lic_lay.addLayout(hdr)

        self._status_box = QFrame(lic_card)
        box_lay = QVBoxLayout(self._status_box)
        box_lay.setContentsMargins(0, 0, 0, 0)
        self._status_lbl = QLabel("暂未检测到授权信息", self._status_box)
        self._status_lbl.setTextFormat(Qt.TextFormat.RichText)
        self._status_lbl.setWordWrap(True)
        box_lay.addWidget(self._status_lbl)
        lic_lay.addWidget(self._status_box)
        root.addWidget(lic_card)

        grp_hdr = QLabel("核心功能与运维", self)
        grp_hdr.setStyleSheet(
            "color: #6b7280; font-size: 11px; font-weight: 700; letter-spacing: 0.6px; "
            "padding-left: 4px; background: transparent; border: none;"
        )
        root.addWidget(grp_hdr)

        self._btn_ops = QPushButton(self)
        self._btn_ops.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_ops.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ops.setMinimumHeight(40)
        self._btn_ops.setStyleSheet(
            "QPushButton { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(0, 210, 255, 89), stop:1 rgba(139, 92, 246, 89)); "
            "border: 1px solid rgba(0, 210, 255, 128); border-radius: 6px; }"
            "QPushButton:hover { border-color: #00f0ff; "
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(0, 210, 255, 120), stop:1 rgba(139, 92, 246, 120)); }"
        )
        ops_lay = QHBoxLayout(self._btn_ops)
        ops_lay.setContentsMargins(14, 8, 14, 8)
        lbl_ops_left = QLabel("运维与调试中心", self._btn_ops)
        lbl_ops_left.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lbl_ops_left.setStyleSheet("color: #f9fafb; font-size: 14px; font-weight: 700; background: transparent; border: none;")
        lbl_ops_right = QLabel("进入", self._btn_ops)
        lbl_ops_right.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lbl_ops_right.setStyleSheet("color: rgba(249, 250, 251, 217); font-size: 12px; font-weight: 600; background: transparent; border: none;")
        ops_lay.addWidget(lbl_ops_left)
        ops_lay.addStretch(1)
        ops_lay.addWidget(lbl_ops_right)
        self._btn_ops.clicked.connect(self._on_ops_clicked)
        root.addWidget(self._btn_ops)

        self.update_license_display(None)

    def _on_import_clicked(self) -> None:
        self.hide()
        self.importLicenseRequested.emit()

    def _on_ops_clicked(self) -> None:
        self.hide()
        self.openOpsTabRequested.emit("tab-robots")

    def _set_card_style(self, bg: str, border: str, margins: tuple[int, int, int, int]) -> None:
        self._status_box.setStyleSheet(f"QFrame {{ background-color: {bg}; border: 1px solid {border}; border-radius: 6px; }}")
        self._status_box.layout().setContentsMargins(*margins)
        self._status_lbl.setStyleSheet("background: transparent; border: none;")

    def update_license_display(self, res: Optional[Dict[str, Any]]) -> None:
        """Render the 4 License authorization states identically to app.js updateLicenseDisplay."""
        if res is None:
            self._set_card_style("transparent", "transparent", (0, 2, 0, 2))
            self._status_lbl.setText("<div style='color:#6b7280;font-size:12px;'>暂未检测到授权信息</div>")
        elif not res.get("connected"):
            self._set_card_style("transparent", "transparent", (0, 4, 0, 4))
            self._status_lbl.setText("<div style='color:#6b7280;font-size:12px;'>暂未连接机器人</div>")
        elif res.get("has_license"):
            p = res.get("license_data") if isinstance(res.get("license_data"), dict) else {}
            exp = html.escape(str(p.get("expire_date") or "永久授权"))
            raw_dances = p.get("dance_count")
            if raw_dances is None:
                raw_dances = len(p.get("dances") or []) if isinstance(p.get("dances"), list) else 0
            dances = html.escape(str(raw_dances))
            customer = html.escape(str(p.get("customer") or "商业客户"))
            model = html.escape(str(p.get("model") or "G1"))
            if res.get("license_valid"):
                self._set_card_style("rgba(16, 185, 129, 31)", "rgba(16, 185, 129, 89)", (10, 8, 10, 8))
                self._status_lbl.setText(
                    f"<div style='color:#34d399;font-weight:700;font-size:13px;margin-bottom:4px;'>"
                    f"授权已生效 &nbsp;<span style='font-size:11px;color:#00f0ff;'>[{model}]</span></div>"
                    f"<div style='color:#a7f3d0;font-size:12px;line-height:1.45;'>"
                    f"<b>授权客户:</b> {customer}<br>"
                    f"<b>有效期限:</b> <span style='color:#6ee7b7;font-weight:600;'>{exp}</span><br>"
                    f"<b>包含舞蹈:</b> <span style='color:#6ee7b7;font-weight:600;'>{dances}</span> 首动作</div>"
                )
            else:
                reason = html.escape(str(res.get("msg"))) if res.get("msg") else "日志检测到 <code>[SKIP] not licensed</code>"
                self._set_card_style("rgba(239, 68, 68, 31)", "rgba(239, 68, 68, 89)", (10, 8, 10, 8))
                self._status_lbl.setText(
                    f"<div style='color:#f87171;font-weight:700;font-size:13px;margin-bottom:4px;'>授权校验未通过</div>"
                    f"<div style='color:#fca5a5;font-size:12px;line-height:1.4;'>{reason}"
                    f"<div style='color:#f87171;margin-top:3px;'>请核对机器码或重新导入授权文件</div></div>"
                )
        else:
            self._set_card_style("rgba(245, 158, 11, 31)", "rgba(245, 158, 11, 89)", (10, 8, 10, 8))
            self._status_lbl.setText(
                "<div style='color:#fbbf24;font-weight:700;font-size:13px;margin-bottom:2px;'>未检测到 License 文件</div>"
                "<div style='color:#fde68a;font-size:12px;'>机器人机载缺少 license.json 授权文件</div>"
            )
        self.adjustSize()

    def show_below(self, anchor: QWidget) -> None:
        """Position popover right-aligned 8px below anchor and clamp inside screen bounds."""
        self.adjustSize()
        br = anchor.mapToGlobal(QPoint(anchor.width(), anchor.height() + 8))
        px = br.x() - self.width()
        py = br.y()
        scr = QGuiApplication.screenAt(br) or anchor.screen() or QGuiApplication.primaryScreen()
        if scr is not None:
            geo = scr.availableGeometry()
            px = max(geo.left() + 6, min(px, geo.right() - self.width() - 6))
            py = max(geo.top() + 6, min(py, geo.bottom() - self.height() - 6))
        self.move(px, py)
        self.show()
        self.raise_()

    def toggle_below(self, anchor: QWidget) -> bool:
        if self.isVisible():
            self.hide()
            return False
        if (time.monotonic() - self._last_hidden_ts) < 0.22:
            return False
        self.show_below(anchor)
        return True

    def hideEvent(self, event: Any) -> None:
        self._last_hidden_ts = time.monotonic()
        super().hideEvent(event)
