"""Shared helpers for the test_review_plan_* attack tests. Plain helpers only: there are no tests in here.

Scenario clock (same as test_ai_support): Monday 2026-10-12 10:00 Chicago (15:00Z, CDT). The default plan starts on
2026-10-05, so week one is history, today is a half-finished Monday and the allowed range is 10-13 .. 10-26.
Everything talks to a real SQLite database; nothing here mocks storage or business rules.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable
from typing import Any

from plan_helpers import add_op, db_fingerprint, init_default_plan  # noqa: F401
from test_ai_support import (  # noqa: F401
    EFFORT_TABLES,
    NOW,
    PLAN_START,
    PLAN_TABLES,
    RANGE_END,
    TODAY,
    TOMORROW,
    TZ,
    bid,
    build_scenario,
    make_proposal,
)

from app.db import connect

PLAN_URL = "/api/v1/plan"
AI_URL = "/api/v1/ai"
PROPOSALS_URL = f"{AI_URL}/proposals"

# Tables that hold actual effort, reviews and execution state: plan work must never change a single byte of them.
EXECUTION_TABLES = ("records", "record_segments", "timers", "timer_segments", "day_logs")


def table_dump(conn: sqlite3.Connection, tables: tuple[str, ...]) -> dict[str, list[tuple]]:
    """Every row of every listed table, in a deterministic order (used for byte-for-byte comparisons)."""
    return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY 1, 2")] for t in tables}


def execution_state(conn: sqlite3.Connection) -> str:
    """Digest of the effort records, segments, timers and daily reviews (nothing else)."""
    return hashlib.sha256(
        json.dumps(table_dump(conn, EXECUTION_TABLES), default=str, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def fingerprint_all(conn: sqlite3.Connection) -> str:
    """Digest of the WHOLE logical database (including sqlite_sequence)."""
    return db_fingerprint(conn)


def start_plan(client, freeze, now: str = NOW, start: str = PLAN_START, weeks: int = 6) -> None:
    """Initialise the default plan through the real endpoint with the clock frozen at `now`."""
    freeze(now)
    response = client.post(f"{PLAN_URL}/init", json={"start_date": start, "weeks": weeks})
    assert response.status_code == 200, response.text


def submit(client, body: dict[str, Any], expect: tuple[int, ...] = (200, 201)) -> dict[str, Any]:
    response = client.post(PROPOSALS_URL, json=body)
    assert response.status_code in expect, response.text
    return response.json()


def apply_proposal(client, proposal_id: str, **body: Any):
    return client.post(f"{PROPOSALS_URL}/{proposal_id}/apply", json={"confirm": True, **body})


def error(response) -> dict[str, Any]:
    return response.json()["error"]


def block_rows(conn: sqlite3.Connection, where: str = "1=1", params: tuple = ()) -> list[sqlite3.Row]:
    return conn.execute(
        f"SELECT * FROM plan_blocks WHERE {where} ORDER BY date, start_time, id", params
    ).fetchall()


def run_threads(cfg, targets: list[Callable[[sqlite3.Connection], Any]]) -> list[Any]:
    """Run each target on its own thread with its OWN connection, released together by a barrier."""
    results: list[Any] = [None] * len(targets)
    barrier = threading.Barrier(len(targets))

    def worker(index: int) -> None:
        conn = connect(cfg.db_path)
        try:
            barrier.wait(timeout=10)
            try:
                results[index] = targets[index](conn)
            except Exception as exc:  # noqa: BLE001 - the test inspects what each thread got
                results[index] = exc
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(len(targets))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return results
