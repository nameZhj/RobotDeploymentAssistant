# @file: scripts/publish_github_release.py
# @brief: Stream-upload packaged ChoreoNexus Windows installer to GitHub Releases.
# @exports: read_app_version, detect_github_repo, resolve_github_token, compute_sha256_and_size, publish_release, main

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Dict, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

CHUNK_SIZE = 1024 * 1024
DEFAULT_OWNER = "nameZhj"
DEFAULT_REPO = "RobotDeploymentAssistant"


def _ensure_utf8_stdio() -> None:
    """Ensure stdout/stderr emit UTF-8 so Chinese messages never garble on Windows."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def read_app_version(iss_path: Path) -> str:
    """Parse MyAppVersion from Inno Setup script; return '2.0.0' if missing."""
    if iss_path.is_file():
        text = iss_path.read_text(encoding="utf-8", errors="replace")
        m = re.search(r'^\s*#define\s+MyAppVersion\s+"([^"]+)"', text, re.MULTILINE)
        if m:
            return m.group(1).strip()
    return "2.0.0"


def detect_github_repo(work_dir: Path) -> Tuple[str, str]:
    """Parse GitHub owner/repo from git remote 'origin' URL."""
    try:
        out = subprocess.check_output(
            ["git", "remote", "get-url", "origin"],
            cwd=str(work_dir),
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        m = re.search(r"github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?$", out)
        if m:
            return m.group(1), m.group(2)
    except Exception:
        pass
    return DEFAULT_OWNER, DEFAULT_REPO


def _detect_target_branch(work_dir: Path) -> str:
    try:
        branch = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(work_dir),
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if branch and branch != "HEAD":
            return branch
    except Exception:
        pass
    return "main"


def resolve_github_token() -> str:
    """Resolve GitHub token from env vars or Git Credential Manager without printing it."""
    for env_key in ("GH_TOKEN", "GITHUB_TOKEN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    for interactive in (False, True):
        cmd = ["git"] + ([] if interactive else ["-c", "credential.interactive=never"]) + ["credential", "fill"]
        try:
            proc = subprocess.run(
                cmd,
                input="protocol=https\nhost=github.com\n\n",
                text=True,
                capture_output=True,
                check=False,
            )
            for line in proc.stdout.splitlines():
                if line.startswith("password="):
                    tok = line.split("=", 1)[1].strip()
                    if tok:
                        return tok
        except Exception:
            pass
    raise RuntimeError("未检测到 GitHub 凭据（请配置 Git Credential Manager 或设置 GH_TOKEN / GITHUB_TOKEN 环境变量）")


def compute_sha256_and_size(path: Path) -> Tuple[str, int]:
    """Compute SHA-256 hex digest and byte length using 1 MB streaming chunks."""
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def _api_request(method: str, path: str, token: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, Any]]:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "RobotDeploymentAssistant",
    }
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(f"https://api.github.com{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw else {}
        except Exception:
            body = {"raw": raw}
        return err.code, body


def _upload_asset_streaming(owner: str, repo: str, release_id: int, asset_path: Path, size: int, token: str) -> Dict[str, Any]:
    conn = http.client.HTTPSConnection("uploads.github.com", timeout=300)
    try:
        qname = urllib.parse.quote(asset_path.name)
        conn.putrequest("POST", f"/repos/{owner}/{repo}/releases/{release_id}/assets?name={qname}")
        conn.putheader("Authorization", f"Bearer {token}")
        conn.putheader("Accept", "application/vnd.github+json")
        conn.putheader("X-GitHub-Api-Version", "2022-11-28")
        conn.putheader("User-Agent", "RobotDeploymentAssistant")
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(size))
        conn.endheaders()
        sent = 0
        total_mb = size / (1024 * 1024)
        with asset_path.open("rb") as fh:
            while True:
                chunk = fh.read(CHUNK_SIZE)
                if not chunk:
                    break
                conn.send(chunk)
                sent += len(chunk)
                pct = (sent * 100.0 / size) if size > 0 else 100.0
                print(f"\r[上传进度] {pct:5.1f}% ({sent / (1024 * 1024):.1f} / {total_mb:.1f} MB)", end="", flush=True)
        print()
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        if resp.status not in (200, 201):
            raise RuntimeError(f"上传附件失败: HTTP {resp.status} {raw}")
        return json.loads(raw)
    finally:
        conn.close()


def publish_release(
    owner: str,
    repo: str,
    tag: str,
    target_branch: str,
    installer_path: Path,
    extra_notes: str = "",
) -> int:
    """Create or update GitHub Release for `tag` and upload `installer_path`."""
    if not installer_path.is_file():
        raise FileNotFoundError(f"未找到安装包文件: {installer_path}")
    sha256, size = compute_sha256_and_size(installer_path)
    size_mb = size / (1024 * 1024)
    token = resolve_github_token()

    rel_name = f"ChoreoNexus {tag}"
    body = (
        f"## ChoreoNexus 上位机 Windows 安装包 ({tag})\n\n"
        f"- **安装包文件**: `{installer_path.name}`\n"
        f"- **文件大小**: {size_mb:.2f} MB ({size:,} bytes)\n"
        f"- **SHA-256**: `{sha256}`\n"
    )
    if extra_notes.strip():
        body += f"\n### 更新说明\n{extra_notes.strip()}\n"

    code, rel = _api_request("GET", f"/repos/{owner}/{repo}/releases/tags/{tag}", token)
    if code == 404:
        print(f"[信息] 正在创建 GitHub Release {tag}（目标分支: {target_branch}）...")
        code, rel = _api_request(
            "POST",
            f"/repos/{owner}/{repo}/releases",
            token,
            {"tag_name": tag, "target_commitish": target_branch, "name": rel_name, "body": body, "draft": False, "prerelease": False},
        )
        if code not in (200, 201):
            raise RuntimeError(f"创建 Release 失败: HTTP {code} {rel}")
    elif code == 200:
        print(f"[信息] 复用已有 Release {tag}，更新发布说明并替换同名安装包...")
        _api_request("PATCH", f"/repos/{owner}/{repo}/releases/{rel['id']}", token, {"name": rel_name, "body": body})
        for asset in rel.get("assets", []):
            if asset.get("name") == installer_path.name:
                del_code, del_body = _api_request("DELETE", f"/repos/{owner}/{repo}/releases/assets/{asset['id']}", token)
                if del_code not in (200, 204):
                    raise RuntimeError(f"删除旧附件失败: HTTP {del_code} {del_body}")
    else:
        raise RuntimeError(f"查询 Release 失败: HTTP {code} {rel}")

    print(f"[信息] 正在上传 {installer_path.name}（{size_mb:.2f} MB）到 {owner}/{repo}...")
    _upload_asset_streaming(owner, repo, int(rel["id"]), installer_path, size, token)

    v_code, v_rel = _api_request("GET", f"/repos/{owner}/{repo}/releases/tags/{tag}", token)
    if v_code != 200:
        raise RuntimeError(f"上传后回查 Release 失败: HTTP {v_code} {v_rel}")
    uploaded = next((a for a in v_rel.get("assets", []) if a.get("name") == installer_path.name), None)
    if uploaded is None or uploaded.get("state") != "uploaded" or int(uploaded.get("size", -1)) != size:
        raise RuntimeError(f"附件校验失败: {uploaded}")

    print("[成功] 安装包已成功发布到 GitHub Releases！")
    print(f"  Release 页面: {v_rel['html_url']}")
    print(f"  安装包直链  : {uploaded['browser_download_url']}")
    print(f"  文件大小    : {uploaded['size']} 字节（{size_mb:.2f} MB）")
    print(f"  SHA-256     : {sha256}")
    return 0


def main() -> int:
    _ensure_utf8_stdio()
    upper_dir = Path(__file__).resolve().parents[1]
    version = read_app_version(upper_dir / "installer" / "ChoreoNexus.iss")
    default_owner, default_repo = detect_github_repo(upper_dir)

    parser = argparse.ArgumentParser(description="将 ChoreoNexus Windows 安装包发布到 GitHub Releases")
    parser.add_argument("--tag", default=f"v{version}", help=f"Release 标签名（默认: v{version}）")
    parser.add_argument("--installer", default=str(upper_dir / "dist_installer" / f"ChoreoNexus_Setup_{version}.exe"), help="安装包 .exe 文件路径")
    parser.add_argument("--repo", default=f"{default_owner}/{default_repo}", help=f"GitHub 仓库 owner/repo（默认: {default_owner}/{default_repo}）")
    parser.add_argument("--target", default=_detect_target_branch(upper_dir), help="新建标签指向的分支名（默认当前分支）")
    parser.add_argument("--notes", default="", help="可选的中文更新说明")
    args = parser.parse_args()

    if "/" not in args.repo:
        raise ValueError(f"--repo 格式应为 owner/repo，收到: {args.repo}")
    owner, repo = args.repo.split("/", 1)
    return publish_release(owner.strip(), repo.strip(), args.tag.strip(), args.target.strip(), Path(args.installer), args.notes)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        raise SystemExit(1)
