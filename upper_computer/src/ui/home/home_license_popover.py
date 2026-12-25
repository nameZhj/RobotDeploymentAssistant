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
        background-color: rgba(29, 48, 46, 245);
        border: 1px solid rgba(255, 190, 140, 64);
        border-radius: 3px;
    }
    QFrame#SettingsLicenseCard {
        background-color: rgba(29, 48, 46, 191);
        border: 1px solid rgba(255, 255, 255, 20);
        border-radius: 3px;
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
        title.setStyleSheet("color: #F2F3EA; font-size: 13px; font-weight: 600; background: transparent; border: none;")
        hdr.addWidget(title)
        hdr.addStretch(1)

        btn_import = QPushButton("导入 License", lic_card)
        btn_import.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_import.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_import.setStyleSheet(
            "QPushButton { background: #FFBE8C; "
            "border: 1px solid #FFBE8C; border-radius: 3px; color: #2B211C; padding: 2px 8px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: #FFD0AB; border-color: #FFD0AB; }"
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
            "color: #7F968C; font-size: 11px; font-weight: 700; letter-spacing: 0.6px; "
            "padding-left: 4px; background: transparent; border: none;"
        )
        root.addWidget(grp_hdr)

        self._btn_ops = QPushButton(self)
        self._btn_ops.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_ops.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ops.setMinimumHeight(40)
        self._btn_ops.setStyleSheet(
            "QPushButton { background: #293F3B; "
            "border: 1px solid #A79474; border-radius: 3px; }"
            "QPushButton:hover { border-color: #FFBE8C; background: #324C47; }"
        )
        ops_lay = QHBoxLayout(self._btn_ops)
        ops_lay.setContentsMargins(14, 8, 14, 8)
        lbl_ops_left = QLabel("运维与调试中心", self._btn_ops)
        lbl_ops_left.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lbl_ops_left.setStyleSheet("color: #F2F3EA; font-size: 14px; font-weight: 700; background: transparent; border: none;")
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
        self._status_box.setStyleSheet(f"QFrame {{ background-color: {bg}; border: 1px solid {border}; border-radius: 3px; }}")
        self._status_box.layout().setContentsMargins(*margins)
        self._status_lbl.setStyleSheet("background: transparent; border: none;")

    def update_license_display(self, res: Optional[Dict[str, Any]]) -> None:
        """Render the 4 License authorization states identically to app.js updateLicenseDisplay."""
        if res is None:
            self._set_card_style("transparent", "transparent", (0, 2, 0, 2))
            self._status_lbl.setText("<div style='color:#7F968C;font-size:12px;'>暂未检测到授权信息</div>")
        elif not res.get("connected"):
            self._set_card_style("transparent", "transparent", (0, 4, 0, 4))
            self._status_lbl.setText("<div style='color:#7F968C;font-size:12px;'>暂未连接机器人</div>")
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
                self._set_card_style("rgba(143, 225, 190, 31)", "rgba(143, 225, 190, 89)", (10, 8, 10, 8))
                self._status_lbl.setText(
                    f"<div style='color:#8FE1BE;font-weight:700;font-size:13px;margin-bottom:4px;'>"
                    f"授权已生效 &nbsp;<span style='font-size:11px;color:#FFBE8C;'>[{model}]</span></div>"
                    f"<div style='color:#8FE1BE;font-size:12px;line-height:1.45;'>"
                    f"<b>授权客户:</b> {customer}<br>"
                    f"<b>有效期限:</b> <span style='color:#8FE1BE;font-weight:600;'>{exp}</span><br>"
                    f"<b>包含舞蹈:</b> <span style='color:#8FE1BE;font-weight:600;'>{dances}</span> 首动作</div>"
                )
            else:
                reason = html.escape(str(res.get("msg"))) if res.get("msg") else "日志检测到 <code>[SKIP] not licensed</code>"
                self._set_card_style("rgba(255, 150, 143, 31)", "rgba(255, 150, 143, 89)", (10, 8, 10, 8))
                self._status_lbl.setText(
                    f"<div style='color:#FF968F;font-weight:700;font-size:13px;margin-bottom:4px;'>授权校验未通过</div>"
                    f"<div style='color:#FF968F;font-size:12px;line-height:1.4;'>{reason}"
                    f"<div style='color:#FF968F;margin-top:3px;'>请核对机器码或重新导入授权文件</div></div>"
                )
        else:
            self._set_card_style("rgba(240, 184, 90, 31)", "rgba(240, 184, 90, 89)", (10, 8, 10, 8))
            self._status_lbl.setText(
                "<div style='color:#F0B85A;font-weight:700;font-size:13px;margin-bottom:2px;'>未检测到 License 文件</div>"
                "<div style='color:#F3DCB2;font-size:12px;'>机器人机载缺少 license.json 授权文件</div>"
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
