#!/usr/bin/env bash
# Runs the checks and prints a summary; exits non-zero when any step fails.
#   scripts/test.sh                  backend (pytest + ruff) and frontend (tsc + vitest)
#   scripts/test.sh --e2e            additionally: build frontend/dist and run Playwright (uses system Chrome)
#   scripts/test.sh --backend-only   only the backend steps
#   scripts/test.sh --frontend-only  only the frontend steps (add --e2e for Playwright)
set -euo pipefail

# shellcheck source=scripts/_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"

RUN_BACKEND=1
RUN_FRONTEND=1
RUN_E2E=0
for arg in "$@"; do
  case "${arg}" in
    --e2e) RUN_E2E=1 ;;
    --backend-only) RUN_FRONTEND=0 ;;
    --frontend-only) RUN_BACKEND=0 ;;
    -h | --help)
      sed -n '2,6p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      lo_err "不认识的参数：${arg}"
      exit 2
      ;;
  esac
done
if [ "${RUN_BACKEND}" -eq 0 ] && [ "${RUN_FRONTEND}" -eq 0 ]; then
  lo_err "--backend-only 和 --frontend-only 不能同时使用。"
  exit 2
fi

# The test suites create their own temporary data directories; never let a developer's variables leak in.
unset LEARNING_OS_DATA_DIR LEARNING_OS_DEMO LEARNING_OS_DEV LEARNING_OS_PORT LEARNING_OS_STATIC_DIR

RESULTS=()
FAILED=0

step() {
  local name="$1" dir="$2"
  shift 2
  printf '\n==> %s\n' "${name}"
  local start=${SECONDS} status=0
  (cd "${dir}" && "$@") || status=$?
  local took=$((SECONDS - start))
  LAST_STATUS="${status}"
  if [ "${status}" -eq 0 ]; then
    RESULTS+=("通过  ${name}（${took}s）")
  else
    RESULTS+=("失败  ${name}（退出码 ${status}，${took}s）")
    FAILED=1
  fi
}

skip() {
  RESULTS+=("跳过  $1（$2）")
  FAILED=1
}

if [ "${RUN_BACKEND}" -eq 1 ]; then
  if command -v uv >/dev/null 2>&1; then
    step "后端 pytest" "${LO_BACKEND}" uv run --frozen pytest -o addopts="" -q
    step "后端 ruff check" "${LO_BACKEND}" uv run --frozen ruff check .
  elif [ -x "${LO_PYTHON}" ]; then
    step "后端 pytest" "${LO_BACKEND}" "${LO_PYTHON}" -m pytest -o addopts="" -q
    step "后端 ruff check" "${LO_BACKEND}" "${LO_PYTHON}" -m ruff check .
  else
    skip "后端测试" "没有 uv，也没有 backend/.venv；请先运行 scripts/setup.sh"
  fi
fi

if [ "${RUN_FRONTEND}" -eq 1 ]; then
  BIN="${LO_FRONTEND}/node_modules/.bin"
  if [ -x "${BIN}/tsc" ] && [ -x "${BIN}/vitest" ]; then
    step "前端 tsc --noEmit" "${LO_FRONTEND}" "${BIN}/tsc" --noEmit
    step "前端 vitest run" "${LO_FRONTEND}" "${BIN}/vitest" run
  else
    skip "前端测试" "没有 frontend/node_modules；请先运行 scripts/setup.sh"
  fi
fi

if [ "${RUN_E2E}" -eq 1 ]; then
  BIN="${LO_FRONTEND}/node_modules/.bin"
  if [ ! -x "${BIN}/playwright" ]; then
    skip "端到端测试" "没有安装 @playwright/test；请先运行 scripts/setup.sh"
  elif [ ! -x "${LO_PYTHON}" ]; then
    skip "端到端测试" "没有 backend/.venv；请先运行 scripts/setup.sh"
  else
    step "前端构建（npm run build）" "${LO_FRONTEND}" npm run build
    if [ "${LAST_STATUS}" -eq 0 ]; then
      step "端到端 playwright test" "${LO_FRONTEND}" "${BIN}/playwright" test
    else
      skip "端到端测试" "构建失败，不能用旧 dist 充当本次构建结果"
    fi
  fi
fi

printf '\n==================== 测试汇总 ====================\n'
for line in ${RESULTS[@]+"${RESULTS[@]}"}; do printf '  %s\n' "${line}"; done
if [ "${FAILED}" -ne 0 ]; then
  printf '结果：有步骤失败或被跳过（见上）。\n'
  exit 1
fi
printf '结果：全部通过。\n'
