#!/usr/bin/env bash
set -euo pipefail

# On-robot lower_computer-only pull & zero-container-restart deploy -> vsis_g1.
REPO_URL="https://github.com/nameZhj/RobotDeploymentAssistant.git"
BRANCH="main"
CONTAINER="vsis_g1"
PORT=8090
BRIDGE_PORT=8091
INSTALL_DIR="/opt/vsis_lower_computer"
BRIDGE_DIR="/opt/vsis_lower_host_bridge"
SYNC_DIR="/opt/vsis_lower_sync"
BIN_LINK="/usr/local/bin/vsis-lower-update"
MOTION_UDP_HOST="127.0.0.1"
MOTION_UDP_PORT=8899
MOTION_UDP_SRC_IP="127.0.0.1"
MOTION_UDP_SRC_PORT=8900
SKIP_HOST_BRIDGE=0
IF_CHANGED=0
FORCE_DEPLOY=0
ACTION="deploy"
TIMER_INTERVAL=120

usage() {
  cat <<'EOF'
Usage: robot_auto_deploy.sh [OPTIONS]
  --repo <url>              Git repository URL (default: GitHub RobotDeploymentAssistant)
  --branch <name|auto>      Branch to pull (default: main; 'auto' tries main then master)
  --container <name>        Target running Docker container (default: vsis_g1)
  --port <port>             Lower computer HTTP port (default: 8090)
  --bridge-port <port>      Host loopback bridge port (default: 8091)
  --skip-host-bridge        Do not deploy/restart host Wi-Fi loopback bridge
  --if-changed              Deploy only if lower_computer tree changed and robot is idle
  --force                   Force deploy even if lower_computer tree hash is unchanged
  --bootstrap [secs]        One-shot pull+deploy, install vsis-lower-update, and enable Plan B timer
  --setup-auth              Interactively (or via GIT_USER/GIT_TOKEN) store repo credentials (chmod 600)
  --install-timer [secs]    Install systemd timer polling --if-changed every N seconds (default: 120)
  --uninstall-timer         Stop, disable, and remove the auto-deploy systemd service & timer
  -h, --help                Show this help message
EOF
}

ORIG_ARGS=("$@")
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo) REPO_URL="$2"; shift 2 ;;
    --branch) BRANCH="$2"; shift 2 ;;
    --container) CONTAINER="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --bridge-port) BRIDGE_PORT="$2"; shift 2 ;;
    --skip-host-bridge) SKIP_HOST_BRIDGE=1; shift ;;
    --if-changed) IF_CHANGED=1; shift ;;
    --force) FORCE_DEPLOY=1; shift ;;
    --setup-auth) ACTION="setup_auth"; shift ;;
    --bootstrap)
      ACTION="bootstrap"
      FORCE_DEPLOY=1
      if [[ $# -ge 2 && "$2" =~ ^[0-9]+$ ]]; then
        TIMER_INTERVAL="$2"; shift 2
      else
        shift
      fi
      ;;
    --install-timer)
      ACTION="install_timer"
      if [[ $# -ge 2 && "$2" =~ ^[0-9]+$ ]]; then
        TIMER_INTERVAL="$2"; shift 2
      else
        shift
      fi
      ;;
    --uninstall-timer) ACTION="uninstall_timer"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[ERROR] Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  if [[ -f "$0" ]]; then
    exec sudo -E bash "$0" "${ORIG_ARGS[@]}"
  fi
  echo "[ERROR] Please run as root (sudo)." >&2
  exit 2
fi

mkdir -p "$SYNC_DIR"
CRED_FILE="$SYNC_DIR/.git-credentials"
TREE_FILE="$SYNC_DIR/last_deployed_tree"
REPO_DIR="$SYNC_DIR/repo"
API_STAGE_DIR="$SYNC_DIR/api_stage"
LOCK_FILE="/var/lock/vsis_lower_auto_deploy.lock"

git_cmd() {
  local extra=()
  if [[ -f "$CRED_FILE" ]]; then
    extra+=(-c "credential.helper=store --file=$CRED_FILE")
  fi
  GIT_TERMINAL_PROMPT="${GIT_TERMINAL_PROMPT:-0}" git "${extra[@]}" "$@"
}

refresh_global_symlink() {
  if [[ -f "$SYNC_DIR/robot_auto_deploy.sh" ]]; then
    chmod 0755 "$SYNC_DIR/robot_auto_deploy.sh"
    mkdir -p "$(dirname "$BIN_LINK")"
    ln -sf "$SYNC_DIR/robot_auto_deploy.sh" "$BIN_LINK"
  fi
}

setup_auth() {
  local guser="${GIT_USER:-}"
  local gtoken="${GIT_TOKEN:-}"
  if [[ -z "$guser" ]]; then
    read -r -p "请输入 Git 仓库用户名 (REPO=${REPO_URL}): " guser
  fi
  if [[ -z "$gtoken" ]]; then
    read -r -s -p "请输入 Git 访问令牌 (Access Token / 密码): " gtoken
    echo ""
  fi
  if [[ -z "$guser" || -z "$gtoken" ]]; then
    echo "[ERROR] 用户名或令牌不能为空。" >&2
    exit 2
  fi
  python3 - "$REPO_URL" "$guser" "$gtoken" "$CRED_FILE" <<'PY'
import pathlib, sys, urllib.parse
url, user, token, out_path = sys.argv[1:5]
p = urllib.parse.urlparse(url)
host = p.netloc
u = urllib.parse.quote(user, safe="")
t = urllib.parse.quote(token, safe="")
line = f"{p.scheme or 'https'}://{u}:{t}@{host}\n"
dst = pathlib.Path(out_path)
dst.parent.mkdir(parents=True, exist_ok=True)
existing = [ln for ln in (dst.read_text(encoding="utf-8").splitlines() if dst.exists() else []) if host not in ln and ln.strip()]
existing.append(line.strip())
dst.write_text("\n".join(existing) + "\n", encoding="utf-8")
dst.chmod(0o600)
PY
  chmod 600 "$CRED_FILE"
  echo "[OK] 凭据已安全保存至 $CRED_FILE (权限 600)"
}

install_timer() {
  local self_target="$SYNC_DIR/robot_auto_deploy.sh"
  if [[ -f "$0" && "$(readlink -f "$0")" != "$(readlink -f "$self_target" 2>/dev/null || echo "$self_target")" ]]; then
    tr -d '\r' <"$0" >"${self_target}.tmp"
    chmod 0755 "${self_target}.tmp"
    mv "${self_target}.tmp" "$self_target"
  elif [[ ! -f "$self_target" ]]; then
    echo "[ERROR] Cannot locate script at $self_target; pass --bootstrap when piping over stdin." >&2
    exit 2
  fi
  refresh_global_symlink
  local bridge_arg=""
  [[ "$SKIP_HOST_BRIDGE" -eq 1 ]] && bridge_arg=" --skip-host-bridge"
  cat >/etc/systemd/system/vsis-lower-auto-deploy.service <<EOF
[Unit]
Description=VSIS Lower Computer Auto Git Pull & Deploy
After=network-online.target docker.service vsis-lower-computer.service
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/bin/bash $self_target --repo "$REPO_URL" --branch "$BRANCH" --container "$CONTAINER" --port $PORT --bridge-port $BRIDGE_PORT$bridge_arg --if-changed
EOF
  cat >/etc/systemd/system/vsis-lower-auto-deploy.timer <<EOF
[Unit]
Description=Periodic Lower Computer Auto Deploy (${TIMER_INTERVAL}s)

[Timer]
OnBootSec=45s
OnUnitActiveSec=${TIMER_INTERVAL}s
AccuracySec=10s
Persistent=false

[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  systemctl enable --now vsis-lower-auto-deploy.timer
  echo "[OK] 已启用方案 B 自动拉取部署定时器 vsis-lower-auto-deploy.timer (每 ${TIMER_INTERVAL}s 检查 $REPO_URL)"
  echo "[OK] 手动一行命令立即拉取部署: sudo vsis-lower-update"
}

uninstall_timer() {
  systemctl disable --now vsis-lower-auto-deploy.timer >/dev/null 2>&1 || true
  rm -f /etc/systemd/system/vsis-lower-auto-deploy.timer /etc/systemd/system/vsis-lower-auto-deploy.service
  systemctl daemon-reload
  echo "[OK] 已卸载自动同步定时器 vsis-lower-auto-deploy.timer (保留手动命令 sudo vsis-lower-update)"
}

if [[ "$ACTION" == "setup_auth" ]]; then
  setup_auth
  exit 0
fi

lock_held_by_deploy_process() {
  python3 - "$LOCK_FILE" "$$" <<'PY'
import os, pathlib, sys
lock_path = pathlib.Path(sys.argv[1])
self_pid = int(sys.argv[2])
try:
    st = lock_path.stat()
    target = (st.st_dev, st.st_ino)
except OSError:
    sys.exit(1)

my_pid = os.getpid()
for entry in pathlib.Path("/proc").iterdir():
    if not entry.name.isdigit():
        continue
    pid = int(entry.name)
    if pid in (self_pid, my_pid):
        continue
    fd_dir = entry / "fd"
    try:
        fds = list(fd_dir.iterdir())
    except OSError:
        continue
    matched = False
    for fd in fds:
        try:
            fst = os.stat(fd)
            if (fst.st_dev, fst.st_ino) == target:
                matched = True
                break
        except OSError:
            continue
    if not matched:
        continue
    try:
        cmd = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="ignore")
    except OSError:
        cmd = ""
    if "robot_auto_deploy.sh" in cmd or "vsis-lower-update" in cmd:
        sys.exit(0)
sys.exit(1)
PY
}

acquire_deploy_lock() {
  exec 9>>"$LOCK_FILE"
  if flock -n 9; then
    printf '%s\n' "$$" >"$LOCK_FILE"
    return 0
  fi
  if lock_held_by_deploy_process; then
    if [[ "$IF_CHANGED" -eq 0 ]]; then
      echo "[INFO] 另一个部署/同步任务正在运行，等待最多 20s 后重试..."
      if flock -w 20 9; then
        printf '%s\n' "$$" >"$LOCK_FILE"
        return 0
      fi
      echo "[INFO] 另一个部署/同步任务仍在运行，请稍后重试。"
      exit 0
    fi
    echo "[INFO] 另一个部署/同步任务正在运行，本次跳过。"
    exit 0
  fi
  echo "[WARN] 检测到旧锁文件被非部署子进程残留占用，正在自动清理并继续执行..."
  exec 9>&-
  rm -f "$LOCK_FILE"
  exec 9>>"$LOCK_FILE"
  if flock -n 9; then
    printf '%s\n' "$$" >"$LOCK_FILE"
    return 0
  fi
  echo "[ERROR] 清理残留锁后仍无法获取部署锁 ($LOCK_FILE)。" >&2
  exit 1
}

acquire_deploy_lock

case "$ACTION" in
  install_timer) install_timer; exit 0 ;;
  uninstall_timer) uninstall_timer; exit 0 ;;
esac

resolve_branch() {
  if [[ "$BRANCH" != "auto" ]]; then
    echo "$BRANCH"
    return 0
  fi
  if command -v git >/dev/null 2>&1; then
    local refs=""
    if refs="$(git_cmd ls-remote --heads "$REPO_URL" 2>/dev/null)" && [[ -n "$refs" ]]; then
      if echo "$refs" | grep -qE $'\trefs/heads/main$'; then
        echo "main"; return 0
      elif echo "$refs" | grep -qE $'\trefs/heads/master$'; then
        echo "master"; return 0
      fi
    fi
  fi
  echo "main"
}

robot_is_busy_for_auto_restart() {
  python3 - "$PORT" <<'PY'
import json, sys, urllib.request
port = int(sys.argv[1])
try:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/api/v1/health", timeout=2.0) as r:
        data = json.loads(r.read().decode("utf-8", errors="ignore") or "{}")
    auth = str(data.get("authority") or "FREE").upper()
    ms = str(data.get("motion_state") or "").upper()
    busy = (auth != "FREE") or (ms in ("DANCE", "DANCING", "NAV_ACTIVE"))
    sys.exit(0 if busy else 1)
except Exception:
    sys.exit(1)
PY
}

pull_lower_git_sparse() {
  local target_branch="$1"
  command -v git >/dev/null 2>&1 || return 1
  local need_clone=0
  if [[ ! -d "$REPO_DIR/.git" ]]; then
    need_clone=1
  else
    local cur_url=""
    cur_url="$(git -C "$REPO_DIR" remote get-url origin 2>/dev/null || true)"
    local is_sparse=""
    is_sparse="$(git -C "$REPO_DIR" config --bool core.sparseCheckout 2>/dev/null || true)"
    if [[ "$cur_url" != "$REPO_URL" || "$is_sparse" != "true" ]]; then
      need_clone=1
    fi
  fi

  if [[ "$need_clone" -eq 1 ]]; then
    rm -rf "$REPO_DIR"
    git_cmd clone --depth 1 --branch "$target_branch" --filter=blob:none --no-checkout "$REPO_URL" "$REPO_DIR" >/dev/null 2>&1 || { rm -rf "$REPO_DIR"; return 1; }
    if ! git -C "$REPO_DIR" sparse-checkout init --no-cone >/dev/null 2>&1; then
      git -C "$REPO_DIR" sparse-checkout init >/dev/null 2>&1 || { rm -rf "$REPO_DIR"; return 1; }
    fi
    git -C "$REPO_DIR" sparse-checkout set "/lower_computer/" "/scripts/robot_auto_deploy.sh" >/dev/null 2>&1 || { rm -rf "$REPO_DIR"; return 1; }
    git -C "$REPO_DIR" checkout -f HEAD >/dev/null 2>&1 || { rm -rf "$REPO_DIR"; return 1; }
  else
    git_cmd -C "$REPO_DIR" fetch --depth 1 --filter=blob:none origin "$target_branch" >/dev/null 2>&1 || return 1
    git -C "$REPO_DIR" sparse-checkout set "/lower_computer/" "/scripts/robot_auto_deploy.sh" >/dev/null 2>&1 || true
    git -C "$REPO_DIR" reset --hard FETCH_HEAD >/dev/null 2>&1 || return 1
  fi

  [[ -d "$REPO_DIR/lower_computer" ]] || return 1
  NEW_TREE="$(git -C "$REPO_DIR" rev-parse HEAD:lower_computer 2>/dev/null || true)"
  [[ -n "$NEW_TREE" ]] || return 1
  SRC_LOWER_DIR="$REPO_DIR/lower_computer"
  SRC_SCRIPT_FILE="$REPO_DIR/scripts/robot_auto_deploy.sh"
  return 0
}

pull_lower_github_api() {
  local target_branch="$1"
  local old_tree="${2:-}"
  local skip_if_same="$3"
  local tmp_stage="${API_STAGE_DIR}.tmp"
  rm -rf "$tmp_stage"
  mkdir -p "$tmp_stage"
  local tree_sha=""
  tree_sha="$(python3 - "$REPO_URL" "$target_branch" "$tmp_stage" "$CRED_FILE" "$old_tree" "$skip_if_same" <<'PY'
import base64, concurrent.futures, json, pathlib, re, sys, urllib.error, urllib.parse, urllib.request

repo_url, branch, stage_dir, cred_file, old_tree, skip_same = sys.argv[1:7]
m = re.search(r"github\.com[:/]([^/]+)/([^/.]+?)(?:\.git)?/?$", repo_url)
if not m:
    raise RuntimeError(f"非 GitHub 地址且本机 git 不支持 partial sparse-checkout: {repo_url}")
owner, repo = m.group(1), m.group(2)

headers = {"User-Agent": "VSIS-Lower-AutoDeploy/2.0", "Accept": "application/vnd.github+json"}
cred_p = pathlib.Path(cred_file)
if cred_p.is_file():
    parsed = urllib.parse.urlparse(repo_url)
    for ln in cred_p.read_text(encoding="utf-8", errors="ignore").splitlines():
        lp = urllib.parse.urlparse(ln.strip())
        if lp.hostname == parsed.hostname and lp.password:
            if lp.username:
                tok = base64.b64encode(f"{urllib.parse.unquote(lp.username)}:{urllib.parse.unquote(lp.password)}".encode()).decode()
                headers["Authorization"] = f"Basic {tok}"
            else:
                headers["Authorization"] = f"Bearer {urllib.parse.unquote(lp.password)}"
            break

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
api_url = f"https://api.github.com/repos/{owner}/{repo}/git/trees/{urllib.parse.quote(branch)}?recursive=1"
with opener.open(urllib.request.Request(api_url, headers=headers), timeout=15.0) as r:
    data = json.loads(r.read().decode("utf-8"))

tree_list = data.get("tree") or []
lower_sha = next((item.get("sha", "") for item in tree_list if item.get("path") == "lower_computer" and item.get("type") == "tree"), "")
if not lower_sha:
    raise RuntimeError("GitHub tree 中未找到 lower_computer 目录")
if skip_same == "1" and old_tree and lower_sha == old_tree:
    print(f"SKIP:{lower_sha}")
    sys.exit(0)

blobs = [
    item["path"] for item in tree_list
    if item.get("type") == "blob" and (item["path"].startswith("lower_computer/") or item["path"] == "scripts/robot_auto_deploy.sh")
]
raw_base = f"https://raw.githubusercontent.com/{owner}/{repo}/{urllib.parse.quote(branch)}/"
raw_headers = {k: v for k, v in headers.items() if k != "Accept"}
stage_root = pathlib.Path(stage_dir)

def _dl(rel_path: str) -> None:
    url = raw_base + urllib.parse.quote(rel_path)
    dst = stage_root / rel_path
    dst.parent.mkdir(parents=True, exist_ok=True)
    with opener.open(urllib.request.Request(url, headers=raw_headers), timeout=20.0) as resp:
        dst.write_bytes(resp.read())

with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
    futs = [pool.submit(_dl, p) for p in blobs]
    for fut in futs:
        fut.result()

print(lower_sha)
PY
)"
  if [[ "$tree_sha" == SKIP:* ]]; then
    rm -rf "$tmp_stage"
    NEW_TREE="${tree_sha#SKIP:}"
    echo "SKIP_UNCHANGED"
    return 0
  fi
  rm -rf "$API_STAGE_DIR"
  mv "$tmp_stage" "$API_STAGE_DIR"
  NEW_TREE="$tree_sha"
  SRC_LOWER_DIR="$API_STAGE_DIR/lower_computer"
  SRC_SCRIPT_FILE="$API_STAGE_DIR/scripts/robot_auto_deploy.sh"
}

TARGET_BRANCH="$(resolve_branch)"
OLD_TREE="$(cat "$TREE_FILE" 2>/dev/null || true)"
SRC_LOWER_DIR=""
SRC_SCRIPT_FILE=""
NEW_TREE=""
SKIP_IF_SAME=0
[[ "$IF_CHANGED" -eq 1 && "$FORCE_DEPLOY" -eq 0 ]] && SKIP_IF_SAME=1

priority_check_and_heal_autostart() {
  local cont_meta=""
  cont_meta="$(docker inspect -f '{{.State.Running}}|{{.HostConfig.RestartPolicy.Name}}' "$CONTAINER" 2>/dev/null || echo 'MISSING|')"
  local c_running="${cont_meta%%|*}"
  local c_policy="${cont_meta##*|}"
  if [[ "$c_running" == "MISSING" ]]; then
    echo "[ERROR] 目标容器 $CONTAINER 不存在，遵守零重建原则中止。" >&2
    exit 3
  fi
  if [[ "${c_running,,}" != "true" ]]; then
    echo "[PRECHECK] 容器 $CONTAINER 当前未运行，正在主动启动..."
    docker start "$CONTAINER" >/dev/null
    sleep 2
  fi
  if [[ "$c_policy" != "unless-stopped" ]]; then
    docker update --restart=unless-stopped "$CONTAINER" >/dev/null 2>&1 || true
    c_policy="unless-stopped"
  fi

  local chk_out=""
  chk_out="$(docker exec "$CONTAINER" bash -c "
    test -x /docker_config/custom_startup.sh && grep -q start_in_container.sh /docker_config/custom_startup.sh && echo HOOK_OK || echo HOOK_MISSING
    python3 -c \"import urllib.request; o=urllib.request.build_opener(urllib.request.ProxyHandler({})); r=o.open('http://127.0.0.1:${PORT}/api/v1/health', timeout=2.0); print('HTTP_OK' if r.status==200 else 'HTTP_BAD')\" 2>/dev/null || echo HTTP_MISSING
  " 2>/dev/null || true)"
  local hook_st="MISSING"
  local http_st="DOWN"
  [[ "$chk_out" == *"HOOK_OK"* ]] && hook_st="OK"
  [[ "$chk_out" == *"HTTP_OK"* ]] && http_st="UP"
  echo "[0/6] 优先检验状态: 容器=${CONTAINER}(RestartPolicy=${c_policy}), 容器自启钩子=${hook_st}, 下位机:${PORT}=${http_st}"

  if [[ "$hook_st" != "OK" || "$http_st" != "UP" ]]; then
    if docker exec "$CONTAINER" test -x "${INSTALL_DIR}/ensure_container_autostart.sh" >/dev/null 2>&1; then
      docker exec "$CONTAINER" bash "${INSTALL_DIR}/ensure_container_autostart.sh" --port "$PORT" || true
    elif docker exec "$CONTAINER" test -x "${INSTALL_DIR}/start_in_container.sh" >/dev/null 2>&1; then
      docker exec "$CONTAINER" bash -c "mkdir -p /docker_config; if [ -f /docker_config/custom_startup.sh ]; then grep -q start_in_container.sh /docker_config/custom_startup.sh || printf '\n[ -x ${INSTALL_DIR}/start_in_container.sh ] && ${INSTALL_DIR}/start_in_container.sh --if-not-running &\n' >> /docker_config/custom_startup.sh; else printf '#!/bin/bash\nsleep 3\n[ -x ${INSTALL_DIR}/start_in_container.sh ] && ${INSTALL_DIR}/start_in_container.sh --if-not-running &\n[ -x /home/ubuntu/vsis_mimic_deploy/run_bg.sh ] && /home/ubuntu/vsis_mimic_deploy/run_bg.sh\n' > /docker_config/custom_startup.sh; fi; chmod +x /docker_config/custom_startup.sh; bash ${INSTALL_DIR}/start_in_container.sh --if-not-running --port ${PORT}" || true
    fi
  fi

  if [[ "$SKIP_HOST_BRIDGE" -eq 0 && -x "${BRIDGE_DIR}/start_host_bridge.sh" ]]; then
    if ! python3 -c "import urllib.request; o=urllib.request.build_opener(urllib.request.ProxyHandler({})); r=o.open('http://127.0.0.1:${BRIDGE_PORT}/internal/health', timeout=1.5); exit(0 if r.status==200 else 1)" >/dev/null 2>&1; then
      echo "[PRECHECK] 宿主机桥接 :${BRIDGE_PORT} 未运行，正在主动启动..."
      bash "${BRIDGE_DIR}/start_host_bridge.sh" 9>&- || true
    fi
  fi
}

priority_check_and_heal_autostart

echo "[1/6] 仅拉取下位机目录 lower_computer/ ($REPO_URL 分支: $TARGET_BRANCH)..."
if pull_lower_git_sparse "$TARGET_BRANCH"; then
  echo "[OK] Git 稀疏检出成功 (未下载 upper_computer 及安装包，tree=${NEW_TREE:0:12})"
else
  echo "[INFO] Git 稀疏部分克隆不可用，自动切换 GitHub 轻量 Tree API 仅拉取 lower_computer/..."
  API_OUT="$(pull_lower_github_api "$TARGET_BRANCH" "$OLD_TREE" "$SKIP_IF_SAME")"
  if [[ "$API_OUT" == "SKIP_UNCHANGED" ]]; then
    echo "[SKIP] lower_computer 无变更 (${NEW_TREE:0:12})，跳过重复部署。"
    exit 0
  fi
  echo "[OK] GitHub API 增量拉取成功 (仅 lower_computer/，tree=${NEW_TREE:0:12})"
fi

if [[ "$SKIP_IF_SAME" -eq 1 && -n "$OLD_TREE" && "$NEW_TREE" == "$OLD_TREE" ]]; then
  echo "[SKIP] lower_computer 无变更 (${NEW_TREE:0:12})，跳过重复部署。"
  exit 0
fi

if [[ "$SKIP_IF_SAME" -eq 1 ]] && robot_is_busy_for_auto_restart; then
  echo "[DEFER] 机器人当前正在执行演出/导航/遥控，本次推迟自动重启。"
  exit 0
fi

if [[ ! -d "$SRC_LOWER_DIR" ]]; then
  echo "[ERROR] 拉取的源码中未找到 lower_computer 目录。" >&2
  exit 3
fi

CONT_RUNNING="$(docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null || true)"
if [[ "${CONT_RUNNING,,}" != "true" ]]; then
  echo "[ERROR] 目标容器 $CONTAINER 未运行 (status=${CONT_RUNNING:-missing})，遵守零重建原则中止部署。" >&2
  exit 3
fi
echo "[2/6] 已确认容器 $CONTAINER 正在运行（不重建、不修改 /home/ubuntu/vsis_mimic_deploy 与 /opt/vsis_nav）"

TMP_TAR="/tmp/vsis_lower_sync_$$.tar.gz"
TMP_START_SH="/tmp/vsis_start_in_container_$$.sh"
TMP_BRIDGE_SH="/tmp/vsis_start_host_bridge_$$.sh"
cleanup() { rm -f "$TMP_TAR" "$TMP_START_SH" "$TMP_BRIDGE_SH"; exec 9>&- 2>/dev/null || true; }
trap cleanup EXIT

python3 - "$SRC_LOWER_DIR" "$TMP_TAR" <<'PY'
import io, pathlib, sys, tarfile
lower_root = pathlib.Path(sys.argv[1])
out_tar = pathlib.Path(sys.argv[2])
text_suffixes = {".py", ".sh", ".txt", ".md", ".yaml", ".yml", ".json", ".service"}
exclude_parts = {"__pycache__", ".pytest_cache", ".agent_workspace", "runtime_cache", "tests"}
cnt = 0
with tarfile.open(out_tar, "w:gz") as tf:
    for p in sorted(lower_root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(lower_root)
        if any(part in exclude_parts for part in rel.parts) or rel.suffix == ".pyc" or rel.name == "lower_computer.log":
            continue
        raw = p.read_bytes()
        if rel.suffix.lower() in text_suffixes:
            raw = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        ti = tarfile.TarInfo(name=rel.as_posix())
        ti.size = len(raw)
        ti.mode = 0o755 if rel.suffix == ".sh" else 0o644
        tf.addfile(ti, io.BytesIO(raw))
        cnt += 1
print(f"[3/6] 已打包 lower_computer ({cnt} 个文件, LF 换行已对齐)")
PY

if ! pgrep -af "${INSTALL_DIR}/main.py" >/dev/null 2>&1; then
  PORT_BUSY="$(ss -lun 2>/dev/null | grep -E ":${MOTION_UDP_SRC_PORT}\b" || true)"
  if [[ -n "$PORT_BUSY" ]]; then
    echo "[ERROR] UDP 源端口 $MOTION_UDP_SRC_PORT 已被其它进程占用:\n$PORT_BUSY" >&2
    exit 3
  fi
fi

BRIDGE_FLAG=""
if [[ "$SKIP_HOST_BRIDGE" -eq 0 ]]; then
  BRIDGE_FLAG="  --host-bridge-url \"http://127.0.0.1:${BRIDGE_PORT}\" \\"$'\n'
fi

cat >"$TMP_START_SH" <<EOF
#!/usr/bin/env bash
set -eo pipefail
INSTALL_DIR="\${VSIS_LOWER_INSTALL_DIR:-$INSTALL_DIR}"
PORT="\${VSIS_HTTP_PORT:-${PORT}}"
IF_NOT_RUNNING=0
while [[ \$# -gt 0 ]]; do
  case "\$1" in
    --if-not-running) IF_NOT_RUNNING=1; shift ;;
    --port) PORT="\$2"; shift 2 ;;
    *) shift ;;
  esac
done
LOCK_DIR="/tmp/vsis_lower_start.lock"
if [[ -d "\$LOCK_DIR" ]]; then
  LOCK_AGE=\$(( \$(date +%s) - \$(stat -c %Y "\$LOCK_DIR" 2>/dev/null || echo 0) ))
  [[ "\$LOCK_AGE" -gt 30 ]] && rmdir "\$LOCK_DIR" >/dev/null 2>&1 || true
fi
ACQUIRED=0
for _ in \$(seq 1 20); do mkdir "\$LOCK_DIR" 2>/dev/null && { ACQUIRED=1; break; }; sleep 0.25; done
cleanup_lock() { [[ "\$ACQUIRED" -eq 1 ]] && rmdir "\$LOCK_DIR" >/dev/null 2>&1 || true; }
trap cleanup_lock EXIT
health_is_ok() {
  python3 - "\$PORT" <<'PY' >/dev/null 2>&1
import sys, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open(f"http://127.0.0.1:{int(sys.argv[1])}/api/v1/health", timeout=1.5) as r:
    sys.exit(0 if r.status == 200 else 1)
PY
}
if [[ "\$IF_NOT_RUNNING" -eq 1 ]] && pgrep -af "\${INSTALL_DIR}/main\\.py" >/dev/null 2>&1 && health_is_ok; then
  exit 0
fi
if [ -f /opt/ros/noetic/setup.bash ]; then
  # shellcheck disable=SC1091
  source /opt/ros/noetic/setup.bash
elif [ -f /opt/ros/melodic/setup.bash ]; then
  # shellcheck disable=SC1091
  source /opt/ros/melodic/setup.bash
fi
pkill -f "python3.*\${INSTALL_DIR}/main\.py" >/dev/null 2>&1 || true
pkill -f "vsis_http_slam_tap" >/dev/null 2>&1 || true
sleep 0.6
cd "\${INSTALL_DIR}"
nohup setsid python3 "\${INSTALL_DIR}/main.py" \\
  --host 0.0.0.0 --port "\${PORT}" \\
${BRIDGE_FLAG}  --motion-udp-host "${MOTION_UDP_HOST}" \\
  --motion-udp-port ${MOTION_UDP_PORT} \\
  --motion-udp-source-ip "${MOTION_UDP_SRC_IP}" \\
  --motion-udp-source-port ${MOTION_UDP_SRC_PORT} \\
  --lora-serial-port "\${VSIS_LORA_SERIAL_PORT:-none}" \\
  > "\${INSTALL_DIR}/lower_computer.log" 2>&1 < /dev/null 9>&- &
for _ in \$(seq 1 20); do health_is_ok && exit 0; sleep 0.4; done
exit 0
EOF

docker exec "$CONTAINER" rm -f /tmp/vsis_lower_deploy.tar.gz
docker exec "$CONTAINER" mkdir -p "$INSTALL_DIR"
docker cp "$TMP_TAR" "${CONTAINER}:/tmp/vsis_lower_deploy.tar.gz"
docker cp "$TMP_START_SH" "${CONTAINER}:${INSTALL_DIR}/start_in_container.sh"
docker exec "$CONTAINER" bash -c "mkdir -p '$INSTALL_DIR' && tar -xzf /tmp/vsis_lower_deploy.tar.gz -C '$INSTALL_DIR' && rm -f /tmp/vsis_lower_deploy.tar.gz && chmod +x '$INSTALL_DIR/start_in_container.sh' '$INSTALL_DIR/ensure_container_autostart.sh'"
docker update --restart=unless-stopped "$CONTAINER" >/dev/null 2>&1 || true
echo "[4/6] 已同步 lower_computer 至容器 ${CONTAINER}:${INSTALL_DIR} (已设置 unless-stopped)"

if [[ "$SKIP_HOST_BRIDGE" -eq 0 ]]; then
  mkdir -p "$BRIDGE_DIR"
  tar -xzf "$TMP_TAR" -C "$BRIDGE_DIR"
  cat >"$TMP_BRIDGE_SH" <<EOF
#!/usr/bin/env bash
set -eo pipefail
BRIDGE_DIR="$BRIDGE_DIR"
pkill -f "python3.*\${BRIDGE_DIR}/host_wifi_bridge\.py" >/dev/null 2>&1 || true
sleep 0.3
cd "\${BRIDGE_DIR}"
nohup setsid python3 "\${BRIDGE_DIR}/host_wifi_bridge.py" --host 127.0.0.1 --port ${BRIDGE_PORT} > "\${BRIDGE_DIR}/host_bridge.log" 2>&1 < /dev/null 9>&- &
sleep 0.5
EOF
  cp "$TMP_BRIDGE_SH" "${BRIDGE_DIR}/start_host_bridge.sh"
  chmod +x "${BRIDGE_DIR}/start_host_bridge.sh"
  bash "${BRIDGE_DIR}/start_host_bridge.sh" 9>&-
  echo "[5/6] 已同步并重启宿主机 Wi-Fi 桥接 (127.0.0.1:${BRIDGE_PORT})"
else
  echo "[5/6] 已跳过宿主机桥接"
fi

docker exec "$CONTAINER" bash "${INSTALL_DIR}/ensure_container_autostart.sh" --restart --port "$PORT"

if [[ -n "$SRC_SCRIPT_FILE" && -f "$SRC_SCRIPT_FILE" ]]; then
  tr -d '\r' <"$SRC_SCRIPT_FILE" >"$SYNC_DIR/.robot_auto_deploy.tmp"
  chmod 0755 "$SYNC_DIR/.robot_auto_deploy.tmp"
  mv "$SYNC_DIR/.robot_auto_deploy.tmp" "$SYNC_DIR/robot_auto_deploy.sh"
fi
refresh_global_symlink

docker exec "$CONTAINER" python3 - "$PORT" <<'PY'
import sys, time, urllib.error, urllib.request
base = f"http://127.0.0.1:{int(sys.argv[1])}"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
deadline = time.monotonic() + 12.0
last_err = None
while time.monotonic() < deadline:
    try:
        with opener.open(base + "/api/v1/health", timeout=2.0) as r:
            body = r.read().decode("utf-8", errors="ignore")
            if r.status == 200:
                print(f"[6/6] 部署并自检成功: GET /api/v1/health -> 200 {body[:200]}")
                sys.exit(0)
    except Exception as ex:
        last_err = ex
        time.sleep(0.4)
print(f"[ERROR] 下位机 HTTP 服务自检未通过: {last_err}", file=sys.stderr)
sys.exit(7)
PY

printf '%s\n' "$NEW_TREE" >"$TREE_FILE"

if [[ "$ACTION" == "bootstrap" ]]; then
  install_timer
fi
