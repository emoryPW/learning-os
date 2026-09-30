#!/usr/bin/env bash
# Production mode: the backend serves the built frontend (frontend/dist) on http://127.0.0.1:<port>, same origin.
#   scripts/start.sh               start in the background (pid <data>/server.pid, log <data>/logs/server.log)
#   scripts/start.sh --foreground  run in this terminal; Ctrl+C stops it
# Environment: LEARNING_OS_PORT (default 8765), LEARNING_OS_DATA_DIR (default <repo>/data),
#              LEARNING_OS_STATIC_DIR (default <repo>/frontend/dist), LEARNING_OS_DEMO=1 (used by scripts/demo.sh),
#              LEARNING_OS_NO_OPEN=1 (print the login link, do not open the browser).
# One start.sh at a time per data directory (<data>/start.lock): a second one waits for the first and then says that it
# lost the race. server.pid is written only for the process that really listens on the port. server.log is rotated
# at start when it is bigger than 5 MB (3 old files are kept).
# Exit code: 0 the server is running (started now, or already), 1 it did not start, 2 bad usage or configuration.
# The login link (single-use, 90 seconds; see open.sh) is a convenience: when it cannot be made the server keeps
# running, the reason is printed, and the exit code stays 0. Get a link later with make open.
set -euo pipefail

# shellcheck source=scripts/_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"

FOREGROUND=0
for arg in "$@"; do
  case "${arg}" in
    --foreground | -f) FOREGROUND=1 ;;
    -h | --help)
      sed -n '2,13p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      lo_err "不认识的参数：${arg}"
      lo_hint "用法：scripts/start.sh [--foreground]"
      exit 2
      ;;
  esac
done

# Everything this script and the server create (data dir, logs, database, backups) is private to this user.
umask 077
# Production start never enables the dev-only extra origin (Vite on :5173).
unset LEARNING_OS_DEV

lo_require_backend
lo_load_config
URL="http://127.0.0.1:${LO_PORT}"

if [ ! -f "${LO_STATIC_DIR}/index.html" ]; then
  lo_err "找不到构建好的前端：${LO_STATIC_DIR}/index.html"
  lo_hint "请先运行 scripts/setup.sh（会安装依赖并构建前端），或单独构建：(cd frontend && npm run build)。"
  exit 1
fi

# --- one start.sh at a time -------------------------------------------------------------------------------------
SERVER_PID=""
STARTING=0 # 1 from the moment the server process exists until its pid file is written
cleanup() {
  trap - EXIT INT TERM
  if [ -n "${SERVER_PID}" ] && { [ "${FOREGROUND}" -eq 1 ] || [ "${STARTING}" -eq 1 ]; }; then
    # Foreground: the server ends with this script. Background: an interrupted start leaves no unreported server.
    kill -TERM "${SERVER_PID}" 2>/dev/null || true
    wait "${SERVER_PID}" 2>/dev/null || true
    if [ "$(lo_read_pid || true)" = "${SERVER_PID}" ]; then rm -f "${LO_PID_FILE}"; fi
  fi
  lo_start_lock_release
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -p "${LO_DATA_DIR}"
WAITED=0
while true; do
  LOCK_STATUS=0
  lo_start_lock_try || LOCK_STATUS=$?
  if [ "${LOCK_STATUS}" -eq 0 ]; then break; fi
  if [ "${LOCK_STATUS}" -eq 2 ]; then exit 1; fi
  if [ "${WAITED}" -eq 0 ]; then
    echo "另一个 start.sh（PID ${LO_LOCK_HOLDER:-?}）正在启动 Learning OS：等它结束，不会再启动第二个服务器。"
  fi
  WAITED=$((WAITED + 1))
  if [ "${WAITED}" -gt 90 ]; then
    lo_err "另一个 start.sh（PID ${LO_LOCK_HOLDER:-?}）持有启动锁超过 45 秒仍没有结束，这次没有启动，也没有改动任何文件。"
    lo_hint "确认那个 start.sh 是不是卡住了；它已经不存在时，锁会被自动清理，直接重新运行即可。"
    exit 1
  fi
  sleep 0.5
done

# --- already running? -------------------------------------------------------------------------------------------
if [ -f "${LO_PID_FILE}" ]; then
  OLD_PID="$(lo_read_pid || true)"
  if lo_pid_is_ours "${OLD_PID}"; then
    if [ "${WAITED}" -gt 0 ]; then
      echo "另一个 start.sh 已经把 Learning OS 启动起来了（PID ${OLD_PID}）：这次启动输给了它，没有重复启动，也没有改动 PID 文件。"
    else
      echo "Learning OS 已经在运行（PID ${OLD_PID}，数据目录 ${LO_DATA_DIR}），不会重复启动。"
    fi
    echo "地址：${URL} （如端口不同，以最初启动时的 LEARNING_OS_PORT 为准）"
    if [ "${LO_DEMO}" = "1" ]; then
      echo "如需重启：先运行 scripts/demo.sh stop。"
      echo "浏览器需要重新登录：运行 scripts/demo.sh open。"
    else
      echo "如需重启：先运行 scripts/stop.sh。"
      echo "浏览器需要重新登录：运行 make open。"
    fi
    exit 0
  fi
  echo "发现过期的 PID 文件（PID ${OLD_PID:-空}，对应的 Learning OS 进程已不存在），已清理。"
  rm -f "${LO_PID_FILE}"
fi

LISTENERS="$(lo_port_listeners "${LO_PORT}")"
if [ -n "${LISTENERS}" ]; then
  lo_err "端口 ${LO_PORT} 已被占用，无法启动。"
  for pid in ${LISTENERS}; do
    printf '  %s\n' "$(lo_describe_pid "${pid}")" >&2
  done
  lo_hint "关闭占用端口的程序，或换一个端口：LEARNING_OS_PORT=8775 scripts/start.sh"
  exit 1
fi

# --- start the server -------------------------------------------------------------------------------------------
mkdir -p "${LO_LOG_DIR}"

write_pid() {
  local tmp="${LO_PID_FILE}.tmp$$"
  printf '%s\n' "$1" >"${tmp}"
  mv -f "${tmp}" "${LO_PID_FILE}"
}

# True when PID is still a running child of this script (a recycled PID of another program is not).
is_my_child() {
  kill -0 "$1" 2>/dev/null && [ "$(ps -o ppid= -p "$1" 2>/dev/null | tr -d ' ')" = "$$" ]
}

if [ "${FOREGROUND}" -eq 1 ]; then
  echo "Learning OS 前台运行：${URL} （数据目录 ${LO_DATA_DIR}；Ctrl+C 停止）"
  echo "登录：另开一个终端运行 make open（演示实例：scripts/demo.sh open）。"
  (cd "${LO_BACKEND}" && exec "${LO_PYTHON}" -m app.main) &
  SERVER_PID=$!
else
  lo_rotate_log
  printf '\n===== %s 启动 Learning OS（端口 %s）=====\n' "$(date '+%Y-%m-%d %H:%M:%S')" "${LO_PORT}" >>"${LO_LOG_FILE}"
  (cd "${LO_BACKEND}" && exec nohup "${LO_PYTHON}" -m app.main >>"${LO_LOG_FILE}" 2>&1 </dev/null) &
  SERVER_PID=$!
fi
STARTING=1

# Ready means: the process we just started is the one listening on the port and /health answers (up to ~30 s).
# Another program that already holds the port can answer /health too; then our process cannot bind and exits, and
# no pid file is written for it.
WAIT_STATUS=0
lo_wait_owned_listener "${SERVER_PID}" "${LO_PORT}" 60 || WAIT_STATUS=$?
if [ "${WAIT_STATUS}" -ne 0 ]; then
  lo_err "Learning OS 没有正常启动。"
  if [ "${WAIT_STATUS}" -eq 1 ]; then
    echo "启动的服务器进程已经退出了。" >&2
    if [ -n "$(lo_port_listeners "${LO_PORT}")" ] || lo_health_ok "${LO_PORT}"; then
      lo_hint "端口 ${LO_PORT} 上有另一个程序在监听，它不是这次启动的进程，所以没有写 PID 文件，也没有动它。"
    fi
  else
    echo "30 秒内没有确认这个服务器进程已经在端口 ${LO_PORT} 上就绪。" >&2
  fi
  if [ "${FOREGROUND}" -eq 0 ]; then
    echo "日志最后几行（${LO_LOG_FILE}）：" >&2
    tail -n 20 "${LO_LOG_FILE}" >&2 || true
  fi
  if is_my_child "${SERVER_PID}"; then
    kill -TERM "${SERVER_PID}" 2>/dev/null || true
    wait "${SERVER_PID}" 2>/dev/null || true
  fi
  STARTING=0
  exit 1
fi

write_pid "${SERVER_PID}"
STARTING=0
lo_start_lock_release

if [ "${FOREGROUND}" -eq 1 ]; then
  set +e
  wait "${SERVER_PID}"
  STATUS=$?
  set -e
  exit "${STATUS}"
fi

STOP_COMMAND="make stop"
echo "Learning OS 已启动：${URL}"
echo "  PID      ${SERVER_PID}（${LO_PID_FILE}）"
echo "  数据目录 ${LO_DATA_DIR}"
echo "  日志     ${LO_LOG_FILE}"
if [ "${LO_DEMO}" = "1" ]; then
  STOP_COMMAND="make demo-stop"
  echo "  模式     演示模式（演示数据，与真实数据库隔离）"
  echo "停止：scripts/demo.sh stop（或 make demo-stop）"
else
  echo "停止：scripts/stop.sh（或 make stop）"
fi
if ! lo_open_login "${LO_PORT}"; then
  echo "服务器已经启动并保持运行（PID ${SERVER_PID}），只是没能生成登录链接，原因见上面。" >&2
  lo_hint "问题解决后运行 $(lo_open_command) 得到登录链接；停止：${STOP_COMMAND}。"
fi
exit 0
