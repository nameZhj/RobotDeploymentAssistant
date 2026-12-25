# @file: src/commands/autostart_helper.py
# @brief: Inspects and writes container-internal autostart hooks without touching third-party robot deploy scripts.
# @exports: CUSTOM_STARTUP_PATH, START_IN_CONTAINER_PATH, CTRL_FATAL_MARKERS, inspect_container_autostart, write_container_autostart, is_process_alive, detect_ctrl_fatal_error, verify_ctrl_startup

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, Tuple

CUSTOM_STARTUP_PATH = Path("/docker_config/custom_startup.sh")
PROFILE_HOOK_PATH = Path("/etc/profile.d/vsis_lower_autostart.sh")
START_IN_CONTAINER_PATH = Path("/opt/vsis_lower_computer/start_in_container.sh")
RUN_BG_PATH = Path("/home/ubuntu/vsis_mimic_deploy/run_bg.sh")
CTRL_FATAL_MARKERS = (
    "unsupported vsis version",
    "vsis 加载失败",
    "[failed] read header",
    "hardware id mismatch",
    "[skip] not licensed",
    "segmentation fault",
    "aborted",
    "error while loading shared libraries",
)


def render_custom_startup_script() -> str:
    """Render unified /docker_config/custom_startup.sh launching both lower_computer and mimic deploy."""
    return (
        "#!/bin/bash\n"
        "sleep 3\n"
        f"[ -x {START_IN_CONTAINER_PATH} ] && {START_IN_CONTAINER_PATH} --if-not-running &\n"
        f"[ -x {RUN_BG_PATH} ] && {RUN_BG_PATH}\n"
    )


def inspect_container_autostart() -> Dict[str, Any]:
    """Inspect container autostart files and return detailed status flags."""
    cs_exists = CUSTOM_STARTUP_PATH.exists()
    cs_text = ""
    if cs_exists:
        try:
            cs_text = CUSTOM_STARTUP_PATH.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            cs_text = ""
    has_run_bg = "run_bg.sh" in cs_text
    has_lower_hook = "start_in_container.sh" in cs_text
    cs_exec = cs_exists and os.access(CUSTOM_STARTUP_PATH, os.X_OK)
    start_exists = START_IN_CONTAINER_PATH.exists()
    profile_exists = PROFILE_HOOK_PATH.exists()
    return {
        "custom_startup_exists": cs_exists,
        "custom_startup_executable": cs_exec,
        "has_run_bg_hook": has_run_bg,
        "has_lower_hook": has_lower_hook,
        "start_script_exists": start_exists,
        "profile_hook_exists": profile_exists,
        "autostart_configured": bool(cs_exists and has_run_bg),
        "lower_autostart_configured": bool(cs_exists and has_lower_hook and start_exists),
    }


def write_container_autostart() -> Dict[str, Any]:
    """Write unified /docker_config/custom_startup.sh and profile.d fallback hook inside container."""
    written = False
    profile_written = False
    try:
        CUSTOM_STARTUP_PATH.parent.mkdir(parents=True, exist_ok=True)
        CUSTOM_STARTUP_PATH.write_text(render_custom_startup_script(), encoding="utf-8")
        os.chmod(CUSTOM_STARTUP_PATH, 0o755)
        if START_IN_CONTAINER_PATH.exists():
            os.chmod(START_IN_CONTAINER_PATH, 0o755)
        written = True
    except OSError:
        written = False

    try:
        PROFILE_HOOK_PATH.parent.mkdir(parents=True, exist_ok=True)
        profile_body = (
            f'if [ -x "{START_IN_CONTAINER_PATH}" ] && ! pgrep -af "/opt/vsis_lower_computer/main\\\\.py" >/dev/null 2>&1; then\n'
            f'  ("{START_IN_CONTAINER_PATH}" --if-not-running >/dev/null 2>&1 &)\n'
            "fi\n"
        )
        PROFILE_HOOK_PATH.write_text(profile_body, encoding="utf-8")
        os.chmod(PROFILE_HOOK_PATH, 0o644)
        profile_written = True
    except OSError:
        profile_written = False

    status = inspect_container_autostart()
    status["autostart_written"] = written
    status["profile_hook_written"] = profile_written
    return status


def is_process_alive(ps_output: str, proc_name: str) -> bool:
    """Return True only when proc_name matches a live non-zombie, non-wrapper process."""
    target = (proc_name or "").strip()
    if not target or not ps_output:
        return False
    for raw in ps_output.splitlines():
        line = raw.strip()
        if not line or "<defunct>" in line:
            continue
        low = line.lower()
        if any(w in low for w in ("grep", "pgrep", "pkill", "bash -c", "sh -c")):
            continue
        tokens = line.split()
        if len(tokens) >= 3 and tokens[0].isdigit():
            if tokens[1].upper().startswith("Z"):
                continue
            cmd_tokens = tokens[2:]
        else:
            cmd_tokens = tokens
        if any(os.path.basename(tok) == target for tok in cmd_tokens):
            return True
    return False


def detect_ctrl_fatal_error(log_text: str) -> str:
    """Return first fatal startup error line found in sec_run.log, else empty string."""
    for raw in (log_text or "").splitlines():
        line = raw.strip()
        low = line.lower()
        if line and any(m in low for m in CTRL_FATAL_MARKERS):
            return line
    return ""


def verify_ctrl_startup(
    shell_fn: Callable[[str, float], Tuple[int, str, str]],
    deploy_root: Path,
    wait_s: float = 3.5,
    poll_interval: float = 0.5,
) -> Tuple[bool, str]:
    """Poll real g1_ctrl_vsis liveness and sec_run.log fatal markers after run_bg.sh."""
    log_path = deploy_root / "log" / "sec_run.log"
    deadline = time.monotonic() + max(0.0, float(wait_s))
    fatal = ""
    alive = False
    while True:
        rc_ps, ps_out, _ = shell_fn("ps -eo pid=,stat=,args= 2>/dev/null || ps -ef", 3.0)
        alive = (rc_ps == 0 and is_process_alive(ps_out, "g1_ctrl_vsis"))
        rc_log, log_out, _ = shell_fn(f"tail -n 80 {log_path} 2>/dev/null || true", 3.0)
        if rc_log == 0 and log_out:
            fatal = detect_ctrl_fatal_error(log_out) or fatal
        if fatal and not alive:
            return False, f"核心运控 g1_ctrl_vsis 启动失败或已退出: {fatal}"
        if time.monotonic() >= deadline:
            break
        time.sleep(max(0.0, float(poll_interval)))
    if not alive or fatal:
        return False, f"核心运控 g1_ctrl_vsis 启动失败或已退出: {fatal or '进程未存活'}"
    return True, "核心运控 g1_ctrl_vsis 已稳定运行"
