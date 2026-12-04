# @file: src/commands/autostart_helper.py
# @brief: Inspects and writes container-internal autostart hooks without touching third-party robot deploy scripts.
# @exports: CUSTOM_STARTUP_PATH, START_IN_CONTAINER_PATH, inspect_container_autostart, write_container_autostart

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict

CUSTOM_STARTUP_PATH = Path("/docker_config/custom_startup.sh")
PROFILE_HOOK_PATH = Path("/etc/profile.d/vsis_lower_autostart.sh")
START_IN_CONTAINER_PATH = Path("/opt/vsis_lower_computer/start_in_container.sh")
RUN_BG_PATH = Path("/home/ubuntu/vsis_mimic_deploy/run_bg.sh")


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
