from __future__ import annotations

import json
import re
import sys
from typing import Any, Dict


_REMOTE_IP_RE = re.compile(r"\b(?:192\.168\.|10\.|172\.(?:1[6-9]|2\d|3[01])\.)\d+\.\d+")
_DANCE_RE = re.compile(r"(/api/v1/control/dance\b|['\"]alias['\"]\s*:|DANCE,|DANCE\b)", re.IGNORECASE)
_PROTECTED_REMOTE_PATHS = ("/opt/vsis_nav", "/home/ubuntu/vsis_mimic_deploy")
_WRITE_OPS_RE = re.compile(
    r"\b(rm|mv|cp|tee|sed\s+-i|chmod|chown|rmdir|mkdir|touch)\b|>>?|Set-Content|Out-File|write_text|write_bytes",
    re.IGNORECASE,
)


def _emit(payload: Dict[str, Any]) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


def evaluate_command(cmd: str) -> Dict[str, Any]:
    """Block live-robot dance commands and direct writes to protected onboard robot directories."""
    if not cmd:
        return {"decision": "allow"}

    # Allow repository's own deployment script (it explicitly preserves protected dirs).
    is_repo_deploy = "deploy_lower_computer" in cmd
    is_remote = bool(_REMOTE_IP_RE.search(cmd))
    is_loopback_only = ("127.0.0.1" in cmd or "localhost" in cmd) and not is_remote

    if is_remote and not is_loopback_only and _DANCE_RE.search(cmd):
        return {
            "decision": "deny",
            "reason": "安全拦截：AGENTS.md 严禁向实机发送 DANCE 或舞蹈控制请求。",
        }

    if (is_remote or "ssh" in cmd.lower() or "paramiko" in cmd.lower()) and not is_repo_deploy:
        for p in _PROTECTED_REMOTE_PATHS:
            if p in cmd and _WRITE_OPS_RE.search(cmd):
                return {
                    "decision": "deny",
                    "reason": f"安全拦截：禁止修改下位机受保护目录 {p}。",
                }

    return {"decision": "allow"}


def main() -> int:
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        return _emit({"decision": "allow"})

    tool_call = data.get("toolCall") if isinstance(data, dict) else {}
    args = tool_call.get("args") if isinstance(tool_call, dict) else {}
    cmd = str((args or {}).get("CommandLine") or "")
    return _emit(evaluate_command(cmd))


if __name__ == "__main__":
    raise SystemExit(main())
