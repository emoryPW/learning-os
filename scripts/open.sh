#!/usr/bin/env bash
# Prints a login link for the running instance and opens it in the browser, already logged in (make open).
#   scripts/open.sh               http://127.0.0.1:<port>/#login=<ticket> for the instance start.sh started
#   scripts/open.sh --port 5173   use another port (development mode: the Vite dev server)
# The ticket is single-use and valid for about 90 seconds: run this again for a fresh link. It only prints a link
# after the server on that port has proved that it holds this data directory's secret; otherwise nothing is printed,
# the browser is not opened and the exit code is 5 (2: not set up yet, 1: other problem).
# Environment as for start.sh: LEARNING_OS_PORT, LEARNING_OS_DATA_DIR, LEARNING_OS_DEMO=1; LEARNING_OS_NO_OPEN=1 only prints.
# The part after # is never sent to any server; the permanent login key is never printed (login-url --permanent does).
set -euo pipefail

# shellcheck source=scripts/_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"

PORT_OVERRIDE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --port)
      if [ $# -lt 2 ]; then
        lo_err "--port 需要一个端口号。"
        exit 2
      fi
      PORT_OVERRIDE="$2"
      shift 2
      ;;
    --port=*)
      PORT_OVERRIDE="${1#--port=}"
      shift
      ;;
    -h | --help)
      sed -n '2,9p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      lo_err "不认识的参数：$1"
      lo_hint "用法：scripts/open.sh [--port N]"
      exit 2
      ;;
  esac
done

lo_require_backend
lo_load_config
PORT="${LO_PORT}"
if [ -n "${PORT_OVERRIDE}" ]; then
  case "${PORT_OVERRIDE}" in '' | *[!0-9]*)
    lo_err "端口必须是 1 到 65535 之间的数字，当前是 ${PORT_OVERRIDE}。"
    exit 2
    ;;
  esac
  if [ "${PORT_OVERRIDE}" -lt 1 ] || [ "${PORT_OVERRIDE}" -gt 65535 ]; then
    lo_err "端口必须是 1 到 65535 之间的数字，当前是 ${PORT_OVERRIDE}。"
    exit 2
  fi
  PORT="${PORT_OVERRIDE}"
fi

RETRY=""
if [ -n "${PORT_OVERRIDE}" ]; then RETRY="bash scripts/open.sh --port ${PORT}"; fi
STATUS=0
lo_open_login "${PORT}" "${RETRY}" || STATUS=$?
exit "${STATUS}"
