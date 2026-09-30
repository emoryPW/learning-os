"""/api/v1/timer: the persistent single timer (browser only). State is computed on the server from timestamps."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from .. import security
from ..db import get_conn, tx
from ..schemas.timer import TimerActionOut, TimerConfirm, TimerConfirmOut, TimerStart, TimerStateOut
from ..security import Principal
from ..services import timer as timer_service

router = APIRouter(prefix="/api/v1/timer", tags=["timer"])


def _action(conn: sqlite3.Connection, timer: dict | None) -> dict:
    return {**timer_service.get_state(conn), "timer": timer}


@router.get("", response_model=TimerStateOut, summary="当前计时器状态（进行中 + 待确认草稿）")
def get_timer_state(
    conn: sqlite3.Connection = Depends(get_conn), _: Principal = Depends(security.require_browser)
) -> dict:
    return timer_service.get_state(conn)


@router.post("/start", response_model=TimerActionOut, status_code=201, summary="开始计时")
def start_timer(
    body: TimerStart | None = None,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict:
    with tx(conn):
        timer = timer_service.start(conn, body if body is not None else TimerStart(), actor=principal.actor)
    return _action(conn, timer)


@router.post("/pause", response_model=TimerActionOut, summary="暂停（暂停的时间不计入投入）")
def pause_timer(
    conn: sqlite3.Connection = Depends(get_conn), principal: Principal = Depends(security.require_browser)
) -> dict:
    with tx(conn):
        timer = timer_service.pause(conn, actor=principal.actor)
    return _action(conn, timer)


@router.post("/resume", response_model=TimerActionOut, summary="继续计时")
def resume_timer(
    conn: sqlite3.Connection = Depends(get_conn), principal: Principal = Depends(security.require_browser)
) -> dict:
    with tx(conn):
        timer = timer_service.resume(conn, actor=principal.actor)
    return _action(conn, timer)


@router.post("/stop", response_model=TimerActionOut, summary="停止计时，生成待确认的草稿（确认前不进入统计）")
def stop_timer(
    conn: sqlite3.Connection = Depends(get_conn), principal: Principal = Depends(security.require_browser)
) -> dict:
    with tx(conn):
        timer = timer_service.stop(conn, actor=principal.actor)
    return _action(conn, timer)


@router.post(
    "/heartbeat",
    response_model=TimerActionOut,
    summary="页面心跳：刷新 last_seen（已失联的计时器不会被刷新）",
)
def heartbeat_timer(
    conn: sqlite3.Connection = Depends(get_conn), _: Principal = Depends(security.require_browser)
) -> dict:
    with tx(conn):
        timer = timer_service.heartbeat(conn)
    return _action(conn, timer)


@router.post("/{timer_id}/confirm", response_model=TimerConfirmOut, summary="确认待确认的草稿并生成投入记录")
def confirm_timer(
    timer_id: str,
    body: TimerConfirm,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict:
    with tx(conn):
        result = timer_service.confirm(conn, timer_id, body, actor=principal.actor)
    return {**_action(conn, result["timer"]), "record": result["record"]}


@router.post("/{timer_id}/discard", response_model=TimerActionOut, summary="放弃计时器（不生成任何记录）")
def discard_timer(
    timer_id: str,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict:
    with tx(conn):
        timer = timer_service.discard(conn, timer_id, actor=principal.actor)
    return _action(conn, timer)
