from __future__ import annotations

import json
from pathlib import Path
import py_compile
import subprocess
import sys
import time
from typing import Any, Dict, List, Tuple


REPO_ROOT = Path(__file__).resolve().parents[2]
RECENT_WINDOW_S = 600.0


def _emit(payload: Dict[str, Any]) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


def _recent_changed_files(now_ts: float) -> Tuple[List[Path], bool, bool]:
    try:
        cp = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if cp.returncode != 0:
            return [], False, False
    except Exception:
        return [], False, False

    recent_py: List[Path] = []
    touched_lower = False
    touched_upper = False
    for line in cp.stdout.splitlines():
        if len(line) < 4:
            continue
        rel_str = line[3:].strip()
        if " -> " in rel_str:
            rel_str = rel_str.split(" -> ", 1)[1].strip()
        rel_str = rel_str.strip('"')
        p = REPO_ROOT / rel_str
        if not p.is_file():
            continue
        try:
            if (now_ts - p.stat().st_mtime) > RECENT_WINDOW_S:
                continue
        except OSError:
            continue
        norm = rel_str.replace("\\", "/")
        if norm.startswith("lower_computer/"):
            touched_lower = True
        elif norm.startswith("upper_computer/"):
            touched_upper = True
        if p.suffix.lower() == ".py" and (norm.startswith("lower_computer/") or norm.startswith("upper_computer/")):
            recent_py.append(p)
    return recent_py, touched_lower, touched_upper


def _run_cmd(argv: List[str], timeout_s: int) -> Tuple[bool, str]:
    try:
        cp = subprocess.run(
            argv,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        out = ((cp.stdout or "") + "\n" + (cp.stderr or "")).strip()
        tail = "\n".join(out.splitlines()[-15:]) if out else ""
        return cp.returncode == 0, tail
    except Exception as ex:
        return False, str(ex)


def main() -> int:
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        return _emit({})

    term = str(data.get("terminationReason") or "")
    if data.get("continuationActive"):
        return _emit({})
    if term and term != "NO_TOOL_CALL":
        return _emit({})

    recent_py, touched_lower, touched_upper = _recent_changed_files(time.time())
    if not recent_py and not touched_lower and not touched_upper:
        return _emit({})

    failures: List[str] = []
    for py in recent_py:
        try:
            py_compile.compile(str(py), doraise=True)
        except py_compile.PyCompileError as ex:
            failures.append(f"[syntax] {py.name}: {ex.msg}")

    ok_closure, closure_tail = _run_cmd([sys.executable, "ai_execution_plan/verify_deep_closure.py"], 20)
    if not ok_closure:
        failures.append(f"[verify_deep_closure] 失败:\n{closure_tail}")

    if failures:
        return _emit({
            "decision": "continue",
            "reason": "自动交付门禁检测到未闭环问题，请全部修复并重新验证后再结束回复：\n" + "\n\n".join(failures),
        })
    return _emit({})


if __name__ == "__main__":
    raise SystemExit(main())
