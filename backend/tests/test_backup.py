"""Backup service over real SQLite: export, inspect (validation without touching the live DB) and restore."""

from __future__ import annotations

import copy
import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest
from test_backup_data import (
    NOW,
    TABLES,
    fresh_export,
    j,
    make_db,
    raw_tables,
    retag,
    seed_all,
    sequences,
)

from app import constants, security, timeutil
from app.errors import AppError
from app.services import audit, planread
from app.services import backup as svc

RESTORE_TIME = "2027-01-07T09:00:00.000000Z"


@pytest.fixture(autouse=True)
def _clock_after_the_seeded_history():
    """seed_all() dates its records in January 2027; a restore refuses records that end in the future."""
    with timeutil.freeze(RESTORE_TIME):
        yield


def as_file(backup: dict[str, Any]) -> dict[str, Any]:
    """What the browser would post: the exported bytes parsed back from JSON."""
    return json.loads(svc.dump_bytes(backup))


def mutated(backup: dict[str, Any], change) -> dict[str, Any]:
    """A corrupted copy whose checksum and counts are recomputed, i.e. it passes the checksum check."""
    clone = copy.deepcopy(backup)
    change(clone["tables"])
    return retag(clone)


@pytest.fixture
def seeded(tmp_path):
    cfg, conn = make_db(tmp_path, "src")
    seed_all(conn)
    yield cfg, conn
    conn.close()


@pytest.fixture
def good(seeded) -> dict[str, Any]:
    _, conn = seeded
    return as_file(fresh_export(conn))


def problem(exc: pytest.ExceptionInfo[AppError]) -> str:
    return exc.value.message + " " + " ".join(exc.value.details.get("problems", []))


# --------------------------------------------------------------------------- export


def test_export_structure_and_checksum(seeded):
    _, conn = seeded
    backup = fresh_export(conn)
    assert list(backup)[:6] == [
        "format", "format_version", "schema_migration", "app_version", "exported_at", "timezone",
    ]  # fmt: skip
    assert backup["format"] == "learning-os-backup" and backup["format_version"] == 1
    assert backup["schema_migration"] == 1
    assert backup["app_version"] == constants.APP_VERSION
    assert backup["exported_at"] == NOW and backup["timezone"] == "America/Chicago"
    assert list(backup["tables"]) == list(TABLES)
    assert backup["counts"] == {t: len(rows) for t, rows in backup["tables"].items()}
    assert backup["counts"]["records"] == 5 and backup["counts"]["record_segments"] == 6
    assert backup["checksum"] == svc.compute_checksum(backup["tables"])
    assert len(backup["checksum"]) == 64


def test_export_matches_raw_sql_and_survives_a_json_round_trip(seeded):
    _, conn = seeded
    backup = fresh_export(conn)
    assert backup["tables"] == raw_tables(conn)
    parsed = as_file(backup)
    assert parsed["tables"] == backup["tables"]
    assert svc.compute_checksum(parsed["tables"]) == backup["checksum"]
    assert svc.inspect_backup(parsed)["checksum"] == backup["checksum"]


def test_export_keeps_real_numbers_exact(seeded):
    _, conn = seeded
    conn.execute(
        "UPDATE records SET duration_seconds = 3599.999999, weight_snapshot = 0.1 WHERE id = 'r_000000000003'"
    )
    parsed = as_file(fresh_export(conn))
    row = next(r for r in parsed["tables"]["records"] if r["id"] == "r_000000000003")
    assert row["duration_seconds"] == 3599.999999 and row["weight_snapshot"] == 0.1
    svc.inspect_backup(parsed)


def test_fresh_install_export_has_no_fabricated_data(tmp_path):
    _, conn = make_db(tmp_path, "empty")
    backup = fresh_export(conn)
    assert all(n == 0 for n in backup["counts"].values())
    summary = svc.inspect_backup(as_file(backup))
    assert summary["records_count"] == 0 and summary["record_date_range"] is None
    assert summary["plan_version_range"] is None and summary["warnings"] == []


def test_export_covers_every_table_in_the_schema(conn):
    names = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
        )
    }
    assert names - {"schema_migrations"} == set(TABLES)
    assert len(TABLES) == len(set(TABLES))


def test_export_refuses_when_the_schema_has_an_uncovered_table(seeded):
    _, conn = seeded
    conn.execute("CREATE TABLE brand_new (id INTEGER PRIMARY KEY)")
    with pytest.raises(AppError) as exc:
        svc.export_backup(conn)
    assert exc.value.code == "backup_schema_drift" and "brand_new" in str(exc.value.details["uncovered"])


def test_settings_are_exported_through_an_allowlist(seeded):
    _, conn = seeded
    for key in ("api_token", "server_secret", "csrf_secret", "session_id", "future_internal_key"):
        conn.execute(
            "INSERT INTO settings(key, value_json, updated_at) VALUES (?,?,?)", (key, j("s3cr3t-value"), NOW)
        )
    keys = {r["key"] for r in fresh_export(conn)["tables"]["settings"]}
    assert keys == {"timezone", "effort_levels", "plan", "course_range", "goals", "timer_stale_minutes"}
    assert set(constants.DEFAULT_SETTINGS) <= svc.SETTINGS_ALLOWLIST


def test_secret_like_setting_keys_are_never_exported_even_if_allowlisted(seeded, monkeypatch):
    _, conn = seeded
    conn.execute("INSERT INTO settings(key, value_json, updated_at) VALUES ('api_token', '\"x\"', ?)", (NOW,))
    monkeypatch.setattr(svc, "SETTINGS_ALLOWLIST", svc.SETTINGS_ALLOWLIST | {"api_token"})
    assert "api_token" not in {r["key"] for r in fresh_export(conn)["tables"]["settings"]}


def test_export_scrubs_exact_secret_values_from_user_text(seeded):
    cfg, conn = seeded
    token = security.ensure_token(cfg)
    secret = security.ensure_server_secret(cfg).decode()
    conn.execute(
        "UPDATE plan_blocks SET note = ? WHERE id = 'b_20270104_mon_A'",
        (f"curl -H 'x: {token}' and {secret}",),
    )
    result = svc.build_export(conn, redact=svc.secret_values(cfg))
    text = svc.dump_bytes(result.payload).decode()
    assert token not in text and secret not in text and svc.REDACTED in text
    assert result.redacted == 2
    assert result.payload["checksum"] == svc.compute_checksum(result.payload["tables"])
    assert svc.secret_values(cfg) == [token, secret]


def test_export_is_read_only_and_repeatable(seeded):
    _, conn = seeded
    before = raw_tables(conn, only_allowed_settings=False)
    first, second = fresh_export(conn), fresh_export(conn)
    assert first == second
    assert raw_tables(conn, only_allowed_settings=False) == before
    assert not conn.in_transaction


# --------------------------------------------------------------------------- inspect: happy path


def test_inspect_summary(good):
    summary = svc.inspect_backup(good)
    assert summary["exported_at"] == NOW and summary["timezone"] == "America/Chicago"
    assert (
        summary["format_version"] == 1
        and summary["schema_migration"] == summary["current_schema_migration"] == 1
    )
    assert summary["counts"] == good["counts"]
    assert summary["plan_version_range"] == {"min": 1, "max": 4}
    assert summary["records_count"] == 4 and summary["records_deleted_count"] == 1
    assert summary["checksum"] == good["checksum"]
    assert summary["record_date_range"] == {"start": "2027-01-04", "end": "2027-01-06"}
    assert any("未结束的计时器" in w for w in summary["warnings"])
    assert any("待确认的 AI 提案" in w for w in summary["warnings"])


def test_inspect_record_dates_use_the_backup_timezone_not_utc(good):
    def shift(tables):
        for row in tables["records"]:
            row["deleted_at"] = NOW
        keep = tables["records"][2]
        keep.update(
            deleted_at=None, start_utc="2027-01-05T03:30:00.000000Z", end_utc="2027-01-05T06:00:00.000000Z"
        )
        for seg in tables["record_segments"]:
            if seg["record_id"] == keep["id"]:
                seg.update(start_utc=keep["start_utc"], end_utc=keep["end_utc"])
        keep["duration_seconds"] = 9000.0

    summary = svc.inspect_backup(mutated(good, shift))
    # 03:30Z is 21:30 on Jan 4 in Chicago; 06:00Z is exactly midnight, which belongs to Jan 4 (end is exclusive)
    assert summary["record_date_range"] == {"start": "2027-01-04", "end": "2027-01-04"}


def test_inspect_never_touches_a_database(good, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    before = sorted(p.name for p in tmp_path.rglob("*"))
    svc.inspect_backup(good)
    assert sorted(p.name for p in tmp_path.rglob("*")) == before
    assert not (tmp_path / "data").exists() and not (tmp_path / "backups").exists()


def test_inspect_rejects_overlapping_records(good):
    def overlap(tables):
        for seg in tables["record_segments"]:
            if seg["record_id"] == "r_000000000003":
                seg.update(start_utc="2027-01-04T15:30:00.000000Z", end_utc="2027-01-04T16:00:00.000000Z")
        rec = next(r for r in tables["records"] if r["id"] == "r_000000000003")
        rec.update(
            start_utc="2027-01-04T15:30:00.000000Z",
            end_utc="2027-01-04T16:00:00.000000Z",
            duration_seconds=1800.0,
        )

    err = assert_rejected(mutated(good, overlap), "时间重叠")
    assert "r_000000000001" in err.message and "r_000000000003" in err.message


def test_inspect_adjacent_records_are_not_overlap(good):
    def adjacent(tables):
        for seg in tables["record_segments"]:
            if seg["record_id"] == "r_000000000003":
                seg.update(start_utc="2027-01-04T16:30:00.000000Z", end_utc="2027-01-04T17:30:00.000000Z")
        rec = next(r for r in tables["records"] if r["id"] == "r_000000000003")
        rec.update(start_utc="2027-01-04T16:30:00.000000Z", end_utc="2027-01-04T17:30:00.000000Z")

    assert not any("重叠" in w for w in svc.inspect_backup(mutated(good, adjacent))["warnings"])


def test_inspect_warns_about_duration_mismatch_dangling_references_and_ignored_settings(good):
    def damage(tables):
        tables["records"][0]["duration_seconds"] = 100.0
        tables["proposals"][0]["applied_version"] = 99
        tables["settings"].append({"key": "mystery", "value_json": "1", "updated_at": NOW})
        tables["settings"].append({"key": "api_token", "value_json": '"x"', "updated_at": NOW})

    warnings = " | ".join(svc.inspect_backup(mutated(good, damage))["warnings"])
    assert "时长与其时间段之和不一致" in warnings and "r_000000000001" in warnings
    assert "引用指向备份中不存在的数据" in warnings and "proposals.applied_version=99" in warnings
    assert "2 个设置项不在允许清单内" in warnings and "api_token" in warnings


def test_inspect_warns_about_unknown_top_level_fields(good):
    good["note_from_ai"] = "hello"
    assert any("note_from_ai" in w for w in svc.inspect_backup(good)["warnings"])


# --------------------------------------------------------------------------- inspect: rejections


def first(tables, table):
    return tables[table][0]


REJECTIONS = {
    "wrong_format": (lambda b: b.update(format="something-else"), "这不是 Learning OS 的备份文件"),
    "format_version_newer": (lambda b: b.update(format_version=2), "更新版本的程序生成"),
    "format_version_zero": (lambda b: b.update(format_version=0), "不支持的备份格式版本"),
    "format_version_string": (lambda b: b.update(format_version="1"), "format_version 应为整数"),
    "format_version_bool": (lambda b: b.update(format_version=True), "format_version 应为整数"),
    "migration_newer": (lambda b: b.update(schema_migration=2), "更新的数据库版本"),
    "migration_zero": (lambda b: b.update(schema_migration=0), "schema_migration 应为正整数"),
    "bad_timezone": (lambda b: b.update(timezone="Mars/Base"), "timezone 不是有效的 IANA 时区"),
    "bad_exported_at": (lambda b: b.update(exported_at="yesterday"), "exported_at 应为 UTC 时间戳"),
    "no_app_version": (lambda b: b.pop("app_version"), "缺少 app_version"),
    "no_tables": (lambda b: b.pop("tables"), "缺少 tables"),
    "no_checksum": (lambda b: b.pop("checksum"), "缺少 checksum"),
    "no_counts": (lambda b: b.pop("counts"), "缺少 counts"),
    "checksum_tampered": (lambda b: b.update(checksum="0" * 64), "校验和不匹配"),
    "value_edited_by_hand": (lambda b: first(b["tables"], "records").update(title="hacked"), "校验和不匹配"),
    "counts_edited": (lambda b: b["counts"].update(records=99), "counts 与表内容不一致"),
    "missing_table": (lambda b: b["tables"].pop("records"), "缺少必需的表：records"),
    "unknown_table": (lambda b: b["tables"].update(evil=[]), "不认识的表：evil"),
    "table_not_a_list": (lambda b: b["tables"].update(records={}), "records 应为数组"),
    "row_not_an_object": (lambda b: b["tables"]["records"].append("x"), "应为对象"),
    "nested_value": (lambda b: first(b["tables"], "records").update(title={"a": 1}), "值不合法"),
    "huge_integer": (lambda b: first(b["tables"], "plan_versions").update(version=2**70), "值不合法"),
}

TABLE_CORRUPTIONS = {
    "extra_column": (lambda t: [r.update(sneaky=1) for r in t["records"]], "当前数据库没有的字段：sneaky"),
    "missing_column": (lambda t: [r.pop("note") for r in t["records"]], "缺少字段：note"),
    "column_has_wrong_type": (lambda t: first(t, "records").update(duration_seconds="90"), "应为数字"),
    "text_in_integer_column": (lambda t: first(t, "plan_blocks").update(protected="yes"), "应为整数"),
    "inconsistent_rows": (lambda t: first(t, "records").pop("note"), "字段不一致"),
    "invalid_json_column": (lambda t: first(t, "records").update(tags_json="not json"), "不是合法的 JSON"),
    "json_nan_constant": (lambda t: first(t, "records").update(tags_json="[NaN]"), "不是合法的 JSON"),
    "json_wrong_shape": (lambda t: first(t, "records").update(tags_json='{"a": 1}'), "应为 JSON 数组"),
    "payload_wrong_shape": (lambda t: first(t, "proposals").update(payload_json="[]"), "应为 JSON 对象"),
    "bad_utc_timestamp": (
        lambda t: first(t, "records").update(start_utc="2027-01-04 15:00"),
        "规范的 UTC 时间戳",
    ),
    "bad_date": (lambda t: first(t, "plan_blocks").update(date="2027-13-40"), "不是有效日期"),
    "bad_wall_clock": (lambda t: first(t, "plan_blocks").update(start_time="25:00"), "不是有效时刻"),
    "block_ends_before_it_starts": (
        lambda t: first(t, "plan_blocks").update(end_time="08:00"),
        "结束时间必须晚于开始时间",
    ),
    "negative_weight": (
        lambda t: first(t, "records").update(weight_snapshot=-1.0),
        "weight_snapshot 不能为负数",
    ),
    "check_constraint_source": (lambda t: first(t, "records").update(source="hand"), "取值不满足数据库约束"),
    "check_constraint_plan_version_source": (
        lambda t: first(t, "plan_versions").update(source="evil"),
        "取值不满足数据库约束",
    ),
    "negative_duration": (
        lambda t: first(t, "records").update(duration_seconds=-5.0),
        "取值不满足数据库约束",
    ),
    "segment_ends_before_it_starts": (
        lambda t: first(t, "record_segments").update(end_utc="2027-01-04T14:00:00.000000Z"),
        "取值不满足数据库约束",
    ),
    "not_null_violated": (lambda t: first(t, "records").update(category=None), "必填字段为空"),
    "duplicate_primary_key": (
        lambda t: t["records"].append(copy.deepcopy(first(t, "records"))),
        "主键或唯一字段重复",
    ),
    "record_points_at_missing_block": (
        lambda t: first(t, "records").update(block_id="b_missing"),
        "外键约束",
    ),
    "segment_points_at_missing_record": (
        lambda t: first(t, "record_segments").update(record_id="r_missing"),
        "外键约束",
    ),
    "plan_change_points_at_missing_version": (
        lambda t: first(t, "plan_changes").update(version=99),
        "外键约束",
    ),
    "template_block_points_at_missing_set": (
        lambda t: first(t, "template_blocks").update(set_id="ts_missing"),
        "外键约束",
    ),
    "two_active_timers": (
        lambda t: next(x for x in t["timers"] if x["status"] == "pending").update(status="running"),
        "多个进行中",
    ),
    "javascript_link_in_record": (
        lambda t: first(t, "records").update(output_link="javascript:alert(1)"),
        "http:// 或 https:// 网址",
    ),
    "javascript_link_in_plan_block": (
        lambda t: first(t, "plan_blocks").update(output_link="javascript:alert(1)"),
        "http:// 或 https:// 网址",
    ),
    "link_with_whitespace": (
        lambda t: first(t, "records").update(output_link="https://example.com/a b"),
        "http:// 或 https:// 网址",
    ),
    "link_without_host": (
        lambda t: first(t, "records").update(output_link="https://"),
        "http:// 或 https:// 网址",
    ),
    "empty_link_string": (lambda t: first(t, "records").update(output_link=""), "http:// 或 https:// 网址"),
    "tags_not_text": (lambda t: first(t, "records").update(tags_json="[1, 2]"), "应为文本数组"),
    "focus_not_text": (lambda t: first(t, "day_logs").update(focus_json="[1]"), "应为文本数组"),
    "sql_in_column_name": (
        lambda t: [r.update({"id) VALUES ('x'); DROP TABLE records; --": 1}) for r in t["records"]],
        "当前数据库没有的字段",
    ),
    "duplicate_plan_block_slot": (
        lambda t: first(t, "plan_blocks").update(date="2027-01-04", slot_key="mon-D"),
        "主键或唯一字段重复",
    ),
}


def assert_rejected(backup: Any, expected: str) -> AppError:
    with pytest.raises(AppError) as exc:
        svc.inspect_backup(backup)
    err = exc.value
    assert err.code == "invalid_backup" and err.status == 422, err.message
    assert expected in problem(exc), problem(exc)
    assert err.hint and "备份" in err.hint
    assert err.details["problems"] and err.details["problem_count"] >= 1
    return err


@pytest.mark.parametrize("name", REJECTIONS)
def test_inspect_rejects_malformed_backups(good, name):
    change, expected = REJECTIONS[name]
    corrupted = copy.deepcopy(good)
    change(corrupted)
    assert_rejected(corrupted, expected)


@pytest.mark.parametrize("name", TABLE_CORRUPTIONS)
def test_inspect_rejects_corrupted_tables_that_pass_the_checksum(good, name):
    change, expected = TABLE_CORRUPTIONS[name]
    corrupted = mutated(good, change)
    assert corrupted["checksum"] == svc.compute_checksum(corrupted["tables"])
    assert_rejected(corrupted, expected)


@pytest.mark.parametrize("payload", [[], "text", 5, None, [{"format": "learning-os-backup"}]])
def test_inspect_rejects_non_objects(payload):
    assert_rejected(payload, "必须是一个 JSON 对象")


def test_inspect_rejects_non_finite_numbers(good):
    good["tables"]["records"][0]["weight_snapshot"] = float("nan")
    assert_rejected(good, "不合法的 JSON 值")


def test_inspect_rejects_more_than_five_megabytes(good):
    good["padding"] = "x" * (5 * 1024 * 1024)
    with pytest.raises(AppError) as exc:
        svc.inspect_backup(good)
    assert exc.value.code == "backup_too_large" and exc.value.status == 413
    assert "5 MB" in exc.value.message and exc.value.hint


def test_inspect_reports_all_problems_not_just_the_first(good):
    def wreck(tables):
        first(tables, "records").update(source="hand")

    corrupted = mutated(good, wreck)
    corrupted["timezone"] = "Mars/Base"
    corrupted["exported_at"] = "yesterday"
    err = assert_rejected(corrupted, "timezone")
    assert err.details["problem_count"] == 2 and "共 2 处问题" in err.message


def test_inspect_error_messages_are_chinese_and_tell_how_to_fix(good):
    corrupted = copy.deepcopy(good)
    corrupted["checksum"] = "f" * 64
    err = assert_rejected(corrupted, "校验和不匹配")
    assert "重新" in err.message or "未被手动修改" in err.hint


# --------------------------------------------------------------------------- restore


def test_restore_requires_explicit_confirmation(seeded, good):
    cfg, conn = seeded
    before = raw_tables(conn, only_allowed_settings=False)
    for confirm in (False, None, "true", 1, "yes"):
        with pytest.raises(AppError) as exc:
            svc.restore_backup(conn, good, cfg, confirm)
        assert exc.value.code == "confirmation_required" and exc.value.status == 400
    assert raw_tables(conn, only_allowed_settings=False) == before
    assert not cfg.backups_dir.exists()


def test_restore_rejects_a_tampered_backup_and_writes_nothing(seeded, good):
    cfg, conn = seeded
    before = raw_tables(conn, only_allowed_settings=False)
    good["tables"]["records"][0]["title"] = "tampered"
    with pytest.raises(AppError) as exc:
        svc.restore_backup(conn, good, cfg, True)
    assert exc.value.code == "invalid_backup" and "校验和不匹配" in exc.value.message
    assert raw_tables(conn, only_allowed_settings=False) == before
    assert not cfg.backups_dir.exists()


def test_restore_of_a_corrupted_backup_that_passes_the_checksum_leaves_live_data_alone(seeded, good):
    cfg, conn = seeded
    before = raw_tables(conn, only_allowed_settings=False)
    corrupted = mutated(good, lambda t: first(t, "records").update(block_id="b_missing"))
    assert corrupted["checksum"] == svc.compute_checksum(corrupted["tables"])
    with pytest.raises(AppError) as exc:
        svc.restore_backup(conn, corrupted, cfg, True)
    assert exc.value.code == "invalid_backup" and "外键" in problem(exc)
    assert raw_tables(conn, only_allowed_settings=False) == before
    assert not cfg.backups_dir.exists()


def strip_restore_rows(tables: dict[str, Any], version: int, audit_id: int) -> dict[str, Any]:
    out = copy.deepcopy(tables)
    out["plan_versions"] = [r for r in out["plan_versions"] if r["version"] != version]
    out["audit_log"] = [r for r in out["audit_log"] if r["id"] != audit_id]
    return out


def test_round_trip_into_a_fresh_database(seeded, tmp_path):
    _, source = seeded
    exported = as_file(fresh_export(source))

    cfg2, target = make_db(tmp_path, "restored")
    with timeutil.freeze(RESTORE_TIME):
        result = svc.restore_backup(target, exported, cfg2, True)

    assert result["restored"] is True and result["exported_at"] == NOW
    assert result["counts"] == exported["counts"]
    assert result["plan_version"] == 5
    assert (cfg2.backups_dir / result["pre_restore_backup"]).is_file()

    again = fresh_export(target)
    version_row = next(r for r in again["tables"]["plan_versions"] if r["version"] == 5)
    assert version_row["source"] == "restore" and version_row["actor"] == "user"
    assert version_row["created_at"] == RESTORE_TIME
    assert NOW in version_row["summary"] and "从备份恢复" in version_row["summary"]
    assert version_row["proposal_id"] is None and version_row["undo_of_version"] is None
    audit_row = again["tables"]["audit_log"][-1]
    assert (audit_row["entity"], audit_row["action"], audit_row["actor"]) == ("backup", "restore", "user")
    assert audit_row["id"] == len(exported["tables"]["audit_log"]) + 1 and audit_row["ts"] == RESTORE_TIME
    assert audit_row["entity_id"] == result["pre_restore_backup"]
    audited = json.loads(audit_row["after_json"])
    assert audited["plan_version"] == 5 and audited["exported_at"] == NOW
    assert json.loads(audit_row["before_json"])["counts"]["records"] == 0

    assert strip_restore_rows(again["tables"], 5, audit_row["id"]) == exported["tables"]
    assert strip_restore_rows(raw_tables(target), 5, audit_row["id"]) == raw_tables(source)
    assert target.execute("PRAGMA foreign_key_check").fetchall() == []
    assert target.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not target.in_transaction
    assert planread.current_plan_version(target) == 5
    assert svc.inspect_backup(as_file(again))["plan_version_range"] == {"min": 1, "max": 5}


def test_restored_database_is_fully_usable_and_ids_continue(seeded, tmp_path):
    _, source = seeded
    cfg2, target = make_db(tmp_path, "restored")
    svc.restore_backup(target, as_file(fresh_export(source)), cfg2, True)
    target.execute(
        "INSERT INTO record_segments(record_id, start_utc, end_utc) VALUES ('r_000000000003', ?, ?)",
        ("2027-01-06T01:00:00.000000Z", "2027-01-06T01:30:00.000000Z"),
    )
    assert target.execute("SELECT MAX(id) FROM record_segments").fetchone()[0] == 7
    audit.log(target, "record", "r_x", "create", "user")
    assert target.execute("SELECT MAX(id) FROM audit_log").fetchone()[0] == 6


def test_restoring_an_older_backup_over_newer_data_keeps_a_snapshot_and_never_reuses_ids(seeded):
    cfg, conn = seeded
    older = as_file(fresh_export(conn))

    conn.execute("INSERT INTO record_segments(record_id, start_utc, end_utc) VALUES ('r_000000000003', ?, ?)",
                 ("2027-01-06T01:00:00.000000Z", "2027-01-06T01:30:00.000000Z"))  # fmt: skip
    conn.execute(
        "INSERT INTO records(id, category, tags_json, level, weight_snapshot, start_utc, end_utc, duration_seconds,"
        " source, created_at, updated_at) VALUES ('r_000000000006','coding','[]','deep',1.0,?,?,1800.0,'manual',?,?)",
        ("2027-01-06T02:00:00.000000Z", "2027-01-06T02:30:00.000000Z", NOW, NOW),
    )
    conn.execute("INSERT INTO record_segments(record_id, start_utc, end_utc) VALUES ('r_000000000006', ?, ?)",
                 ("2027-01-06T02:00:00.000000Z", "2027-01-06T02:30:00.000000Z"))  # fmt: skip
    conn.execute(
        "INSERT INTO plan_versions(created_at, source, actor, summary) VALUES (?, 'manual', 'user', '之后的修改')",
        (NOW,),
    )
    audit.log(conn, "record", "r_000000000006", "create", "user")
    newer_state = raw_tables(conn)
    newer_seq = sequences(conn)
    assert newer_seq["plan_versions"] == 5 and newer_seq["record_segments"] == 8

    with timeutil.freeze(RESTORE_TIME):
        result = svc.restore_backup(conn, older, cfg, True)

    snapshot_path = cfg.backups_dir / result["pre_restore_backup"]
    assert result["pre_restore_backup"] == "pre-restore-20270107T090000Z.json"
    assert stat.S_IMODE(snapshot_path.stat().st_mode) == 0o600
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert svc.inspect_backup(snapshot)["counts"]["records"] == 6
    assert snapshot["tables"] == newer_state  # the snapshot is exactly the data that was replaced

    now_state = raw_tables(conn)
    assert now_state["records"] == older["tables"]["records"]
    assert [r["id"] for r in now_state["record_segments"]] == [1, 2, 3, 4, 5, 6]
    assert result["plan_version"] == 6
    assert [r["version"] for r in now_state["plan_versions"]] == [1, 2, 3, 4, 6]

    seq_after = sequences(conn)
    assert (
        seq_after["plan_versions"] == 6 and seq_after["record_segments"] == 8 and seq_after["audit_log"] >= 6
    )
    conn.execute("INSERT INTO record_segments(record_id, start_utc, end_utc) VALUES ('r_000000000003', ?, ?)",
                 ("2027-01-06T03:00:00.000000Z", "2027-01-06T03:30:00.000000Z"))  # fmt: skip
    assert conn.execute("SELECT MAX(id) FROM record_segments").fetchone()[0] == 9  # 7 and 8 were used before
    audit_after = [r["id"] for r in raw_tables(conn)["audit_log"]]
    assert audit_after[-1] > max(r["id"] for r in newer_state["audit_log"])


def test_restore_makes_outstanding_proposals_stale(seeded):
    cfg, conn = seeded
    backup = as_file(fresh_export(conn))
    pending_base = max(
        r["base_plan_version"] for r in backup["tables"]["proposals"] if r["status"] == "pending"
    )
    assert planread.current_plan_version(conn) == pending_base
    svc.restore_backup(conn, backup, cfg, True)
    assert planread.current_plan_version(conn) > pending_base


def test_two_restores_in_the_same_second_never_overwrite_a_snapshot(seeded):
    cfg, conn = seeded
    backup = as_file(fresh_export(conn))
    with timeutil.freeze(RESTORE_TIME):
        one = svc.restore_backup(conn, backup, cfg, True)
        two = svc.restore_backup(conn, backup, cfg, True)
    assert one["pre_restore_backup"] == "pre-restore-20270107T090000Z.json"
    assert two["pre_restore_backup"] == "pre-restore-20270107T090000Z-2.json"
    assert one["plan_version"] == 5 and two["plan_version"] == 6
    first_snapshot = json.loads((cfg.backups_dir / one["pre_restore_backup"]).read_text(encoding="utf-8"))
    second_snapshot = json.loads((cfg.backups_dir / two["pre_restore_backup"]).read_text(encoding="utf-8"))
    assert first_snapshot["counts"]["plan_versions"] == 4 and second_snapshot["counts"]["plan_versions"] == 5
    rows = raw_tables(conn)
    assert [r["version"] for r in rows["plan_versions"] if r["source"] == "restore"] == [6]
    assert not [f for f in os.listdir(cfg.backups_dir) if f.startswith(".")]


def test_restore_is_atomic_when_the_database_fails_midway(seeded):
    cfg, conn = seeded
    backup = as_file(fresh_export(conn))
    conn.execute("DELETE FROM day_logs")
    conn.execute("DELETE FROM record_segments WHERE record_id = 'r_000000000005'")
    before = raw_tables(conn, only_allowed_settings=False)
    seq_before = sequences(conn)
    # A real database-level failure that the scratch database used for validation cannot know about.
    conn.execute(
        "CREATE TRIGGER refuse_day_logs BEFORE INSERT ON day_logs BEGIN SELECT RAISE(ABORT, 'disk on fire'); END"
    )
    with pytest.raises(AppError) as exc:
        svc.restore_backup(conn, backup, cfg, True)
    assert exc.value.code == "restore_failed" and exc.value.status == 500
    assert "回滚" in exc.value.message and "disk on fire" in exc.value.details["error"]
    assert not conn.in_transaction
    assert raw_tables(conn, only_allowed_settings=False) == before
    assert sequences(conn) == seq_before
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.execute("DROP TRIGGER refuse_day_logs")
    svc.restore_backup(conn, backup, cfg, True)  # the same backup works once the obstacle is gone
    assert len(raw_tables(conn)["day_logs"]) == 2


def test_restore_fails_when_the_pre_restore_backup_cannot_be_written(seeded):
    cfg, conn = seeded
    backup = as_file(fresh_export(conn))
    conn.execute("DELETE FROM record_segments")
    before = raw_tables(conn, only_allowed_settings=False)
    cfg.backups_dir.parent.mkdir(parents=True, exist_ok=True)
    cfg.backups_dir.write_text("I am a file, not a directory")
    with pytest.raises(AppError) as exc:
        svc.restore_backup(conn, backup, cfg, True)
    assert exc.value.code == "pre_restore_backup_failed" and exc.value.status == 500
    assert "当前数据没有任何改动" in exc.value.message
    assert raw_tables(conn, only_allowed_settings=False) == before
    assert not conn.in_transaction


def test_restore_refuses_to_run_inside_a_caller_transaction(seeded):
    cfg, conn = seeded
    backup = as_file(fresh_export(conn))
    conn.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(RuntimeError):
            svc.restore_backup(conn, backup, cfg, True)
    finally:
        conn.execute("ROLLBACK")


def test_restore_replaces_only_allowlisted_settings_and_leaves_secret_files_alone(seeded):
    cfg, conn = seeded
    token = security.ensure_token(cfg)
    secret = security.ensure_server_secret(cfg)
    token_bytes, secret_bytes = cfg.token_path.read_bytes(), cfg.secret_path.read_bytes()
    exported = as_file(fresh_export(conn))

    def rogue(tables):
        for key in ("api_token", "server_secret", "session_cookie", "mystery"):
            tables["settings"].append({"key": key, "value_json": j("evil-value"), "updated_at": NOW})

    backup = mutated(exported, rogue)
    conn.execute("UPDATE settings SET value_json = '99' WHERE key = 'timer_stale_minutes'")
    conn.execute("DELETE FROM settings WHERE key = 'goals'")
    conn.execute(
        "INSERT INTO settings(key, value_json, updated_at) VALUES ('future_internal', '1', ?)", (NOW,)
    )

    result = svc.restore_backup(conn, backup, cfg, True)

    live = {
        r["key"]: json.loads(r["value_json"]) for r in conn.execute("SELECT key, value_json FROM settings")
    }
    assert live["timer_stale_minutes"] == 20 and live["goals"]["profile"] == "MPCS"
    assert live["future_internal"] == 1  # a live key outside the allowlist is neither exported nor deleted
    assert not ({"api_token", "server_secret", "session_cookie", "mystery"} & set(live))
    assert result["counts"]["settings"] == 6
    assert any("4 个设置项不在允许清单内" in w for w in result["warnings"])
    assert cfg.token_path.read_bytes() == token_bytes and cfg.secret_path.read_bytes() == secret_bytes
    assert security.read_token(cfg) == token and security.ensure_server_secret(cfg) == secret
    assert "evil-value" not in svc.dump_bytes(fresh_export(conn)).decode()


def test_restore_reports_a_running_live_timer_that_it_replaces(seeded, tmp_path):
    _, source = seeded
    exported = as_file(fresh_export(source))
    cfg2, target = make_db(tmp_path, "live")
    seed_all(target, with_active_timer=True)
    result = svc.restore_backup(target, exported, cfg2, True)
    assert any(
        "恢复前有" in w and "计时器" in w and result["pre_restore_backup"] in w for w in result["warnings"]
    )
    snapshot = json.loads((cfg2.backups_dir / result["pre_restore_backup"]).read_text(encoding="utf-8"))
    assert any(t["status"] == "running" for t in snapshot["tables"]["timers"])


def test_restore_does_not_count_class_or_deleted_history_differently(seeded, tmp_path):
    _, source = seeded
    exported = as_file(fresh_export(source))
    cfg2, target = make_db(tmp_path, "t2")
    svc.restore_backup(target, exported, cfg2, True)
    assert target.execute("SELECT COUNT(*) FROM records WHERE deleted_at IS NOT NULL").fetchone()[0] == 1
    assert target.execute("SELECT is_class FROM records WHERE id='r_000000000005'").fetchone()[0] == 1
    assert (
        target.execute("SELECT COUNT(*) FROM record_segments WHERE record_id='r_000000000004'").fetchone()[0]
        == 1
    )


def test_restoring_an_empty_backup_wipes_data_but_keeps_the_snapshot(seeded, tmp_path):
    cfg, conn = seeded
    _, blank = make_db(tmp_path, "blank")
    empty = as_file(fresh_export(blank))
    result = svc.restore_backup(conn, empty, cfg, True)
    assert result["counts"]["records"] == 0
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM plan_versions").fetchone()[0] == 1  # only the restore row
    snapshot = json.loads((cfg.backups_dir / result["pre_restore_backup"]).read_text(encoding="utf-8"))
    assert snapshot["counts"]["records"] == 5


def test_restore_snapshot_of_timezone_and_settings_survives(seeded, tmp_path):
    cfg, conn = seeded
    conn.execute("UPDATE settings SET value_json = ? WHERE key = 'timezone'", (j("Europe/London"),))
    backup = as_file(fresh_export(conn))
    assert backup["timezone"] == "Europe/London"
    cfg2, target = make_db(tmp_path, "tz")
    result = svc.restore_backup(target, backup, cfg2, True)
    assert result["timezone"] == "Europe/London"
    from app.services import settings as settings_service

    assert settings_service.timezone(target) == "Europe/London"


# --------------------------------------------------------------------------- guards against silent data loss


def test_autoincrement_counters_never_fall_below_ids_already_handed_out(conn):
    assert svc._autoincrement_tables(conn) == [
        "plan_versions",
        "plan_changes",
        "record_segments",
        "timer_segments",
        "audit_log",
    ]
    assert conn.execute("SELECT COUNT(*) FROM sqlite_sequence").fetchone()[0] == 0  # never inserted into yet
    svc._raise_sequences(conn, {"record_segments": 50, "audit_log": 7})
    assert sequences(conn) == {"record_segments": 50, "audit_log": 7, "plan_versions": 0, "plan_changes": 0, "timer_segments": 0}  # fmt: skip
    conn.execute("INSERT INTO plan_versions(created_at, source, summary) VALUES (?, 'manual', 'x')", (NOW,))
    svc._raise_sequences(conn, {"plan_versions": 3})
    svc._raise_sequences(conn, {"plan_versions": 1})  # a lower floor never moves a counter backwards
    assert sequences(conn)["plan_versions"] == 3
    conn.execute("INSERT INTO plan_versions(created_at, source, summary) VALUES (?, 'manual', 'y')", (NOW,))
    assert conn.execute("SELECT MAX(version) FROM plan_versions").fetchone()[0] == 4


def test_every_setting_key_the_app_writes_is_covered_by_the_backup_allowlist():
    """A new persisted setting must be added to SETTINGS_ALLOWLIST, otherwise backups would silently drop it."""
    import re

    root = Path(__file__).resolve().parents[1] / "app"
    pattern = re.compile(
        r"\b(?:settings_service|settings_svc|settings)\.set\(\s*conn\s*,\s*[\"']([A-Za-z_]+)[\"']"
    )
    written: set[str] = set()
    for path in root.rglob("*.py"):
        written.update(pattern.findall(path.read_text(encoding="utf-8")))
    assert {"timezone", "effort_levels"} <= written  # the scan actually finds the settings router's writes
    assert written - svc.SETTINGS_ALLOWLIST == set(), (
        "add these keys to services/backup.py SETTINGS_ALLOWLIST"
    )
    assert not [key for key in written if svc._SECRET_KEY.search(key)]


def test_a_hostile_backup_cannot_run_sql_or_plant_a_script_link(seeded, good):
    cfg, conn = seeded
    before = raw_tables(conn, only_allowed_settings=False)
    injection = mutated(
        good, lambda t: [r.update({"id) VALUES ('x'); DROP TABLE records; --": 1}) for r in t["records"]]
    )
    script = mutated(
        good, lambda t: first(t, "records").update(output_link="javascript:alert(document.cookie)")
    )
    for hostile, expected in ((injection, "当前数据库没有的字段"), (script, "http:// 或 https:// 网址")):
        with pytest.raises(AppError) as exc:
            svc.restore_backup(conn, hostile, cfg, True)
        assert exc.value.code == "invalid_backup" and expected in problem(exc)
    assert raw_tables(conn, only_allowed_settings=False) == before
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 5
    assert not cfg.backups_dir.exists()


def test_real_https_and_http_links_are_accepted(good):
    def links(tables):
        tables["records"][0]["output_link"] = "http://localhost:8000/x?y=1#z"
        tables["records"][1]["output_link"] = "HTTPS://Example.com/PR/1"

    svc.inspect_backup(mutated(good, links))


def test_the_replace_step_itself_rolls_back_on_a_constraint_violation_even_without_validation(seeded, good):
    """Bypass inspect entirely: the live transaction must still leave the data untouched when the database says no."""
    import sqlite3

    from app import db

    _, conn = seeded
    before = raw_tables(conn, only_allowed_settings=False)
    seq_before = sequences(conn)
    corrupted = mutated(good, lambda t: first(t, "record_segments").update(record_id="r_missing"))
    assert corrupted["checksum"] == svc.compute_checksum(corrupted["tables"])
    with pytest.raises(sqlite3.IntegrityError), db.tx(conn):
        svc._replace_all(conn, corrupted["tables"])
    assert raw_tables(conn, only_allowed_settings=False) == before
    assert sequences(conn) == seq_before
    assert not conn.in_transaction


def test_the_replace_step_refuses_unknown_column_names(seeded, good):
    from app import db

    _, conn = seeded
    before = raw_tables(conn, only_allowed_settings=False)
    hostile = copy.deepcopy(good)
    for row in hostile["tables"]["records"]:
        row["id) VALUES (1); DROP TABLE records; --"] = 1
    with pytest.raises(ValueError, match="未知字段"), db.tx(conn):
        svc._replace_all(conn, hostile["tables"])
    assert raw_tables(conn, only_allowed_settings=False) == before


def test_backups_from_an_older_schema_may_omit_columns_that_have_defaults(seeded, good):
    """Forward-compatibility rule (exercised directly because only migration 001 exists today)."""
    scratch = svc._scratch_db()
    try:
        columns = {t: svc._table_columns(scratch, t) for t in svc.TABLES}
    finally:
        scratch.close()
    tables = copy.deepcopy(good["tables"])
    for row in tables["plan_blocks"]:
        del row["customized"]  # NOT NULL DEFAULT 0
        del row["output_link"]  # nullable
    svc._check_columns(tables, columns, same_migration=False)
    with pytest.raises(AppError, match="缺少字段"):
        svc._check_columns(tables, columns, same_migration=True)
    for row in tables["plan_blocks"]:
        del row["title"]  # NOT NULL without a default can never be invented
    with pytest.raises(AppError, match="缺少必需字段：title"):
        svc._check_columns(tables, columns, same_migration=False)
    warnings = svc._collect_warnings(good["tables"], migration=1, current=2, extra_keys=[])
    assert any("较早的数据库版本" in w for w in warnings)
