"""The single persistent timer (ARCHITECTURE.md 3.2).

All state is in SQLite (timers, timer_segments) and every number is computed from stored timestamps at the
moment it is asked for; a browser counter can only decorate what the server reports.

  running -> paused <-> running -> pending (stopped, awaiting confirmation) -> confirmed | discarded

* At most one active (running|paused) timer exists system-wide; the partial unique index has the last word.
* Stale: a RUNNING timer with no interaction for `timer_stale_minutes`. Its counted time ends at
  last_seen + GRACE_SECONDS and the rest up to "now" is reported as `uncertain`. It is only counted when the user
  explicitly supplies segments that include it when confirming.
  Only stop / discard / read / heartbeat-without-effect are possible on a stale timer, so a browser waking from
  sleep can never silently turn the gap into effort.
* `stopped_utc` is the instant the user pressed stop, except for a paused timer, where it is the pause instant.
  So a pending draft's uncertain gap is exactly (end of its last closed segment, stopped_utc), non-empty only
  when a stale running timer was truncated.
* Pending and discarded timers never reach the statistics; confirming creates a record through
  records.create_record, i.e. the same validation as manual entry. A failed confirmation leaves the timer pending.
"""

from __future__ import annotations

import math
import secrets
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from .. import timeutil
from ..constants import CATEGORY_KEYS
from ..db import tx
from ..errors import AppError
from ..schemas.timer import TimerConfirm, TimerStart
from . import audit, effort, planread, records
from . import settings as settings_service

GRACE_SECONDS = 90
_GRACE = timedelta(seconds=GRACE_SECONDS)
ACTIVE = ("running", "paused")


# --------------------------------------------------------------------------- reading


def _get_row(conn: sqlite3.Connection, timer_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM timers WHERE id = ?", (timer_id,)).fetchone()
    if row is None:
        raise AppError(
            "timer_not_found",
            f"找不到计时器：{timer_id}。",
            "请刷新页面获取最新的计时器状态。",
            status=404,
            details={"timer_id": timer_id},
        )
    return row


def _active_row(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM timers WHERE status IN ('running','paused') LIMIT 1").fetchone()


def _stale_cutoff(row: sqlite3.Row, now: datetime, stale_minutes: int) -> datetime | None:
    """End of the trustworthy time of a stale RUNNING timer, else None."""
    if row["status"] != "running":
        return None
    last_seen = timeutil.parse_utc(row["last_seen_utc"])
    if now - last_seen <= timedelta(minutes=stale_minutes):
        return None
    return min(last_seen + _GRACE, now)


def _seconds(start: datetime, end: datetime) -> float:
    return max((end - start).total_seconds(), 0.0)


def _view(conn: sqlite3.Connection, row: sqlite3.Row, now: datetime, stale_minutes: int) -> dict[str, Any]:
    cutoff = _stale_cutoff(row, now, stale_minutes)
    segments: list[dict[str, Any]] = []
    open_since: str | None = None
    closed_ends: list[str] = []
    for seg in conn.execute(
        "SELECT start_utc, end_utc FROM timer_segments WHERE timer_id = ? ORDER BY id", (row["id"],)
    ):
        start = timeutil.parse_utc(seg["start_utc"])
        if seg["end_utc"] is None:
            open_since = seg["start_utc"]
            seconds = _seconds(start, cutoff or now)
        else:
            closed_ends.append(seg["end_utc"])
            seconds = _seconds(start, timeutil.parse_utc(seg["end_utc"]))
        segments.append({"start_utc": seg["start_utc"], "end_utc": seg["end_utc"], "seconds": seconds})

    uncertain: dict[str, Any] | None = None
    if cutoff is not None and cutoff < now:
        uncertain = {
            "start_utc": timeutil.to_utc_str(cutoff),
            "end_utc": timeutil.to_utc_str(now),
            "seconds": _seconds(cutoff, now),
        }
    elif (
        row["status"] == "pending"
        and row["stopped_utc"]
        and closed_ends
        and row["stopped_utc"] > max(closed_ends)
    ):
        gap_start = max(closed_ends)
        uncertain = {
            "start_utc": gap_start,
            "end_utc": row["stopped_utc"],
            "seconds": _seconds(timeutil.parse_utc(gap_start), timeutil.parse_utc(row["stopped_utc"])),
        }

    block_title = None
    if row["block_id"]:
        block = planread.get_block(conn, row["block_id"])
        block_title = block["title"] if block else None
    return {
        "id": row["id"],
        "status": row["status"],
        "block_id": row["block_id"],
        "block_title": block_title,
        "category": row["category"],
        "title": row["title"],
        "started_utc": row["started_utc"],
        "stopped_utc": row["stopped_utc"],
        "last_seen_utc": row["last_seen_utc"],
        "segments": segments,
        "elapsed_seconds": math.fsum(s["seconds"] for s in segments),
        "open_since_utc": open_since,
        "stale": cutoff is not None,
        "uncertain": uncertain,
        "record_id": row["record_id"],
    }


def get_timer(conn: sqlite3.Connection, timer_id: str) -> dict[str, Any]:
    return _view(
        conn, _get_row(conn, timer_id), timeutil.utcnow(), settings_service.timer_stale_minutes(conn)
    )


def get_state(conn: sqlite3.Connection) -> dict[str, Any]:
    """{active, pending[], server_now, stale_minutes}. Read-only: it never refreshes last_seen."""
    now = timeutil.utcnow()
    stale_minutes = settings_service.timer_stale_minutes(conn)
    active = _active_row(conn)
    pending = conn.execute(
        "SELECT * FROM timers WHERE status = 'pending' ORDER BY started_utc, id"
    ).fetchall()
    return {
        "active": _view(conn, active, now, stale_minutes) if active else None,
        "pending": [_view(conn, r, now, stale_minutes) for r in pending],
        "server_now": timeutil.to_utc_str(now),
        "stale_minutes": stale_minutes,
    }


# --------------------------------------------------------------------------- transitions


def _already_active(conn: sqlite3.Connection) -> AppError:
    active = _active_row(conn)
    view = (
        _view(conn, active, timeutil.utcnow(), settings_service.timer_stale_minutes(conn)) if active else None
    )
    return AppError(
        "timer_already_active",
        "已经有一个计时器在进行中（同一时间只能有一个，包括其他浏览器标签页）。",
        "请先回到那个计时器，暂停、停止或放弃它，再开始新的。",
        status=409,
        details={"active": view},
    )


def _insert_timer(
    conn: sqlite3.Connection, block_id: str | None, category: str | None, title: str | None, now: str
) -> str:
    timer_id = f"t_{secrets.token_hex(6)}"
    try:
        conn.execute(
            "INSERT INTO timers(id, status, block_id, category, title, started_utc, last_seen_utc, created_at, updated_at) "
            "VALUES (?, 'running', ?, ?, ?, ?, ?, ?, ?)",
            (timer_id, block_id, category, title, now, now, now, now),
        )
    except sqlite3.IntegrityError:
        raise _already_active(conn) from None
    conn.execute("INSERT INTO timer_segments(timer_id, start_utc) VALUES (?, ?)", (timer_id, now))
    return timer_id


def start(
    conn: sqlite3.Connection,
    payload: Any = None,
    actor: str = "user",
    *,
    block_id: str | None = None,
    category: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Start a running timer, optionally for a plan block. 409 timer_already_active if one is active.

    Takes a TimerStart/dict payload, or block_id/category/title as keywords.
    """
    if payload is None:
        given = {"block_id": block_id, "category": category, "title": title}
        payload = {k: v for k, v in given.items() if v is not None}
    form = records.coerce_model(TimerStart, payload)
    title = records.clean_text(form.title)
    with tx(conn):
        block = records.check_block(conn, form.block_id)
        category = form.category or (
            block["category"] if block and block["category"] in CATEGORY_KEYS else None
        )
        effort.check_category(category)
        if _active_row(conn) is not None:
            raise _already_active(conn)
        now = timeutil.now_utc_str()
        timer_id = _insert_timer(conn, form.block_id, category, title, now)
        audit.log(
            conn,
            "timer",
            timer_id,
            "start",
            actor,
            after={"block_id": form.block_id, "category": category, "title": title, "started_utc": now},
        )
    return get_timer(conn, timer_id)


def _require_active(conn: sqlite3.Connection) -> sqlite3.Row:
    row = _active_row(conn)
    if row is None:
        raise AppError(
            "no_active_timer",
            "当前没有进行中的计时器。",
            "请先开始一个计时器；如果它已在其他标签页停止，请刷新页面。",
            status=409,
        )
    return row


def _stale_refusal(view: dict[str, Any]) -> AppError:
    return AppError(
        "timer_stale",
        "这个计时器已经很久没有活动（浏览器可能被挂起，或电脑休眠过），应用无法确认这段时间你是否真的在工作。",
        "请先「停止」并核对时间：可信的部分会保留，不确定的部分由你决定是否计入；需要继续工作就再开始一个新计时器。",
        status=409,
        details={"timer": view},
    )


def pause(conn: sqlite3.Connection, actor: str = "user") -> dict[str, Any]:
    with tx(conn):
        row = _require_active(conn)
        stale_minutes = settings_service.timer_stale_minutes(conn)
        now = timeutil.utcnow()
        if _stale_cutoff(row, now, stale_minutes) is not None:
            raise _stale_refusal(_view(conn, row, now, stale_minutes))
        if row["status"] != "running":
            raise AppError(
                "timer_not_running", "计时器已经处于暂停状态。", "请点击「继续」恢复计时。", status=409
            )
        stamp = timeutil.to_utc_str(now)
        _close_open_segment(conn, row["id"], stamp)
        conn.execute(
            "UPDATE timers SET status = 'paused', last_seen_utc = ?, updated_at = ? WHERE id = ?",
            (stamp, stamp, row["id"]),
        )
    return get_timer(conn, row["id"])


def resume(conn: sqlite3.Connection, actor: str = "user") -> dict[str, Any]:
    with tx(conn):
        row = _require_active(conn)
        if row["status"] != "paused":
            raise AppError(
                "timer_not_paused", "计时器正在计时，不需要继续。", "如需暂停请点击「暂停」。", status=409
            )
        stamp = timeutil.now_utc_str()
        conn.execute("INSERT INTO timer_segments(timer_id, start_utc) VALUES (?, ?)", (row["id"], stamp))
        conn.execute(
            "UPDATE timers SET status = 'running', last_seen_utc = ?, updated_at = ? WHERE id = ?",
            (stamp, stamp, row["id"]),
        )
    return get_timer(conn, row["id"])


def _close_open_segment(conn: sqlite3.Connection, timer_id: str, end_utc: str) -> None:
    """Close the open segment at end_utc (never before its own start; empty segments are ignored later)."""
    conn.execute(
        "UPDATE timer_segments SET end_utc = MAX(?, start_utc) WHERE timer_id = ? AND end_utc IS NULL",
        (end_utc, timer_id),
    )


def stop(conn: sqlite3.Connection, actor: str = "user") -> dict[str, Any]:
    """Close the timer into a pending draft. A stale timer is truncated at last_seen + grace (rest = uncertain)."""
    with tx(conn):
        row = _require_active(conn)
        now = timeutil.utcnow()
        stamp = timeutil.to_utc_str(now)
        cutoff = _stale_cutoff(row, now, settings_service.timer_stale_minutes(conn))
        if row["status"] == "running":
            _close_open_segment(conn, row["id"], timeutil.to_utc_str(cutoff or now))
            stopped = stamp
        else:
            ends = conn.execute(
                "SELECT MAX(end_utc) FROM timer_segments WHERE timer_id = ? AND end_utc IS NOT NULL",
                (row["id"],),
            ).fetchone()[0]
            stopped = ends or row["started_utc"]
        conn.execute(
            "UPDATE timers SET status = 'pending', stopped_utc = ?, updated_at = ? WHERE id = ?",
            (stopped, stamp, row["id"]),
        )
        draft = get_timer(conn, row["id"])
        audit.log(
            conn,
            "timer",
            row["id"],
            "stop",
            actor,
            after={
                "stopped_utc": stopped,
                "counted_seconds": draft["elapsed_seconds"],
                "uncertain": draft["uncertain"],
            },
        )
    return draft


def heartbeat(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Tell the server a page is still looking. Returns the active timer, or None when there is none.

    A stale running timer is NOT refreshed: waking from sleep must not legitimise the gap. It stays stale until
    the user stops or discards it.
    """
    with tx(conn):
        row = _active_row(conn)
        if row is None:
            return None
        now = timeutil.utcnow()
        if _stale_cutoff(row, now, settings_service.timer_stale_minutes(conn)) is None:
            stamp = timeutil.to_utc_str(now)
            conn.execute(
                "UPDATE timers SET last_seen_utc = ?, updated_at = ? WHERE id = ?", (stamp, stamp, row["id"])
            )
    return get_timer(conn, row["id"])


def discard(conn: sqlite3.Connection, timer_id: str, actor: str = "user") -> dict[str, Any]:
    """Give up a running, paused or pending timer. Nothing is recorded."""
    with tx(conn):
        row = _get_row(conn, timer_id)
        if row["status"] not in (*ACTIVE, "pending"):
            raise AppError(
                "timer_not_open",
                "这个计时器已经处理完毕（已确认或已放弃），不能再放弃。",
                "如果需要删除对应的投入记录，请在记录列表中操作。",
                status=409,
                details={"status": row["status"], "record_id": row["record_id"]},
            )
        stamp = timeutil.now_utc_str()
        if row["status"] == "running":
            _close_open_segment(conn, row["id"], stamp)
        conn.execute(
            "UPDATE timers SET status = 'discarded', stopped_utc = COALESCE(stopped_utc, ?), updated_at = ? WHERE id = ?",
            (stamp, stamp, row["id"]),
        )
        audit.log(
            conn,
            "timer",
            row["id"],
            "discard",
            actor,
            before={"status": row["status"]},
            after={"status": "discarded"},
        )
    return get_timer(conn, timer_id)


def _draft_segments(conn: sqlite3.Connection, timer_id: str) -> list[tuple[datetime, datetime]]:
    rows = conn.execute(
        "SELECT start_utc, end_utc FROM timer_segments WHERE timer_id = ? AND end_utc IS NOT NULL ORDER BY id",
        (timer_id,),
    ).fetchall()
    return [
        (timeutil.parse_utc(r["start_utc"]), timeutil.parse_utc(r["end_utc"]))
        for r in rows
        if r["end_utc"] > r["start_utc"]
    ]


def confirm(conn: sqlite3.Connection, timer_id: str, payload: Any, actor: str = "user") -> dict[str, Any]:
    """Turn a pending draft into a record. Returns {'timer': view, 'record': record}.

    Time comes from the draft segments unless the form supplies its own (local time or explicit segments), which
    is the only way to include an `uncertain` gap. Validation failures roll everything back: the timer stays pending.
    """
    form = records.coerce_model(TimerConfirm, payload)
    tzname = settings_service.timezone(conn)
    with tx(conn):
        row = _get_row(conn, timer_id)
        if row["status"] != "pending":
            already = row["status"] == "confirmed"
            raise AppError(
                "timer_not_pending",
                "这个计时器已经确认过了，不会重复生成记录。"
                if already
                else "只有已停止、待确认的计时器才能确认。",
                "请在记录列表中查看/修改那条记录。" if already else "请先停止计时器，再核对并确认。",
                status=409,
                details={"status": row["status"], "record_id": row["record_id"], "timer_id": row["id"]},
            )
        segments = records.resolve_time(form, tzname)
        if segments is None:
            segments = _draft_segments(conn, row["id"])
        record = records.create_record(
            conn,
            segments=segments,
            level=form.level,
            content=form,
            defaults={"block_id": row["block_id"], "category": row["category"], "title": row["title"]},
            source="timer",
            timer_id=row["id"],
            actor=actor,
        )
        stamp = timeutil.now_utc_str()
        conn.execute(
            "UPDATE timers SET status = 'confirmed', record_id = ?, updated_at = ? WHERE id = ? AND status = 'pending'",
            (record["id"], stamp, row["id"]),
        )
        audit.log(
            conn,
            "timer",
            row["id"],
            "confirm",
            actor,
            before={"status": "pending"},
            after={"status": "confirmed", "record_id": record["id"]},
        )
    return {"timer": get_timer(conn, timer_id), "record": record}
