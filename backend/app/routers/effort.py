"""/api/v1/effort: statistics over confirmed records. The summary is readable with the API token (R scope)."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Query

from .. import security
from ..db import get_conn
from ..schemas.effort import EffortDayDetailOut, EffortSummaryOut
from ..security import Principal
from ..services import effort as effort_service

router = APIRouter(prefix="/api/v1/effort", tags=["effort"])


@router.get(
    "/summary",
    response_model=EffortSummaryOut,
    summary="日期范围内每天的原始投入与加权 effort（最多 400 天，不含任何私人文字）",
)
def effort_summary(
    start: str = Query(..., description="本地开始日期 YYYY-MM-DD"),
    end: str = Query(..., description="本地结束日期 YYYY-MM-DD（含）"),
    include_class: bool | None = Query(None, description="是否包含已确认的课堂投入；缺省取设置中的默认值"),
    category: str | None = Query(None, max_length=40, description="只统计某个类别"),
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_read),
) -> dict:
    return effort_service.summary(conn, start, end, include_class, category)


@router.get(
    "/day/{date}", response_model=EffortDayDetailOut, summary="某一天的明细：计划、实际投入、类别、复盘"
)
def effort_day(
    date: str,
    include_class: bool | None = Query(None),
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_browser),
) -> dict:
    return effort_service.day_detail(conn, date, include_class)
