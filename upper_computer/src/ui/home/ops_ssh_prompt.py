# @file: src/ui/home/ops_ssh_prompt.py
# @brief: Compact temporary per-target SSH confirmation dialog for Ops Center base Docker image re-flash.
# @exports: prompt_temp_ssh_credentials

from __future__ import annotations

from typing import Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)


def prompt_temp_ssh_credentials(
    parent: Optional[QWidget],
    default_ip: str = "192.168.123.164",
    action_label: str = "基础 Docker 镜像上传与重刷",
) -> Optional[Tuple[str, int, str, str, bool]]:
    """
    Prompt operator for temporary per-target SSH credentials before base Docker image re-flash.
    Returns (ip, port, user, password, auto_restart_lower) or None if cancelled.
    """
    dlg = QDialog(parent)
    dlg.setObjectName("HomeDialog")
    dlg.setWindowTitle("临时 SSH 登录")
    dlg.setModal(True)
    dlg.setMinimumWidth(360)

    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(10)

    tip = QLabel(
        f"「{action_label}」仅支持有线或 Wi-Fi，完成后自动断开临时 SSH。",
        dlg,
    )
    tip.setWordWrap(True)
    tip.setStyleSheet("color: #F3DCB2; font-size: 12px;")
    lay.addWidget(tip)

    form = QFormLayout()
    form.setSpacing(8)
    ip_ed = QLineEdit(default_ip or "192.168.123.164", dlg)
    ip_ed.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    port_sp = QSpinBox(dlg)
    port_sp.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    port_sp.setRange(1, 65535)
    port_sp.setValue(22)
    user_ed = QLineEdit("unitree", dlg)
    user_ed.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    pw_ed = QLineEdit("123", dlg)
    pw_ed.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    pw_ed.setEchoMode(QLineEdit.EchoMode.Password)
    chk_auto = QCheckBox("导入后启动容器并初始化主控程序", dlg)
    chk_auto.setChecked(True)
    chk_auto.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    form.addRow("目标 IP:", ip_ed)
    form.addRow("端口:", port_sp)
    form.addRow("用户名:", user_ed)
    form.addRow("密码:", pw_ed)
    lay.addLayout(form)
    lay.addWidget(chk_auto)

    btns = QHBoxLayout()
    btns.addStretch(1)
    b_cancel = QPushButton("取消", dlg)
    b_cancel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b_ok = QPushButton("确认并开始执行", dlg)
    b_ok.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b_ok.setProperty("homeBtn", "primary")
    b_cancel.clicked.connect(dlg.reject)
    def _on_accept() -> None:
        if not ip_ed.text().strip():
            ip_ed.setFocus()
            tip.setText("请输入有效的目标高速 IP（例如 192.168.123.164 或 Wi-Fi IP），不能为空。")
            tip.setStyleSheet("color: #FF968F; font-size: 12px;")
            return
        dlg.accept()
    b_ok.clicked.connect(_on_accept)
    btns.addWidget(b_cancel)
    btns.addWidget(b_ok)
    lay.addLayout(btns)

    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return (
        ip_ed.text().strip(),
        int(port_sp.value()),
        user_ed.text().strip() or "unitree",
        pw_ed.text() or "123",
        bool(chk_auto.isChecked()),
    )
