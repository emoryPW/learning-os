#!/usr/bin/env bash
# Stops the server started by scripts/start.sh, using <data>/server.pid. Only a PID whose command line is this
# checkout's backend is ever signalled; anything else is left alone. Honours the same environment as start.sh
# (LEARNING_OS_DATA_DIR, LEARNING_OS_DEMO=1 for the demo instance).
set -euo pipefail

# shellcheck source=scripts/_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"

case "${1:-}" in
  '') ;;
  -h | --help)
    sed -n '2,4p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    exit 0
    ;;
  *)
    lo_err "不认识的参数：$1"
    exit 2
    ;;
esac

lo_require_backend
lo_load_config
NAME="Learning OS"
[ "${LO_DEMO}" = "1" ] && NAME="Learning OS 演示实例"

if [ ! -f "${LO_PID_FILE}" ]; then
  echo "${NAME} 没有在运行（没有 PID 文件：${LO_PID_FILE}）。"
  STARTER="$(lo_lock_holder_pid)"
  if lo_pid_is_start_script "${STARTER}"; then
    echo "注意：另一个 start.sh（PID ${STARTER}）正在启动它，PID 文件要等服务器就绪后才会写入；稍等片刻再运行 stop.sh。"
  fi
  LISTENERS="$(lo_port_listeners "${LO_PORT}")"
  for pid in ${LISTENERS}; do
    if lo_pid_is_ours "${pid}"; then
      echo "注意：端口 ${LO_PORT} 上有一个不是由 start.sh 启动的 Learning OS 进程（PID ${pid}，可能是 dev.sh 或前台运行），未处理它。"
    fi
  done
  exit 0
fi

PID="$(lo_read_pid || true)"
if ! lo_pid_is_ours "${PID}"; then
  if [ -n "${PID}" ] && kill -0 "${PID}" 2>/dev/null; then
    echo "PID 文件里的进程（$(lo_describe_pid "${PID}")）不是 Learning OS，不会结束它。"
  else
    echo "${NAME} 没有在运行（PID ${PID:-空} 已不存在）。"
  fi
  rm -f "${LO_PID_FILE}"
  echo "已删除过期的 PID 文件：${LO_PID_FILE}"
  exit 0
fi

kill -TERM "${PID}"
for _ in $(seq 1 40); do
  kill -0 "${PID}" 2>/dev/null || break
  sleep 0.25
done
if kill -0 "${PID}" 2>/dev/null && lo_pid_is_ours "${PID}"; then
  echo "进程 ${PID} 10 秒内没有退出，强制结束。"
  kill -KILL "${PID}" 2>/dev/null || true
  sleep 0.5
fi
if kill -0 "${PID}" 2>/dev/null; then
  lo_err "无法结束进程 ${PID}。"
  exit 1
fi
rm -f "${LO_PID_FILE}"
echo "${NAME} 已停止（PID ${PID}）。"
