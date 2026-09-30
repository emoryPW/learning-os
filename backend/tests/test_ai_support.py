"""Shared scenario and factories for the test_ai_* modules. Plain helpers only: there are no tests in here.

The scenario clock is Monday 2026-10-12 10:00 in Chicago (15:00Z, CDT = UTC-5). The default plan starts on
2026-10-05, so the first week is history, today (Mon) is half over and the allowed range is Tue 10-13 .. Mon 10-26.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from plan_helpers import init_default_plan, insert_record_row

from app.services import plan as plan_service

NOW = "2026-10-12T15:00:00Z"
TODAY = "2026-10-12"
PLAN_START = "2026-10-05"
TOMORROW = "2026-10-13"
RANGE_END = "2026-10-26"
TZ = "America/Chicago"

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES_DIR = REPO_ROOT / "examples"
SCHEMAS_DIR = REPO_ROOT / "schemas"

PLAN_TABLES = ("plan_versions", "plan_changes", "plan_blocks", "template_sets", "template_blocks")
EFFORT_TABLES = ("records", "record_segments", "timers", "timer_segments", "day_logs")


def bid(date: str, slot: str) -> str:
    return plan_service.plan_block_id(date, slot)


def build_scenario(conn: sqlite3.Connection) -> dict[str, str]:
    """Default plan from 2026-10-05 plus a little real execution history. Call with the clock frozen at NOW."""
    init_default_plan(conn, PLAN_START)
    plan_service.set_block_status(conn, bid("2026-10-05", "mon-A"), "done")
    plan_service.set_block_status(conn, bid("2026-10-05", "mon-B"), "partial")
    plan_service.set_block_status(conn, bid("2026-10-05", "mon-C"), "skipped")
    plan_service.set_block_status(conn, bid("2026-10-06", "tue-A"), "done")
    ids = {
        # Mon 10-05 09:00-10:30 deep coding, linked to mon-A
        "deep": insert_record_row(
            conn,
            block=bid("2026-10-05", "mon-A"),
            start_utc="2026-10-05T14:00:00.000000Z",
            end_utc="2026-10-05T15:30:00.000000Z",
            category="coding",
            level="deep",
            weight=1.0,
        ),
        # Mon 10-05 10:45-12:45 normal coursework, linked to mon-B
        "normal": insert_record_row(
            conn,
            block=bid("2026-10-05", "mon-B"),
            start_utc="2026-10-05T15:45:00.000000Z",
            end_utc="2026-10-05T17:45:00.000000Z",
            category="coursework",
            level="normal",
            weight=0.5,
        ),
        # Tue 10-06 13:00-14:00 low job search, not linked to any block (ad-hoc work)
        "low": insert_record_row(
            conn,
            start_utc="2026-10-06T18:00:00.000000Z",
            end_utc="2026-10-06T19:00:00.000000Z",
            category="job_search",
            level="low",
            weight=0.25,
        ),
    }
    return ids


def make_proposal(
    base_version: int,
    operations: list[dict[str, Any]],
    *,
    summary: str = "调整未来一周的安排",
    allowed: tuple[str, str] | None = (TOMORROW, RANGE_END),
    proposal_id: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": "1.0",
        "proposal_id": proposal_id or str(uuid.uuid4()),
        "base_plan_version": base_version,
        "timezone": TZ,
        "summary": summary,
    }
    if allowed is not None:
        body["allowed_range"] = {"start_date": allowed[0], "end_date": allowed[1]}
    body["operations"] = operations
    body.update(extra)
    return body


def table_rows(conn: sqlite3.Connection, table: str) -> list[tuple]:
    return [tuple(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2")]


def snapshot(conn: sqlite3.Connection, tables: tuple[str, ...]) -> dict[str, list[tuple]]:
    return {t: table_rows(conn, t) for t in tables}


def fingerprint(conn: sqlite3.Connection, tables: tuple[str, ...] = PLAN_TABLES) -> str:
    digest = hashlib.sha256()
    for table, rows in snapshot(conn, tables).items():
        digest.update(json.dumps([table, rows], default=str, ensure_ascii=False).encode("utf-8"))
    return digest.hexdigest()


def proposal_count(conn: sqlite3.Connection, where: str = "1=1", params: tuple = ()) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM proposals WHERE {where}", params).fetchone()[0])


def find_block(ctx: dict[str, Any], date: str, slot: str) -> dict[str, Any]:
    for day in ctx["upcoming_plan"]["days"]:
        if day["date"] == date:
            for block in day["blocks"]:
                if block["slot_key"] == slot:
                    return block
    raise AssertionError(f"block {date} {slot} not in context")


def all_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def codes(items: list[dict[str, Any]]) -> list[str]:
    return [item["code"] for item in items]
