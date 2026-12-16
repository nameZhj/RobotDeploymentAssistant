# @file: ai_execution_plan/run_quality_gate.py
# @brief: Unified low-token quality gate: L1 AST/ruff hygiene, L2 exact+relative caller imports, L3 prefix pytest with head+tail truncation.
# @exports: collect_changed_py_files, collect_removed_py_files, find_reverse_importers, run_import_audit, select_test_targets, main

from __future__ import annotations

import argparse
import ast
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import time
from typing import Dict, List, Optional, Sequence, Set, Tuple

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
TESTS_DIR = REPO_ROOT / "ai_execution_plan" / "tests"
MAX_ERROR_LINES = 40
HEAD_ERROR_LINES = 12

_SCOPE_PREFIXES: Dict[str, str] = {
    "contract": "test_contract_*.py",
    "core": "test_core_*.py",
    "ui": "test_ui_*.py",
}

_CORE_IMPORTS: Dict[str, List[str]] = {
    "lower_computer": ["src.api.routes", "src.api.http_server", "src.api.wifi_routes", "host_wifi_bridge"],
    "upper_computer": ["src.protocol.robot_http_client", "backend.ssh_client", "backend.g1_wifi_service"],
}

_SCAN_SUBDIRS: Tuple[str, ...] = ("src", "utils", "backend")


def _truncate_lines(text: str, max_lines: int = MAX_ERROR_LINES) -> str:
    """Keep head 12 + tail 28 lines so tracebacks and failure summaries at the end are never cut off."""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) <= max_lines:
        return "\n".join(lines)
    head_n = min(HEAD_ERROR_LINES, max_lines // 2)
    tail_n = max(1, max_lines - head_n)
    omitted = len(lines) - head_n - tail_n
    return "\n".join(lines[:head_n] + [f"... (省略 {omitted} 行) ..."] + lines[-tail_n:])


def _resolve_ruff_cmd() -> Optional[List[str]]:
    if (ruff_bin := shutil.which("ruff")):
        return [ruff_bin]
    if importlib.util.find_spec("ruff") is not None:
        return [sys.executable, "-m", "ruff"]
    return None


def _collect_head_commit_py_changes(repo_root: pathlib.Path) -> Tuple[List[str], List[str]]:
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", "diff-tree", "--no-commit-id", "--name-status", "-r", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except OSError:
        return [], []
    if proc.returncode != 0:
        return [], []
    changed: List[str] = []
    removed: List[str] = []
    for raw in proc.stdout.splitlines():
        parts = raw.split("\t")
        if len(parts) < 2:
            continue
        status = parts[0].strip()
        if status.startswith("R") and len(parts) >= 3:
            old_p = parts[1].strip().strip('"').replace("\\", "/")
            new_p = parts[2].strip().strip('"').replace("\\", "/")
            if old_p.endswith(".py"):
                removed.append(old_p)
            if new_p.endswith(".py") and (repo_root / new_p).is_file():
                changed.append(new_p)
        elif status.startswith("D"):
            del_p = parts[1].strip().strip('"').replace("\\", "/")
            if del_p.endswith(".py"):
                removed.append(del_p)
        else:
            p = parts[-1].strip().strip('"').replace("\\", "/")
            if p.endswith(".py") and (repo_root / p).is_file():
                changed.append(p)
    return sorted(set(changed)), sorted(set(removed))


def _collect_git_py_changes(repo_root: pathlib.Path, fallback_to_head: bool = True) -> Tuple[List[str], List[str]]:
    """Collect (changed_py, removed_or_renamed_old_py) from git status --porcelain, falling back to HEAD when clean."""
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", "status", "--porcelain"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except OSError:
        return [], []
    if proc.returncode != 0:
        return [], []
    if not proc.stdout.strip():
        return _collect_head_commit_py_changes(repo_root) if fallback_to_head else ([], [])

    changed: List[str] = []
    removed: List[str] = []
    for raw in proc.stdout.splitlines():
        if len(raw) < 4:
            continue
        xy = raw[:2]
        body = raw[3:].strip()
        if " -> " in body:
            old_part, new_part = body.split(" -> ", 1)
            old_p = old_part.strip().strip('"').replace("\\", "/")
            new_p = new_part.strip().strip('"').replace("\\", "/")
            if "R" in xy and old_p.endswith(".py"):
                removed.append(old_p)
            if new_p.endswith(".py") and (repo_root / new_p).is_file():
                changed.append(new_p)
        else:
            p = body.strip('"').replace("\\", "/")
            if "D" in xy:
                if p.endswith(".py"):
                    removed.append(p)
            elif p.endswith(".py") and (repo_root / p).is_file():
                changed.append(p)
    return sorted(set(changed)), sorted(set(removed))


def collect_changed_py_files(repo_root: pathlib.Path = REPO_ROOT, fallback_to_head: bool = True) -> List[str]:
    """Read modified/untracked Python paths from git status (quotepath=false); optionally fall back to HEAD when clean."""
    changed, _ = _collect_git_py_changes(repo_root, fallback_to_head=fallback_to_head)
    return changed


def collect_removed_py_files(repo_root: pathlib.Path = REPO_ROOT, fallback_to_head: bool = True) -> List[str]:
    """Read deleted (D) and renamed-from (R old -> new) Python paths for L2 broken-import detection."""
    _, removed = _collect_git_py_changes(repo_root, fallback_to_head=fallback_to_head)
    return removed


def _path_to_module(rel_path: str, prefix: str) -> str:
    sub = rel_path[len(prefix) + 1 :]
    if sub.endswith("/__init__.py"):
        sub = sub[: -len("/__init__.py")]
    elif sub.endswith(".py"):
        sub = sub[:-3]
    return sub.replace("/", ".")


def _iter_project_py_files(proj_dir: pathlib.Path) -> List[pathlib.Path]:
    """Scan only whitelisted source folders (src/utils/backend) and top-level *.py; skip build/dist/installer dirs."""
    files: List[pathlib.Path] = []
    for py in sorted(proj_dir.glob("*.py")):
        if py.is_file():
            files.append(py)
    for sub in _SCAN_SUBDIRS:
        base = proj_dir / sub
        if base.exists():
            for py in sorted(base.rglob("*.py")):
                if "__pycache__" not in py.parts and "tests" not in py.parts:
                    files.append(py)
    return files


def _resolve_import_from_base(node: ast.ImportFrom, pkg_parts: Sequence[str]) -> Optional[str]:
    if node.level > 0:
        drop = node.level - 1
        if drop > len(pkg_parts):
            return None
        base_parts = list(pkg_parts[: len(pkg_parts) - drop])
        if node.module:
            base_parts.extend(node.module.split("."))
        return ".".join(base_parts)
    return node.module or ""


def find_reverse_importers(proj_dir: pathlib.Path, target_mods: Set[str]) -> List[str]:
    """Find untouched modules inside proj_dir that accurately import any module in target_mods (incl. relative imports)."""
    if not target_mods or not proj_dir.exists():
        return []
    callers: List[str] = []
    for py in _iter_project_py_files(proj_dir):
        rel = py.relative_to(proj_dir).as_posix()
        mod = _path_to_module(f"{proj_dir.name}/{rel}", proj_dir.name)
        if not mod or mod in target_mods:
            continue
        pkg_parts = mod.split(".") if py.name == "__init__.py" else mod.split(".")[:-1]
        try:
            tree = ast.parse(py.read_text(encoding="utf-8", errors="ignore"), filename=str(py))
        except SyntaxError:
            continue
        hit = False
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                base = _resolve_import_from_base(node, pkg_parts)
                if base is None:
                    continue
                if base in target_mods:
                    hit = True
                    break
                if base:
                    if any(f"{base}.{a.name}" in target_mods for a in node.names if a.name != "*"):
                        hit = True
                        break
                elif any(a.name in target_mods for a in node.names if a.name != "*"):
                    hit = True
                    break
            elif isinstance(node, ast.Import):
                if any(a.name in target_mods for a in node.names):
                    hit = True
                    break
        if hit:
            callers.append(mod)
    return callers


def run_import_audit(
    changed_files: Sequence[str],
    removed_files: Sequence[str] = (),
    repo_root: pathlib.Path = REPO_ROOT,
) -> Tuple[bool, str]:
    """Import core + changed + reverse-caller modules (incl. callers of deleted/renamed old paths)."""
    buckets: Dict[str, List[str]] = {k: list(v) for k, v in _CORE_IMPORTS.items()}
    lookup_mods: Dict[str, Set[str]] = {"lower_computer": set(), "upper_computer": set()}

    for rel in changed_files:
        for proj in ("lower_computer", "upper_computer"):
            if rel.startswith(proj + "/") and "/tests/" not in rel:
                mod = _path_to_module(rel, proj)
                if mod:
                    lookup_mods[proj].add(mod)
                    if mod not in buckets[proj]:
                        buckets[proj].append(mod)

    for rel in removed_files:
        for proj in ("lower_computer", "upper_computer"):
            if rel.startswith(proj + "/") and "/tests/" not in rel:
                old_mod = _path_to_module(rel, proj)
                if old_mod:
                    lookup_mods[proj].add(old_mod)

    reverse_count = 0
    for proj in ("lower_computer", "upper_computer"):
        callers = find_reverse_importers(repo_root / proj, lookup_mods[proj])
        for cmod in callers:
            if cmod not in buckets[proj]:
                buckets[proj].append(cmod)
                reverse_count += 1

    total_imported = 0
    for proj, modules in buckets.items():
        if not modules:
            continue
        env = dict(os.environ)
        env["PYTHONPATH"] = str(repo_root / proj)
        env["QT_QPA_PLATFORM"] = "offscreen"
        code = "import importlib, sys\nfor m in sys.argv[1:]:\n    importlib.import_module(m)\n"
        proc = subprocess.run(
            [sys.executable, "-c", code, *modules],
            cwd=str(repo_root),
            env=env,
            capture_output=True,
            text=True,
            timeout=35.0,
            check=False,
        )
        if proc.returncode != 0:
            err = _truncate_lines(proc.stderr or proc.stdout)
            return False, f"[L2 IMPORT FAIL] ({proj})\n{err}"
        total_imported += len(modules)
    return True, f"[L2 OK] Isolated imports verified ({total_imported} modules, {reverse_count} reverse callers)."


def _glob_tests(pattern: str) -> List[pathlib.Path]:
    return sorted(TESTS_DIR.glob(pattern))


def _glob_scope(scope_name: str) -> List[pathlib.Path]:
    return _glob_tests(_SCOPE_PREFIXES[scope_name])


def select_test_targets(scope: str, changed_files: Sequence[str]) -> List[pathlib.Path]:
    if scope == "full":
        return _glob_tests("test_*.py")
    if scope in _SCOPE_PREFIXES:
        return _glob_scope(scope)

    picked: List[pathlib.Path] = []
    seen: Set[pathlib.Path] = set()

    def _add(paths: Sequence[pathlib.Path]) -> None:
        for p in paths:
            if p.is_file() and p not in seen:
                seen.add(p)
                picked.append(p)

    for rel in changed_files:
        if rel.startswith("ai_execution_plan/tests/test_") and rel.endswith(".py"):
            _add([REPO_ROOT / rel])
        elif rel in (
            "ai_execution_plan/run_quality_gate.py",
            "ai_execution_plan/verify_deep_closure.py",
            "ai_execution_plan/tests/conftest.py",
        ):
            return _glob_tests("test_*.py")
        else:
            if (
                rel.startswith("lower_computer/")
                or rel.startswith("upper_computer/backend/")
                or rel.startswith("upper_computer/src/network/")
                or "protocol/" in rel
            ):
                _add(_glob_scope("contract"))
            if (
                "drivers/" in rel
                or "ssh_" in rel
                or "wifi" in rel
                or "network" in rel
                or "scripts/" in rel
                or rel.startswith("lower_computer/")
                or rel.startswith("upper_computer/backend/")
            ):
                _add(_glob_scope("core"))
            if "/ui/" in rel or "async_task.py" in rel:
                _add(_glob_scope("ui"))

    if not picked:
        return _glob_scope("core") if changed_files else _glob_tests("test_*.py")
    return sorted(picked)


def run_l1_hygiene(changed_files: Sequence[str], repo_root: pathlib.Path = REPO_ROOT) -> Tuple[bool, str]:
    proc = subprocess.run(
        [sys.executable, str(repo_root / "ai_execution_plan" / "verify_deep_closure.py")],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    if proc.returncode != 0:
        return False, _truncate_lines(proc.stderr or proc.stdout or "[L1 FAIL] verify_deep_closure.py failed.")

    ruff_cmd = _resolve_ruff_cmd()
    if not ruff_cmd:
        return False, "[L1 RUFF FAIL] ruff is not installed (neither on PATH nor importable via python -m ruff)."

    lint_targets = [
        str(repo_root / p)
        for p in changed_files
        if p.startswith(("upper_computer/", "lower_computer/", "ai_execution_plan/tests/"))
    ]
    if lint_targets:
        rproc = subprocess.run(
            [*ruff_cmd, "check", "--select", "F,E9", "--output-format", "concise", *lint_targets],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
        if rproc.returncode != 0:
            return False, f"[L1 RUFF FAIL] (changed files)\n{_truncate_lines(rproc.stdout or rproc.stderr)}"

    return True, f"[L1 OK] {(proc.stdout or '').strip()}"


def run_l3_tests(
    targets: Sequence[pathlib.Path],
    k_expr: Optional[str] = None,
    repo_root: pathlib.Path = REPO_ROOT,
) -> Tuple[bool, str]:
    if not targets:
        return False, "[L3 FAIL] No test files matched the requested scope."
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    cmd = [sys.executable, "-m", "pytest", "-q", "--tb=line", "--maxfail=3", "--no-header"]
    if k_expr:
        cmd.extend(["-k", k_expr])
    cmd.extend(str(t) for t in targets)
    proc = subprocess.run(cmd, cwd=str(repo_root), env=env, capture_output=True, text=True, timeout=60.0, check=False)
    if "No module named pytest" in (proc.stderr or ""):
        return False, "[L3 FAIL] pytest is not installed; install pytest instead of silent fallback."
    if proc.returncode == 0:
        summary = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        tail = summary[-1] if summary else "passed"
        return True, f"[L3 OK] {tail} ({len(targets)} file(s))"
    detail = _truncate_lines("\n".join(x for x in ((proc.stdout or "").strip(), (proc.stderr or "").strip()) if x))
    return False, f"[L3 FAIL]\n{detail}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Unified low-token quality gate for RobotDeploymentAssistant.")
    parser.add_argument("--scope", choices=("auto", "full", "contract", "core", "ui"), default="auto")
    parser.add_argument("--full", action="store_true", help="Run all L1/L2/L3 checks")
    parser.add_argument("-k", dest="k_expr", default="", help="Forward pytest -k expression for single-test rerun")
    parser.add_argument("--only-l3", action="store_true", help="Skip L1/L2 during rapid 2-round test fix iteration")
    args = parser.parse_args(argv)
    scope = "full" if args.full else args.scope

    t0 = time.monotonic()
    changed, removed = _collect_git_py_changes(REPO_ROOT)
    k_expr = args.k_expr.strip()

    if not args.only_l3:
        ok1, msg1 = run_l1_hygiene(changed)
        print(msg1, file=sys.stdout if ok1 else sys.stderr)
        if not ok1:
            return 1

        ok2, msg2 = run_import_audit(changed, removed_files=removed)
        print(msg2, file=sys.stdout if ok2 else sys.stderr)
        if not ok2:
            return 2

    targets = select_test_targets(scope, changed)
    ok3, msg3 = run_l3_tests(targets, k_expr=(k_expr or None))
    print(msg3, file=sys.stdout if ok3 else sys.stderr)
    if not ok3:
        return 3

    elapsed = time.monotonic() - t0
    if args.only_l3 or k_expr:
        print(
            f"[L3 PARTIAL PASS] scope={scope} elapsed={elapsed:.2f}s "
            "(run full gate without --only-l3/-k before delivery)"
        )
    else:
        print(f"[QUALITY GATE PASS] scope={scope} elapsed={elapsed:.2f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
