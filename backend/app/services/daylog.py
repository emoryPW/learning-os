"""Daily review / focus / day-type override, and the composite read model behind GET /today.

today_view() only reads: it never materializes plan blocks, moves unfinished work or creates rows.
Plan numbers (minutes), actual time (seconds) and weighted effort (seconds) are always separate fields.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .. import timeutil
from ..constants import DAY_LABELS, DAY_TYPE_LABELS
from ..db import tx
from ..errors import AppError
from ..schemas.today import DayLogIn
from . import audit, effort, planread, records, timer
from . import settings as settings_service

TASK_KINDS = ("work", "class")


def _empty_log(date: str) -> dict[str, Any]:
    return {
        "date": date,
        "done_text": "",
        "blocked_text": "",
        "tomorrow_text": "",
        "focus_block_ids": [],
        "day_type_override": None,
        "exists": False,
        "updated_at": None,
    }


def _stored(row: sqlite3.Row | None, date: str) -> dict[str, Any]:
    if row is None:
        return _empty_log(date)
    return {
        "date": date,
        "done_text": row["done_text"] or "",
        "blocked_text": row["blocked_text"] or "",
        "tomorrow_text": row["tomorrow_text"] or "",
        "focus_block_ids": json.loads(row["focus_json"] or "[]"),
        "day_type_override": row["day_type_override"],
        "exists": True,
        "updated_at": row["updated_at"],
    }


def get_log(conn: sqlite3.Connection, date: str) -> dict[str, Any]:
    """The day's review. Focus ids that meanwhile point at cancelled/missing blocks are hidden, not rewritten."""
    timeutil.parse_date(date)
    log = _stored(conn.execute("SELECT * FROM day_logs WHERE date = ?", (date,)).fetchone(), date)
    if log["focus_block_ids"]:
        live = {b["id"] for b in planread.list_blocks(conn, date, date)}
        log["focus_block_ids"] = [i for i in log["focus_block_ids"] if i in live]
    return log


def _check_focus(conn: sqlite3.Connection, date: str, ids: list[str]) -> list[str]:
    unique = [*dict.fromkeys(ids)]
    live = {b["id"] for b in planread.list_blocks(conn, date, date)}
    unknown = [i for i in unique if i not in live]
    if unknown:
        raise AppError(
            "invalid_focus_block",
            f"「今日最重要」只能从 {date} 当天未取消的计划块中选择，这些不符合：{', '.join(unknown)}。",
            "请刷新页面，重新从当天的安排里选择。",
            status=422,
            details={"block_ids": unknown, "date": date},
        )
    return unique


def put_log(conn: sqlite3.Connection, date: str, payload: Any, actor: str = "user") -> dict[str, Any]:
    """Partial update of the day log; audited; a request that changes nothing writes nothing."""
    timeutil.parse_date(date)
    data = records.coerce_model(DayLogIn, payload)
    provided = data.model_fields_set
    with tx(conn):
        row = conn.execute("SELECT * FROM day_logs WHERE date = ?", (date,)).fetchone()
        current = _stored(row, date)
        new = dict(current)
        for name in ("done_text", "blocked_text", "tomorrow_text"):
            if name in provided:
                new[name] = records.clean_text(getattr(data, name)) or ""
        if "focus_block_ids" in provided:
            new["focus_block_ids"] = _check_focus(conn, date, data.focus_block_ids or [])
        if "day_type_override" in provided:
            new["day_type_override"] = data.day_type_override

        keys = ("done_text", "blocked_text", "tomorrow_text", "focus_block_ids", "day_type_override")
        if all(new[k] == current[k] for k in keys):
            return get_log(conn, date)

        now = timeutil.now_utc_str()
        conn.execute(
            "INSERT INTO day_logs(date, done_text, blocked_text, tomorrow_text, focus_json, day_type_override, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(date) DO UPDATE SET done_text = excluded.done_text, blocked_text = excluded.blocked_text, "
            "tomorrow_text = excluded.tomorrow_text, focus_json = excluded.focus_json, "
            "day_type_override = excluded.day_type_override, updated_at = excluded.updated_at",
            (
                date,
                new["done_text"] or None,
                new["blocked_text"] or None,
                new["tomorrow_text"] or None,
                json.dumps(new["focus_block_ids"]),
                new["day_type_override"],
                now,
                now,
            ),
        )
        audit.log(
            conn,
            "day_log",
            date,
            "update" if row is not None else "create",
            actor,
            before={k: current[k] for k in keys} if row is not None else None,
            after={k: new[k] for k in keys},
        )
    return get_log(conn, date)


def today_view(conn: sqlite3.Connection) -> dict[str, Any]:
    """Everything the Today page needs in one read. Not initialized => empty plan lists, still no error."""
    now = timeutil.utcnow()
    tzname = settings_service.timezone(conn)
    local_now = timeutil.utc_to_local(now, tzname)
    today = local_now.date().isoformat()
    now_minutes = local_now.hour * 60 + local_now.minute
    weekday = timeutil.weekday_of(today)
    day_type = planread.day_type(conn, today)
    initialized = settings_service.has(conn, "plan")
    include_class = settings_service.include_class_default(conn)

    blocks_raw = planread.list_blocks(conn, today, today) if initialized else []
    stats = effort.block_stats(conn, [b["id"] for b in blocks_raw])
    blocks = [{**b, **stats[b["id"]]} for b in blocks_raw]

    current_id = next_id = None
    unfinished: list[str] = []
    for block in blocks:
        if block["kind"] not in TASK_KINDS:
            continue
        start = timeutil.minutes_of_day(block["start_time"])
        end = timeutil.minutes_of_day(block["end_time"])
        if current_id is None and start <= now_minutes < end:
            current_id = block["id"]
        if next_id is None and start > now_minutes and block["status"] not in ("done", "skipped"):
            next_id = block["id"]
        if block["kind"] == "work" and end <= now_minutes and block["status"] in ("planned", "partial"):
            unfinished.append(block["id"])

    counts = effort.plan_counts(blocks_raw)
    day = effort.summary(conn, today, today, include_class=include_class)["days"][0]
    tstate = timer.get_state(conn)
    log = get_log(conn, today)
    return {
        "date": today,
        "weekday": weekday,
        "weekday_label": DAY_LABELS[weekday],
        "day_type": day_type,
        "day_type_label": DAY_TYPE_LABELS[day_type],
        "timezone": tzname,
        "local_time": local_now.strftime("%H:%M"),
        "server_now": timeutil.to_utc_str(now),
        "initialized": initialized,
        "plan_version": planread.current_plan_version(conn),
        "course_range_confirmed": bool(settings_service.course_range(conn)["confirmed"]),
        "include_class": include_class,
        "blocks": blocks,
        "current_block_id": current_id,
        "next_block_id": next_id,
        "focus_block_ids": log["focus_block_ids"] if initialized else [],
        "totals": {
            "planned_work_minutes": counts["planned_work_minutes"],
            "planned_class_minutes": counts["planned_class_minutes"],
            "flex_minutes": counts["flex_minutes"],
            "actual_raw_seconds": day["raw_seconds"],
            "actual_effort_seconds": day["effort_seconds"],
        },
        "unfinished_block_ids": unfinished,
        "active_timer": tstate["active"],
        "pending_timers": tstate["pending"],
        "log": log,
    }
