#!/usr/bin/env bash
set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${VSIS_LOWER_INSTALL_DIR:-$SCRIPT_DIR}"
PORT="${VSIS_HTTP_PORT:-8090}"
BRIDGE_PORT="${VSIS_HOST_BRIDGE_PORT:-8091}"
BRIDGE_URL="${VSIS_HOST_BRIDGE_URL:-http://127.0.0.1:${BRIDGE_PORT}}"
MOTION_UDP_HOST="${VSIS_MOTION_UDP_HOST:-127.0.0.1}"
MOTION_UDP_PORT="${VSIS_MOTION_UDP_PORT:-8899}"
MOTION_UDP_SOURCE_IP="${VSIS_MOTION_UDP_SOURCE_IP:-127.0.0.1}"
MOTION_UDP_SOURCE_PORT="${VSIS_MOTION_UDP_SOURCE_PORT:-8900}"

IF_NOT_RUNNING=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --if-not-running) IF_NOT_RUNNING=1; shift ;;
    --port) PORT="$2"; shift 2 ;;
    *) shift ;;
  esac
done

LOCK_DIR="/tmp/vsis_lower_start.lock"
if [[ -d "$LOCK_DIR" ]]; then
  LOCK_AGE=$(( $(date +%s) - $(stat -c %Y "$LOCK_DIR" 2>/dev/null || echo 0) ))
  if [[ "$LOCK_AGE" -gt 30 ]]; then
    rmdir "$LOCK_DIR" >/dev/null 2>&1 || true
  fi
fi

ACQUIRED=0
for _ in $(seq 1 20); do
  if mkdir "$LOCK_DIR" 2>/dev/null; then
    ACQUIRED=1
    break
  fi
  sleep 0.25
done
cleanup_lock() {
  if [[ "$ACQUIRED" -eq 1 ]]; then
    rmdir "$LOCK_DIR" >/dev/null 2>&1 || true
  fi
}
trap cleanup_lock EXIT

health_is_ok() {
  python3 - "$PORT" <<'PY' >/dev/null 2>&1
import sys, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open(f"http://127.0.0.1:{int(sys.argv[1])}/api/v1/health", timeout=1.5) as r:
    sys.exit(0 if r.status == 200 else 1)
PY
}

if [[ "$IF_NOT_RUNNING" -eq 1 ]]; then
  if pgrep -af "${INSTALL_DIR}/main\\.py" >/dev/null 2>&1 && health_is_ok; then
    echo "[SKIP] lower_computer 已在容器内健康运行 (:${PORT})"
    exit 0
  fi
fi

if [[ -f /opt/ros/noetic/setup.bash ]]; then
  # shellcheck disable=SC1091
  source /opt/ros/noetic/setup.bash
elif [[ -f /opt/ros/melodic/setup.bash ]]; then
  # shellcheck disable=SC1091
  source /opt/ros/melodic/setup.bash
fi

if [[ -f "${INSTALL_DIR}/autostart.env" ]]; then
  # shellcheck disable=SC1091
  source "${INSTALL_DIR}/autostart.env"
fi

pkill -f "python3.*${INSTALL_DIR}/main\\.py" >/dev/null 2>&1 || true
pkill -f "vsis_http_slam_tap" >/dev/null 2>&1 || true
sleep 0.6

mkdir -p /tmp/vsis_lower_computer
LOG_FILE="${INSTALL_DIR}/lower_computer.log"
cd "${INSTALL_DIR}"

CMD_ARGS=(
  "${INSTALL_DIR}/main.py"
  --host 0.0.0.0
  --port "${PORT}"
  --motion-udp-host "${MOTION_UDP_HOST}"
  --motion-udp-port "${MOTION_UDP_PORT}"
  --motion-udp-source-ip "${MOTION_UDP_SOURCE_IP}"
  --motion-udp-source-port "${MOTION_UDP_SOURCE_PORT}"
  --lora-serial-port "${VSIS_LORA_SERIAL_PORT:-none}"
)
if [[ -n "${BRIDGE_URL}" ]]; then
  CMD_ARGS+=(--host-bridge-url "${BRIDGE_URL}")
fi

nohup setsid python3 "${CMD_ARGS[@]}" > "${LOG_FILE}" 2>&1 < /dev/null &

for _ in $(seq 1 20); do
  if health_is_ok; then
    echo "[OK] lower_computer 已在容器内启动并健康响应 (:${PORT})"
    exit 0
  fi
  sleep 0.4
done

echo "[WARN] lower_computer 已拉起，但 :${PORT}/api/v1/health 在 8s 内未就绪，请检查 ${LOG_FILE}" >&2
exit 0
