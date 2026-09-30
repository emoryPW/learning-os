#!/usr/bin/env bash
# One-time (and repeatable) install: backend deps from backend/uv.lock, frontend deps from package-lock.json,
# then builds the frontend into frontend/dist. Safe to run again; it only touches learning-os/.
#   scripts/setup.sh           install + build
#   scripts/setup.sh --check   only check the prerequisites
# Needs network access for the install itself; daily use afterwards is fully local.
set -euo pipefail

# shellcheck source=scripts/_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"

CHECK_ONLY=0
case "${1:-}" in
  '') ;;
  --check) CHECK_ONLY=1 ;;
  -h | --help)
    sed -n '2,6p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    exit 0
    ;;
  *)
    lo_err "不认识的参数：$1"
    exit 2
    ;;
esac

PROBLEMS=0
ok() { printf '  [好] %s\n' "$*"; }
bad() {
  printf '  [缺] %s\n' "$*" >&2
  PROBLEMS=1
}

echo "检查环境……"

# --- Python / uv -------------------------------------------------------------------------------------------
if command -v uv >/dev/null 2>&1; then
  ok "uv $(uv --version 2>/dev/null | awk '{print $2}')"
else
  bad "没有找到 uv（后端依赖按 backend/uv.lock 锁定版本安装，需要 uv）。"
  echo "       安装方法（任选其一）：" >&2
  echo "         brew install uv" >&2
  echo "         curl -LsSf https://astral.sh/uv/install.sh | sh   # 官方安装脚本，装到 ~/.local/bin" >&2
  echo "       装好后重新打开终端，再运行 scripts/setup.sh。" >&2
  echo "       （不提供 pip 退路：只有 uv 能按锁文件精确还原依赖版本。）" >&2
fi
FOUND_PY=""
for candidate in python3.13 python3.12 python3; do
  if command -v "${candidate}" >/dev/null 2>&1 &&
    "${candidate}" -c 'import sys; sys.exit(0 if (3, 12) <= sys.version_info[:2] < (3, 14) else 1)' 2>/dev/null; then
    FOUND_PY="${candidate}"
    break
  fi
done
if [ -n "${FOUND_PY}" ]; then
  ok "Python $("${FOUND_PY}" -c 'import platform; print(platform.python_version())')（${FOUND_PY}）"
elif command -v uv >/dev/null 2>&1; then
  ok "本机没有 Python 3.12/3.13；uv 会自动下载 backend/.python-version 指定的版本（$(cat "${LO_BACKEND}/.python-version" 2>/dev/null || echo 3.12)）"
else
  bad "没有找到 Python 3.12 或 3.13（系统自带的 python3 通常太旧）；安装 uv 后它会自动准备合适的 Python。"
fi
if [ ! -f "${LO_BACKEND}/uv.lock" ]; then
  bad "缺少后端锁文件 backend/uv.lock。"
fi

# --- Node / npm ---------------------------------------------------------------------------------------------
if command -v node >/dev/null 2>&1; then
  NODE_VERSION="$(node -p 'process.versions.node' 2>/dev/null || echo 0.0.0)"
  NODE_MAJOR="${NODE_VERSION%%.*}"
  NODE_REST="${NODE_VERSION#*.}"
  NODE_MINOR="${NODE_REST%%.*}"
  if [ "${NODE_MAJOR}" -gt 22 ] || { [ "${NODE_MAJOR}" -eq 22 ] && [ "${NODE_MINOR}" -ge 12 ]; }; then
    ok "Node.js ${NODE_VERSION}"
  else
    bad "Node.js 版本太旧：${NODE_VERSION}（需要 >= 22.12）。可以用 brew install node 或 nvm 安装新版本。"
  fi
else
  bad "没有找到 Node.js（需要 >= 22.12）。可以用 brew install node 安装。"
fi
if command -v npm >/dev/null 2>&1; then
  ok "npm $(npm --version 2>/dev/null)"
else
  bad "没有找到 npm（通常随 Node.js 一起安装）。"
fi
if [ ! -f "${LO_FRONTEND}/package-lock.json" ]; then
  bad "缺少前端锁文件 frontend/package-lock.json。"
fi

if [ "${PROBLEMS}" -ne 0 ]; then
  echo
  lo_err "环境检查没有通过，请按上面的提示处理后重新运行 scripts/setup.sh。"
  exit 1
fi
if [ "${CHECK_ONLY}" -eq 1 ]; then
  echo "环境检查通过。"
  exit 0
fi

echo
echo "==> 安装后端依赖（uv sync --frozen，按 backend/uv.lock）"
(cd "${LO_BACKEND}" && uv sync --frozen)

echo
echo "==> 安装前端依赖（npm ci，按 frontend/package-lock.json）"
(cd "${LO_FRONTEND}" && npm ci --no-audit --no-fund)

echo
echo "==> 构建前端（npm run build → frontend/dist）"
if ! (cd "${LO_FRONTEND}" && npm run build); then
  lo_err "前端构建失败，请看上面的错误信息。"
  exit 1
fi

cat <<EOF

安装完成。下一步：
  make start      （或 scripts/start.sh）启动 http://127.0.0.1:${LEARNING_OS_PORT:-8765}，并打开已登录的浏览器页面
  make open       换浏览器、登录过期或退出登录后，重新打开已登录的页面
  make stop       （或 scripts/stop.sh）停止
  make demo       （或 scripts/demo.sh）用演示数据试用，端口 8766，与真实数据隔离
  make test       （或 scripts/test.sh）运行测试
首次打开会让你选择计划起始日期；课程日期范围需要你确认后才算正式课表。
EOF
