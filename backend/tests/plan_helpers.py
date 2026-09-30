"""Stable helpers for tests that need a seeded plan (plan-domain tests and other areas' tests import this).

Import style (pytest puts tests/ on sys.path):  `from plan_helpers import init_default_plan, ...`

Calendar used by default (America/Chicago):
  DEFAULT_NOW    2026-09-29 (Tue) 10:00 local  -> the whole plan is in the future
  MID_PLAN_NOW   2026-10-14 (Wed) 10:00 local  -> 10-05 .. 10-13 are past, today is a class day
  DEFAULT_START  2026-10-05 (Mon): plan start; weeks=6 -> horizon_end 2026-11-15 (Sun)

Nothing here mocks storage or business rules: everything talks to a real SQLite connection.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from typing import Any

from app import timeutil
from app.services import plan as plan_service
from app.services import planread

DEFAULT_START = "2026-10-05"
DEFAULT_NOW = "2026-09-29T15:00:00Z"
MID_PLAN_NOW = "2026-10-14T15:00:00Z"
HORIZON_END = "2026-11-15"


def init_default_plan(
    conn: sqlite3.Connection,
    start: str = DEFAULT_START,
    weeks: int = 6,
    course_range: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Seed the default template and materialise `weeks` weeks from `start` (a real init_plan call)."""
    return plan_service.init_plan(conn, start, weeks, course_range)


def block_id(date: str, slot: str) -> str:
    """Deterministic id of a template block, e.g. block_id('2026-10-05', 'mon-A') == 'b_20261005_mon_A'."""
    return plan_service.plan_block_id(date, slot)


def blocks_on(conn: sqlite3.Connection, date: str, include_cancelled: bool = False) -> list[dict[str, Any]]:
    return planread.list_blocks(conn, date, date, include_cancelled=include_cancelled)


def get_block(conn: sqlite3.Connection, bid: str) -> dict[str, Any]:
    block = planread.get_block(conn, bid)
    assert block is not None, f"block {bid} not found"
    return block


def by_slot(conn: sqlite3.Connection, date: str, slot: str) -> dict[str, Any]:
    return get_block(conn, block_id(date, slot))


# --------------------------------------------------------------------------- operation factories


def add_op(
    date: str,
    start: str,
    end: str,
    title: str = "测试任务",
    category: str = "coding",
    reason: str = "测试",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "op": "add_block",
        "date": date,
        "start_time": start,
        "end_time": end,
        "title": title,
        "category": category,
        "reason": reason,
        **extra,
    }


def update_op(block: str, reason: str = "测试", **changes: Any) -> dict[str, Any]:
    return {"op": "update_block", "block_id": block, "changes": changes, "reason": reason}


def cancel_op(block: str, reason: str = "测试") -> dict[str, Any]:
    return {"op": "cancel_block", "block_id": block, "reason": reason}


def template_op(
    effective_from: str,
    changes: list[dict[str, Any]] | None = None,
    budget: dict[str, int] | None = None,
    reason: str = "测试",
) -> dict[str, Any]:
    op: dict[str, Any] = {"op": "update_template", "effective_from": effective_from, "reason": reason}
    op["changes"] = changes or []
    if budget:
        op["budget"] = budget
    return op


def apply_ops(conn: sqlite3.Connection, ops: list[dict[str, Any]], **kw: Any) -> plan_service.ApplyResult:
    """apply_operations as the browser user would (actor 'user', source 'manual'); override any keyword."""
    kw.setdefault("actor", "user")
    kw.setdefault("source", "manual")
    return plan_service.apply_operations(conn, ops, **kw)


def propose_ops(conn: sqlite3.Connection, ops: list[dict[str, Any]], **kw: Any) -> plan_service.ApplyResult:
    """apply_operations as a confirmed AI proposal (actor 'proposal', source 'proposal')."""
    kw.setdefault("actor", "proposal")
    kw.setdefault("source", "proposal")
    kw.setdefault("proposal_id", "00000000-0000-4000-8000-000000000001")
    return plan_service.apply_operations(conn, ops, **kw)


def codes(result: plan_service.ApplyResult) -> list[str]:
    return [e.code for e in result.errors]


def acked(result: plan_service.ApplyResult) -> list[str]:
    """Warning codes that need acknowledgement in `result` (to feed acknowledged_warnings)."""
    return sorted({w.code for w in result.warnings if w.ack_required})


# --------------------------------------------------------------------------- effort record fixtures (direct SQL)


def insert_record_row(
    conn: sqlite3.Connection,
    *,
    block: str | None = None,
    start_utc: str = "2026-10-06T14:00:00.000000Z",
    end_utc: str = "2026-10-06T15:30:00.000000Z",
    category: str = "coding",
    level: str = "deep",
    weight: float = 1.0,
    record_id: str | None = None,
) -> str:
    """Insert one effort record + its segment directly with SQL (bypasses every service on purpose)."""
    rid = record_id or f"r_{secrets.token_hex(6)}"
    start, end = timeutil.parse_utc(start_utc), timeutil.parse_utc(end_utc)
    stamp = "2026-10-06T16:00:00.000000Z"
    conn.execute(
        "INSERT INTO records(id, block_id, category, level, weight_snapshot, start_utc, end_utc, duration_seconds, "
        "source, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            rid,
            block,
            category,
            level,
            weight,
            start_utc,
            end_utc,
            (end - start).total_seconds(),
            "manual",
            stamp,
            stamp,
        ),
    )
    conn.execute(
        "INSERT INTO record_segments(record_id, start_utc, end_utc) VALUES (?,?,?)", (rid, start_utc, end_utc)
    )
    return rid


def record_snapshot(conn: sqlite3.Connection) -> list[tuple]:
    """Every record and segment row, for 'nothing about actual effort changed' assertions."""
    records = [tuple(r) for r in conn.execute("SELECT * FROM records ORDER BY id")]
    segments = [tuple(r) for r in conn.execute("SELECT * FROM record_segments ORDER BY id")]
    return [*records, *segments]


def count(conn: sqlite3.Connection, table: str, where: str = "1=1", params: tuple = ()) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", params).fetchone()[0])


def db_fingerprint(conn: sqlite3.Connection) -> str:
    """Hash of the whole logical database content. Equal before/after == nothing was written."""
    digest = hashlib.sha256()
    for line in conn.iterdump():
        digest.update(line.encode("utf-8"))
    return digest.hexdigest()
