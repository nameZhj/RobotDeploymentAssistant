# @file: src/config/github_log_client.py
# @brief: Stdlib Gitea/GitHub REST Contents uploader for lower-computer fallback log reporting.
# @exports: GithubLogConfig, load_github_log_config, save_github_log_config, GithubLogUploader

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from src.config.git_http_pusher import push_file_via_git_http

_DEFAULT_API_BASE = "http://180.201.6.137:3000"
_DEFAULT_REPO = "zanghongjie/log"
_DEFAULT_BRANCH = "master"
_DEFAULT_TOKEN = "268f5028759188691ef569af48b268a07d732b2d"
_README_INIT = (
    "# RobotDeploymentAssistant Automated Diagnostic Logs\n\n"
    "Lightweight, deduplicated, AI-readable Markdown logs:\n"
    "- `RobotLog/incidents/YYYY-MM-DD/`: Error incident snapshots triggered on faults/failures.\n"
    "- `RobotLog/periodic/YYYY-MM-DD/`: 8-hour periodic fleet/robot health summaries.\n"
)


@dataclass
class GithubLogConfig:
    """Configuration for Gitea/GitHub REST log uploads."""

    enabled: bool = True
    token: str = _DEFAULT_TOKEN
    api_base: str = _DEFAULT_API_BASE
    repo: str = _DEFAULT_REPO
    branch: str = _DEFAULT_BRANCH
    periodic_hours: float = 8.0

    def public_dict(self) -> Dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "api_base": self.api_base,
            "repo": self.repo,
            "branch": self.branch,
            "periodic_hours": float(self.periodic_hours),
            "has_token": bool(self.token.strip()),
        }


def _parse_bool(val: Any, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    s = str(val or "").strip().lower()
    return True if s in ("1", "true", "yes", "on") else (False if s in ("0", "false", "no", "off") else default)


def _read_local_token_file(cache_dir: Path) -> str:
    c_dir = Path(cache_dir)
    for name in ("gitea_log_token.local", "github_log_token.local"):
        for cand in (c_dir / name, c_dir.parent / name):
            if cand.exists():
                try:
                    for ln in cand.read_text(encoding="utf-8").splitlines():
                        tok = ln.strip()
                        if tok and not tok.startswith("#"):
                            return tok
                except Exception:
                    pass
    return ""


def load_github_log_config(cache_dir: Path) -> GithubLogConfig:
    """Load config from runtime JSON and apply local token file & environment variable overrides."""
    raw: Dict[str, Any] = {}
    cfg_file = Path(cache_dir) / "github_log_config.json"
    if cfg_file.exists():
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except Exception:
            pass
    env_tok = (os.environ.get("GITEA_LOG_TOKEN") or os.environ.get("GITHUB_LOG_TOKEN") or "").strip()
    local_tok = _read_local_token_file(Path(cache_dir))
    env_base = (os.environ.get("GITEA_LOG_URL") or os.environ.get("LOG_GIT_API_BASE") or "").strip()
    env_repo = (os.environ.get("GITEA_LOG_REPO") or os.environ.get("GITHUB_LOG_REPO") or "").strip()
    env_br = (os.environ.get("GITEA_LOG_BRANCH") or os.environ.get("GITHUB_LOG_BRANCH") or "").strip()
    env_en = os.environ.get("GITHUB_LOG_ENABLED", "")
    env_hrs = os.environ.get("GITHUB_LOG_PERIODIC_HOURS", "").strip()
    try:
        hrs = max(0.5, min(72.0, float(env_hrs or raw.get("periodic_hours") or 8.0)))
    except (ValueError, TypeError):
        hrs = 8.0
    return GithubLogConfig(
        enabled=_parse_bool(env_en, _parse_bool(raw.get("enabled"), True)) if env_en else _parse_bool(raw.get("enabled"), True),
        token=(env_tok or local_tok or str(raw.get("token") or "").strip() or _DEFAULT_TOKEN),
        api_base=(env_base or str(raw.get("api_base") or _DEFAULT_API_BASE).strip() or _DEFAULT_API_BASE).rstrip("/"),
        repo=(env_repo or str(raw.get("repo") or _DEFAULT_REPO).strip() or _DEFAULT_REPO),
        branch=(env_br or str(raw.get("branch") or _DEFAULT_BRANCH).strip() or _DEFAULT_BRANCH),
        periodic_hours=hrs,
    )


def save_github_log_config(cache_dir: Path, data: Dict[str, Any]) -> GithubLogConfig:
    """Persist config to runtime JSON while preserving existing token unless replaced or explicitly cleared."""
    cfg_file = Path(cache_dir) / "github_log_config.json"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    prev = load_github_log_config(cache_dir)
    inc_tok = data.get("token")
    if bool(data.get("clear_token", False)):
        token = ""
    elif inc_tok is not None and str(inc_tok).strip():
        token = str(inc_tok).strip()
    else:
        token = prev.token
    try:
        hrs = max(0.5, min(72.0, float(data.get("periodic_hours", prev.periodic_hours))))
    except (ValueError, TypeError):
        hrs = prev.periodic_hours
    cfg = GithubLogConfig(
        enabled=_parse_bool(data.get("enabled"), prev.enabled) if "enabled" in data else prev.enabled,
        token=token,
        api_base=str(data.get("api_base") or prev.api_base).strip().rstrip("/") or _DEFAULT_API_BASE,
        repo=str(data.get("repo") or prev.repo).strip() or _DEFAULT_REPO,
        branch=str(data.get("branch") or prev.branch).strip() or _DEFAULT_BRANCH,
        periodic_hours=hrs,
    )
    cfg_file.write_text(json.dumps(asdict(cfg), ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


class GithubLogUploader:
    """Minimal stdlib Gitea v1 / GitHub REST API client supporting branch bootstrap and UTF-8 Markdown uploads."""

    def __init__(self, cfg: GithubLogConfig, timeout_s: float = 8.0) -> None:
        self.cfg = cfg
        self._timeout_s = max(2.0, float(timeout_s))
        self._branch_ready = False
        self._is_github = "api.github.com" in (cfg.api_base or "").lower()

    def is_configured(self) -> bool:
        return bool(self.cfg.enabled and self.cfg.token.strip() and "/" in self.cfg.repo)

    def _base_prefix(self) -> str:
        base = (self.cfg.api_base or _DEFAULT_API_BASE).strip().rstrip("/")
        if self._is_github:
            return base
        return base if base.endswith("/api/v1") else f"{base}/api/v1"

    def _api(self, method: str, endpoint: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[int, Any, str]:
        url = f"{self._base_prefix()}{endpoint}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        tok = self.cfg.token.strip()
        headers = {
            "Authorization": f"Bearer {tok}" if self._is_github else f"token {tok}",
            "Accept": "application/vnd.github+json" if self._is_github else "application/json",
            "User-Agent": "RobotDeploymentAssistant-LogReporter",
        }
        if self._is_github:
            headers["X-GitHub-Api-Version"] = "2022-11-28"
        if body is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=self._timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
                return int(resp.status), (json.loads(raw) if raw.strip() else {}), ""
        except urllib.error.HTTPError as ex:
            raw = ex.read().decode("utf-8", errors="ignore") if ex.fp is not None else ""
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except Exception:
                parsed = {}
            msg = str((parsed.get("message") if isinstance(parsed, dict) else "") or raw or f"HTTP {ex.code}")[:200]
            return int(ex.code), parsed, msg
        except Exception as ex:
            return 0, {}, str(ex)[:200]

    def ensure_logs_branch(self) -> Tuple[bool, str]:
        if not self.is_configured():
            return False, "未配置有效的 Gitea/Git 日志 Token 或仓库"
        if self._branch_ready:
            return True, "cached"
        repo, br_enc = self.cfg.repo.strip("/"), urllib.parse.quote(self.cfg.branch, safe="")
        if not self._is_github:
            st, _d, err = self._api("GET", f"/repos/{repo}/branches/{br_enc}")
            if st == 200:
                self._branch_ready = True
                return True, "exists"
            if st != 404:
                return False, f"检查 Gitea 分支 {self.cfg.branch} 失败 (HTTP {st}): {err}"
            st_r, d_r, err_r = self._api("GET", f"/repos/{repo}")
            if st_r != 200 or not isinstance(d_r, dict):
                return False, f"读取 Gitea 仓库失败 (HTTP {st_r}): {err_r}"
            if bool(d_r.get("empty")) or not d_r.get("default_branch"):
                self._branch_ready = True
                return True, "empty_repo_ready"
            st_c, _dc, err_c = self._api(
                "POST", f"/repos/{repo}/branches",
                {"new_branch_name": self.cfg.branch, "old_branch_name": str(d_r["default_branch"])},
            )
            if st_c in (200, 201, 409):
                self._branch_ready = True
                return True, "created" if st_c in (200, 201) else "exists"
            return False, f"创建 Gitea 分支失败 (HTTP {st_c}): {err_c}"

        st, _d, err = self._api("GET", f"/repos/{repo}/git/ref/heads/{br_enc}")
        if st == 200:
            self._branch_ready = True
            return True, "exists"
        if st != 404:
            return False, f"检查分支 {self.cfg.branch} 失败 (HTTP {st}): {err}"
        st_b, d_b, err_b = self._api("POST", f"/repos/{repo}/git/blobs", {"content": _README_INIT, "encoding": "utf-8"})
        st_t, d_t, err_t = self._api("POST", f"/repos/{repo}/git/trees", {"tree": [{"path": "RobotLog/README.md", "mode": "100644", "type": "blob", "sha": d_b.get("sha", "")}]}) if st_b in (200, 201) else (st_b, {}, err_b)
        st_c, d_c, err_c = self._api("POST", f"/repos/{repo}/git/commits", {"message": "chore(log): init orphan logs branch", "tree": d_t.get("sha", ""), "parents": []}) if st_t in (200, 201) else (st_t, {}, err_t)
        st_r, _dr, err_r = self._api("POST", f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{self.cfg.branch}", "sha": d_c.get("sha", "")}) if st_c in (200, 201) else (st_c, {}, err_c)
        if st_r in (200, 201) or (st_r == 422 and "already exists" in err_r.lower()):
            self._branch_ready = True
            return True, "created"
        return False, f"初始化分支失败 (HTTP {st_r}): {err_r}"

    def upload_markdown(self, repo_path: str, content: str, commit_message: str) -> Tuple[bool, str]:
        ok_br, br_msg = self.ensure_logs_branch()
        if not ok_br:
            return False, br_msg
        repo, clean_path = self.cfg.repo.strip("/"), repo_path.lstrip("/")
        if not self._is_github:
            clone_url = f"{self.cfg.api_base.rstrip('/')}/{repo}.git"
            username = repo.split("/", 1)[0]
            return push_file_via_git_http(
                clone_url, username, self.cfg.token.strip(), self.cfg.branch,
                clean_path, content, commit_message, timeout_s=max(10.0, self._timeout_s),
            )
        path_enc, br_enc = urllib.parse.quote(clean_path, safe="/"), urllib.parse.quote(self.cfg.branch, safe="")
        st_g, d_g, _err_g = self._api("GET", f"/repos/{repo}/contents/{path_enc}?ref={br_enc}")
        existing_sha = str(d_g.get("sha") or "") if (st_g == 200 and isinstance(d_g, dict)) else ""
        payload: Dict[str, Any] = {
            "message": commit_message[:120],
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
            "branch": self.cfg.branch,
        }
        if existing_sha:
            payload["sha"] = existing_sha
        method = "PUT" if (self._is_github or existing_sha) else "POST"
        st_p, d_p, err_p = self._api(method, f"/repos/{repo}/contents/{path_enc}", payload)
        if st_p in (200, 201):
            c_obj = d_p.get("content") if isinstance(d_p, dict) else None
            html_url = str((c_obj or {}).get("html_url") or clean_path)
            return True, html_url
        if st_p == 409:
            self._branch_ready = False
        return False, f"上传 {clean_path} 失败 (HTTP {st_p}): {err_p}"
