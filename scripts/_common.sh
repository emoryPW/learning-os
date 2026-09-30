# shellcheck shell=bash
# Shared helpers for the Learning OS scripts. Sourced (never executed) by start.sh, stop.sh, open.sh, dev.sh, demo.sh.
# macOS bash 3.2 + BSD tools compatible. Nothing here touches files outside learning-os/ and the data directory.

LO_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LO_ROOT="$(cd "${LO_SCRIPT_DIR}/.." && pwd)"
LO_BACKEND="${LO_ROOT}/backend"
LO_FRONTEND="${LO_ROOT}/frontend"
LO_PYTHON="${LO_BACKEND}/.venv/bin/python"

# lsof lives in /usr/sbin on macOS, which a minimal PATH (cron, some launchers) does not have.
LO_LSOF="$(command -v lsof 2>/dev/null || true)"
if [ -z "${LO_LSOF}" ] && [ -x /usr/sbin/lsof ]; then LO_LSOF=/usr/sbin/lsof; fi

# start.sh rotates <data>/logs/server.log once it is bigger than this many bytes, and keeps this many old files.
LO_LOG_MAX_BYTES=5242880
LO_LOG_KEEP=3

lo_err() { printf '错误：%s\n' "$*" >&2; }
lo_hint() { printf '提示：%s\n' "$*" >&2; }

lo_require_backend() {
  if [ ! -x "${LO_PYTHON}" ]; then
    lo_err "还没有安装后端依赖（找不到 ${LO_PYTHON}）。"
    lo_hint "请先运行 scripts/setup.sh（或 make setup）。"
    exit 1
  fi
}

# Resolve the effective configuration exactly as the backend does (app.config.Config.from_env), so the scripts
# and the server can never disagree about the data directory, port or static directory.
# Sets LO_DATA_DIR, LO_PORT, LO_STATIC_DIR, LO_DEMO (1/0), LO_PID_FILE, LO_LOCK_DIR, LO_LOG_DIR, LO_LOG_FILE.
lo_load_config() {
  local out
  if ! out="$(cd "${LO_BACKEND}" && "${LO_PYTHON}" -c '
import sys
from app.config import Config
try:
    c = Config.from_env()
except ValueError as exc:
    print(exc, file=sys.stderr)
    sys.exit(2)
print(c.data_dir)
print(c.port)
print(c.static_dir)
print(1 if c.demo else 0)
')"; then
    lo_err "配置无效，请检查 LEARNING_OS_PORT / LEARNING_OS_DATA_DIR / LEARNING_OS_STATIC_DIR 环境变量。"
    exit 2
  fi
  LO_DATA_DIR="$(printf '%s\n' "${out}" | sed -n 1p)"
  LO_PORT="$(printf '%s\n' "${out}" | sed -n 2p)"
  LO_STATIC_DIR="$(printf '%s\n' "${out}" | sed -n 3p)"
  LO_DEMO="$(printf '%s\n' "${out}" | sed -n 4p)"
  LO_PID_FILE="${LO_DATA_DIR}/server.pid"
  LO_LOCK_DIR="${LO_DATA_DIR}/start.lock"
  LO_LOG_DIR="${LO_DATA_DIR}/logs"
  LO_LOG_FILE="${LO_LOG_DIR}/server.log"
}

lo_lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

# True when PID is alive, runs "app.main" (python -m app.main or uvicorn app.main:create_app) AND belongs to this
# checkout: either its command line contains this backend's path, or its working directory is this backend
# (on macOS, ps shows the resolved framework Python instead of backend/.venv/bin/python, so the cwd is what
# identifies it). A recycled PID that now belongs to another program never matches.
lo_pid_is_ours() {
  local pid="$1" cmd backend cwd
  case "${pid}" in '' | *[!0-9]*) return 1 ;; esac
  kill -0 "${pid}" 2>/dev/null || return 1
  cmd="$(ps -p "${pid}" -o command= 2>/dev/null)" || return 1
  # macOS file systems are usually case-insensitive: compare paths case-insensitively.
  cmd="$(lo_lower "${cmd}")"
  case "${cmd}" in *"app.main"*) ;; *) return 1 ;; esac
  backend="$(lo_lower "$(cd "${LO_BACKEND}" && pwd -P)")"
  case "${cmd}" in *"${backend}"*) return 0 ;; esac
  [ -n "${LO_LSOF}" ] || return 1
  cwd="$({ "${LO_LSOF}" -a -p "${pid}" -d cwd -Fn 2>/dev/null || true; } | sed -n 's/^n//p' | head -n 1)"
  [ -n "${cwd}" ] && [ "$(lo_lower "${cwd}")" = "${backend}" ]
}

lo_read_pid() {
  [ -f "${LO_PID_FILE}" ] || return 1
  tr -cd '0-9' <"${LO_PID_FILE}"
}

# PID(s) listening on a TCP port on this machine (empty when free or lsof is unavailable).
lo_port_listeners() {
  [ -n "${LO_LSOF}" ] || return 0
  # lsof exits 1 when nothing listens; that is the normal "port is free" answer, not an error.
  { "${LO_LSOF}" -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null || true; } | sort -u | tr '\n' ' ' | sed 's/ $//'
}

lo_describe_pid() {
  ps -p "$1" -o pid=,command= 2>/dev/null | sed 's/^ *//' | cut -c1-160
}

lo_health_ok() {
  curl -fsS --max-time 2 "http://127.0.0.1:$1/api/v1/health" 2>/dev/null | grep -q '"status":"ok"'
}

# ---------------------------------------------------------------------------------------------------- start lock

# start.sh holds <data>/start.lock (a directory: mkdir is atomic on every file system, so exactly one caller creates
# it) while it starts the server, so two start.sh at once never race for the port or the pid file. The directory holds
# the holder's PID. It is stale when that process is gone, or is no longer a start.sh (the PID was recycled).
# Recovering a stale lock has a tiny window in which two callers could both take it; that is harmless, because the pid
# file is only ever written for the process that really listens on the port (lo_wait_owned_listener).

lo_lock_holder_pid() {
  { tr -cd '0-9' <"${LO_LOCK_DIR}/pid"; } 2>/dev/null || true
}

# True when PID is alive and is a start.sh (also true for demo.sh, which execs start.sh).
lo_pid_is_start_script() {
  local pid="$1" cmd
  case "${pid}" in '' | *[!0-9]*) return 1 ;; esac
  kill -0 "${pid}" 2>/dev/null || return 1
  cmd="$(ps -p "${pid}" -o command= 2>/dev/null)" || return 1
  case "${cmd}" in *start.sh*) return 0 ;; esac
  return 1
}

# One attempt to take the lock. 0: taken. 1: a live start.sh holds it (its PID is in LO_LOCK_HOLDER). 2: the lock
# directory cannot be created at all (a message says why).
lo_start_lock_try() {
  local n=0 holder=""
  LO_LOCK_HOLDER=""
  if mkdir "${LO_LOCK_DIR}" 2>/dev/null; then
    printf '%s\n' "$$" >"${LO_LOCK_DIR}/pid"
    return 0
  fi
  if [ ! -d "${LO_LOCK_DIR}" ]; then
    lo_err "无法创建启动锁 ${LO_LOCK_DIR}（数据目录不可写？）。"
    return 2
  fi
  # A holder has made the directory but not written its PID yet? Give it a moment before calling the lock stale.
  while [ "${n}" -lt 20 ]; do
    holder="$(lo_lock_holder_pid)"
    if [ -n "${holder}" ] || [ ! -d "${LO_LOCK_DIR}" ]; then break; fi
    sleep 0.1
    n=$((n + 1))
  done
  if [ -n "${holder}" ] && lo_pid_is_start_script "${holder}"; then
    LO_LOCK_HOLDER="${holder}"
    return 1
  fi
  if [ -d "${LO_LOCK_DIR}" ]; then
    # Stale. Rename before removing, so a lock somebody else takes a moment later is never deleted half way.
    if mv "${LO_LOCK_DIR}" "${LO_LOCK_DIR}.stale.$$" 2>/dev/null; then
      rm -rf "${LO_LOCK_DIR}.stale.$$"
      echo "发现过期的启动锁（PID ${holder:-空}，对应的 start.sh 已不存在），已清理。"
    fi
  fi
  if mkdir "${LO_LOCK_DIR}" 2>/dev/null; then
    printf '%s\n' "$$" >"${LO_LOCK_DIR}/pid"
    return 0
  fi
  LO_LOCK_HOLDER="$(lo_lock_holder_pid)"
  return 1
}

# Removes the lock, but only when this process holds it.
lo_start_lock_release() {
  [ -n "${LO_LOCK_DIR:-}" ] || return 0
  if [ -d "${LO_LOCK_DIR}" ] && [ "$(lo_lock_holder_pid)" = "$$" ]; then
    rm -rf "${LO_LOCK_DIR}"
  fi
  return 0
}

# ---------------------------------------------------------------------------------------------------- server start

# True when the server on this config's port proves that it holds this data directory's secret (the CLI's own probe).
# Only used where lsof is not available; it cannot tell two servers of the same data directory apart.
lo_health_proof_ok() {
  (cd "${LO_BACKEND}" && "${LO_PYTHON}" -c '
import sys
from app import cli, security
from app.config import Config
cfg = Config.from_env()
secret = security.read_server_secret(cfg)
sys.exit(0 if secret is not None and cli.probe_health(cfg.port, secret).outcome == "verified" else 1)
') >/dev/null 2>&1
}

# Waits until PID (the server this script just started) is what listens on PORT and /health answers. Answers from
# anything else do not count: another program may already hold the port, and then PID never binds and exits.
# 0: ready, and the listener is PID. 1: PID exited. 2: not ready after TRIES half-seconds.
lo_wait_owned_listener() {
  local pid="$1" port="$2" tries="$3" i=0
  while [ "${i}" -lt "${tries}" ]; do
    kill -0 "${pid}" 2>/dev/null || return 1
    if lo_health_ok "${port}"; then
      if [ -n "${LO_LSOF}" ]; then
        if [ "$(lo_port_listeners "${port}")" = "${pid}" ]; then return 0; fi
      elif lo_health_proof_ok; then
        return 0
      fi
    fi
    sleep 0.5
    i=$((i + 1))
  done
  return 2
}

# Rotates server.log when it is bigger than LO_LOG_MAX_BYTES: server.log -> .1 -> .2 -> .3, the oldest is dropped.
# Only called by start.sh while it holds the start lock and no server of this data directory is running.
lo_rotate_log() {
  local size i
  [ -f "${LO_LOG_FILE}" ] || return 0
  size="$(wc -c <"${LO_LOG_FILE}" | tr -d ' ')"
  [ "${size:-0}" -gt "${LO_LOG_MAX_BYTES}" ] || return 0
  rm -f "${LO_LOG_FILE}.${LO_LOG_KEEP}"
  i=$((LO_LOG_KEEP - 1))
  while [ "${i}" -ge 1 ]; do
    if [ -f "${LO_LOG_FILE}.${i}" ]; then mv -f "${LO_LOG_FILE}.${i}" "${LO_LOG_FILE}.$((i + 1))"; fi
    i=$((i - 1))
  done
  mv -f "${LO_LOG_FILE}" "${LO_LOG_FILE}.1"
  echo "日志超过 5 MB，已轮换为 ${LO_LOG_FILE}.1（最多保留 ${LO_LOG_KEEP} 个旧日志）。"
}

# ---------------------------------------------------------------------------------------------------- login link

# The command that gets the user a fresh login link, for messages.
lo_open_command() {
  if [ "${LO_DEMO:-0}" = "1" ]; then
    printf 'make demo-open'
  else
    printf 'make open'
  fi
}

# Prints the login link of the server answering on PORT and opens it in the browser, so the browser arrives already
# logged in. Needs lo_load_config first. Returns 0 when a link was printed. Otherwise it prints why and returns the
# CLI's exit code (5: the server on that port could not prove that it is this data directory's; 2: not set up yet;
# 1: other); no link is printed and the browser is not opened. Callers that only want the convenience use `|| true`.
# RETRY (optional) names the command for the "try again" message, default: make open.
#
# The link comes from `python -m app.cli login-url --verify` and only from there. The CLI first asks the server on
# PORT to prove, with an HMAC over a fresh challenge (a plain GET, no credential), that it holds this data
# directory's secret, and only then mints a single-use ticket that is valid for 90 seconds. This script sends
# nothing to the server itself and never handles the permanent login key: a program that merely squats on the port
# learns nothing and is never sent the browser. LEARNING_OS_NO_OPEN=1 prints the link without opening the browser.
lo_open_login() {
  local port="$1" retry="${2:-}" url status=0
  [ -n "${retry}" ] || retry="$(lo_open_command)"
  if url="$(cd "${LO_BACKEND}" && "${LO_PYTHON}" -m app.cli login-url --verify --port "${port}")"; then
    [ -n "${url}" ] || status=1
  else
    status=$?
  fi
  if [ "${status}" -ne 0 ]; then
    if [ "${status}" -eq 5 ]; then
      lo_hint "没有打开浏览器，也没有把任何凭据发给端口 ${port} 上的程序。问题解决后再运行 ${retry}（不要在那个端口的页面里输入登录密钥）。"
    else
      lo_hint "没有打开浏览器。问题解决后再运行 ${retry}。"
    fi
    return "${status}"
  fi
  echo
  echo "登录链接（一次性，约 90 秒内有效，只用于你自己的浏览器；用过或过期后再运行 ${retry}）："
  echo "${url}"
  if [ "${LEARNING_OS_NO_OPEN:-0}" = "1" ]; then
    echo "（LEARNING_OS_NO_OPEN=1：没有自动打开浏览器，请在 90 秒内复制上面的链接打开。）"
  elif [ "$(uname -s)" = "Darwin" ] && command -v open >/dev/null 2>&1; then
    if open "${url}"; then
      echo "已在默认浏览器中打开；之后再次登录运行 ${retry}。"
    else
      lo_hint "没能自动打开浏览器，请在 90 秒内复制上面的链接。"
    fi
  else
    echo "没有找到 macOS 的 open 命令，请在 90 秒内复制上面的链接到浏览器。"
  fi
}
