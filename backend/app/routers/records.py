"""/api/v1/records: manual effort records (browser only). All rules live in services/records.py."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Query

from .. import security
from ..db import get_conn, tx
from ..schemas.records import AuditTrailOut, RecordCreate, RecordDelete, RecordListOut, RecordOut, RecordPatch
from ..security import Principal
from ..services import records as records_service

router = APIRouter(prefix="/api/v1/records", tags=["records"])


@router.get("", response_model=RecordListOut, summary="投入记录列表（按本地日期范围，或某个计划块）")
def list_records(
    start: str | None = Query(None, description="本地开始日期 YYYY-MM-DD；不填且无 block_id 时取最近 30 天"),
    end: str | None = Query(None, description="本地结束日期 YYYY-MM-DD（含）"),
    block_id: str | None = Query(None, max_length=80),
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_browser),
) -> dict:
    return records_service.list_records(conn, start, end, block_id)


@router.post("", response_model=RecordOut, status_code=201, summary="手动补记一条实际投入")
def create_record(
    body: RecordCreate,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict:
    with tx(conn):
        return records_service.create_manual(conn, body, actor=principal.actor)


@router.get("/{record_id}", response_model=RecordOut, summary="读取一条投入记录")
def get_record(
    record_id: str,
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_browser),
) -> dict:
    return records_service.get(conn, record_id)


@router.patch("/{record_id}", response_model=RecordOut, summary="修改一条投入记录（只更新提供的字段）")
def patch_record(
    record_id: str,
    body: RecordPatch,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict:
    with tx(conn):
        return records_service.update(conn, record_id, body, actor=principal.actor)


@router.delete("/{record_id}", response_model=RecordOut, summary="删除一条投入记录（需要 confirm=true）")
def delete_record(
    record_id: str,
    body: RecordDelete | None = None,
    confirm: bool = Query(False, description='也可以用请求体 {"confirm": true}'),
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict:
    confirmed = confirm or bool(body and body.confirm)
    with tx(conn):
        return records_service.delete(conn, record_id, confirm=confirmed, actor=principal.actor)


@router.get("/{record_id}/audit", response_model=AuditTrailOut, summary="一条投入记录的审计轨迹（新的在前）")
def record_audit(
    record_id: str,
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_browser),
) -> dict:
    return records_service.audit_trail(conn, record_id)
