# @file: src/ui/home/github_log_dialog.py
# @brief: Compact Ops Center dialog for Gitea/Git automated log upload configuration, branch check, and status.
# @exports: GitHubLogConfigDialog

from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QVBoxLayout, QWidget,
)

from src.services.ai_log_reporter import get_ai_log_reporter
from src.ui.common.async_task import run_in_background


class GitHubLogConfigDialog(QDialog):
    """Modal configuration dialog for automated AI-readable Gitea/Git log reporting."""

    def __init__(self, toast_mgr: Optional[Any] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._toast_mgr = toast_mgr
        self._closing = False
        self.setWindowTitle("云端自动日志上传配置 (Gitea / Git)")
        self.setModal(True)
        self.resize(540, 425)
        self.setStyleSheet("QDialog { background: #0b1120; color: #e2e8f0; } QLabel { color: #cbd5e1; }")

        root = QVBoxLayout(self); root.setContentsMargins(18, 16, 18, 16); root.setSpacing(12)
        intro = QLabel(
            "遇到报错时自动去重上传摘要，在线每间隔设定小时上传一次总日志。\n"
            "若检测不到下位机连接（或断连提示后），自动静默并停止记录直到重连。\n"
            "默认上传至 Gitea 日志仓库（zanghongjie/log @ master）；也可放置 gitea_log_token.local 免界面生效。",
            self,
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #94a3b8; font-size: 12px;")
        root.addWidget(intro)

        card = QFrame(self); card.setProperty("homeCard", True)
        form = QFormLayout(card); form.setContentsMargins(14, 12, 14, 12); form.setSpacing(10)

        self.chk_enabled = QCheckBox("启用自动上传日志", card)
        self.chk_enabled.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        form.addRow("自动上报:", self.chk_enabled)

        self.api_base_edit = QLineEdit(card); self.api_base_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.api_base_edit.setPlaceholderText("例如 http://180.201.6.137:3000")
        form.addRow("服务地址:", self.api_base_edit)

        self.repo_edit = QLineEdit(card); self.repo_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.repo_edit.setPlaceholderText("owner/repo，例如 zanghongjie/log")
        form.addRow("目标仓库:", self.repo_edit)

        self.branch_edit = QLineEdit(card); self.branch_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.branch_edit.setPlaceholderText("默认 master")
        form.addRow("目标分支:", self.branch_edit)

        self.hours_edit = QLineEdit(card); self.hours_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.hours_edit.setPlaceholderText("例如 8（小时）")
        form.addRow("总日志周期(h):", self.hours_edit)

        self.token_edit = QLineEdit(card); self.token_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("访问令牌 Token:", self.token_edit)
        root.addWidget(card)

        self.status_lbl = QLabel("", self)
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet(
            "background: #050912; border: 1px solid #1e293b; border-radius: 6px; "
            "padding: 8px 10px; font-size: 12px; color: #93c5fd;"
        )
        root.addWidget(self.status_lbl)

        self._btns: list[QPushButton] = []
        row1 = QHBoxLayout(); row1.setSpacing(8)
        row2 = QHBoxLayout(); row2.setSpacing(8)
        row1.addWidget(self._mk_btn("保存配置", "primary", self._on_save))
        row1.addWidget(self._mk_btn("测试连接并检查分支", "", self._on_test))
        row2.addWidget(self._mk_btn("立即上传快照", "", self._on_upload_now))
        row2.addWidget(self._mk_btn("同步至在线下位机", "", self._on_sync_robots))
        row2.addStretch(1)
        row2.addWidget(self._mk_btn("关闭", "", self.accept))
        root.addLayout(row1); root.addLayout(row2)
        self._load_state()

    def _mk_btn(self, text: str, variant: str, slot: Callable[[], Any]) -> QPushButton:
        b = QPushButton(text, self)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if variant:
            b.setProperty("homeBtn", variant)
        b.clicked.connect(slot)
        self._btns.append(b)
        return b

    def _toast(self, msg: str, kind: str = "info") -> None:
        if self._toast_mgr is not None:
            self._toast_mgr.show_toast(msg, kind)

    def _load_state(self) -> None:
        st = get_ai_log_reporter().get_status()
        cfg = st.get("config") or {}
        self.chk_enabled.setChecked(bool(cfg.get("enabled", True)))
        self.api_base_edit.setText(str(cfg.get("api_base") or "http://180.201.6.137:3000"))
        self.repo_edit.setText(str(cfg.get("repo") or "zanghongjie/log"))
        self.branch_edit.setText(str(cfg.get("branch") or "master"))
        self.hours_edit.setText(str(cfg.get("periodic_hours") or 8.0))
        self.token_edit.clear()
        self.token_edit.setPlaceholderText("已加载 Token（留空保留，输入则覆盖）" if cfg.get("has_token") else "粘贴 Gitea 访问令牌 (Token)")
        self._render_status(st)

    def _render_status(self, st: Dict[str, Any]) -> None:
        online = ",".join(st.get("online_robots") or []) or "无"
        state_txt = "活跃记录中" if st.get("logging_active") else "已静默（等待下位机连接）"
        last_at = str(st.get("last_upload_at") or "-")
        last_msg = str(st.get("last_upload_msg") or "暂无上传记录")
        self.status_lbl.setText(
            f"在线机器人: {online} ｜ 状态: {state_txt} ｜ 已去重次数: {st.get('suppressed_duplicates', 0)}\n"
            f"最近上传 ({last_at}): {last_msg}"
        )

    def _collect_payload(self) -> Dict[str, Any]:
        try:
            hrs = max(0.5, min(72.0, float(self.hours_edit.text().strip() or "8")))
        except ValueError:
            hrs = 8.0
        payload: Dict[str, Any] = {
            "enabled": self.chk_enabled.isChecked(),
            "api_base": self.api_base_edit.text().strip() or "http://180.201.6.137:3000",
            "repo": self.repo_edit.text().strip(),
            "branch": self.branch_edit.text().strip() or "master",
            "periodic_hours": hrs,
        }
        tok = self.token_edit.text().strip()
        if tok:
            payload["token"] = tok
        return payload

    def _on_save(self) -> None:
        get_ai_log_reporter().reload_config(self._collect_payload())
        self._load_state()
        self._toast("云日志上传配置已保存", "success")

    def _run_bg(self, fn: Callable[[], Tuple[bool, str]]) -> None:
        for b in self._btns:
            b.setEnabled(False)
        get_ai_log_reporter().reload_config(self._collect_payload())

        def _done(res: Tuple[bool, str]) -> None:
            if self._closing:
                return
            for b in self._btns:
                b.setEnabled(True)
            ok, msg = res
            self._load_state()
            self._toast(msg, "success" if ok else "warning")

        def _err(ex: Any) -> None:
            if self._closing:
                return
            for b in self._btns:
                b.setEnabled(True)
            self._toast(f"操作异常: {ex}", "error")

        run_in_background(fn, on_done=_done, on_error=_err)

    def _on_test(self) -> None:
        self._run_bg(get_ai_log_reporter().test_github_connection)

    def _on_upload_now(self) -> None:
        self._run_bg(get_ai_log_reporter().upload_manual_snapshot)

    def _on_sync_robots(self) -> None:
        self._run_bg(lambda: get_ai_log_reporter().sync_config_to_online_robots(include_token=True))

    def closeEvent(self, event: Any) -> None:
        self._closing = True
        super().closeEvent(event)
