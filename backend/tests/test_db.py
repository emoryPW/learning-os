"""db: pragmas, idempotent transactional migrations, tx() semantics and schema invariants (real SQLite)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app import db

NOW = "2026-09-29T12:00:00.000000Z"


def tables(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def indexes(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}


def add_block(conn, block_id="b_20270104_mon_A", date="2027-01-04", slot_key="mon_A"):
    conn.execute(
        "INSERT INTO plan_blocks(id,date,start_time,end_time,kind,title,origin,slot_key,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (block_id, date, "09:00", "10:30", "work", "t", "template", slot_key, NOW, NOW),
    )


def add_record(conn, record_id="r_1", block_id=None):
    conn.execute(
        "INSERT INTO records(id,block_id,category,level,weight_snapshot,start_utc,end_utc,duration_seconds,source,"
        "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (record_id, block_id, "coding", "deep", 1.0, NOW, NOW, 3600, "manual", NOW, NOW),
    )


def add_timer(conn, timer_id, status):
    conn.execute(
        "INSERT INTO timers(id,status,started_utc,last_seen_utc,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        (timer_id, status, NOW, NOW, NOW, NOW),
    )


# --------------------------------------------------------------------------- connect


def test_connect_sets_required_pragmas_and_row_factory(tmp_path):
    conn = db.connect(tmp_path / "nested" / "x.sqlite3")
    try:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.isolation_level is None
        assert conn.row_factory is sqlite3.Row
        assert not conn.in_transaction
    finally:
        conn.close()


# --------------------------------------------------------------------------- migrate


def test_migrate_applies_001_once_and_is_idempotent(tmp_path):
    conn = db.connect(tmp_path / "m.sqlite3")
    assert db.migrate(conn) == [1]
    assert db.migrate(conn) == []
    assert db.migrate(conn) == []
    rows = conn.execute("SELECT version, name FROM schema_migrations").fetchall()
    assert [(r["version"], r["name"]) for r in rows] == [(1, "001_init")]
    expected = {
        "settings",
        "plan_versions",
        "plan_changes",
        "template_sets",
        "template_blocks",
        "plan_blocks",
        "records",
        "record_segments",
        "timers",
        "timer_segments",
        "day_logs",
        "audit_log",
        "proposals",
    }
    assert expected <= tables(conn)
    conn.close()


def test_fresh_database_has_no_fabricated_rows(conn):
    for table in (
        "records",
        "record_segments",
        "timers",
        "plan_blocks",
        "plan_versions",
        "day_logs",
        "settings",
    ):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table


def test_migrating_from_two_connections_does_not_double_apply(tmp_path):
    path = tmp_path / "shared.sqlite3"
    a, b = db.connect(path), db.connect(path)
    assert db.migrate(a) == [1]
    assert db.migrate(b) == []
    a.close()
    b.close()


def _migrations_dir(tmp_path: Path, monkeypatch, files: dict[str, str]) -> Path:
    folder = tmp_path / "migs"
    folder.mkdir()
    for name, sql in files.items():
        (folder / name).write_text(sql, encoding="utf-8")
    monkeypatch.setattr(db, "MIGRATIONS_DIR", folder)
    return folder


def test_failed_migration_rolls_back_completely_and_can_be_retried(tmp_path, monkeypatch):
    folder = _migrations_dir(
        tmp_path,
        monkeypatch,
        {
            "001_a.sql": "CREATE TABLE a(x INTEGER); -- first; with a semicolon in a comment\nINSERT INTO a VALUES (1);\n",
            "002_bad.sql": "CREATE TABLE b(x INTEGER);\nINSERT INTO b VALUES (1);\nINSERT INTO nope VALUES (1);\n",
        },
    )
    conn = db.connect(tmp_path / "t.sqlite3")
    with pytest.raises(sqlite3.OperationalError):
        db.migrate(conn)
    assert not conn.in_transaction
    assert "a" in tables(conn) and "b" not in tables(conn)
    assert [r[0] for r in conn.execute("SELECT version FROM schema_migrations")] == [1]

    (folder / "002_bad.sql").write_text(
        "CREATE TABLE b(x INTEGER);\nINSERT INTO b VALUES (1);\n", encoding="utf-8"
    )
    assert db.migrate(conn) == [2]
    assert conn.execute("SELECT COUNT(*) FROM b").fetchone()[0] == 1
    assert db.migrate(conn) == []
    conn.close()


def test_migrations_apply_in_numeric_order(tmp_path, monkeypatch):
    _migrations_dir(
        tmp_path,
        monkeypatch,
        {
            "010_c.sql": "CREATE TABLE c(x); INSERT INTO c VALUES ((SELECT COUNT(*) FROM b));",
            "002_b.sql": "CREATE TABLE b(x); INSERT INTO b VALUES (1);",
            "001_a.sql": "CREATE TABLE a(x);",
        },
    )
    conn = db.connect(tmp_path / "o.sqlite3")
    assert db.migrate(conn) == [1, 2, 10]
    assert conn.execute("SELECT x FROM c").fetchone()[0] == 1
    conn.close()


def test_unknown_applied_migration_and_bad_filenames_are_refused(tmp_path, monkeypatch):
    conn = db.connect(tmp_path / "u.sqlite3")
    db.migrate(conn)
    conn.execute("INSERT INTO schema_migrations(version,name,applied_at) VALUES (99,'099_future',?)", (NOW,))
    with pytest.raises(RuntimeError, match="99"):
        db.migrate(conn)
    conn.close()

    _migrations_dir(tmp_path, monkeypatch, {"init.sql": "CREATE TABLE z(x);"})
    other = db.connect(tmp_path / "v.sqlite3")
    with pytest.raises(RuntimeError, match="NNN_name.sql"):
        db.migrate(other)
    other.close()


# --------------------------------------------------------------------------- schema invariants


def test_only_one_active_timer_can_exist(conn):
    assert "uq_one_active_timer" in indexes(conn)
    add_timer(conn, "t_a", "running")
    for status in ("running", "paused"):
        with pytest.raises(sqlite3.IntegrityError):
            add_timer(conn, f"t_{status}", status)
    add_timer(conn, "t_pending", "pending")  # stopped drafts do not count as active
    add_timer(conn, "t_done", "confirmed")
    add_timer(conn, "t_gone", "discarded")
    conn.execute("UPDATE timers SET status='paused' WHERE id='t_a'")
    with pytest.raises(sqlite3.IntegrityError):
        add_timer(conn, "t_b", "running")
    conn.execute("UPDATE timers SET status='pending' WHERE id='t_a'")
    add_timer(conn, "t_b", "running")


def test_foreign_keys_are_enforced(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO plan_changes(version,seq,entity,entity_id,op) VALUES (999,1,'block','x','update')"
        )


def test_deleting_a_plan_block_never_deletes_records(conn):
    add_block(conn)
    add_record(conn, "r_1", block_id="b_20270104_mon_A")
    conn.execute("DELETE FROM plan_blocks WHERE id='b_20270104_mon_A'")
    row = conn.execute("SELECT block_id, duration_seconds FROM records WHERE id='r_1'").fetchone()
    assert row is not None and row["block_id"] is None and row["duration_seconds"] == 3600


def test_plan_block_uniqueness_is_per_date_and_slot_but_custom_blocks_may_repeat(conn):
    add_block(conn)
    with pytest.raises(sqlite3.IntegrityError):
        add_block(conn, block_id="b_other")
    add_block(conn, block_id="b_c1", slot_key=None)
    add_block(conn, block_id="b_c2", slot_key=None)


def test_unlinked_adhoc_records_are_allowed_and_bad_values_rejected(conn):
    add_record(conn, "r_adhoc", block_id=None)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO records(id,category,level,weight_snapshot,start_utc,end_utc,duration_seconds,source,"
            "created_at,updated_at) VALUES ('r_neg','coding','deep',1,?,?,-5,'manual',?,?)",
            (NOW, NOW, NOW, NOW),
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO record_segments(record_id,start_utc,end_utc) VALUES ('r_adhoc',?,?)", (NOW, NOW)
        )


# --------------------------------------------------------------------------- tx


def test_tx_commits_on_success(conn):
    with db.tx(conn):
        conn.execute("INSERT INTO settings(key,value_json,updated_at) VALUES ('a','1',?)", (NOW,))
        assert conn.in_transaction
    assert not conn.in_transaction
    other = db.connect(Path(conn.execute("PRAGMA database_list").fetchone()["file"]))
    assert other.execute("SELECT value_json FROM settings WHERE key='a'").fetchone()[0] == "1"
    other.close()


def test_tx_rolls_back_every_statement_on_error_and_reraises(conn):
    with pytest.raises(ZeroDivisionError):
        with db.tx(conn):
            conn.execute("INSERT INTO settings(key,value_json,updated_at) VALUES ('a','1',?)", (NOW,))
            conn.execute("INSERT INTO settings(key,value_json,updated_at) VALUES ('b','2',?)", (NOW,))
            1 / 0  # noqa: B018
    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0


def test_tx_rolls_back_on_sql_error_midway(conn):
    with pytest.raises(sqlite3.IntegrityError):
        with db.tx(conn):
            conn.execute("INSERT INTO settings(key,value_json,updated_at) VALUES ('a','1',?)", (NOW,))
            conn.execute("INSERT INTO settings(key,value_json,updated_at) VALUES ('a','dup',?)", (NOW,))
    assert conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0


def test_nested_tx_uses_savepoints(conn):
    with db.tx(conn):
        conn.execute("INSERT INTO settings(key,value_json,updated_at) VALUES ('outer','1',?)", (NOW,))
        with pytest.raises(ValueError):
            with db.tx(conn):
                conn.execute("INSERT INTO settings(key,value_json,updated_at) VALUES ('inner','1',?)", (NOW,))
                raise ValueError("inner failure")
        assert conn.in_transaction
        with db.tx(conn):
            conn.execute("INSERT INTO settings(key,value_json,updated_at) VALUES ('inner2','1',?)", (NOW,))
    keys = sorted(r[0] for r in conn.execute("SELECT key FROM settings"))
    assert keys == ["inner2", "outer"]

    with pytest.raises(RuntimeError):
        with db.tx(conn):
            with db.tx(conn):
                conn.execute("INSERT INTO settings(key,value_json,updated_at) VALUES ('x','1',?)", (NOW,))
            raise RuntimeError("outer failure after inner success")
    assert conn.execute("SELECT COUNT(*) FROM settings WHERE key='x'").fetchone()[0] == 0


def test_tx_takes_the_write_lock_immediately(tmp_path):
    path = tmp_path / "lock.sqlite3"
    a = db.connect(path)
    db.migrate(a)
    b = db.connect(path)
    b.execute("PRAGMA busy_timeout=50")
    with db.tx(a):
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            with db.tx(b):
                pass
    with db.tx(b):
        b.execute("INSERT INTO settings(key,value_json,updated_at) VALUES ('ok','1',?)", (NOW,))
    a.close()
    b.close()


def test_get_conn_closes_the_connection_after_the_request(app, mount_router):
    from fastapi import APIRouter, Depends

    seen: list[sqlite3.Connection] = []
    router = APIRouter()

    @router.get("/api/v1/_probe/conn")
    def probe(conn=Depends(db.get_conn)):
        seen.append(conn)
        return {"n": conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]}

    mount_router(app, router)
    from fastapi.testclient import TestClient

    client = TestClient(app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"})
    response = client.get("/api/v1/_probe/conn")
    assert response.status_code == 200 and response.json() == {"n": 0}
    with pytest.raises(sqlite3.ProgrammingError):
        seen[0].execute("SELECT 1")
