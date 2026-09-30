#!/usr/bin/env bash
# Regenerates schemas/proposal.schema.json and schemas/context.schema.json from the pydantic models.
# A backend test fails when the committed files drift from the models, so run this after changing
# backend/app/schemas/proposal.py or backend/app/schemas/ops.py.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PYTHON="${PYTHON:-${REPO_ROOT}/backend/.venv/bin/python}"

if [ ! -x "${PYTHON}" ]; then
  echo "gen_schemas: 找不到后端 Python：${PYTHON}。请先安装后端依赖，或用 PYTHON=... 指定解释器。" >&2
  exit 1
fi

cd "${REPO_ROOT}/backend"
exec "${PYTHON}" -m app.cli schemas --out "${REPO_ROOT}/schemas"
