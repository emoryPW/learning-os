"""Append-only audit trail for execution-side changes (records, block status, settings, tokens, proposals...).

Plan changes have their own version history (plan_versions / plan_changes); this table never stores secrets.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .. import timeutil


def _dump(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def log(
    conn: sqlite3.Connection,
    entity: str,
    entity_id: str,
    action: str,
    actor: str,
    before: Any = None,
    after: Any = None,
    note: str | None = None,
) -> int:
    """Insert one audit row and return its id. Call inside the caller's transaction."""
    cur = conn.execute(
        "INSERT INTO audit_log(ts, entity, entity_id, action, actor, before_json, after_json, note) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (timeutil.now_utc_str(), entity, str(entity_id), action, actor, _dump(before), _dump(after), note),
    )
    return int(cur.lastrowid or 0)


def _row(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": r["id"],
        "ts": r["ts"],
        "entity": r["entity"],
        "entity_id": r["entity_id"],
        "action": r["action"],
        "actor": r["actor"],
        "before": json.loads(r["before_json"]) if r["before_json"] else None,
        "after": json.loads(r["after_json"]) if r["after_json"] else None,
        "note": r["note"],
    }


def recent(
    conn: sqlite3.Connection,
    limit: int = 50,
    entity: str | None = None,
    entity_id: str | None = None,
) -> list[dict[str, Any]]:
    """Newest first."""
    where, params = [], []
    if entity is not None:
        where.append("entity = ?")
        params.append(entity)
    if entity_id is not None:
        where.append("entity_id = ?")
        params.append(str(entity_id))
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    rows = conn.execute(
        f"SELECT * FROM audit_log {clause} ORDER BY id DESC LIMIT ?", (*params, max(1, min(limit, 500)))
    ).fetchall()
    return [_row(r) for r in rows]
