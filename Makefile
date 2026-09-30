# Learning OS — thin wrappers around scripts/*.sh (run `make` or `make help` for the list).
# Backups are made in the app (设置 → 备份与恢复); there is no command-line backup.

SHELL := /bin/bash

.DEFAULT_GOAL := help
.PHONY: help setup check start stop restart open dev test test-backend e2e demo demo-stop demo-open schemas types

help:
	@echo "Learning OS 常用命令："
	@echo "  make setup         安装依赖并构建前端（scripts/setup.sh）"
	@echo "  make check         只检查环境（uv / Python / Node / npm）"
	@echo "  make start         启动：http://127.0.0.1:8765（后台运行，并打开已登录的浏览器页面）"
	@echo "  make stop          停止"
	@echo "  make restart       重启"
	@echo "  make open          打开已登录的页面（一次性链接，约 90 秒内有效；换浏览器、登录过期或退出登录后使用）"
	@echo "  make dev           开发模式：后端自动重载 + Vite（http://127.0.0.1:5173）"
	@echo "  make test          后端 pytest + ruff，前端 tsc + vitest"
	@echo "  make test-backend  只跑后端测试"
	@echo "  make e2e           以上全部 + 构建前端 + Playwright 端到端测试"
	@echo "  make demo          演示模式：http://127.0.0.1:8766（演示数据，与真实数据隔离）"
	@echo "  make demo-open     打开演示实例的已登录页面（同样是一次性链接）"
	@echo "  make demo-stop     停止演示实例"
	@echo "  make schemas       重新生成 schemas/*.json"
	@echo "  make types         从后端 OpenAPI 重新生成 frontend/src/api/types.ts"

setup:
	@bash scripts/setup.sh

check:
	@bash scripts/setup.sh --check

start:
	@bash scripts/start.sh

stop:
	@bash scripts/stop.sh

restart:
	@bash scripts/stop.sh
	@bash scripts/start.sh

open:
	@bash scripts/open.sh

dev:
	@bash scripts/dev.sh

test:
	@bash scripts/test.sh

test-backend:
	@bash scripts/test.sh --backend-only

e2e:
	@bash scripts/test.sh --e2e

demo:
	@bash scripts/demo.sh

demo-open:
	@bash scripts/demo.sh open

demo-stop:
	@bash scripts/demo.sh stop

schemas:
	@bash scripts/gen_schemas.sh

types:
	@cd frontend && npm run gen:types
