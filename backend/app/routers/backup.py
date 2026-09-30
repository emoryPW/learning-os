"""Backup and restore (browser only): a token can never export, inspect, restore or list backups."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Body, Depends, Request, Response

from .. import security
from ..db import get_conn
from ..schemas.backup import BackupListOut, BackupSummary, RestoreRequest, RestoreResult
from ..security import Principal
from ..services import backup as backup_service

router = APIRouter(prefix="/api/v1/backup", tags=["backup"])


@router.get(
    "/export",
    summary="导出完整逻辑备份（JSON 文件下载，不含 API token、密钥和会话）",
    response_class=Response,
    responses={
        200: {
            "description": "learning-os-backup 格式的 JSON 文件（Content-Disposition: attachment）。",
            "content": {"application/json": {}},
        }
    },
)
def export_backup(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_browser),
) -> Response:
    result = backup_service.build_export(conn, redact=backup_service.secret_values(request.app.state.cfg))
    filename = backup_service.export_filename(result.payload)
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    if result.redacted:
        headers["X-Learning-OS-Redacted"] = str(result.redacted)
    return Response(backup_service.dump_bytes(result.payload), media_type="application/json", headers=headers)


@router.post(
    "/inspect",
    response_model=BackupSummary,
    summary="校验备份文件并返回摘要（不修改任何数据）",
)
def inspect_backup(
    body: Any = Body(
        ...,
        description="备份文件的完整内容（GET /backup/export 生成的 JSON 对象）。",
    ),
    _: Principal = Depends(security.require_browser),
) -> dict[str, Any]:
    return backup_service.inspect_backup(body)


@router.post(
    "/restore",
    response_model=RestoreResult,
    summary="用备份替换当前全部数据（需 confirm:true；恢复前自动备份当前数据）",
)
def restore_backup(
    payload: RestoreRequest,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_browser),
) -> dict[str, Any]:
    return backup_service.restore_backup(conn, payload.backup, request.app.state.cfg, payload.confirm)


@router.get(
    "/list",
    response_model=BackupListOut,
    summary="列出数据目录 backups/ 下的备份文件（例如恢复前自动备份）",
)
def list_backups(request: Request, _: Principal = Depends(security.require_browser)) -> dict[str, Any]:
    return backup_service.list_backups(request.app.state.cfg)
