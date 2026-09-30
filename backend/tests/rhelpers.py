"""Helpers for the records / timer / effort / today tests (real SQLite, no mocks).

Plan blocks are inserted with plain SQL so these tests do not depend on the plan service.
Chicago facts used by the tests: 2026-11-01 is a 25 h day (01:30 occurs twice), 2027-03-14 a 23 h day
(02:30 does not exist); 2027-01-04 is a Monday and Chicago is UTC-6 there.
"""

from __future__ import annotations

import sqlite3
import threading
from typing import Any

from app import db, timeutil
from app.config import Config
from app.services import records
from app.services import settings as settings_service

AFTER_ALL_DST = "2027-12-01T18:00:00Z"  # local Wed 2027-12-01 12:00: every date used in the DST tests is past


def insert_block(
    conn: sqlite3.Connection,
    date: str,
    start: str,
    end: str,
    *,
    kind: str = "work",
    title: str = "块",
    category: str | None = "coding",
    status: str = "planned",
    block_id: str | None = None,
    definition_of_done: str | None = None,
    protected: int = 0,
    slot_key: str | None = None,
) -> str:
    block_id = block_id or f"b_{date.replace('-', '')}_{start.replace(':', '')}"
    now = timeutil.now_utc_str()
    conn.execute(
        "INSERT INTO plan_blocks(id, date, start_time, end_time, kind, title, category, definition_of_done, "
        "protected, status, origin, slot_key, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (block_id, date, start, end, kind, title, category, definition_of_done, protected, status,
         "custom", slot_key, now, now),
    )  # fmt: skip
    return block_id


def mark_initialized(conn: sqlite3.Connection, plan_version: int = 1) -> None:
    """What today_view treats as 'the plan exists': the `plan` setting plus a seed plan version."""
    settings_service.set(conn, "plan", {"start_date": "2027-01-04", "weeks": 6})
    conn.execute(
        "INSERT INTO plan_versions(version, created_at, source, actor, summary) VALUES (?,?,?,?,?)",
        (plan_version, timeutil.now_utc_str(), "seed", "system", "seed"),
    )


def add_record(
    conn: sqlite3.Connection,
    date: str,
    start: str,
    end: str,
    level: str = "deep",
    category: str = "coding",
    **extra: Any,
) -> dict[str, Any]:
    return records.create_manual(
        conn,
        {"date": date, "start_time": start, "end_time": end, "level": level, "category": category, **extra},
    )


def set_block_status(conn: sqlite3.Connection, block_id: str, status: str) -> None:
    conn.execute("UPDATE plan_blocks SET status = ? WHERE id = ?", (status, block_id))


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}


def fresh_connection(cfg: Config) -> sqlite3.Connection:
    """A second, independent connection to the same database file (like another process or a restarted server)."""
    return db.connect(cfg.db_path)


def run_threads(n: int, target) -> list[Any]:
    """Run `target(index)` in n threads released together; returns results or the raised exceptions."""
    barrier = threading.Barrier(n)
    results: list[Any] = [None] * n

    def runner(i: int) -> None:
        try:
            barrier.wait()
            results[i] = target(i)
        except BaseException as exc:  # noqa: BLE001 - collected and asserted on by the test
            results[i] = exc

    threads = [threading.Thread(target=runner, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    return results


def err_code(response) -> str:
    return response.json()["error"]["code"]
