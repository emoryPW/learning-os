"""Shared helpers for the backup tests (no tests here): populate every table with plain SQL and dump raw rows.

Nothing in this module calls another agent's service; it only depends on the DB schema (001_init.sql).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from app import timeutil
from app.config import Config
from app.db import connect, migrate
from app.services import backup as backup_service

NOW = "2027-01-06T18:00:00.000000Z"
TABLES = backup_service.TABLES

TOKEN_MARKER_NOTE = "private note: remember to email recruiter"


def j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def make_db(tmp_path: Path, name: str) -> tuple[Config, sqlite3.Connection]:
    cfg = Config(data_dir=tmp_path / name, static_dir=tmp_path / "no-static")
    conn = connect(cfg.db_path)
    migrate(conn)
    return cfg, conn


def seed_all(conn: sqlite3.Connection, *, with_active_timer: bool = True) -> None:
    """Every table gets realistic rows: seed/manual/proposal/undo versions, class + custom blocks, records that
    cross midnight, a paused record, a deleted record, all timer states, day logs, audit rows and proposals."""
    ex = conn.execute
    ins = "INSERT INTO settings(key, value_json, updated_at) VALUES (?,?,?)"
    for key, value in {
        "timezone": "America/Chicago",
        "effort_levels": {
            "deep": {"label": "深度投入", "weight": 1.0},
            "normal": {"label": "普通投入", "weight": 0.5},
            "low": {"label": "低投入", "weight": 0.25},
            "rest": {"label": "休息/纯等待", "weight": 0.0},
        },
        "plan": {"start_date": "2027-01-04", "weeks": 6},
        "course_range": {"valid_from": "2027-01-04", "valid_until": "2027-03-12", "confirmed": True},
        "goals": {"profile": "MPCS", "targets": ["Summer 2027 SWE internship"]},
        "timer_stale_minutes": 20,
    }.items():
        ex(ins, (key, j(value), NOW))

    versions = [
        (1, "seed", "system", "初始计划", None, None, None, 0),
        (2, "manual", "user", "手动调整周一 D 块", "本周先做简历", None, None, 0),
        (
            3,
            "proposal",
            "api",
            "应用提案 p-applied",
            "面试邀请",
            "11111111-1111-4111-8111-111111111111",
            None,
            4,
        ),
        (4, "undo", "user", "撤销版本 3", None, None, 3, 0),
    ]
    for v, source, actor, summary, reason, pid, undo_of, undone_by in versions:
        ex(
            "INSERT INTO plan_versions(version, created_at, source, actor, summary, reason, proposal_id,"
            " undo_of_version, undone_by_version) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                v,
                f"2027-01-0{v}T12:00:00.000000Z",
                source,
                actor,
                summary,
                reason,
                pid,
                undo_of,
                undone_by or None,
            ),
        )
    for seq, (version, entity, entity_id, op) in enumerate(
        [(2, "block", "b_20270104_mon_D", "update"), (3, "block", "b_abcdef123456", "create"),
         (3, "template_set", "ts_1", "update"), (4, "block", "b_abcdef123456", "cancel")]
    ):  # fmt: skip
        ex(
            "INSERT INTO plan_changes(version, seq, entity, entity_id, op, before_json, after_json, reason)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (version, seq, entity, entity_id, op, j({"title": "旧"}), j({"title": "新"}), "原因"),
        )

    for sid, eff, budget in [
        ("ts_1", "2027-01-04", {"coding": 450, "coursework": 630}),
        ("ts_2", "2027-02-01", {"coding": 450, "coursework": 630, "review": 60}),
    ]:
        ex(
            "INSERT INTO template_sets(id, effective_from, active, budget_json, timezone, label, created_version,"
            " created_at) VALUES (?,?,?,?,?,?,?,?)",
            (sid, eff, 1, j(budget), "America/Chicago", "默认模板", 1, NOW),
        )
    tb = "INSERT INTO template_blocks(id, set_id, slot_key, weekday, start_time, end_time, kind, title, category," \
         " definition_of_done, depth, protected, course_code, location, note, sort) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"  # fmt: skip
    ex(tb, ("tb_1", "ts_1", "mon-A", 0, "09:00", "10:30", "work", "独立编码 / 算法", "coding", "做完两题", "deep", 0, None, None, None, 1))  # fmt: skip
    ex(tb, ("tb_2", "ts_1", "wed-51046", 2, "14:00", "17:00", "class", "Intermediate Python Programming", "coursework", None, None, 1, "MPCS 51046", "线上", "提前到学校", 2))  # fmt: skip
    ex(tb, ("tb_3", "ts_1", "mon-brk1", 0, "10:30", "10:45", "break", "休息", None, None, None, 0, None, None, None, 3))  # fmt: skip

    pb = (
        "INSERT INTO plan_blocks(id, date, start_time, end_time, kind, title, category, definition_of_done, depth,"
        " protected, course_code, location, note, output_link, status, status_updated_at, origin, slot_key,"
        " template_set_id, customized, created_version, updated_version, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    )
    ex(pb, ("b_20270104_mon_A", "2027-01-04", "09:00", "10:30", "work", "独立编码 / 算法", "coding", "做完两题", "deep", 0, None, None, TOKEN_MARKER_NOTE, "https://example.com/pr/1", "done", NOW, "template", "mon-A", "ts_1", 0, 1, 1, NOW, NOW))  # fmt: skip
    ex(pb, ("b_20270104_mon_D", "2027-01-04", "14:45", "16:15", "work", "求职批处理", "job_search", None, "regular", 0, None, None, None, None, "partial", NOW, "template", "mon-D", "ts_1", 1, 1, 2, NOW, NOW))  # fmt: skip
    ex(pb, ("b_20270106_wed_51046", "2027-01-06", "14:00", "17:00", "class", "Intermediate Python Programming", "coursework", None, None, 1, "MPCS 51046", "线上", None, None, "planned", None, "template", "wed-51046", "ts_1", 0, 1, 1, NOW, NOW))  # fmt: skip
    ex(pb, ("b_abcdef123456", "2027-01-07", "10:00", "11:00", "work", "面试专项", "coding", "完成一次限时模拟", "deep", 0, None, None, None, None, "cancelled", NOW, "custom", None, None, 0, 3, 4, NOW, NOW))  # fmt: skip
    ex(pb, ("b_fedcba654321", "2027-01-08", "10:00", "11:00", "work", "临时任务", "review", None, None, 0, None, None, None, None, "planned", None, "custom", None, None, 0, 2, 2, NOW, NOW))  # fmt: skip

    rec = (
        "INSERT INTO records(id, block_id, timer_id, category, title, tags_json, level, weight_snapshot, start_utc,"
        " end_utc, duration_seconds, source, is_class, note, output_link, created_at, updated_at, deleted_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    )
    seg = "INSERT INTO record_segments(record_id, start_utc, end_utc) VALUES (?,?,?)"
    # 90 min deep, linked to a block (2027-01-04 09:00-10:30 CST)
    ex(rec, ("r_000000000001", "b_20270104_mon_A", None, "coding", "两数之和", j(["leetcode"]), "deep", 1.0, "2027-01-04T15:00:00.000000Z", "2027-01-04T16:30:00.000000Z", 5400.0, "manual", 0, TOKEN_MARKER_NOTE, "https://example.com/solution", NOW, NOW, None))  # fmt: skip
    ex(seg, ("r_000000000001", "2027-01-04T15:00:00.000000Z", "2027-01-04T16:30:00.000000Z"))
    # crosses local midnight, with a pause (23:30-00:00 and 00:10-00:40 CST)
    ex(rec, ("r_000000000002", None, "t_000000000001", "personal_project", "夜间调试", "[]", "normal", 0.5, "2027-01-05T05:30:00.000000Z", "2027-01-05T06:40:00.000000Z", 3600.0, "timer", 0, None, None, NOW, NOW, None))  # fmt: skip
    ex(seg, ("r_000000000002", "2027-01-05T05:30:00.000000Z", "2027-01-05T06:00:00.000000Z"))
    ex(seg, ("r_000000000002", "2027-01-05T06:10:00.000000Z", "2027-01-05T06:40:00.000000Z"))
    # 60 min low, ad hoc (unlinked)
    ex(rec, ("r_000000000003", None, None, "interview_soft_skills", "临时面试准备", "[]", "low", 0.25, "2027-01-05T20:00:00.000000Z", "2027-01-05T21:00:00.000000Z", 3600.0, "manual", 0, None, None, NOW, NOW, None))  # fmt: skip
    ex(seg, ("r_000000000003", "2027-01-05T20:00:00.000000Z", "2027-01-05T21:00:00.000000Z"))
    # soft-deleted record (kept for history) + class record
    ex(rec, ("r_000000000004", None, None, "coding", "误记", "[]", "deep", 1.0, "2027-01-05T22:00:00.000000Z", "2027-01-05T22:30:00.000000Z", 1800.0, "manual", 0, None, None, NOW, NOW, NOW))  # fmt: skip
    ex(seg, ("r_000000000004", "2027-01-05T22:00:00.000000Z", "2027-01-05T22:30:00.000000Z"))
    ex(rec, ("r_000000000005", "b_20270106_wed_51046", None, "coursework", "Python 课", "[]", "normal", 0.5, "2027-01-06T14:00:00.000000Z", "2027-01-06T16:00:00.000000Z", 7200.0, "manual", 1, None, None, NOW, NOW, None))  # fmt: skip
    ex(seg, ("r_000000000005", "2027-01-06T14:00:00.000000Z", "2027-01-06T16:00:00.000000Z"))

    tm = (
        "INSERT INTO timers(id, status, block_id, category, title, started_utc, stopped_utc, last_seen_utc,"
        " record_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
    )
    ts = "INSERT INTO timer_segments(timer_id, start_utc, end_utc) VALUES (?,?,?)"
    ex(tm, ("t_000000000001", "confirmed", None, "personal_project", "夜间调试", "2027-01-05T05:30:00.000000Z", "2027-01-05T06:40:00.000000Z", "2027-01-05T06:40:00.000000Z", "r_000000000002", NOW, NOW))  # fmt: skip
    ex(ts, ("t_000000000001", "2027-01-05T05:30:00.000000Z", "2027-01-05T06:00:00.000000Z"))
    ex(ts, ("t_000000000001", "2027-01-05T06:10:00.000000Z", "2027-01-05T06:40:00.000000Z"))
    ex(tm, ("t_000000000002", "discarded", None, "coding", "误开", "2027-01-05T10:00:00.000000Z", "2027-01-05T10:01:00.000000Z", "2027-01-05T10:01:00.000000Z", None, NOW, NOW))  # fmt: skip
    ex(ts, ("t_000000000002", "2027-01-05T10:00:00.000000Z", "2027-01-05T10:01:00.000000Z"))
    ex(tm, ("t_000000000003", "pending", "b_20270104_mon_D", "job_search", "投递", "2027-01-05T11:00:00.000000Z", "2027-01-05T11:40:00.000000Z", "2027-01-05T11:40:00.000000Z", None, NOW, NOW))  # fmt: skip
    ex(ts, ("t_000000000003", "2027-01-05T11:00:00.000000Z", "2027-01-05T11:40:00.000000Z"))
    if with_active_timer:
        ex(tm, ("t_000000000004", "running", None, "coding", "进行中", "2027-01-06T17:00:00.000000Z", None, "2027-01-06T17:10:00.000000Z", None, NOW, NOW))  # fmt: skip
        ex(ts, ("t_000000000004", "2027-01-06T17:00:00.000000Z", None))

    dl = (
        "INSERT INTO day_logs(date, done_text, blocked_text, tomorrow_text, focus_json, day_type_override,"
        " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)"
    )
    ex(dl, ("2027-01-04", "完成两数之和", "DP 卡住", "复习 DP", j(["b_20270104_mon_A"]), None, NOW, NOW))
    ex(dl, ("2027-01-06", None, None, None, "[]", "recovery", NOW, NOW))

    au = "INSERT INTO audit_log(ts, entity, entity_id, action, actor, before_json, after_json, note) VALUES (?,?,?,?,?,?,?,?)"  # fmt: skip
    ex(au, ("2027-01-04T16:31:00.000000Z", "record", "r_000000000001", "create", "user", None, j({"category": "coding"}), None))  # fmt: skip
    ex(au, ("2027-01-05T22:31:00.000000Z", "record", "r_000000000004", "delete", "user", j({"category": "coding"}), None, "误记"))  # fmt: skip
    ex(au, ("2027-01-06T12:00:00.000000Z", "setting", "timer_stale_minutes", "update", "user", j(15), j(20), None))  # fmt: skip
    ex(au, ("2027-01-06T13:00:00.000000Z", "token", "api_token", "rotate", "user", None, None, "API token 已轮换（内容不记录）"))  # fmt: skip

    pr = (
        "INSERT INTO proposals(id, status, source, payload_json, payload_sha256, base_plan_version, summary,"
        " created_at, updated_at, applied_version, applied_at, rejected_at, rebased_from, last_preview_json)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    )
    payload = {"schema_version": "1.0", "operations": []}
    ex(pr, ("11111111-1111-4111-8111-111111111111", "applied", "api", j(payload), "a" * 64, 2, "已应用", NOW, NOW, 3, NOW, None, None, j({"ok": True})))  # fmt: skip
    ex(pr, ("22222222-2222-4222-8222-222222222222", "pending", "api", j(payload), "b" * 64, 4, "待确认", NOW, NOW, None, None, None, None, None))  # fmt: skip
    ex(pr, ("33333333-3333-4333-8333-333333333333", "rejected", "cli", j(payload), "c" * 64, 2, "已拒绝", NOW, NOW, None, None, NOW, None, None))  # fmt: skip
    ex(pr, ("44444444-4444-4444-8444-444444444444", "pending", "ui", j(payload), "d" * 64, 4, "重新预览", NOW, NOW, None, None, None, "22222222-2222-4222-8222-222222222222", None))  # fmt: skip


def _pk_order(conn: sqlite3.Connection, table: str) -> str:
    info = conn.execute(f"PRAGMA table_info({table})").fetchall()
    pk = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
    return ", ".join(pk)


def raw_tables(
    conn: sqlite3.Connection, *, only_allowed_settings: bool = True
) -> dict[str, list[dict[str, Any]]]:
    """Independent of the backup code: SELECT * per table ordered by primary key."""
    out: dict[str, list[dict[str, Any]]] = {}
    for table in TABLES:
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY {_pk_order(conn, table)}")]
        if table == "settings" and only_allowed_settings:
            rows = [r for r in rows if r["key"] in backup_service.SETTINGS_ALLOWLIST]
        out[table] = rows
    return out


def retag(backup: dict[str, Any]) -> dict[str, Any]:
    """Recompute counts and checksum after a test corrupted `tables`, so the file passes the checksum."""
    backup["counts"] = {t: len(rows) for t, rows in backup["tables"].items()}
    backup["checksum"] = backup_service.compute_checksum(backup["tables"])
    return backup


def fresh_export(conn: sqlite3.Connection) -> dict[str, Any]:
    with timeutil.freeze(NOW):
        return backup_service.export_backup(conn)


def sequences(conn: sqlite3.Connection) -> dict[str, int]:
    return {r[0]: r[1] for r in conn.execute("SELECT name, seq FROM sqlite_sequence")}
