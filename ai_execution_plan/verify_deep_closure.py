# @file: ai_execution_plan/verify_deep_closure.py
# @brief: L1 gate: <=300/200 hygiene, AST @exports, backend index, atomic INDEX write, Py3.8 hazards, fail-fast ruff, AST anti-mock.
# @exports: extract_ast_symbols, resolve_ruff_cmd, audit_project_hygiene, audit_backend_index, audit_lower_py38, audit_tests_hygiene, audit_ruff_static, audit_forbidden_terms, main

from __future__ import annotations

import ast
import importlib.util
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Set, Tuple

MAX_LINES = 300
MAX_TEST_LINES = 200
HEADER_WINDOW = 10
MAX_ERROR_LINES = 40
HEAD_ERROR_LINES = 12
FORBIDDEN_TERMS: Tuple[str, ...] = ("宇树",)
_PY39_GENERIC_BASES: Set[str] = {"list", "dict", "tuple", "set", "frozenset", "type"}
_TYPE_LIKE_NAMES: Set[str] = {
    "int", "str", "float", "bool", "bytes", "bytearray", "object", "list", "dict", "tuple", "set",
    "Any", "Dict", "List", "Tuple", "Set", "Optional", "Sequence", "Iterable", "Callable", "Path",
}
_FORBIDDEN_MOCK_CALLS: Set[str] = {
    "MagicMock", "Mock", "AsyncMock", "PropertyMock", "NonCallableMock", "NonCallableMagicMock",
}
_FORBIDDEN_BARE_CALLS: Set[str] = _FORBIDDEN_MOCK_CALLS | {"patch"}
_FORBIDDEN_MOCK_ASSERT_METHODS: Set[str] = {"assert_not_called", "assert_any_call", "assert_has_calls"}
_FORBIDDEN_MOCK_RECEIVERS: Set[str] = {"mocker", "mock", "patch"}


def truncate_head_tail(lines: Sequence[str], max_lines: int = MAX_ERROR_LINES) -> List[str]:
    clean = [ln for ln in lines if ln.strip()]
    if len(clean) <= max_lines:
        return clean
    head_n = min(HEAD_ERROR_LINES, max_lines // 2)
    tail_n = max(1, max_lines - head_n)
    omitted = len(clean) - head_n - tail_n
    return list(clean[:head_n]) + [f"... (省略 {omitted} 行) ..."] + list(clean[-tail_n:])


def resolve_ruff_cmd() -> Optional[List[str]]:
    if (ruff_bin := shutil.which("ruff")):
        return [ruff_bin]
    if importlib.util.find_spec("ruff") is not None:
        return [sys.executable, "-m", "ruff"]
    return None


def parse_header(lines: List[str]) -> Dict[str, str]:
    meta: Dict[str, str] = {}
    for line in lines[:HEADER_WINDOW]:
        m = re.match(r"^\s*#?\s*@(file|brief|exports)\s*:\s*(.+)$", line)
        if m:
            meta[m.group(1)] = m.group(2).strip()
    return meta


def extract_ast_symbols(tree: ast.Module) -> Set[str]:
    """Collect module-level defined, assigned, or re-exported symbol names from AST."""
    names: Set[str] = set()

    def _collect(stmts: List[ast.stmt]) -> None:
        for node in stmts:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        names.add(tgt.id)
                    elif isinstance(tgt, ast.Tuple):
                        for elt in tgt.elts:
                            if isinstance(elt, ast.Name):
                                names.add(elt.id)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names.add(node.target.id)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    names.add(alias.asname or alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    names.add((alias.asname or alias.name).split(".")[0])
            elif isinstance(node, ast.If):
                _collect(node.body)
                _collect(node.orelse)
            elif isinstance(node, ast.Try):
                _collect(node.body)
                _collect(node.orelse)
                _collect(node.finalbody)
                for h in node.handlers:
                    _collect(h.body)

    _collect(tree.body)
    return names


def _parse_export_tokens(raw_exports: str) -> List[str]:
    if not raw_exports or raw_exports.lower() in ("none", "-", "(none)", "n/a"):
        return []
    out: List[str] = []
    for part in raw_exports.split(","):
        tok = re.sub(r"\(.*\)$", "", part.strip()).strip("`").strip()
        if not tok or tok.lower() in ("none", "-") or tok.startswith("(") or "*" in tok or "." in tok:
            continue
        out.append(tok)
    return out


def _has_future_annotations(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            if any(a.name == "annotations" for a in node.names):
                return True
    return False


def _looks_like_type_expr(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and node.value is None:
        return True
    if isinstance(node, ast.Name):
        return node.id in _TYPE_LIKE_NAMES or (len(node.id) >= 2 and node.id[0].isupper() and any(c.islower() for c in node.id))
    if isinstance(node, ast.Subscript):
        return _looks_like_type_expr(node.value)
    if isinstance(node, ast.BitOr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _looks_like_type_expr(node.left) or _looks_like_type_expr(node.right)
    return False


def _expr_has_py38_type_hazard(expr: ast.AST) -> Optional[str]:
    """Check whether an evaluated expression uses Python 3.9+ builtin generics or Python 3.10+ X | Y union."""
    for sub in ast.walk(expr):
        if isinstance(sub, ast.Subscript) and isinstance(sub.value, ast.Name) and sub.value.id in _PY39_GENERIC_BASES:
            return f"`{sub.value.id}[...]` (PEP 585)"
        if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
            if _looks_like_type_expr(sub.left) or _looks_like_type_expr(sub.right):
                return "`A | B` type union (PEP 604)"
    return None


def _is_type_alias_ann(ann: Optional[ast.AST]) -> bool:
    if ann is None:
        return False
    return any(
        (isinstance(n, ast.Name) and n.id == "TypeAlias")
        or (isinstance(n, ast.Attribute) and n.attr == "TypeAlias")
        for n in ast.walk(ann)
    )


def _find_py38_runtime_hazards(tree: ast.Module) -> List[str]:
    """Detect Python 3.8 runtime crashes: unguarded annotations AND runtime-evaluated aliases/isinstance/cast/TypeVar."""
    hazards: List[str] = []
    has_future = _has_future_annotations(tree)

    if not has_future:
        for node in ast.walk(tree):
            ann_nodes: List[ast.AST] = []
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.returns is not None:
                    ann_nodes.append(node.returns)
                for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                    if arg.annotation is not None:
                        ann_nodes.append(arg.annotation)
                if node.args.vararg and node.args.vararg.annotation:
                    ann_nodes.append(node.args.vararg.annotation)
                if node.args.kwarg and node.args.kwarg.annotation:
                    ann_nodes.append(node.args.kwarg.annotation)
            elif isinstance(node, ast.AnnAssign) and node.annotation is not None:
                ann_nodes.append(node.annotation)
            for ann in ann_nodes:
                if (hit := _expr_has_py38_type_hazard(ann)) is not None:
                    hazards.append(f"line {getattr(ann, 'lineno', 0)}: annotation {hit} requires `from __future__ import annotations` on Py3.8")
                    break

    # Runtime-evaluated contexts that crash on Python 3.8 EVEN WITH `from __future__ import annotations`
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id[:1].isupper() for t in stmt.targets):
                if (hit := _expr_has_py38_type_hazard(stmt.value)) is not None:
                    hazards.append(f"line {stmt.lineno}: module type alias uses runtime {hit} (crashes on Py3.8)")
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            is_upper = isinstance(stmt.target, ast.Name) and stmt.target.id[:1].isupper()
            if is_upper or _is_type_alias_ann(stmt.annotation):
                if (hit := _expr_has_py38_type_hazard(stmt.value)) is not None:
                    hazards.append(f"line {stmt.lineno}: annotated type alias uses runtime {hit} (crashes on Py3.8)")

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            fn_name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
            if fn_name in ("isinstance", "issubclass") and len(node.args) >= 2:
                if (hit := _expr_has_py38_type_hazard(node.args[1])) is not None:
                    hazards.append(f"line {node.lineno}: `{fn_name}(..., ...)` uses runtime {hit} (crashes on Py3.8)")
            elif fn_name == "cast" and len(node.args) >= 1:
                if (hit := _expr_has_py38_type_hazard(node.args[0])) is not None:
                    hazards.append(f"line {node.lineno}: `cast(...)` uses runtime {hit} (crashes on Py3.8)")
            elif fn_name == "NewType" and len(node.args) >= 2:
                if (hit := _expr_has_py38_type_hazard(node.args[1])) is not None:
                    hazards.append(f"line {node.lineno}: `NewType(...)` uses runtime {hit} (crashes on Py3.8)")
            elif fn_name == "TypeVar":
                candidates: List[ast.AST] = list(node.args[1:]) + [kw.value for kw in node.keywords if kw.arg == "bound"]
                for expr in candidates:
                    if (hit := _expr_has_py38_type_hazard(expr)) is not None:
                        hazards.append(f"line {node.lineno}: `TypeVar(...)` uses runtime {hit} (crashes on Py3.8)")
                        break
    return hazards


def _find_forbidden_mocks(tree: ast.Module) -> List[str]:
    """AST-based fake-mock detection: catches unittest.mock/Mock/patch/mocker/assert_called without comment/string false positives."""
    hits: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "unittest.mock" or alias.name.startswith("unittest.mock.") or alias.name == "pytest_mock":
                    hits.append(f"line {node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "unittest.mock" or mod.startswith("unittest.mock.") or mod == "pytest_mock":
                hits.append(f"line {node.lineno}: from {mod} import ...")
            elif mod == "unittest" and any(a.name == "mock" for a in node.names):
                hits.append(f"line {node.lineno}: from unittest import mock")
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in _FORBIDDEN_BARE_CALLS:
                hits.append(f"line {node.lineno}: {fn.id}(...)")
            elif isinstance(fn, ast.Attribute):
                attr = fn.attr
                if attr in _FORBIDDEN_MOCK_CALLS:
                    hits.append(f"line {node.lineno}: .{attr}(...)")
                elif attr in _FORBIDDEN_MOCK_ASSERT_METHODS or attr.startswith("assert_called"):
                    hits.append(f"line {node.lineno}: .{attr}(...)")
                elif isinstance(fn.value, ast.Name) and fn.value.id in _FORBIDDEN_MOCK_RECEIVERS:
                    hits.append(f"line {node.lineno}: {fn.value.id}.{attr}(...)")
                elif isinstance(fn.value, ast.Attribute) and fn.value.attr in _FORBIDDEN_MOCK_RECEIVERS:
                    hits.append(f"line {node.lineno}: .{fn.value.attr}.{attr}(...)")
    return hits


def audit_project_hygiene(
    project_dir: pathlib.Path,
    scan_folders: Tuple[str, ...] = ("src", "utils"),
    py_feature_version: Optional[Tuple[int, int]] = None,
) -> Tuple[List[str], List[str]]:
    errors: List[str] = []
    rows: List[str] = []
    targets: List[pathlib.Path] = []
    for folder in scan_folders:
        p = project_dir / folder
        if p.exists():
            targets.extend(sorted(f for f in p.rglob("*.py") if "__pycache__" not in str(f)))

    for py in targets:
        rel = py.relative_to(project_dir).as_posix()
        src = py.read_text(encoding="utf-8")
        lines = src.splitlines()
        if len(lines) > MAX_LINES:
            errors.append(f"[{project_dir.name}] {rel}: {len(lines)} lines > {MAX_LINES}")
        meta = parse_header(lines)
        for tag in ("file", "brief", "exports"):
            if tag not in meta:
                errors.append(f"[{project_dir.name}] {rel}: missing @{tag}")
        if "file" in meta and meta["file"] != rel:
            errors.append(f"[{project_dir.name}] {rel}: @file '{meta['file']}' != '{rel}'")

        parse_kw = {"feature_version": py_feature_version} if py_feature_version else {}
        try:
            tree = ast.parse(src, filename=f"{project_dir.name}/{rel}", **parse_kw)
        except SyntaxError as exc:
            errors.append(f"[{project_dir.name}] {rel}: SyntaxError: {exc}")
            continue

        if py_feature_version == (3, 8):
            for hz in _find_py38_runtime_hazards(tree):
                errors.append(f"[{project_dir.name}] {rel}: {hz}")

        if "exports" in meta:
            defined = extract_ast_symbols(tree)
            ghost = [sym for sym in _parse_export_tokens(meta["exports"]) if sym not in defined]
            if ghost:
                errors.append(f"[{project_dir.name}] {rel}: @exports missing from AST: {', '.join(ghost)}")

        exp_col = "-" if py.name == "__init__.py" else meta.get("exports", "-")
        rows.append(f"{rel} | {meta.get('brief', '-')} | {exp_col}")

    return errors, rows


def audit_backend_index(upper_dir: pathlib.Path) -> Tuple[List[str], List[str]]:
    """Index upper_computer/backend/ into INDEX.md & GLOBAL_SYMBOL_INDEX and verify declared @exports against AST."""
    errors: List[str] = []
    rows: List[str] = []
    bdir = upper_dir / "backend"
    if not bdir.exists():
        return errors, rows
    for py in sorted(bdir.rglob("*.py")):
        if "__pycache__" in str(py):
            continue
        rel = py.relative_to(upper_dir).as_posix()
        src = py.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src, filename=f"upper_computer/{rel}")
        except SyntaxError as exc:
            errors.append(f"[upper_computer] {rel}: SyntaxError: {exc}")
            continue
        meta = parse_header(src.splitlines())
        defined = extract_ast_symbols(tree)
        if "exports" in meta:
            ghost = [sym for sym in _parse_export_tokens(meta["exports"]) if sym not in defined]
            if ghost:
                errors.append(f"[upper_computer] {rel}: @exports missing from AST: {', '.join(ghost)}")
            exp_str = meta["exports"]
        else:
            pub = [
                n.name for n in tree.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not n.name.startswith("_")
            ]
            exp_str = ", ".join(pub[:12]) if pub else "-"
        brief = meta.get("brief") or (ast.get_docstring(tree) or "-").splitlines()[0][:90]
        exp_col = "-" if py.name == "__init__.py" else exp_str
        rows.append(f"{rel} | {brief} | {exp_col}")
    return errors, rows


def audit_lower_py38(lower_dir: pathlib.Path) -> List[str]:
    """Ensure top-level lower_computer entrypoints outside src/ also pass Python 3.8 AST & runtime hazard rules."""
    errors: List[str] = []
    if not lower_dir.exists():
        return errors
    for py in sorted(lower_dir.glob("*.py")):
        src = py.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src, filename=f"lower_computer/{py.name}", feature_version=(3, 8))
        except SyntaxError as exc:
            errors.append(f"[lower_computer] {py.name}: Python 3.8 SyntaxError: {exc}")
            continue
        for hz in _find_py38_runtime_hazards(tree):
            errors.append(f"[lower_computer] {py.name}: {hz}")
    return errors


def audit_tests_hygiene(tests_dir: pathlib.Path) -> List[str]:
    """Enforce <= 200 lines and AST-based anti-fake-mock rules on ai_execution_plan/tests/*.py."""
    errors: List[str] = []
    if not tests_dir.exists():
        return errors
    for py in sorted(tests_dir.glob("*.py")):
        src = py.read_text(encoding="utf-8")
        lines = src.splitlines()
        if len(lines) > MAX_TEST_LINES:
            errors.append(f"[tests] {py.name}: {len(lines)} lines > {MAX_TEST_LINES}")
        try:
            tree = ast.parse(src, filename=str(py))
        except SyntaxError as exc:
            errors.append(f"[tests] {py.name}: SyntaxError: {exc}")
            continue
        for hit in _find_forbidden_mocks(tree):
            errors.append(f"[tests] {py.name}: forbidden fake-mock ({hit}; use outer-boundary fake instead)")
    return errors


def audit_ruff_static(repo_root: pathlib.Path) -> List[str]:
    """Run ruff fatal-error check across the codebase; fail fast if ruff is unavailable."""
    ruff_cmd = resolve_ruff_cmd()
    if not ruff_cmd:
        return ["[L1 RUFF FAIL] ruff is not installed (neither on PATH nor importable via python -m ruff)."]
    targets = [
        str(repo_root / p)
        for p in ("upper_computer/src", "upper_computer/backend", "lower_computer", "ai_execution_plan/tests")
        if (repo_root / p).exists()
    ]
    proc = subprocess.run(
        [*ruff_cmd, "check", "--select", "F821,F822,F823,F601,F602,E9", "--output-format", "concise", *targets],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=20.0,
        check=False,
    )
    if proc.returncode == 0:
        return []
    return [f"[ruff] {ln}" for ln in (proc.stdout or proc.stderr).splitlines() if ln.strip() and not ln.startswith("Found ")]


def audit_forbidden_terms(repo_root: pathlib.Path) -> List[str]:
    errors: List[str] = []
    for folder in ("upper_computer", "lower_computer", "scripts"):
        base = repo_root / folder
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or "__pycache__" in str(path) or path.suffix.lower() not in {".py", ".ps1", ".sh"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for term in FORBIDDEN_TERMS:
                if term in text:
                    errors.append(f"[forbidden-term] {path.relative_to(repo_root).as_posix()}: contains '{term}'")
    return errors


def main() -> int:
    repo_root = pathlib.Path(__file__).resolve().parents[1]
    all_errors: List[str] = []
    project_indexes: List[Tuple[str, pathlib.Path, List[str]]] = []
    global_rows: List[str] = ["# Global Dual-Project Symbol Index (AST-Verified Fast Lookup)", ""]

    for proj_name, py_ver in (("upper_computer", None), ("lower_computer", (3, 8))):
        proj_dir = repo_root / proj_name
        if not proj_dir.exists():
            all_errors.append(f"Missing project directory: {proj_name}")
            continue
        errs, rows = audit_project_hygiene(proj_dir, py_feature_version=py_ver)
        all_errors.extend(errs)
        if proj_name == "upper_computer":
            b_errs, b_rows = audit_backend_index(proj_dir)
            all_errors.extend(b_errs)
            rows = rows + b_rows
        project_indexes.append((proj_name, proj_dir / ".agent_workspace" / "INDEX.md", rows))
        global_rows.append(f"## {proj_name} ({len(rows)} modules)")
        global_rows.extend(f"{proj_name}/{r}" for r in rows)
        global_rows.append("")

    all_errors.extend(audit_lower_py38(repo_root / "lower_computer"))
    all_errors.extend(audit_tests_hygiene(repo_root / "ai_execution_plan" / "tests"))
    all_errors.extend(audit_ruff_static(repo_root))
    all_errors.extend(audit_forbidden_terms(repo_root))

    if all_errors:
        for e in truncate_head_tail(all_errors, MAX_ERROR_LINES):
            print(f"[CLOSURE ERROR] {e}", file=sys.stderr)
        return 1

    # Write all INDEX.md files and GLOBAL_SYMBOL_INDEX.md atomically ONLY after every check passes
    for proj_name, index_path, rows in project_indexes:
        index_path.parent.mkdir(parents=True, exist_ok=True)
        header = [f"# {proj_name} Module Index (AST-Verified)", "", "Format: `path | brief | exported_symbols`", ""]
        index_path.write_text("\n".join(header + rows) + "\n", encoding="utf-8")

    global_idx = repo_root / "ai_execution_plan" / "GLOBAL_SYMBOL_INDEX.md"
    global_idx.write_text("\n".join(global_rows) + "\n", encoding="utf-8")
    print("[CLOSURE OK] Hygiene, AST @exports, backend index, Py3.8 runtime, ruff F/E9 & AST anti-mock passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
