"""Read-only views of the plan. Every mutation goes through services/plan.py (apply_operations)."""

from __future__ import annotations

import sqlite3
from typing import Any

from .. import timeutil
from ..constants import WEEKDAY_DEFAULT_DAY_TYPE

BLOCK_COLUMNS = (
    "id, date, start_time, end_time, kind, title, category, definition_of_done, depth, protected, "
    "course_code, location, note, output_link, status, origin, slot_key, customized"
)


def row_to_block(row: sqlite3.Row) -> dict[str, Any]:
    block = {key: row[key] for key in row.keys()}
    block["protected"] = bool(block["protected"])
    block["customized"] = bool(block["customized"])
    block["duration_minutes"] = timeutil.minutes_of_day(block["end_time"]) - timeutil.minutes_of_day(
        block["start_time"]
    )
    return block


def current_plan_version(conn: sqlite3.Connection) -> int:
    """Highest plan version, 0 before any plan exists."""
    return int(conn.execute("SELECT COALESCE(MAX(version), 0) FROM plan_versions").fetchone()[0])


def get_block(conn: sqlite3.Connection, block_id: str) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {BLOCK_COLUMNS} FROM plan_blocks WHERE id = ?", (block_id,)).fetchone()
    return row_to_block(row) if row else None


def list_blocks(
    conn: sqlite3.Connection, start: str, end: str, include_cancelled: bool = False
) -> list[dict[str, Any]]:
    """Blocks with start <= date <= end (inclusive), ordered by date then start time."""
    sql = f"SELECT {BLOCK_COLUMNS} FROM plan_blocks WHERE date >= ? AND date <= ?"
    if not include_cancelled:
        sql += " AND status != 'cancelled'"
    sql += " ORDER BY date, start_time, end_time, id"
    return [row_to_block(r) for r in conn.execute(sql, (start, end))]


def day_type(conn: sqlite3.Connection, date: str) -> str:
    """'focus' | 'class' | 'recovery': the day log override wins over the weekday default."""
    row = conn.execute("SELECT day_type_override FROM day_logs WHERE date = ?", (date,)).fetchone()
    if row is not None and row["day_type_override"]:
        return row["day_type_override"]
    return WEEKDAY_DEFAULT_DAY_TYPE[timeutil.weekday_of(date)]
