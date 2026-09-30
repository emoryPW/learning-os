"""Logical JSON backup: export, inspect (validate without touching the live DB) and restore (one transaction).

File format (format_version 1)
  {format, format_version, schema_migration, app_version, exported_at, timezone,
   tables: {<table>: [row, ...]}, counts: {<table>: n}, checksum}
  checksum = sha256 over the canonical JSON (sorted keys, compact) of `tables`. It detects accidental damage and
  hand edits; it is not a signature, so a restore never trusts a backup blindly: every value is still validated,
  with the same rules the write paths enforce (settings via services/settings.validate_value; records: nothing
  finished in the future, positive time spans, weight within the settings range, no overlapping live records).

What is never in a backup: the API token, the server secret, CSRF/session data, environment variables. Settings are
exported through an ALLOWLIST (SETTINGS_ALLOWLIST); a setting whose key looks like a credential is never exported or
restored even if someone adds it to the allowlist. As a last line of defence the exact token/secret strings are
scrubbed from every exported text value (`redact=`), so a credential pasted into a note cannot leak either.

Restore order of events (all-or-nothing)
  BEGIN IMMEDIATE -> snapshot current data to <data>/backups/pre-restore-<UTC>.json (restore fails if that file cannot
  be written) -> replace every table (children first) -> append ONE plan_versions row (source 'restore', so any
  outstanding AI proposal becomes stale) + ONE audit row -> PRAGMA foreign_key_check must be clean -> COMMIT.
  Any error rolls everything back and the live data stays exactly as it was.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
from collections import defaultdict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .. import db, security, timeutil
from ..config import Config
from ..constants import (
    APP_VERSION,
    CATEGORY_KEYS,
    DEFAULT_SETTINGS,
    EFFORT_LEVEL_KEYS,
    MAX_BACKUP_BYTES,
)
from ..errors import AppError
from . import audit
from . import settings as settings_service
from .records import FUTURE_GRACE

FORMAT = "learning-os-backup"
FORMAT_VERSION = 1
SCRATCH_ONLY_TABLES = frozenset({"schema_migrations"})

# Dependency order: parents before children. Deleting walks it backwards.
TABLES: tuple[str, ...] = (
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
)

# 'plan' is written by the plan service (initialization marker); the rest are the user-facing settings.
SETTINGS_ALLOWLIST: frozenset[str] = frozenset(DEFAULT_SETTINGS) | {"plan"}
_SECRET_KEY = re.compile(
    r"token|secret|session|csrf|password|passwd|credential|bearer|authorization|api[_-]?key|cookie", re.I
)

JSON_COLUMNS: dict[str, tuple[str, ...]] = {
    "settings": ("value_json",),
    "plan_changes": ("before_json", "after_json"),
    "template_sets": ("budget_json",),
    "records": ("tags_json",),
    "day_logs": ("focus_json",),
    "audit_log": ("before_json", "after_json"),
    "proposals": ("payload_json", "last_preview_json"),
}
_JSON_SHAPES: dict[tuple[str, str], tuple[type, str]] = {
    ("template_sets", "budget_json"): (dict, "对象"),
    ("records", "tags_json"): (list, "数组"),
    ("day_logs", "focus_json"): (list, "数组"),
    ("proposals", "payload_json"): (dict, "对象"),
}
UTC_COLUMNS: dict[str, tuple[str, ...]] = {
    "records": ("start_utc", "end_utc"),
    "record_segments": ("start_utc", "end_utc"),
    "timers": ("started_utc", "stopped_utc", "last_seen_utc"),
    "timer_segments": ("start_utc", "end_utc"),
}
DATE_COLUMNS: dict[str, tuple[str, ...]] = {
    "plan_blocks": ("date",),
    "day_logs": ("date",),
    "template_sets": ("effective_from",),
}
TIME_COLUMNS: dict[str, tuple[str, ...]] = {
    "plan_blocks": ("start_time", "end_time"),
    "template_blocks": ("start_time", "end_time"),
}
LINK_COLUMNS: dict[str, tuple[str, ...]] = {"plan_blocks": ("output_link",), "records": ("output_link",)}
_TEXT_LIST_COLUMNS = frozenset({("records", "tags_json"), ("day_logs", "focus_json")})
MAX_LINK_LENGTH = 2000

_HEADER_KEYS = frozenset(
    {
        "format",
        "format_version",
        "schema_migration",
        "app_version",
        "exported_at",
        "timezone",
        "tables",
        "counts",
        "checksum",
    }
)
REDACTED = "[已移除的凭据]"
MAX_PROBLEMS = 50
MAX_REPORTED_PROBLEMS = 20
_INT64 = 2**63

INVALID_HINT = (
    "请选择由 Learning OS「导出备份」生成、且未被手动修改过的 JSON 文件；如果文件已损坏，请改用更早的备份。"
)


# --------------------------------------------------------------------------- helpers


@dataclass(frozen=True)
class _Col:
    name: str
    type: str
    notnull: bool
    has_default: bool
    pk: int


@dataclass(frozen=True)
class ExportResult:
    payload: dict[str, Any]
    redacted: int


def _short(value: Any, limit: int = 60) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _table_columns(conn: sqlite3.Connection, table: str) -> list[_Col]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [_Col(r[1], str(r[2] or ""), bool(r[3]), r[4] is not None, int(r[5])) for r in rows]


def _pk_columns(columns: Sequence[_Col]) -> list[str]:
    return [c.name for c in sorted((c for c in columns if c.pk), key=lambda c: c.pk)]


def _current_migration(conn: sqlite3.Connection) -> int:
    try:
        return int(conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0])
    except sqlite3.OperationalError:
        return 0


def _setting_allowed(key: str) -> bool:
    return key in SETTINGS_ALLOWLIST and not _SECRET_KEY.search(key)


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def compute_checksum(tables: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(tables)).hexdigest()


def dump_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def secret_values(cfg: Config) -> list[str]:
    """The live API token and server secret strings, for scrubbing. Never logged or returned to clients."""
    values: list[str] = []
    token = security.read_token(cfg)
    if token:
        values.append(token)
    try:
        secret = Path(cfg.secret_path).read_text(encoding="utf-8").strip()
    except OSError:
        secret = ""
    if secret:
        values.append(secret)
    return [v for v in values if len(v) >= 16]


def _require_covered(conn: sqlite3.Connection) -> None:
    """Fail loudly if the schema has a table this module does not back up (a silent omission would lose data)."""
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
    ).fetchall()
    present = {r[0] for r in rows} - SCRATCH_ONLY_TABLES
    uncovered, absent = sorted(present - set(TABLES)), sorted(set(TABLES) - present)
    if uncovered or absent:
        raise AppError(
            "backup_schema_drift",
            f"数据库结构与备份模块不一致（未覆盖的表：{uncovered or '无'}；缺失的表：{absent or '无'}）。",
            "这是程序缺陷：请不要恢复备份，先升级程序或联系维护者。",
            status=500,
            details={"uncovered": uncovered, "missing": absent},
        )


@contextmanager
def _read_snapshot(conn: sqlite3.Connection) -> Iterator[None]:
    """One consistent read view for a multi-table export (WAL snapshot); a no-op inside a caller's transaction."""
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN")
    try:
        yield
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")


def _dump_table(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    columns = _table_columns(conn, table)
    names = [c.name for c in columns]
    order = ", ".join(_pk_columns(columns)) or "rowid"
    cursor = conn.execute(f"SELECT {', '.join(names)} FROM {table} ORDER BY {order}")
    return [dict(zip(names, tuple(row), strict=True)) for row in cursor.fetchall()]


def _redact(tables: dict[str, list[dict[str, Any]]], values: Sequence[str]) -> int:
    replaced = 0
    for rows in tables.values():
        for row in rows:
            for key, value in list(row.items()):
                if not isinstance(value, str):
                    continue
                updated = value
                for secret in values:
                    hits = updated.count(secret)
                    if hits:
                        updated = updated.replace(secret, REDACTED)
                        replaced += hits
                if updated is not value:
                    row[key] = updated
    return replaced


# --------------------------------------------------------------------------- export


def build_export(conn: sqlite3.Connection, *, redact: Sequence[str] = ()) -> ExportResult:
    _require_covered(conn)
    with _read_snapshot(conn):
        tables = {table: _dump_table(conn, table) for table in TABLES}
        migration = _current_migration(conn)
        tzname = settings_service.timezone(conn)
    tables["settings"] = [r for r in tables["settings"] if _setting_allowed(r["key"])]
    redacted = _redact(tables, redact) if redact else 0
    try:
        checksum = compute_checksum(tables)
    except (TypeError, ValueError) as exc:
        raise AppError(
            "backup_export_failed",
            "数据中含有无法写入 JSON 的值（例如无穷大或二进制数据），备份未生成。",
            "请检查最近手动写入数据库的内容；应用自身产生的数据不会出现这种情况。",
            status=500,
            details={"error": str(exc)[:200]},
        ) from exc
    payload: dict[str, Any] = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "schema_migration": migration,
        "app_version": APP_VERSION,
        "exported_at": timeutil.now_utc_str(),
        "timezone": tzname,
        "tables": tables,
        "counts": {table: len(rows) for table, rows in tables.items()},
        "checksum": checksum,
    }
    return ExportResult(payload, redacted)


def export_backup(conn: sqlite3.Connection, *, redact: Sequence[str] = ()) -> dict[str, Any]:
    """The full logical backup as a dict (see the module docstring for the format)."""
    return build_export(conn, redact=redact).payload


def export_filename(payload: dict[str, Any]) -> str:
    """learning-os-backup-<local timestamp in the backup's timezone>.json"""
    local = timeutil.utc_to_local(timeutil.parse_utc(payload["exported_at"]), payload["timezone"])
    return f"learning-os-backup-{local:%Y%m%d-%H%M%S}.json"


# --------------------------------------------------------------------------- inspect


def _invalid(problems: list[str]) -> AppError:
    total = len(problems)
    first = problems[0]
    message = (
        f"备份文件无法使用：{first}"
        if total == 1
        else f"备份文件无法使用（共 {total} 处问题，首个）：{first}"
    )
    return AppError(
        "invalid_backup",
        message,
        INVALID_HINT,
        status=422,
        details={"problems": problems[:MAX_REPORTED_PROBLEMS], "problem_count": total},
    )


def _scratch_db() -> sqlite3.Connection:
    """An in-memory database built from the CURRENT migrations: the authority on constraints."""
    scratch = sqlite3.connect(":memory:", isolation_level=None)
    scratch.row_factory = sqlite3.Row
    scratch.execute("PRAGMA foreign_keys=ON")
    db.migrate(scratch)
    return scratch


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _scalar_ok(value: Any) -> bool:
    if value is None or isinstance(value, str):
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return -_INT64 <= value < _INT64
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _check_size(obj: dict[str, Any]) -> None:
    try:
        size = len(
            json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
        )
    except (TypeError, ValueError, RecursionError):
        raise _invalid(["文件内容含有不合法的 JSON 值（例如 NaN、Infinity）。"]) from None
    if size > MAX_BACKUP_BYTES:
        raise AppError(
            "backup_too_large",
            f"备份文件约 {size / 1024 / 1024:.1f} MB，超过 5 MB 的上限。",
            "备份恢复只接受 5 MB 以内的文件；请确认选对了文件，或先清理不需要的数据后重新导出。",
            status=413,
            details={"size_bytes": size, "limit_bytes": MAX_BACKUP_BYTES},
        )


def _check_header(obj: dict[str, Any], current: int) -> tuple[str, int, list[str]]:
    problems: list[str] = []
    if obj.get("format") != FORMAT:
        problems.append(
            f"这不是 Learning OS 的备份文件：format 应为 “{FORMAT}”，实际为 {_short(obj.get('format'))}。"
        )
    version = obj.get("format_version")
    if not _is_int(version):
        problems.append(f"format_version 应为整数 {FORMAT_VERSION}，实际为 {_short(version)}。")
    elif version > FORMAT_VERSION:
        problems.append(
            f"备份由更新版本的程序生成（format_version={version}），当前程序只支持 {FORMAT_VERSION}。请先升级 Learning OS。"
        )
    elif version != FORMAT_VERSION:
        problems.append(f"不支持的备份格式版本 {version}（当前只支持 {FORMAT_VERSION}）。")
    migration = obj.get("schema_migration")
    if not _is_int(migration) or migration < 1:
        problems.append(f"schema_migration 应为正整数，实际为 {_short(migration)}。")
        migration = 0
    elif migration > current:
        problems.append(
            f"备份来自更新的数据库版本（迁移 {migration}），当前程序只支持到 {current}。请先升级 Learning OS，不要降级恢复。"
        )
    if not isinstance(obj.get("app_version"), str) or not obj["app_version"]:
        problems.append("缺少 app_version（应为文本）。")
    if not timeutil.is_utc_str(obj.get("exported_at")):
        problems.append(
            f"exported_at 应为 UTC 时间戳（如 2027-01-04T15:00:00.000000Z），实际为 {_short(obj.get('exported_at'))}。"
        )
    tzname = obj.get("timezone")
    if not timeutil.is_valid_timezone(tzname):
        problems.append(f"timezone 不是有效的 IANA 时区名称：{_short(tzname)}。")
        tzname = ""
    if not isinstance(obj.get("checksum"), str):
        problems.append("缺少 checksum（应为文本）。")
    if not isinstance(obj.get("counts"), dict):
        problems.append("缺少 counts（应为对象）。")
    if not isinstance(obj.get("tables"), dict):
        problems.append("缺少 tables（应为对象）。")
    if problems:
        raise _invalid(problems)
    return tzname, migration, sorted(set(obj) - _HEADER_KEYS)


def _check_shape(raw: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    problems: list[str] = []
    missing = [t for t in TABLES if t not in raw]
    unknown = [str(k) for k in raw if k not in TABLES]
    if missing:
        problems.append(f"缺少必需的表：{', '.join(missing)}。")
    if unknown:
        problems.append(f"包含本程序不认识的表：{', '.join(unknown[:10])}（这些数据无处恢复，已拒绝）。")
    for table in TABLES:
        rows = raw.get(table)
        if table in missing:
            continue
        if not isinstance(rows, list):
            problems.append(f"{table} 应为数组（每行一个对象）。")
            continue
        for index, row in enumerate(rows):
            if len(problems) >= MAX_PROBLEMS:
                break
            if not isinstance(row, dict):
                problems.append(f"{table} 表第 {index + 1} 行应为对象。")
                continue
            for key, value in row.items():
                if not _scalar_ok(value):
                    problems.append(
                        f"{table} 表第 {index + 1} 行字段 {key} 的值不合法（只允许文本、有限数字或 null）：{_short(value)}。"
                    )
                    break
    if problems:
        raise _invalid(problems)
    return {t: raw[t] for t in TABLES}


def _check_integrity(obj: dict[str, Any], tables: dict[str, list[dict[str, Any]]]) -> None:
    try:
        actual = compute_checksum(tables)
    except (TypeError, ValueError):
        raise _invalid(["无法计算校验和：表中含有不合法的值。"]) from None
    if obj["checksum"] != actual:
        raise _invalid(
            [
                "校验和不匹配：文件在导出之后可能已损坏，或被手动修改过"
                f"（文件声明 {obj['checksum'][:12]}…，实际内容为 {actual[:12]}…）。"
            ]
        )
    counts = obj["counts"]
    wrong = [
        f"{t}（声明 {_short(counts.get(t))}，实际 {len(rows)}）"
        for t, rows in tables.items()
        if counts.get(t) != len(rows) or not _is_int(counts.get(t))
    ]
    extra = [str(k) for k in counts if k not in TABLES]
    if wrong or extra:
        raise _invalid([f"counts 与表内容不一致：{'；'.join(wrong + extra)}。"])


def _row_label(table: str, row: dict[str, Any], index: int, pk: Sequence[str]) -> str:
    ident = "，".join(f"{k}={_short(row[k], 40)}" for k in pk if k in row)
    return f"{table} 表第 {index + 1} 行" + (f"（{ident}）" if ident else "")


def _type_ok(declared: str, value: Any) -> tuple[bool, str]:
    if value is None:
        return True, ""
    upper = declared.upper()
    if "INT" in upper:
        return isinstance(value, int), "整数"
    if any(word in upper for word in ("REAL", "FLOA", "DOUB")):
        return isinstance(value, int | float), "数字"
    if any(word in upper for word in ("CHAR", "TEXT", "CLOB")):
        return isinstance(value, str), "文本"
    return True, ""


def _check_columns(
    tables: dict[str, list[dict[str, Any]]], columns: dict[str, list[_Col]], same_migration: bool
) -> None:
    problems: list[str] = []
    for table in TABLES:
        by_name = {c.name: c for c in columns[table]}
        pk = _pk_columns(columns[table])
        keysets: set[frozenset[str]] = set()
        reported: set[tuple[str, frozenset[str]]] = set()
        for index, row in enumerate(tables[table]):
            if len(problems) >= MAX_PROBLEMS:
                break
            keys = frozenset(row)
            keysets.add(keys)
            label = _row_label(table, row, index, pk)
            extra = frozenset(keys - by_name.keys())
            if extra and ("extra", extra) not in reported:
                reported.add(("extra", extra))
                problems.append(f"{label} 含有当前数据库没有的字段：{', '.join(sorted(extra))}。")
            missing = by_name.keys() - keys
            if missing and ("missing", frozenset(missing)) not in reported:
                reported.add(("missing", frozenset(missing)))
                if same_migration:
                    problems.append(f"{label} 缺少字段：{', '.join(sorted(missing))}。")
                else:
                    required = [
                        n for n in sorted(missing) if by_name[n].notnull and not by_name[n].has_default
                    ]
                    if required:
                        problems.append(f"{label} 缺少必需字段：{', '.join(required)}。")
            for key, value in row.items():
                if key in by_name:
                    ok, expected = _type_ok(by_name[key].type, value)
                    if not ok:
                        problems.append(f"{label} 字段 {key} 应为{expected}，实际为 {_short(value)}。")
        if len(keysets) > 1:
            problems.append(f"{table} 表各行的字段不一致。")
    if problems:
        raise _invalid(problems)


def _reject_constant(name: str) -> Any:
    raise ValueError(f"不允许的 JSON 常量 {name}")


def _check_content(tables: dict[str, list[dict[str, Any]]], columns: dict[str, list[_Col]]) -> None:
    problems: list[str] = []
    for table in TABLES:
        pk = _pk_columns(columns[table])
        for index, row in enumerate(tables[table]):
            if len(problems) >= MAX_PROBLEMS:
                break
            label = _row_label(table, row, index, pk)
            for name in JSON_COLUMNS.get(table, ()):
                value = row.get(name)
                if value is None:
                    continue
                try:
                    parsed = json.loads(value, parse_constant=_reject_constant)
                except (ValueError, RecursionError):
                    problems.append(f"{label} 的 {name} 不是合法的 JSON。")
                    continue
                shape = _JSON_SHAPES.get((table, name))
                if shape and not isinstance(parsed, shape[0]):
                    problems.append(f"{label} 的 {name} 应为 JSON {shape[1]}。")
                elif (table, name) in _TEXT_LIST_COLUMNS and not all(isinstance(x, str) for x in parsed):
                    problems.append(f"{label} 的 {name} 应为文本数组。")
            for name in UTC_COLUMNS.get(table, ()):
                value = row.get(name)
                if value is not None and not timeutil.is_utc_str(value):
                    problems.append(f"{label} 的 {name} 不是规范的 UTC 时间戳：{_short(value)}。")
            for name in DATE_COLUMNS.get(table, ()):
                value = row.get(name)
                if value is not None and not _valid(timeutil.parse_date, value):
                    problems.append(f"{label} 的 {name} 不是有效日期（YYYY-MM-DD）：{_short(value)}。")
            for name in LINK_COLUMNS.get(table, ()):
                value = row.get(name)
                if value is not None and not _safe_link(value):
                    problems.append(
                        f"{label} 的 {name} 不是 http:// 或 https:// 网址（出于安全，其他协议的链接会被拒绝）：{_short(value)}。"
                    )
            for name in TIME_COLUMNS.get(table, ()):
                value = row.get(name)
                if value is not None and not _valid(timeutil.parse_hhmm, value):
                    problems.append(f"{label} 的 {name} 不是有效时刻（HH:MM）：{_short(value)}。")
            if table in TIME_COLUMNS:
                start, end = row.get("start_time"), row.get("end_time")
                if _valid(timeutil.parse_hhmm, start) and _valid(timeutil.parse_hhmm, end):
                    if timeutil.minutes_of_day(end) <= timeutil.minutes_of_day(start):
                        problems.append(f"{label} 的结束时间必须晚于开始时间（{start}–{end}）。")
            if table == "settings" and _setting_allowed(row.get("key")):
                problems.extend(_setting_problems(label, row))
            if table == "records":
                weight = row.get("weight_snapshot")
                if isinstance(weight, int | float):
                    if weight < settings_service.WEIGHT_MIN:
                        problems.append(f"{label} 的 weight_snapshot 不能为负数。")
                    elif weight > settings_service.WEIGHT_MAX:
                        problems.append(
                            f"{label} 的 weight_snapshot 是 {_short(weight)}，超过了权重上限 "
                            f"{settings_service.WEIGHT_MAX}（设置里的权重只能在 "
                            f"{settings_service.WEIGHT_MIN} 到 {settings_service.WEIGHT_MAX} 之间）。"
                        )
    if problems:
        raise _invalid(problems)


def _setting_problems(label: str, row: dict[str, Any]) -> list[str]:
    """Judge a settings row with the very rules PUT /settings uses (unparseable JSON is reported elsewhere)."""
    try:
        value = json.loads(row["value_json"], parse_constant=_reject_constant)
    except (TypeError, ValueError, RecursionError):
        return []
    reason = settings_service.validate_value(row["key"], value)
    return [f"{label} 的设置项 {row['key']} 取值不合法：{reason}"] if reason else []


def _at(instant: str, tzname: str) -> str:
    return f"{timeutil.utc_to_local(timeutil.parse_utc(instant), tzname):%Y-%m-%d %H:%M}"


def _check_records(tables: dict[str, list[dict[str, Any]]], tzname: str) -> None:
    """The time rules of records.validate_segments, for live records only (deleted ones count nowhere)."""
    problems: list[str] = []
    live = [r for r in tables["records"] if r.get("deleted_at") is None]
    live_ids = {r["id"] for r in live}
    segments: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for seg in tables["record_segments"]:
        if seg["record_id"] in live_ids:
            segments[seg["record_id"]].append(seg)

    limit = timeutil.to_utc_str(timeutil.utcnow() + FUTURE_GRACE)
    for index, rec in enumerate(tables["records"]):
        if rec.get("deleted_at") is not None:
            continue
        label = _row_label("records", rec, index, ["id"])
        if rec["end_utc"] <= rec["start_utc"]:
            problems.append(
                f"{label} 的结束时间必须晚于开始时间（{_at(rec['start_utc'], tzname)} → {_at(rec['end_utc'], tzname)}）。"
            )
        latest = max([rec["end_utc"], *(s["end_utc"] for s in segments[rec["id"]])])
        if latest > limit:
            problems.append(
                f"{label} 的结束时间 {_at(latest, tzname)} 晚于现在，不能把还没发生的投入记为已完成。"
                "请把它改到现在或更早。"
            )

    spans = sorted((s["start_utc"], s["end_utc"], rid) for rid, segs in segments.items() for s in segs)
    reach, holder = "", ""
    for start, end, rid in spans:
        if start < reach:
            problems.append(
                f"记录 {holder} 与 {rid} 在 {_at(start, tzname)} 附近时间重叠；同一时刻只能记一次投入，"
                "否则会被重复计入 effort。请只保留其中一条，或让它们首尾相接。"
                if rid != holder
                else f"记录 {rid} 内部的时间段在 {_at(start, tzname)} 附近互相重叠。"
            )
        if end > reach:
            reach, holder = end, rid
    if problems:
        raise _invalid(problems)


def _safe_link(value: Any) -> bool:
    """Same rule the record/plan services enforce on input: an http(s) URL with a host, no whitespace or controls."""
    if not isinstance(value, str) or not value or len(value) > MAX_LINK_LENGTH:
        return False
    if value != value.strip() or any(ch.isspace() or ord(ch) < 32 for ch in value):
        return False
    try:
        parts = urlsplit(value)
        return parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


def _insert_sql(table: str, names: Sequence[str], known: Sequence[_Col]) -> str:
    """INSERT statement whose column names have been checked against the real schema (never raw input)."""
    allowed = {c.name for c in known}
    unknown = [n for n in names if n not in allowed]
    if unknown:
        raise ValueError(f"{table} 含有未知字段：{unknown}")
    return f"INSERT INTO {table}({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})"


def _valid(parser: Any, value: Any) -> bool:
    try:
        parser(value)
    except AppError:
        return False
    return True


def _explain_sqlite(exc: BaseException) -> str:
    message = str(exc)
    if "uq_one_active_timer" in message:
        return "同时存在多个进行中（running/paused）的计时器，系统最多允许一个。"
    if "FOREIGN KEY" in message:
        return "引用了备份中不存在的数据（外键约束）。"
    if message.startswith("CHECK constraint failed"):
        return f"取值不满足数据库约束（{message}）。"
    if "NOT NULL constraint failed" in message:
        return f"必填字段为空（{message.rsplit(': ', 1)[-1]}）。"
    if "UNIQUE constraint failed" in message or "PRIMARY KEY" in message:
        return f"主键或唯一字段重复（{message}）。"
    if isinstance(exc, OverflowError):
        return "数值超出数据库能表示的范围。"
    return message


def _check_constraints(
    scratch: sqlite3.Connection, tables: dict[str, list[dict[str, Any]]], columns: dict[str, list[_Col]]
) -> None:
    """Insert everything into an empty in-memory database that has the real schema: CHECK / NOT NULL / UNIQUE / FK."""
    scratch.execute("BEGIN")
    try:
        for table in TABLES:
            rows = tables[table]
            if not rows:
                continue
            names = list(rows[0])
            sql = _insert_sql(table, names, columns[table])
            pk = _pk_columns(columns[table])
            for index, row in enumerate(rows):
                try:
                    scratch.execute(sql, [row[n] for n in names])
                except (sqlite3.Error, OverflowError) as exc:
                    raise _invalid(
                        [f"{_row_label(table, row, index, pk)} 未通过数据库约束检查：{_explain_sqlite(exc)}"]
                    ) from None
        violations = scratch.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            first = violations[0]
            raise _invalid(
                [f"{first[0]} 表存在指向 {first[2]} 表中不存在数据的引用（共 {len(violations)} 处）。"]
            )
    finally:
        if scratch.in_transaction:
            scratch.execute("ROLLBACK")


def _examples(items: Sequence[str], limit: int = 3) -> str:
    text = "、".join(items[:limit])
    return text + ("等" if len(items) > limit else "")


def _collect_warnings(
    tables: dict[str, list[dict[str, Any]]], migration: int, current: int, extra_keys: Sequence[str]
) -> list[str]:
    warnings: list[str] = []
    if extra_keys:
        warnings.append(f"文件含有未识别的顶层字段（{', '.join(extra_keys[:5])}），将被忽略。")
    if migration < current:
        warnings.append(
            f"备份来自较早的数据库版本（迁移 {migration}，当前 {current}）；备份中没有的新字段会使用默认值。"
        )
    ignored = sorted(str(r["key"]) for r in tables["settings"] if not _setting_allowed(r["key"]))
    if ignored:
        warnings.append(
            f"有 {len(ignored)} 个设置项不在允许清单内，恢复时会被忽略：{_examples(ignored, 5)}。"
        )

    timers = tables["timers"]
    active = [t for t in timers if t.get("status") in ("running", "paused")]
    pending = [t for t in timers if t.get("status") == "pending"]
    if active:
        warnings.append(
            "备份中有一个未结束的计时器；恢复后它会按最后一次心跳被判定为长时间未响应，请在「今日」页检查后再停止。"
        )
    if pending:
        warnings.append(f"备份中有 {len(pending)} 个等待确认的计时草稿，恢复后仍需要你逐个确认或丢弃。")
    open_proposals = [p for p in tables["proposals"] if p.get("status") == "pending"]
    if open_proposals:
        warnings.append(
            f"备份中有 {len(open_proposals)} 个待确认的 AI 提案；恢复会生成新的计划版本，这些提案会因版本过期而"
            "需要重新预览（rebase）后才能应用。"
        )

    warnings.extend(_record_warnings(tables))
    dangling = _dangling_references(tables)
    if dangling:
        warnings.append(
            f"有 {len(dangling)} 处引用指向备份中不存在的数据（{_examples(dangling)}），数据库不强制这些引用，"
            "恢复后相关页面可能缺少关联信息。"
        )
    unknown = sorted(
        {str(r["category"]) for r in (*tables["plan_blocks"], *tables["records"]) if r.get("category")}
        - set(CATEGORY_KEYS)
    )
    if unknown:
        warnings.append(f"出现了当前程序未定义的类别：{', '.join(unknown[:5])}。")
    levels = sorted({str(r["level"]) for r in tables["records"]} - set(EFFORT_LEVEL_KEYS))
    if levels:
        warnings.append(f"出现了未定义的投入等级：{', '.join(levels[:5])}。")
    return warnings


def _record_warnings(tables: dict[str, list[dict[str, Any]]]) -> list[str]:
    warnings: list[str] = []
    segments: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for seg in tables["record_segments"]:
        segments[seg["record_id"]].append(seg)

    mismatched: list[str] = []
    for rec in tables["records"]:
        total = sum(
            (timeutil.parse_utc(s["end_utc"]) - timeutil.parse_utc(s["start_utc"])).total_seconds()
            for s in segments.get(rec["id"], ())
        )
        if abs(total - float(rec["duration_seconds"])) > 1.0:
            mismatched.append(str(rec["id"]))
    if mismatched:
        warnings.append(
            f"有 {len(mismatched)} 条记录的时长与其时间段之和不一致（{_examples(mismatched)}）；"
            "effort 以时间段为准。"
        )

    return warnings


def _dangling_references(tables: dict[str, list[dict[str, Any]]]) -> list[str]:
    versions = {r["version"] for r in tables["plan_versions"]}
    proposals = {r["id"] for r in tables["proposals"]}
    timers = {r["id"] for r in tables["timers"]}
    blocks = {r["id"] for r in tables["plan_blocks"]}
    checks: list[tuple[str, str, set[Any]]] = [
        ("plan_versions", "undo_of_version", versions),
        ("plan_versions", "undone_by_version", versions),
        ("plan_versions", "proposal_id", proposals),
        ("proposals", "applied_version", versions),
        ("proposals", "rebased_from", proposals),
        ("records", "timer_id", timers),
        ("plan_blocks", "created_version", versions),
        ("plan_blocks", "updated_version", versions),
        ("template_sets", "created_version", versions),
    ]
    found: list[str] = []
    for table, column, valid in checks:
        for row in tables[table]:
            value = row.get(column)
            if value is not None and value not in valid:
                found.append(f"{table}.{column}={_short(value, 30)}")
    for row in tables["day_logs"]:
        try:
            focus = json.loads(row.get("focus_json") or "[]")
        except ValueError:
            continue
        for block_id in focus if isinstance(focus, list) else ():
            if block_id not in blocks:
                found.append(f"day_logs.focus_json={_short(block_id, 30)}")
    return found


def _local_date(instant: str, tzname: str, *, end: bool = False) -> str:
    moment = timeutil.parse_utc(instant)
    if end:
        moment -= timedelta(microseconds=1)
    return timeutil.utc_to_local(moment, tzname).date().isoformat()


def inspect_backup(obj: Any) -> dict[str, Any]:
    """Validate a parsed backup and summarize it. Pure: never opens or changes the live database.

    Raises AppError('invalid_backup', 422) with a zh-CN explanation of every problem found (first 20 listed),
    AppError('backup_too_large', 413) above 5 MB.
    """
    if not isinstance(obj, dict):
        raise _invalid(["备份内容必须是一个 JSON 对象（即 GET /backup/export 导出的整个文件）。"])
    _check_size(obj)
    scratch = _scratch_db()
    try:
        _require_covered(scratch)
        current = _current_migration(scratch)
        tzname, migration, extra_keys = _check_header(obj, current)
        tables = _check_shape(obj["tables"])
        _check_integrity(obj, tables)
        columns = {t: _table_columns(scratch, t) for t in TABLES}
        _check_columns(tables, columns, same_migration=migration == current)
        _check_content(tables, columns)
        _check_constraints(scratch, tables, columns)
        _check_records(tables, tzname)
    finally:
        scratch.close()

    live = [r for r in tables["records"] if r.get("deleted_at") is None]
    versions = [r["version"] for r in tables["plan_versions"]]
    return {
        "format_version": obj["format_version"],
        "schema_migration": migration,
        "current_schema_migration": current,
        "app_version": obj["app_version"],
        "exported_at": obj["exported_at"],
        "timezone": tzname,
        "checksum": obj["checksum"],
        "counts": {t: len(rows) for t, rows in tables.items()},
        "plan_version_range": {"min": min(versions), "max": max(versions)} if versions else None,
        "records_count": len(live),
        "records_deleted_count": len(tables["records"]) - len(live),
        "record_date_range": {
            "start": _local_date(min(r["start_utc"] for r in live), tzname),
            "end": _local_date(max(r["end_utc"] for r in live), tzname, end=True),
        }
        if live
        else None,
        "warnings": _collect_warnings(tables, migration, current, extra_keys),
    }


# --------------------------------------------------------------------------- restore


def _write_pre_restore_snapshot(cfg: Config, data: bytes) -> Path:
    """Atomically write pre-restore-<UTC>.json (0600) without ever overwriting an existing file."""
    directory = Path(cfg.backups_dir)
    stamp = f"{timeutil.utcnow():%Y%m%dT%H%M%SZ}"
    tmp: Path | None = None
    try:
        created = not directory.exists()
        directory.mkdir(parents=True, exist_ok=True)
        if created:
            directory.chmod(0o700)
        final = directory / f"pre-restore-{stamp}.json"
        attempt = 1
        while final.exists() or final.is_symlink():
            attempt += 1
            final = directory / f"pre-restore-{stamp}-{attempt}.json"
        tmp = directory / f".pre-restore-{stamp}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, final)
        tmp = None
        return final
    except OSError as exc:
        raise AppError(
            "pre_restore_backup_failed",
            "无法写入恢复前的自动备份，恢复已取消，当前数据没有任何改动。",
            f"请检查数据目录下的 backups 文件夹是否可写、磁盘是否已满：{directory}",
            status=500,
            details={"error": str(exc)[:200]},
        ) from exc
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _autoincrement_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND sql LIKE '%AUTOINCREMENT%'"
    ).fetchall()
    return [r[0] for r in rows if r[0] in TABLES]


def _sequences(conn: sqlite3.Connection) -> dict[str, int]:
    try:
        return {r[0]: int(r[1]) for r in conn.execute("SELECT name, seq FROM sqlite_sequence")}
    except sqlite3.OperationalError:
        return {}


def _raise_sequences(conn: sqlite3.Connection, floor: dict[str, int]) -> None:
    """AUTOINCREMENT counters must never fall below any id this database has ever handed out."""
    for table in _autoincrement_tables(conn):
        pk = _pk_columns(_table_columns(conn, table))[0]
        top = conn.execute(f"SELECT COALESCE(MAX({pk}), 0) FROM {table}").fetchone()[0]
        target = max(int(top), floor.get(table, 0))
        current = _sequences(conn).get(table)
        if current is None:
            conn.execute("INSERT INTO sqlite_sequence(name, seq) VALUES (?, ?)", (table, target))
        elif current < target:
            conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (target, table))


def _replace_all(conn: sqlite3.Connection, tables: dict[str, list[dict[str, Any]]]) -> dict[str, int]:
    for table in reversed(TABLES):
        if table == "settings":
            stale = [r[0] for r in conn.execute("SELECT key FROM settings") if _setting_allowed(r[0])]
            conn.executemany("DELETE FROM settings WHERE key = ?", [(k,) for k in stale])
        else:
            conn.execute(f"DELETE FROM {table}")
    restored: dict[str, int] = {}
    for table in TABLES:
        rows = tables[table]
        if table == "settings":
            rows = [r for r in rows if _setting_allowed(r["key"])]
        restored[table] = len(rows)
        if not rows:
            continue
        names = list(rows[0])
        conn.executemany(
            _insert_sql(table, names, _table_columns(conn, table)), [[row[n] for n in names] for row in rows]
        )
    return restored


def restore_backup(conn: sqlite3.Connection, obj: Any, cfg: Config, confirm: bool) -> dict[str, Any]:
    """Replace ALL data with the backup's, atomically. See the module docstring for the exact sequence."""
    if confirm is not True:
        raise AppError(
            "confirmation_required",
            "恢复会用备份内容替换当前的全部数据，需要你明确确认后才会执行。",
            "确认后请在请求中带上 confirm: true；恢复前会自动把当前数据备份到数据目录的 backups 文件夹。",
            status=400,
        )
    summary = inspect_backup(obj)
    tables: dict[str, list[dict[str, Any]]] = obj["tables"]

    if conn.in_transaction:
        raise RuntimeError("restore_backup 必须在没有打开事务的连接上调用：它自己管理事务。")
    if not conn.execute("PRAGMA foreign_keys").fetchone()[0]:
        conn.execute("PRAGMA foreign_keys=ON")

    try:
        with db.tx(conn):
            before = build_export(conn, redact=secret_values(cfg)).payload
            snapshot = _write_pre_restore_snapshot(cfg, dump_bytes(before))
            floors = _sequences(conn)
            previous_version = int(
                conn.execute("SELECT COALESCE(MAX(version), 0) FROM plan_versions").fetchone()[0]
            )
            restored = _replace_all(conn, tables)
            _raise_sequences(conn, floors)
            cursor = conn.execute(
                "INSERT INTO plan_versions(created_at, source, actor, summary, reason) VALUES (?,?,?,?,?)",
                (
                    timeutil.now_utc_str(),
                    "restore",
                    "user",
                    f"从备份恢复：备份导出于 {summary['exported_at']}",
                    f"恢复前的数据已自动备份为 {snapshot.name}",
                ),
            )
            new_version = int(cursor.lastrowid or 0)
            audit.log(
                conn,
                "backup",
                snapshot.name,
                "restore",
                "user",
                before={"counts": before["counts"], "plan_version": previous_version},
                after={
                    "counts": restored,
                    "plan_version": new_version,
                    "exported_at": summary["exported_at"],
                    "pre_restore_backup": snapshot.name,
                },
                note=f"从备份恢复（备份导出于 {summary['exported_at']}）",
            )
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise AppError(
                    "restore_integrity_failed",
                    f"恢复后的数据存在 {len(violations)} 处外键不一致，所有改动已撤销，当前数据没有变化。",
                    "请换一个备份文件重试；如果反复出现，请保留该文件并联系维护者。",
                    status=500,
                    details={"violations": len(violations)},
                )
    except AppError:
        raise
    except (sqlite3.Error, OverflowError) as exc:
        raise AppError(
            "restore_failed",
            "恢复过程中数据库报错，所有改动已回滚，当前数据没有变化。",
            "请重试；如果仍然失败，请保留备份文件并查看后端日志。",
            status=500,
            details={"error": str(exc)[:300]},
        ) from exc

    warnings = list(summary["warnings"])
    live_active = [t for t in before["tables"]["timers"] if t["status"] in ("running", "paused", "pending")]
    if live_active:
        warnings.append(
            f"恢复前有 {len(live_active)} 个进行中或待确认的计时器，已被备份内容替换；"
            f"它们保存在恢复前的备份 {snapshot.name} 中。"
        )
    return {
        "restored": True,
        "exported_at": summary["exported_at"],
        "timezone": summary["timezone"],
        "counts": restored,
        "plan_version": new_version,
        "pre_restore_backup": snapshot.name,
        "warnings": warnings,
    }


# --------------------------------------------------------------------------- listing


def list_backups(cfg: Config) -> dict[str, Any]:
    """Regular files directly inside <data>/backups. Symlinks, sub-directories and hidden temp files are skipped."""
    directory = Path(cfg.backups_dir)
    items: list[dict[str, Any]] = []
    if directory.is_dir() and not directory.is_symlink():
        with os.scandir(directory) as entries:
            for entry in entries:
                if (
                    entry.name.startswith(".")
                    or entry.is_symlink()
                    or not entry.is_file(follow_symlinks=False)
                ):
                    continue
                info = entry.stat(follow_symlinks=False)
                items.append(
                    {
                        "name": entry.name,
                        "size_bytes": info.st_size,
                        "modified_at": timeutil.to_utc_str(datetime.fromtimestamp(info.st_mtime, UTC)),
                        "kind": "pre-restore" if entry.name.startswith("pre-restore-") else "other",
                    }
                )
    items.sort(key=lambda i: (i["modified_at"], i["name"]), reverse=True)
    return {"directory": str(directory), "items": items}
