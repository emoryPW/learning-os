"""/api/v1/today: one read model for the Today page (browser only, never writes)."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from .. import security
from ..db import get_conn
from ..schemas.today import TodayOut
from ..security import Principal
from ..services import daylog as daylog_service

router = APIRouter(prefix="/api/v1/today", tags=["today"])


@router.get("", response_model=TodayOut, summary="今日视图：计划、当前/下一项、计时器、实际投入与 effort")
def get_today(
    conn: sqlite3.Connection = Depends(get_conn), _: Principal = Depends(security.require_browser)
) -> dict:
    return daylog_service.today_view(conn)
