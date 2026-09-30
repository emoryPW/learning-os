#!/usr/bin/env bash
# Demo mode: an isolated instance with demo data, on http://127.0.0.1:8766 by default.
#   scripts/demo.sh                start in the background (seeds demo data the first time)
#   scripts/demo.sh --foreground   run in this terminal
#   scripts/demo.sh stop           stop the demo instance
#   scripts/demo.sh open           print the login link of the running demo instance and open it
# Data lives in <data>/demo (LEARNING_OS_DEMO=1), never in the real database. Port: LEARNING_OS_DEMO_PORT.
# To reset the demo, stop it and delete the <data>/demo directory. Starting it opens the browser already logged in.
set -euo pipefail

# shellcheck source=scripts/_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"

export LEARNING_OS_DEMO=1
export LEARNING_OS_PORT="${LEARNING_OS_DEMO_PORT:-8766}"

case "${1:-}" in
  stop) exec bash "${LO_SCRIPT_DIR}/stop.sh" ;;
  open) exec bash "${LO_SCRIPT_DIR}/open.sh" ;;
  '' | --foreground | -f) ;;
  -h | --help)
    sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    exit 0
    ;;
  *)
    lo_err "不认识的参数：$1"
    lo_hint "用法：scripts/demo.sh [--foreground | stop | open]"
    exit 2
    ;;
esac

umask 077
lo_require_backend
lo_load_config
if [ "${LO_DEMO}" != "1" ] || [ "$(basename "${LO_DATA_DIR}")" != "demo" ]; then
  lo_err "演示模式没有指向独立的 demo 数据目录（${LO_DATA_DIR}），已停止。"
  exit 1
fi

echo "==================== 演示模式 ===================="
echo "这里显示的计划、投入记录和复盘都是自动生成的演示数据，"
echo "与真实数据库隔离（演示数据目录：${LO_DATA_DIR}）。"
echo "=================================================="

(cd "${LO_BACKEND}" && "${LO_PYTHON}" -m app.cli demo-seed)
exec bash "${LO_SCRIPT_DIR}/start.sh" "$@"
