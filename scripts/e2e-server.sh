#!/usr/bin/env bash
# Starts the real backend on 127.0.0.1:${E2E_PORT:-8799} with a fresh temp data dir, serving ${E2E_STATIC_DIR:-frontend/dist}.
# Used by Playwright (frontend/playwright.config.ts). Build the frontend first: npm run build.
# E2E_LOGIN_KEY (set by playwright.config.ts) is written to <data>/login_key so the tests can log in.
# E2E_DATA_DIR (also set by playwright.config.ts, made there with fs.mkdtempSync) is the data dir to use, so specs can
# run the CLI on it (login-url mints a ticket); without it a fresh one is made here. Either way the directory is a
# real one directly under the temp root named learning-os-e2e.XXXXXX, and it is removed again when the server stops
# (Playwright ends it with SIGTERM); anything else is refused, so a stray E2E_DATA_DIR can never point the clean-up
# at real data.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
BACKEND_DIR="${REPO_ROOT}/backend"
STATIC_DIR="${E2E_STATIC_DIR:-${REPO_ROOT}/frontend/dist}"
PYTHON="${BACKEND_DIR}/.venv/bin/python"
PORT="${E2E_PORT:-8799}"

if [ ! -f "${STATIC_DIR}/index.html" ]; then
  echo "e2e-server: 找不到 ${STATIC_DIR}/index.html。请先构建前端：cd frontend && npm run build" >&2
  exit 1
fi
if [ ! -x "${PYTHON}" ]; then
  echo "e2e-server: 找不到后端 Python：${PYTHON}。请先安装后端依赖。" >&2
  exit 1
fi
if [ -n "${E2E_LOGIN_KEY:-}" ]; then
  case "${E2E_LOGIN_KEY}" in
    *[!A-Za-z0-9_-]*)
      echo "e2e-server: E2E_LOGIN_KEY 只能包含字母、数字、_ 和 -。" >&2
      exit 2
      ;;
  esac
  if [ "${#E2E_LOGIN_KEY}" -lt 20 ] || [ "${#E2E_LOGIN_KEY}" -gt 128 ]; then
    echo "e2e-server: E2E_LOGIN_KEY 的长度必须在 20 到 128 个字符之间。" >&2
    exit 2
  fi
fi

TMP_ROOT="$(cd "${TMPDIR:-/tmp}" && pwd -P)"
if [ -n "${E2E_DATA_DIR:-}" ]; then
  if [ ! -d "${E2E_DATA_DIR}" ] || [ -L "${E2E_DATA_DIR}" ]; then
    echo "e2e-server: E2E_DATA_DIR 必须是已经存在的真实目录（不能是符号链接）：${E2E_DATA_DIR}" >&2
    exit 2
  fi
  DATA_DIR="$(cd "${E2E_DATA_DIR}" && pwd -P)"
  case "${DATA_DIR}" in
    "${TMP_ROOT}"/learning-os-e2e.??????) ;;
    *)
      echo "e2e-server: 拒绝使用 ${DATA_DIR}：E2E_DATA_DIR 必须直接位于 ${TMP_ROOT} 下，名字形如 learning-os-e2e.XXXXXX（由 playwright.config.ts 创建）。" >&2
      exit 2
      ;;
  esac
else
  DATA_DIR="$(mktemp -d "${TMP_ROOT}/learning-os-e2e.XXXXXX")"
fi
echo "e2e-server: data dir ${DATA_DIR}" >&2

SERVER_PID=""
cleanup() {
  trap - EXIT INT TERM
  if [ -n "${SERVER_PID}" ] && kill -0 "${SERVER_PID}" 2>/dev/null; then
    kill -TERM "${SERVER_PID}" 2>/dev/null || true
    for _ in $(seq 1 20); do
      kill -0 "${SERVER_PID}" 2>/dev/null || break
      sleep 0.2
    done
    kill -KILL "${SERVER_PID}" 2>/dev/null || true
    wait "${SERVER_PID}" 2>/dev/null || true
  fi
  # Only ever remove the directory this script created: a real directory directly under the temp root, named by mktemp.
  case "${DATA_DIR}" in
    "${TMP_ROOT}"/learning-os-e2e.??????)
      if [ -d "${DATA_DIR}" ] && [ ! -L "${DATA_DIR}" ]; then rm -rf "${DATA_DIR}"; fi
      ;;
  esac
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [ -n "${E2E_LOGIN_KEY:-}" ]; then
  (umask 077 && printf '%s' "${E2E_LOGIN_KEY}" >"${DATA_DIR}/login_key")
  chmod 600 "${DATA_DIR}/login_key"
fi

unset LEARNING_OS_DEMO LEARNING_OS_DEV
export LEARNING_OS_DATA_DIR="${DATA_DIR}"
export LEARNING_OS_PORT="${PORT}"
export LEARNING_OS_STATIC_DIR="${STATIC_DIR}"

(cd "${BACKEND_DIR}" && exec "${PYTHON}" -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port "${PORT}") &
SERVER_PID=$!
set +e
# The shell reports a SIGTERM-ed child ("Terminated: 15") on its own stderr; that is the normal way this ends.
{ wait "${SERVER_PID}"; } 2>/dev/null
STATUS=$?
set -e
exit "${STATUS}"
