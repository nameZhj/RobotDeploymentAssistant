# @file: src/ros_bridge/navctl_runner.py
# @brief: Serialized /opt/vsis_nav/navctl executor with mode tracking, busy guard, and clean stop helper.
# @exports: NavctlResult, NavctlRunner

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from src.config.agent_logger import log_agent_event
from src.config.ros_env_config import NAVCTL_ACTIONS, NAVCTL_BIN


@dataclass(frozen=True)
class NavctlResult:
    """Authentic execution outcome from /opt/vsis_nav/navctl."""

    ok: bool
    available: bool
    action: str
    command: str
    returncode: int
    stdout: str
    stderr: str
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "available": self.available,
            "action": self.action,
            "command": self.command,
            "returncode": self.returncode,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "reason": self.reason,
        }


CmdRunner = Callable[[List[str], float], subprocess.CompletedProcess]


def _default_cmd_runner(argv: List[str], timeout_s: float) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s, check=False)


class NavctlRunner:
    """Runs serialized G1 navigation manager commands with mode tracking and conditional shutdown."""

    def __init__(
        self,
        navctl_bin: str = NAVCTL_BIN,
        use_sudo: bool = True,
        cmd_runner: Optional[CmdRunner] = None,
        exists_checker: Optional[Callable[[str], bool]] = None,
    ) -> None:
        self.navctl_bin = navctl_bin
        self.use_sudo = use_sudo
        self._run = cmd_runner or _default_cmd_runner
        self._exists = exists_checker or (lambda p: Path(p).exists())
        self._lock = threading.Lock()
        self._busy = False
        self._active_mode = ""

    @property
    def is_busy(self) -> bool:
        return self._busy

    @property
    def active_mode(self) -> str:
        return self._active_mode

    def is_available(self) -> bool:
        return bool(self._exists(self.navctl_bin))

    def _update_mode_from_outcome(self, norm: str, ok: bool, stdout: str) -> None:
        if not ok:
            return
        if norm in ("start mapping", "restart mapping"):
            self._active_mode = "mapping"
        elif norm in ("start localization", "restart localization"):
            self._active_mode = "localization"
        elif norm == "stop":
            self._active_mode = "stopped"
        elif norm == "finish-mapping":
            # /opt/vsis_nav/manage.py auto-starts localization after finish-mapping; clear cache so stop_if_running probes live status.
            self._active_mode = ""
        elif norm == "status" and stdout:
            try:
                parsed = json.loads(stdout)
                if isinstance(parsed, dict):
                    if parsed.get("alive") is False:
                        self._active_mode = "stopped"
                    elif parsed.get("alive") is True and parsed.get("mode") in ("mapping", "localization"):
                        self._active_mode = str(parsed["mode"])
            except ValueError:
                pass

    def execute(self, action: str, timeout_s: float = 20.0) -> NavctlResult:
        norm = " ".join((action or "").strip().lower().split())
        if norm not in NAVCTL_ACTIONS:
            return NavctlResult(
                ok=False, available=self.is_available(), action=norm, command="",
                returncode=-1, stdout="", stderr="",
                reason=f"不支持的 navctl 指令: '{action}'，允许集合: {', '.join(NAVCTL_ACTIONS)}",
            )

        argv: List[str] = ["sudo", "-n", self.navctl_bin, *norm.split()] if self.use_sudo else [self.navctl_bin, *norm.split()]
        cmd_str = " ".join(argv)
        if not self.is_available():
            return NavctlResult(
                ok=False, available=False, action=norm, command=cmd_str,
                returncode=127, stdout="", stderr="",
                reason=f"未检测到 {self.navctl_bin}（当前主机未部署 G1 导航容器管理程序）",
            )
        with self._lock:
            t0 = time.monotonic()
            self._busy = True
            try:
                proc = self._run(argv, timeout_s)
                stdout = (proc.stdout or "").strip()
                stderr = (proc.stderr or "").strip()
                ok = proc.returncode == 0
                self._update_mode_from_outcome(norm, ok, stdout)
                tail = (stderr or stdout).splitlines()[-1].strip()[:120] if (not ok and (stderr or stdout)) else ""
                fail_msg = f"navctl 退出码 {proc.returncode}: {tail}" if tail else f"navctl 退出码 {proc.returncode}"
                res = NavctlResult(
                    ok=ok, available=True, action=norm, command=cmd_str,
                    returncode=proc.returncode, stdout=stdout, stderr=stderr,
                    reason="" if ok else fail_msg,
                )
            except Exception as ex:
                res = NavctlResult(
                    ok=False, available=True, action=norm, command=cmd_str,
                    returncode=-1, stdout="", stderr=str(ex), reason=f"执行异常: {ex}",
                )
            finally:
                self._busy = False
            if norm != "status" or not res.ok:
                log_agent_event(
                    "NAVCTL",
                    f"action={norm}",
                    ok=res.ok,
                    rc=res.returncode,
                    mode=self._active_mode or "-",
                    elapsed_s=round(time.monotonic() - t0, 2),
                    reason=res.reason,
                )
            return res

    def stop_if_running(self, timeout_s: float = 15.0) -> Dict[str, Any]:
        """Stop navctl stack only if it is known running or status reports alive."""
        if not self.is_available():
            return {"attempted": False, "skipped": True, "reason": "navctl_unavailable"}
        if self._active_mode == "stopped":
            return {"attempted": False, "skipped": True, "reason": "already_stopped"}
        if self._active_mode == "":
            st = self.execute("status", timeout_s=4.0)
            if st.ok and st.stdout:
                try:
                    parsed = json.loads(st.stdout)
                    if isinstance(parsed, dict) and parsed.get("alive") is False:
                        self._active_mode = "stopped"
                        return {"attempted": False, "skipped": True, "reason": "status_not_alive"}
                except ValueError:
                    pass
        res = self.execute("stop", timeout_s=timeout_s)
        return {"attempted": True, "ok": res.ok, "result": res.to_dict()}
