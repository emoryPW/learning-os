#!/usr/bin/env bash
# Development mode: backend with auto-reload on http://127.0.0.1:8765 plus the Vite dev server on
# http://127.0.0.1:5173 (proxies /api to 8765; see frontend/vite.config.ts). Open http://127.0.0.1:5173.
# LEARNING_OS_DEV=1 lets the backend accept the 5173 origin. Ctrl+C stops both. Opens the browser already logged in
# (a single-use link, valid about 90 seconds; bash scripts/open.sh --port 5173 makes a new one).
# Uses the normal data directory (LEARNING_OS_DATA_DIR, default <repo>/data) unless you point it elsewhere.
set -euo pipefail

# shellcheck source=scripts/_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"

case "${1:-}" in
  '') ;;
  -h | --help)
    sed -n '2,6p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    exit 0
    ;;
  *)
    lo_err "不认识的参数：$1"
    exit 2
    ;;
esac

BACKEND_PORT=8765
VITE_PORT=5173
VITE="${LO_FRONTEND}/node_modules/.bin/vite"

umask 077
if [ -n "${LEARNING_OS_PORT:-}" ] && [ "${LEARNING_OS_PORT}" != "${BACKEND_PORT}" ]; then
  echo "提示：开发模式固定使用后端端口 ${BACKEND_PORT}（Vite 代理写在 frontend/vite.config.ts），忽略 LEARNING_OS_PORT=${LEARNING_OS_PORT}。"
fi
export LEARNING_OS_PORT="${BACKEND_PORT}"
export LEARNING_OS_DEV=1

lo_require_backend
if [ ! -x "${VITE}" ]; then
  lo_err "还没有安装前端依赖（找不到 ${VITE}）。"
  lo_hint "请先运行 scripts/setup.sh，或 (cd frontend && npm ci)。"
  exit 1
fi
lo_load_config

for port in "${BACKEND_PORT}" "${VITE_PORT}"; do
  LISTENERS="$(lo_port_listeners "${port}")"
  if [ -n "${LISTENERS}" ]; then
    lo_err "端口 ${port} 已被占用："
    for pid in ${LISTENERS}; do printf '  %s\n' "$(lo_describe_pid "${pid}")" >&2; done
    lo_hint "如果是 scripts/start.sh 启动的正式实例，请先运行 scripts/stop.sh。"
    exit 1
  fi
done

# Same access-log redaction as production (query strings never reach the terminal).
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/learning-os-dev.XXXXXX")"
LOG_CONFIG="${WORK_DIR}/uvicorn-log.json"
(cd "${LO_BACKEND}" && "${LO_PYTHON}" -c \
  'import json; from app.main import _uvicorn_log_config; print(json.dumps(_uvicorn_log_config()))') >"${LOG_CONFIG}"

BACKEND_PID=""
VITE_PID=""
cleanup() {
  trap - EXIT INT TERM
  echo
  echo "正在停止开发服务器……"
  for pid in ${VITE_PID} ${BACKEND_PID}; do kill -TERM "${pid}" 2>/dev/null || true; done
  for pid in ${VITE_PID} ${BACKEND_PID}; do wait "${pid}" 2>/dev/null || true; done
  rm -rf "${WORK_DIR}"
  echo "开发服务器已停止。"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

(cd "${LO_BACKEND}" && exec "${LO_PYTHON}" -m uvicorn app.main:create_app --factory --reload --reload-dir app \
  --host 127.0.0.1 --port "${BACKEND_PORT}" --log-config "${LOG_CONFIG}") &
BACKEND_PID=$!

for _ in $(seq 1 60); do
  lo_health_ok "${BACKEND_PORT}" && break
  kill -0 "${BACKEND_PID}" 2>/dev/null || { lo_err "后端启动失败，请看上面的输出。"; exit 1; }
  sleep 0.5
done

(cd "${LO_FRONTEND}" && exec "${VITE}" --host 127.0.0.1 --port "${VITE_PORT}" --strictPort) &
VITE_PID=$!

echo
echo "开发模式已启动：打开 http://127.0.0.1:${VITE_PORT} （API 经 Vite 代理到 http://127.0.0.1:${BACKEND_PORT}）"
echo "数据目录：${LO_DATA_DIR}"
echo "按 Ctrl+C 停止两个服务。"

# Vite needs a moment before it (and its /api proxy) answers; open the login link only once it does.
for _ in $(seq 1 60); do
  lo_health_ok "${VITE_PORT}" && break
  kill -0 "${VITE_PID}" 2>/dev/null || break
  sleep 0.25
done
# The browser goes to Vite, so the link is for 5173, and login-url --verify probes THROUGH Vite's /api proxy: the
# backend behind it has to prove that it holds this data directory's secret before a ticket is minted. The dev backend
# accepts tickets signed for 5173 (LEARNING_OS_DEV=1, above).
lo_open_login "${VITE_PORT}" "bash scripts/open.sh --port ${VITE_PORT}" || true

# bash 3.2 has no `wait -n`: poll until either process exits.
while kill -0 "${BACKEND_PID}" 2>/dev/null && kill -0 "${VITE_PID}" 2>/dev/null; do
  sleep 1
done
lo_err "有一个开发服务器意外退出了，正在停止另一个。"
exit 1
