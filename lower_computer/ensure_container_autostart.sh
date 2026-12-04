#!/usr/bin/env bash
set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${VSIS_LOWER_INSTALL_DIR:-$SCRIPT_DIR}"
PORT="${VSIS_HTTP_PORT:-8090}"
CUSTOM_STARTUP="/docker_config/custom_startup.sh"
PROFILE_HOOK="/etc/profile.d/vsis_lower_autostart.sh"

CHECK_ONLY=0
FORCE_RESTART=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --check-only) CHECK_ONLY=1; shift ;;
    --restart) FORCE_RESTART=1; shift ;;
    --port) PORT="$2"; shift 2 ;;
    *) shift ;;
  esac
done

START_SCRIPT="${INSTALL_DIR}/start_in_container.sh"

check_hook() {
  [[ -x "$CUSTOM_STARTUP" ]] && grep -q "start_in_container.sh" "$CUSTOM_STARTUP" 2>/dev/null
}

check_profile_hook() {
  [[ -f "$PROFILE_HOOK" ]] && grep -q "start_in_container.sh" "$PROFILE_HOOK" 2>/dev/null
}

check_running() {
  pgrep -af "${INSTALL_DIR}/main\\.py" >/dev/null 2>&1 || return 1
  python3 - "$PORT" <<'PY' >/dev/null 2>&1
import sys, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open(f"http://127.0.0.1:{int(sys.argv[1])}/api/v1/health", timeout=1.5) as r:
    sys.exit(0 if r.status == 200 else 1)
PY
}

HOOK_OK="MISSING"
PROFILE_OK="MISSING"
RUNNING_OK="NO"
check_hook && HOOK_OK="OK"
check_profile_hook && PROFILE_OK="OK"
check_running && RUNNING_OK="YES"

echo "AUTOSTART_HOOK=${HOOK_OK}"
echo "PROFILE_HOOK=${PROFILE_OK}"
echo "LOWER_RUNNING=${RUNNING_OK}"

if [[ "$CHECK_ONLY" -eq 1 ]]; then
  if [[ "$HOOK_OK" == "OK" && "$RUNNING_OK" == "YES" ]]; then
    exit 0
  fi
  exit 1
fi

if [[ -f "$START_SCRIPT" ]]; then
  chmod +x "$START_SCRIPT" || true
fi

if [[ "$HOOK_OK" != "OK" ]]; then
  mkdir -p "$(dirname "$CUSTOM_STARTUP")"
  if [[ -f "$CUSTOM_STARTUP" ]]; then
    if ! grep -q "start_in_container.sh" "$CUSTOM_STARTUP" 2>/dev/null; then
      TMP_CS="$(mktemp)"
      {
        head -n 1 "$CUSTOM_STARTUP" | grep -q '^#!' && head -n 1 "$CUSTOM_STARTUP" || echo '#!/bin/bash'
        echo "[ -x \"${START_SCRIPT}\" ] && \"${START_SCRIPT}\" --if-not-running &"
        if head -n 1 "$CUSTOM_STARTUP" | grep -q '^#!'; then
          tail -n +2 "$CUSTOM_STARTUP"
        else
          cat "$CUSTOM_STARTUP"
        fi
      } >"$TMP_CS"
      mv "$TMP_CS" "$CUSTOM_STARTUP"
    fi
  else
    cat >"$CUSTOM_STARTUP" <<EOF
#!/bin/bash
sleep 3
[ -x "${START_SCRIPT}" ] && "${START_SCRIPT}" --if-not-running &
[ -x /home/ubuntu/vsis_mimic_deploy/run_bg.sh ] && /home/ubuntu/vsis_mimic_deploy/run_bg.sh
EOF
  fi
  chmod +x "$CUSTOM_STARTUP"
  echo "[AUTOSTART] 已配置容器内自启钩子: ${CUSTOM_STARTUP}"
fi

if [[ "$PROFILE_OK" != "OK" ]]; then
  mkdir -p "$(dirname "$PROFILE_HOOK")"
  cat >"$PROFILE_HOOK" <<EOF
if [ -x "${START_SCRIPT}" ] && ! pgrep -af "${INSTALL_DIR}/main\\.py" >/dev/null 2>&1; then
  ("${START_SCRIPT}" --if-not-running >/dev/null 2>&1 &)
fi
EOF
  chmod 0644 "$PROFILE_HOOK"
  echo "[AUTOSTART] 已配置容器 Shell 兜底自启钩子: ${PROFILE_HOOK}"
fi

if [[ "$FORCE_RESTART" -eq 1 ]]; then
  echo "[START] 正在容器内重启 lower_computer ..."
  bash "$START_SCRIPT" --port "$PORT"
elif [[ "$RUNNING_OK" != "YES" ]]; then
  echo "[START] 检测到 lower_computer 未运行，正在主动启动..."
  bash "$START_SCRIPT" --if-not-running --port "$PORT"
fi

check_hook && HOOK_OK="OK" || HOOK_OK="MISSING"
check_running && RUNNING_OK="YES" || RUNNING_OK="NO"
echo "FINAL_AUTOSTART_HOOK=${HOOK_OK}"
echo "FINAL_LOWER_RUNNING=${RUNNING_OK}"
[[ "$HOOK_OK" == "OK" && "$RUNNING_OK" == "YES" ]]
