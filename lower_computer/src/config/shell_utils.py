# @file: src/config/shell_utils.py
# @brief: Process-group-safe shell runner preventing orphaned ROS/CLI child processes on timeout.
# @exports: run_shell_command

from __future__ import annotations

import os
import signal
import subprocess
from typing import Tuple


def run_shell_command(cmd: str, timeout_s: float) -> Tuple[int, str, str]:
    """Execute a shell command cleanly, killing the whole POSIX process group on timeout."""
    is_posix = os.name == "posix"
    try:
        proc = subprocess.Popen(
            cmd,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=is_posix,
        )
    except OSError as ex:
        return 127, "", f"系统调用失败: {ex}"

    try:
        out, err = proc.communicate(timeout=timeout_s)
        return int(proc.returncode or 0), (out or "").strip(), (err or "").strip()
    except subprocess.TimeoutExpired:
        if is_posix:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass
        else:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.communicate(timeout=1.0)
        except Exception:
            pass
        return 124, "", f"命令执行超时 ({timeout_s:.1f}s)"
    except OSError as ex:
        return 127, "", f"系统调用失败: {ex}"
