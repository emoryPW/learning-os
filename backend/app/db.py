"""SQLite access: connections, migrations and the single transaction primitive."""

from __future__ import annotations

import itertools
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi import Request

from .timeutil import now_utc_str

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_MIGRATION_NAME = re.compile(r"^(\d{3,})_[A-Za-z0-9_\-]+\.sql$")
_savepoint_ids = itertools.count(1)


def connect(path: Path) -> sqlite3.Connection:
    """Open a per-request style connection: autocommit mode (we issue BEGIN/COMMIT ourselves), Row results."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        # Create the file 0600 ourselves: sqlite3 would honour the umask and leave it readable until a later chmod.
        # (SQLite gives -wal/-shm the main file's permissions.)
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _split_statements(script: str) -> Iterator[str]:
    """Split a SQL script into complete statements (executescript cannot run inside our transaction)."""
    start = 0
    for end, char in enumerate(script):
        if char == ";" and sqlite3.complete_statement(script[start : end + 1]):
            yield script[start : end + 1]
            start = end + 1
    if script[start:].strip():
        yield script[start:]


def _discover_migrations() -> list[tuple[int, str, Path]]:
    found: dict[int, tuple[str, Path]] = {}
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        m = _MIGRATION_NAME.match(f.name)
        if not m:
            raise RuntimeError(f"迁移文件名不合规范（应为 NNN_name.sql）：{f.name}")
        version = int(m.group(1))
        if version in found:
            raise RuntimeError(f"迁移编号重复：{version}")
        found[version] = (f.stem, f)
    return [(v, name, path) for v, (name, path) in sorted(found.items())]


def migrate(conn: sqlite3.Connection) -> list[int]:
    """Apply pending migrations/NNN_*.sql in order, one transaction each. Idempotent. Returns applied versions."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    migrations = _discover_migrations()
    known = {v for v, _, _ in migrations}
    applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    unknown = applied - known
    if unknown:
        raise RuntimeError(
            f"数据库包含本程序不认识的迁移版本 {sorted(unknown)}，可能来自更新版本的 Learning OS。请升级程序，不要降级使用。"
        )
    newly: list[int] = []
    for version, name, path in migrations:
        if version in applied:
            continue
        sql = path.read_text(encoding="utf-8")
        conn.execute("BEGIN IMMEDIATE")
        try:
            already = conn.execute("SELECT 1 FROM schema_migrations WHERE version=?", (version,)).fetchone()
            if not already:
                for statement in _split_statements(sql):
                    conn.execute(statement)
                conn.execute(
                    "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?,?,?)",
                    (version, name, now_utc_str()),
                )
                newly.append(version)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return newly


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE ... COMMIT; any exception rolls everything back and re-raises.

    Re-entrant: inside an open transaction this becomes a SAVEPOINT, so a failing inner block undoes only
    itself and an outer block can still decide to roll back everything.
    """
    if conn.in_transaction:
        name = f"lo_sp_{next(_savepoint_ids)}"
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield conn
            conn.execute(f"RELEASE {name}")
        except BaseException:
            if conn.in_transaction:
                conn.execute(f"ROLLBACK TO {name}")
                conn.execute(f"RELEASE {name}")
            raise
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    """FastAPI dependency: one connection per request, DB path taken from app.state.cfg."""
    conn = connect(request.app.state.cfg.db_path)
    try:
        yield conn
    finally:
        conn.close()
