"""/api/v1/days/{date}/log: the three-sentence daily review, today's focus blocks and the day-type override."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from .. import security
from ..db import get_conn, tx
from ..schemas.today import DayLogIn, DayLogOut
from ..security import Principal
from ..services import daylog as daylog_service

router = APIRouter(prefix="/api/v1/days", tags=["days"])


@router.get("/{date}/log", response_model=DayLogOut, summary="读取某天的复盘与「最重要」任务")
def get_day_log(
    date: str, conn: sqlite3.Connection = Depends(get_conn), _: Principal = Depends(security.require_browser)
) -> dict:
    return daylog_service.get_log(conn, date)


@router.put("/{date}/log", response_model=DayLogOut, summary="保存某天的复盘（只更新提供的字段）")
def put_day_log(
    date: str,
    body: DayLogIn,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict:
    with tx(conn):
        return daylog_service.put_log(conn, date, body, actor=principal.actor)
