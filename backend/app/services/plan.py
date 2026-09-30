"""Plan domain: initialisation, materialisation, the ONE mutation pipeline, versions, undo, reads.

Single code path (ARCHITECTURE.md 3.1): web edits, proposals, "stable phase", course-range changes and undo all run
through `_execute`, which does: parse -> version check -> run operations against a working state inside a SAVEPOINT
-> checks on the FINAL state of every affected date -> load deltas -> persist one plan version (+ change rows) ->
return an ApplyResult. A dry run or any blocking error rolls the SAVEPOINT back, so preview == apply and nothing is
ever partially saved.

What the plan never touches: effort records, record segments, timers, day logs, private annotations. Cancelling a
block is a soft cancel (status 'cancelled'); records keep their block_id.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import secrets
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .. import db, timeutil
from ..constants import (
    DAY_LABELS,
    DAY_TYPE_LABELS,
    MAX_RANGE_DAYS,
    MAX_TEXT_LEN,
    WEEKDAY_DEFAULT_DAY_TYPE,
)
from ..errors import AppError
from ..links import normalize_link
from ..schemas.ops import (
    AddBlockOp,
    CancelBlockOp,
    TemplateAddChange,
    TemplateRemoveChange,
    TemplateSetChange,
    UpdateBlockOp,
    UpdateTemplateOp,
    parse_operations,
)
from ..schemas.plan import (
    ApplyIssue,
    ApplyResult,
    ApplyWarning,
    ChangeItem,
    DailyLoad,
    LoadSide,
    OperationResult,
    SkippedItem,
    WeeklyLoad,
)
from . import audit, budget, planread, template
from . import settings as settings_service

UNSET: Any = object()

PLAN_SOURCES = ("seed", "manual", "proposal", "undo", "settings", "stable_phase", "restore")
NOT_UNDOABLE_SOURCES = ("seed", "undo", "restore")
BLOCK_STATUS_CHOICES = ("planned", "done", "partial", "skipped")
HISTORY_STATUSES = ("done", "partial", "skipped")
STATUS_KINDS = ("work", "class")
MIN_SUPPORTED_DATE = "2000-01-01"
MAX_SUPPORTED_DATE = "2100-12-31"
CLASS_DAY_LOAD_LIMIT_MINUTES = 60
MAX_CONFLICT_ERRORS = 20
MAX_COURSE_RANGE_DAYS = 800

# Plan-owned columns of a block: what versions record and what undo restores. Execution state (done/partial/
# skipped, note, output_link) is deliberately NOT here: it is not a plan change and undo must never touch it.
SNAPSHOT_KEYS = (
    "id",
    "date",
    "start_time",
    "end_time",
    "kind",
    "title",
    "category",
    "definition_of_done",
    "depth",
    "protected",
    "course_code",
    "location",
    "status",
    "origin",
    "slot_key",
    "template_set_id",
    "customized",
)
_BOOL_KEYS = frozenset({"protected", "customized"})
_MUTABLE_KEYS = frozenset(SNAPSHOT_KEYS) - {"id", "origin"}

_savepoint_ids = itertools.count(1)


# =========================================================================== small helpers


def _norm(key: str, value: Any) -> Any:
    return bool(value) if key in _BOOL_KEYS else value


def _db_value(key: str, value: Any) -> Any:
    return (1 if value else 0) if key in _BOOL_KEYS else value


def _snapshot(row: Mapping[str, Any]) -> dict[str, Any]:
    return {key: _norm(key, row[key]) for key in SNAPSHOT_KEYS}


def _dumps(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _loads(text: str | None) -> Any:
    return json.loads(text) if text else None


def plan_block_id(date: str, slot_key: str) -> str:
    """Deterministic id of a template block: b_YYYYMMDD_<slot_key with '-' -> '_'>."""
    return f"b_{date.replace('-', '')}_{slot_key.replace('-', '_')}"


def _plan_setting(conn: sqlite3.Connection) -> dict[str, Any] | None:
    if not settings_service.has(conn, "plan"):
        return None
    value = settings_service.get(conn, "plan")
    return value if isinstance(value, dict) else None


def _not_initialized() -> AppError:
    return AppError(
        "plan_not_initialized",
        "还没有初始化学习计划。",
        "请先在首次使用引导中选择计划起始日期（POST /api/v1/plan/init）。",
        status=409,
    )


def require_plan(conn: sqlite3.Connection) -> dict[str, Any]:
    plan = _plan_setting(conn)
    if plan is None:
        raise _not_initialized()
    return plan


def _check_supported_date(date: str) -> str:
    timeutil.parse_date(date)
    if not MIN_SUPPORTED_DATE <= date <= MAX_SUPPORTED_DATE:
        raise AppError(
            "out_of_range",
            f"日期 {date} 超出支持范围（{MIN_SUPPORTED_DATE} 到 {MAX_SUPPORTED_DATE}）。",
            "请选择合理的日期。",
            status=422,
            details={"date": date},
        )
    return date


def _range_allows(course_range: Mapping[str, Any], date: str) -> bool:
    lo, hi = course_range.get("valid_from"), course_range.get("valid_until")
    return (lo is None or date >= lo) and (hi is None or date <= hi)


def _horizon_for(start: str, weeks: int) -> str:
    """The Sunday on/after start + 7*weeks - 1."""
    raw = timeutil.add_days(start, 7 * weeks - 1)
    return timeutil.add_days(raw, 6 - timeutil.weekday_of(raw))


def _record_count(conn: sqlite3.Connection, block_id: str) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) FROM records WHERE block_id = ? AND deleted_at IS NULL", (block_id,)
        ).fetchone()[0]
    )


def _local_today(conn: sqlite3.Connection, now: datetime | None = None) -> str:
    tzname = settings_service.timezone(conn)
    return timeutil.utc_to_local(now or timeutil.utcnow(), tzname).date().isoformat()


def _insert_change_row(
    conn: sqlite3.Connection,
    version: int,
    seq: int,
    entity: str,
    entity_id: str,
    op: str,
    before: Any,
    after: Any,
    reason: str | None,
) -> None:
    conn.execute(
        "INSERT INTO plan_changes(version, seq, entity, entity_id, op, before_json, after_json, reason) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (version, seq, entity, entity_id, op, _dumps(before), _dumps(after), reason),
    )


# =========================================================================== materialisation


_INSERT_BLOCK_SQL = (
    "INSERT OR IGNORE INTO plan_blocks(id, date, start_time, end_time, kind, title, category, "
    "definition_of_done, depth, protected, course_code, location, note, output_link, status, status_updated_at, "
    "origin, slot_key, template_set_id, customized, created_version, updated_version, created_at, updated_at) "
    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,'planned',NULL,'template',?,?,0,?,?,?,?)"
)


def _template_block_params(
    date: str, slot: Mapping[str, Any], set_id: str, version: int | None, stamp: str
) -> tuple:
    return (
        plan_block_id(date, slot["slot_key"]),
        date,
        slot["start_time"],
        slot["end_time"],
        slot["kind"],
        slot["title"],
        slot.get("category"),
        slot.get("definition_of_done"),
        slot.get("depth"),
        1 if slot.get("protected") else 0,
        slot.get("course_code"),
        slot.get("location"),
        slot.get("note"),
        slot["slot_key"],
        set_id,
        version,
        version,
        stamp,
        stamp,
    )


def _materialize(
    conn: sqlite3.Connection, start: str, end: str, *, version: int | None, stamp: str | None = None
) -> int:
    """Insert the template blocks of every date in [start, end] that do not exist yet (INSERT OR IGNORE).

    Existing rows (edited, moved or cancelled) are never touched or re-created: ids are deterministic and
    UNIQUE(date, slot_key) backs that up. Class blocks only appear inside the configured course range.
    """
    stamp = stamp or timeutil.now_utc_str()
    course_range = settings_service.course_range(conn)
    sets = template.list_sets(conn, active_only=True)
    slots_by_set: dict[str, dict[int, list[dict[str, Any]]]] = {}
    created = 0
    for date in timeutil.daterange(start, end):
        tset = template.active_set_for(conn, date, sets)
        if tset is None:
            continue
        by_weekday = slots_by_set.get(tset["id"])
        if by_weekday is None:
            by_weekday = {}
            for slot in template.set_blocks(conn, tset["id"]):
                by_weekday.setdefault(slot["weekday"], []).append(slot)
            slots_by_set[tset["id"]] = by_weekday
        for slot in by_weekday.get(timeutil.weekday_of(date), []):
            if slot["kind"] == "class" and not _range_allows(course_range, date):
                continue
            cur = conn.execute(
                _INSERT_BLOCK_SQL, _template_block_params(date, slot, tset["id"], version, stamp)
            )
            created += max(cur.rowcount, 0)
    return created


def ensure_materialized(conn: sqlite3.Connection, start: str, end: str) -> int:
    """Extend the materialised horizon through `end` (clamped to [plan_start, plan_start + 400 days]).

    Idempotent and contiguous: only dates after the current horizon are generated, so edited, moved or cancelled
    blocks are never re-created. Returns the number of blocks inserted. Not a plan mutation (no version).
    """
    plan = _plan_setting(conn)
    if plan is None:
        return 0
    lo = plan["start_date"]
    hi = timeutil.add_days(lo, MAX_RANGE_DAYS)
    first, last = timeutil.parse_date(start).isoformat(), min(timeutil.parse_date(end).isoformat(), hi)
    if last < first or last <= plan["horizon_end"]:
        return 0
    with db.tx(conn):
        plan = require_plan(conn)
        first_new = timeutil.add_days(plan["horizon_end"], 1)
        version = planread.current_plan_version(conn)
        created = _materialize(conn, max(first_new, lo), last, version=version)
        settings_service.set(conn, "plan", {**plan, "horizon_end": last}, actor="system")
    return created


def _validate_course_range_dates(valid_from: Any, valid_until: Any) -> tuple[str, str]:
    start, end = timeutil.parse_date(valid_from).isoformat(), timeutil.parse_date(valid_until).isoformat()
    _check_supported_date(start)
    _check_supported_date(end)
    if end < start:
        raise AppError(
            "invalid_range",
            f"课程结束日期 {end} 早于开始日期 {start}。",
            "请把结束日期设为不早于开始日期。",
            status=422,
            details={"valid_from": start, "valid_until": end},
        )
    if (timeutil.parse_date(end) - timeutil.parse_date(start)).days + 1 > MAX_COURSE_RANGE_DAYS:
        raise AppError(
            "invalid_range",
            f"课程日期范围超过 {MAX_COURSE_RANGE_DAYS} 天。",
            "课程生效范围通常是一个学期；请缩短后重试。",
            status=422,
        )
    return start, end


def init_plan(
    conn: sqlite3.Connection,
    start_date: str,
    weeks: int = 6,
    course_range: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """First-use setup. 409 already_initialized if a plan exists: existing data is never overwritten.

    Creates plan version 1 (source 'seed'), the default template set (from seed/default_template.json), the
    'plan' setting and every block in [start_date, horizon_end]. The course range stays UNCONFIRMED unless the
    caller passes explicit dates (then it is stored as confirmed unless `confirmed` is false).
    """
    if isinstance(weeks, bool) or not isinstance(weeks, int) or not 1 <= weeks <= 52:
        raise AppError("invalid_weeks", "计划周数必须是 1 到 52 之间的整数。", "常用的是 6 周。", status=422)
    start = _check_supported_date(timeutil.parse_date(start_date).isoformat())
    horizon_end = _horizon_for(start, weeks)
    _check_supported_date(horizon_end)
    dates: tuple[str, str] | None = None
    confirmed = False
    if course_range:
        given = [course_range.get("valid_from"), course_range.get("valid_until")]
        if any(given) and not all(given):
            raise AppError(
                "invalid_range",
                "课程日期范围需要同时给出开始和结束日期。",
                "两个日期都填写才会被视为已确认；不确定就都留空，课表会保持为待确认模板。",
                status=422,
            )
        if all(given):
            dates = _validate_course_range_dates(given[0], given[1])
            confirmed = bool(course_range.get("confirmed", True))
    with db.tx(conn):
        if settings_service.has(conn, "plan"):
            raise AppError(
                "already_initialized",
                "学习计划已经初始化，不会覆盖现有数据。",
                "如需调整，请在周计划页修改；如需重新开始，请先导出备份，再使用新的数据目录。",
                status=409,
                details={"plan": settings_service.get(conn, "plan")},
            )
        stamp = timeutil.now_utc_str()
        cur = conn.execute(
            "INSERT INTO plan_versions(created_at, source, actor, summary, reason) VALUES (?,?,?,?,?)",
            (stamp, "seed", "user", "初始化计划", "首次使用"),
        )
        version = int(cur.lastrowid or 0)
        set_id = template.ensure_default_template(conn, start, created_version=version)
        seq = 0
        tset = template.get_set(conn, set_id, with_blocks=False) or {}
        seq += 1
        _insert_change_row(
            conn,
            version,
            seq,
            "template_set",
            set_id,
            "create",
            None,
            {
                "id": set_id,
                "effective_from": tset.get("effective_from"),
                "active": True,
                "budget": tset.get("budget"),
            },
            "首次使用",
        )
        if dates is not None:
            rng = {"valid_from": dates[0], "valid_until": dates[1], "confirmed": confirmed}
            before = settings_service.course_range(conn)
            settings_service.set(conn, "course_range", rng, actor="user")
            seq += 1
            _insert_change_row(conn, version, seq, "setting", "course_range", "set", before, rng, "首次使用")
        plan = {"start_date": start, "weeks": weeks, "horizon_end": horizon_end}
        settings_service.set(conn, "plan", plan, actor="user")
        seq += 1
        _insert_change_row(conn, version, seq, "setting", "plan", "set", None, plan, "首次使用")
        created = _materialize(conn, start, horizon_end, version=version, stamp=stamp)
        conn.execute(
            "UPDATE plan_versions SET summary = ? WHERE version = ?",
            (f"初始化计划：{start} 起 {weeks} 周（到 {horizon_end}），生成 {created} 个计划块", version),
        )
        rng_now = settings_service.course_range(conn)
    return {
        "start_date": start,
        "weeks": weeks,
        "horizon_end": horizon_end,
        "plan_version": version,
        "blocks_created": created,
        "template_set_id": set_id,
        "course_range": rng_now,
        "course_range_confirmed": rng_now["confirmed"],
    }


def _undo_target(conn: sqlite3.Connection) -> dict[str, Any] | None:
    placeholders = ",".join("?" for _ in NOT_UNDOABLE_SOURCES)
    row = conn.execute(
        f"SELECT * FROM plan_versions WHERE source NOT IN ({placeholders}) AND undone_by_version IS NULL "
        "ORDER BY version DESC LIMIT 1",
        NOT_UNDOABLE_SOURCES,
    ).fetchone()
    return dict(row) if row else None


def get_status(conn: sqlite3.Connection, now: datetime | None = None) -> dict[str, Any]:
    """Read-only plan status (never writes)."""
    plan = _plan_setting(conn)
    rng = settings_service.course_range(conn)
    target = _undo_target(conn)
    return {
        "initialized": plan is not None,
        "plan_version": planread.current_plan_version(conn),
        "plan_start_date": plan["start_date"] if plan else None,
        "weeks": plan.get("weeks") if plan else None,
        "horizon_end": plan["horizon_end"] if plan else None,
        "course_range": rng,
        "course_range_confirmed": rng["confirmed"],
        "timezone": settings_service.timezone(conn),
        "today": _local_today(conn, now),
        "undo_available": target is not None,
        "undo_version": target["version"] if target else None,
    }


# =========================================================================== operation engine


class _OpError(Exception):
    """A blocking problem inside one operation. Collected into ApplyResult.errors, never a silent skip."""

    def __init__(
        self,
        code: str,
        message: str,
        hint: str | None = None,
        *,
        path: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.path = path
        self.details = details or {}


@dataclass
class _Change:
    seq: int
    op_index: int | None
    entity: str
    entity_id: str
    op: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    date: str | None
    reason: str | None


def _normalize_range(value: Any) -> tuple[str, str] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        lo, hi = value.get("start") or value.get("from"), value.get("end") or value.get("to")
    else:
        lo, hi = value
    return timeutil.parse_date(lo).isoformat(), timeutil.parse_date(hi).isoformat()


class _Engine:
    """Working state of one apply/dry-run. Mutates plan tables only through the primitives below."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        actor: str,
        allow_protected: bool,
        now: datetime | None,
        allowed_range: Any,
        proposal_id: str | None,
        undo_mode: bool = False,
    ) -> None:
        self.conn = conn
        self.actor = actor
        self.strict = actor not in ("user", "system")
        self.allow_protected = bool(allow_protected) and not self.strict
        self.now = now or timeutil.utcnow()
        self.now_str = timeutil.to_utc_str(self.now)
        self.tz = settings_service.timezone(conn)
        self.today = timeutil.utc_to_local(self.now, self.tz).date().isoformat()
        self.window = settings_service.day_window(conn)
        self.plan = _plan_setting(conn) or {}
        self.allowed_range = _normalize_range(allowed_range)
        self.proposal_id = proposal_id
        self.undo_mode = undo_mode
        self.version: int | None = None
        self.errors: list[ApplyIssue] = []
        self.warnings: list[ApplyWarning] = []
        self.needs_ack: list[str] = []
        self.op_results: list[dict[str, Any]] = []
        self.op_reasons: dict[int, str] = {}
        self.changes: list[_Change] = []
        self.skipped: list[SkippedItem] = []
        self.cur: int | None = None
        self.current_reason: str | None = None
        self.day_before: dict[str, int] = {}
        self.week_before: dict[str, dict[str, Any]] = {}
        self.last_op_for_date: dict[str, int | None] = {}
        self.changed_ids: set[str] = set()
        self.warn_dates: set[str] = set()
        self.daily_load: list[DailyLoad] = []
        self.weekly_load: list[WeeklyLoad] = []

    # ------------------------------------------------------------------ reporting

    def error(
        self,
        code: str,
        message: str,
        hint: str | None = None,
        *,
        op_index: int | None | Any = UNSET,
        path: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.errors.append(
            ApplyIssue(
                code=code,
                message=message,
                hint=hint,
                op_index=self.cur if op_index is UNSET else op_index,
                path=path,
                details=details or {},
            )
        )

    def record(
        self,
        entity: str,
        entity_id: str,
        op: str,
        before: dict | None,
        after: dict | None,
        date: str | None = None,
    ) -> None:
        self.changes.append(
            _Change(
                seq=len(self.changes) + 1,
                op_index=self.cur,
                entity=entity,
                entity_id=entity_id,
                op=op,
                before=before,
                after=after,
                date=date,
                reason=self.current_reason,
            )
        )

    def skip(self, block: Mapping[str, Any], code: str, message: str) -> None:
        self.skipped.append(
            SkippedItem(entity="block", entity_id=block["id"], date=block["date"], code=code, message=message)
        )

    # ------------------------------------------------------------------ ids

    def _derived_hex(self, seed: str) -> str:
        if self.proposal_id:
            return hashlib.sha256(f"{self.proposal_id}|{seed}".encode()).hexdigest()[:12]
        return secrets.token_hex(6)

    def new_block_id(self, seed: str) -> str:
        candidate = f"b_{self._derived_hex(seed)}"
        while self.row(candidate) is not None:
            candidate = f"b_{secrets.token_hex(6)}"
        return candidate

    def new_set_id(self, seed: str) -> str:
        candidate = f"ts_{self._derived_hex(seed)}"
        while template.get_set(self.conn, candidate, with_blocks=False) is not None:
            candidate = f"ts_{secrets.token_hex(6)}"
        return candidate

    # ------------------------------------------------------------------ reads

    def row(self, block_id: str) -> dict[str, Any] | None:
        r = self.conn.execute("SELECT * FROM plan_blocks WHERE id = ?", (block_id,)).fetchone()
        return dict(r) if r else None

    def row_at(self, date: str, slot_key: str) -> dict[str, Any] | None:
        r = self.conn.execute(
            "SELECT * FROM plan_blocks WHERE date = ? AND slot_key = ?", (date, slot_key)
        ).fetchone()
        return dict(r) if r else None

    def blocks_on(self, date: str) -> list[dict[str, Any]]:
        return planread.list_blocks(self.conn, date, date)

    def has_history(self, row: Mapping[str, Any]) -> bool:
        return row["status"] in HISTORY_STATUSES or _record_count(self.conn, row["id"]) > 0

    def _work_minutes(self, date: str) -> int:
        return sum(budget.block_minutes(b) for b in self.blocks_on(date) if b["kind"] == "work")

    def _week_load(self, week_start: str) -> dict[str, Any]:
        return budget.load_of(planread.list_blocks(self.conn, week_start, timeutil.add_days(week_start, 6)))

    def touch(self, date: str) -> None:
        """Call BEFORE mutating anything on `date`: snapshots its (and its week's) load once, notes the operation."""
        self.last_op_for_date[date] = self.cur
        if date in self.day_before:
            return
        week = timeutil.week_start(date)
        if week not in self.week_before:
            self.week_before[week] = self._week_load(week)
        self.day_before[date] = self._work_minutes(date)

    # ------------------------------------------------------------------ block primitives

    def insert_block(self, fields: Mapping[str, Any]) -> dict[str, Any]:
        self.touch(fields["date"])
        row = {
            "id": fields["id"],
            "date": fields["date"],
            "start_time": fields["start_time"],
            "end_time": fields["end_time"],
            "kind": fields["kind"],
            "title": fields["title"],
            "category": fields.get("category"),
            "definition_of_done": fields.get("definition_of_done"),
            "depth": fields.get("depth"),
            "protected": 1 if fields.get("protected") else 0,
            "course_code": fields.get("course_code"),
            "location": fields.get("location"),
            "note": fields.get("note"),
            "origin": fields["origin"],
            "slot_key": fields.get("slot_key"),
            "template_set_id": fields.get("template_set_id"),
            "customized": 1 if fields.get("customized") else 0,
        }
        self.conn.execute(
            "INSERT INTO plan_blocks(id, date, start_time, end_time, kind, title, category, definition_of_done, "
            "depth, protected, course_code, location, note, output_link, status, status_updated_at, origin, "
            "slot_key, template_set_id, customized, created_version, updated_version, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,'planned',NULL,?,?,?,?,?,?,?,?)",
            (
                row["id"],
                row["date"],
                row["start_time"],
                row["end_time"],
                row["kind"],
                row["title"],
                row["category"],
                row["definition_of_done"],
                row["depth"],
                row["protected"],
                row["course_code"],
                row["location"],
                row["note"],
                row["origin"],
                row["slot_key"],
                row["template_set_id"],
                row["customized"],
                self.version,
                self.version,
                self.now_str,
                self.now_str,
            ),
        )
        created = self.row(row["id"]) or {}
        self.record("block", row["id"], "create", None, _snapshot(created), created["date"])
        return created

    def update_block_row(
        self, cur: Mapping[str, Any], updates: Mapping[str, Any], op: str = "update"
    ) -> dict | None:
        """Apply the keys of `updates` that differ; returns the new row, or None when nothing changed."""
        diff = {k: v for k, v in updates.items() if _norm(k, cur[k]) != _norm(k, v)}
        if not diff:
            return None
        bad = set(diff) - _MUTABLE_KEYS
        if bad:
            raise ValueError(f"不能修改的字段：{sorted(bad)}")
        self.touch(cur["date"])
        if "date" in diff:
            self.touch(diff["date"])
            if cur["slot_key"] is not None and "slot_key" not in diff:
                # A moved template block no longer occupies its slot on any date. Its deterministic id keeps
                # materialisation from re-creating the original occurrence, and UNIQUE(date, slot_key) stays safe.
                diff["slot_key"] = None
            slot = diff.get("slot_key", cur["slot_key"])
            if (
                slot is not None
                and self.conn.execute(
                    "SELECT 1 FROM plan_blocks WHERE date = ? AND slot_key = ? AND id != ?",
                    (diff["date"], slot, cur["id"]),
                ).fetchone()
            ):
                raise _OpError(
                    "undo_conflict",
                    f"无法恢复「{cur['title']}」到 {diff['date']}：那一天已经有同编号的块。",
                    "请手动调整后再试。",
                )
        assignments = ", ".join(f"{k} = ?" for k in diff)
        params = [_db_value(k, v) for k, v in diff.items()]
        self.conn.execute(
            f"UPDATE plan_blocks SET {assignments}, updated_version = ?, updated_at = ? WHERE id = ?",
            (*params, self.version, self.now_str, cur["id"]),
        )
        after = self.row(cur["id"]) or {}
        self.record("block", cur["id"], op, _snapshot(cur), _snapshot(after), after["date"])
        return after

    def cancel_row(self, cur: Mapping[str, Any], *, customize: bool = True) -> dict | None:
        updates: dict[str, Any] = {"status": "cancelled"}
        if customize and cur["origin"] == "template":
            updates["customized"] = 1
        return self.update_block_row(cur, updates, op="cancel")

    # ------------------------------------------------------------------ validation helpers

    def _check_date(self, date: str, path: str | None) -> None:
        if date < self.today:
            raise _OpError(
                "past_date",
                f"{date} 早于今天（{self.today}），过去的计划不能修改。",
                "历史保持原样；请选择今天或之后的日期。已发生的执行情况请通过状态或投入记录来更正。",
                path=path,
                details={"date": date, "today": self.today},
            )
        start, horizon = self.plan.get("start_date"), self.plan.get("horizon_end")
        if start and date < start:
            raise _OpError(
                "out_of_range",
                f"{date} 早于计划起始日期 {start}。",
                "请选择计划范围内的日期。",
                path=path,
                details={"date": date, "plan_start": start},
            )
        if horizon and date > horizon:
            raise _OpError(
                "out_of_range",
                f"{date} 超出已生成的计划范围（到 {horizon}）。",
                "请先延长计划范围（周计划页的「延长计划」，或 POST /api/v1/plan/extend），再修改这一天。",
                path=path,
                details={"date": date, "horizon_end": horizon},
            )
        if date > timeutil.add_days(self.today, MAX_RANGE_DAYS):
            raise _OpError(
                "out_of_range",
                f"{date} 距今超过 {MAX_RANGE_DAYS} 天。",
                "请选择更近的日期。",
                path=path,
                details={"date": date},
            )
        if self.allowed_range and not (self.allowed_range[0] <= date <= self.allowed_range[1]):
            raise _OpError(
                "out_of_range",
                f"{date} 不在本次允许修改的范围 {self.allowed_range[0]} 至 {self.allowed_range[1]} 内。",
                "请只修改允许范围内的日期，或重新导出上下文并放宽范围。",
                path=path,
                details={"date": date, "allowed_range": list(self.allowed_range)},
            )

    def _check_times(self, date: str, start: str, end: str, path: str | None) -> None:
        if timeutil.minutes_of_day(end) <= timeutil.minutes_of_day(start):
            raise _OpError(
                "invalid_time",
                f"结束时间 {end} 必须晚于开始时间 {start}（同一天内，不能跨午夜）。",
                "请调整时间；需要跨午夜的安排请拆成两天的两个块。",
                path=path,
                details={"date": date, "start_time": start, "end_time": end},
            )
        # Wall-clock plan times must exist exactly once on that date (DST): never guess.
        timeutil.local_to_utc(date, start, self.tz)
        timeutil.local_to_utc(date, end, self.tz)

    def _load_editable(self, block_id: str, path: str) -> dict[str, Any]:
        row = self.row(block_id)
        if row is None:
            raise _OpError(
                "block_not_found",
                f"找不到计划块 {block_id}。",
                "请使用导出上下文或计划接口里的真实 ID，不要自己编造。",
                path=f"{path}.block_id",
                details={"block_id": block_id},
            )
        if row["status"] == "cancelled":
            raise _OpError(
                "block_not_found",
                f"计划块「{row['title']}」（{row['date']}）已经取消，不能再修改。",
                "如需恢复，请新增一个块，或撤销取消它的那次修改。",
                path=f"{path}.block_id",
                details={"block_id": block_id, "status": "cancelled"},
            )
        if row["protected"] and not self.allow_protected:
            who = "AI 提案" if self.strict else "这里"
            raise _OpError(
                "protected_block",
                f"「{row['title']}」是受保护的固定课程，{who}不能修改或取消。",
                "固定课程只能由你在应用界面中明确确认后修改。"
                if self.strict
                else "如确实要改，请在界面里勾选确认修改固定课程。",
                path=f"{path}.block_id",
                details={"block_id": block_id, "course_code": row["course_code"]},
            )
        if self.strict and row["kind"] in ("break", "flex"):
            what = "休息时段" if row["kind"] == "break" else "机动容量"
            raise _OpError(
                "protected_block",
                f"「{row['title']}」是{what}，AI 提案不能直接修改或取消它。",
                "休息约束和机动容量由你自己在应用界面中调整；提案只能安排工作块（在机动时段安排任务时，机动容量会自动让出）。",
                path=f"{path}.block_id",
                details={"block_id": block_id, "kind": row["kind"]},
            )
        if self.strict and self.has_history(row):
            raise _OpError(
                "block_has_history",
                f"「{row['title']}」已经有执行情况（{row['status']} 或已有投入记录），提案不能修改它。",
                "已完成、部分完成、已跳过或已有投入记录的块受到保护，请改为新增块。",
                path=f"{path}.block_id",
                details={"block_id": block_id, "status": row["status"]},
            )
        self._check_date(row["date"], f"{path}.block_id")
        return row

    # ------------------------------------------------------------------ operations

    def run_op(self, index: int, op: Any) -> None:
        self.cur = index
        self.current_reason = op.reason
        self.op_reasons[index] = op.reason
        sp = f"lo_op_{next(_savepoint_ids)}"
        n_changes = len(self.changes)
        self.conn.execute(f"SAVEPOINT {sp}")
        summary, ok = "", True
        try:
            summary = getattr(self, f"_op_{op.op}")(op)
        except _OpError as exc:
            ok = False
            self.error(exc.code, exc.message, exc.hint, path=exc.path, details=exc.details)
        except AppError as exc:
            ok = False
            self.error(exc.code, exc.message, exc.hint, details=exc.details)
        if ok:
            self.conn.execute(f"RELEASE {sp}")
        else:
            self.conn.execute(f"ROLLBACK TO {sp}")
            self.conn.execute(f"RELEASE {sp}")
            del self.changes[n_changes:]
        self.op_results.append({"index": index, "op": op.op, "ok": ok, "summary": summary or "未执行"})

    def _op_add_block(self, op: AddBlockOp) -> str:
        path = f"operations[{self.cur}]"
        self._check_date(op.date, f"{path}.date")
        self._check_times(op.date, op.start_time, op.end_time, path)
        block_id = self.new_block_id(f"add:{self.cur}")
        self.insert_block(
            {
                "id": block_id,
                "date": op.date,
                "start_time": op.start_time,
                "end_time": op.end_time,
                "kind": "work",
                "title": op.title,
                "category": op.category,
                "definition_of_done": op.definition_of_done or None,
                "depth": op.depth,
                "origin": "custom",
            }
        )
        self.changed_ids.add(block_id)
        self.warn_dates.add(op.date)
        return f"新增 {op.date} {op.start_time}–{op.end_time}「{op.title}」"

    def _op_update_block(self, op: UpdateBlockOp) -> str:
        path = f"operations[{self.cur}]"
        row = self._load_editable(op.block_id, path)
        given = op.changes.model_dump(exclude_unset=True)
        label = f"{row['date']} {row['start_time']}–{row['end_time']}「{row['title']}」"
        updates: dict[str, Any] = {}
        for key in ("title", "category", "depth", "date", "start_time", "end_time"):
            if key in given:
                updates[key] = given[key]
        if "definition_of_done" in given:
            updates["definition_of_done"] = given["definition_of_done"] or None
        if row["kind"] != "work" and ("category" in given or "depth" in given):
            raise _OpError(
                "validation_error",
                f"「{row['title']}」不是工作块（{row['kind']}），不能设置类别或深度。",
                "休息、机动和课程块只能修改标题、完成条件或时间。",
                path=f"{path}.changes",
            )
        moves = [k for k in ("date", "start_time", "end_time") if k in given and given[k] != row[k]]
        if row["kind"] == "flex" and moves:
            raise _OpError(
                "validation_error",
                "机动容量不能直接改日期或时间。",
                "在想使用的时段直接安排具体任务，机动容量会自动让出；不需要的机动容量可以取消。",
                path=f"{path}.changes",
            )
        new_date = updates.get("date", row["date"])
        if "date" in given and given["date"] != row["date"]:
            self._check_date(new_date, f"{path}.changes.date")
        if moves:
            self._check_times(
                new_date,
                updates.get("start_time", row["start_time"]),
                updates.get("end_time", row["end_time"]),
                f"{path}.changes",
            )
        content = {k: v for k, v in updates.items() if _norm(k, row[k]) != _norm(k, v)}
        if not content:
            return f"无变化：{label}"
        if row["origin"] == "template":
            content["customized"] = 1
        after = self.update_block_row(row, content)
        if after is None:
            return f"无变化：{label}"
        if moves:
            self.changed_ids.add(row["id"])
            self.warn_dates.add(new_date)
        names = {
            "title": "标题",
            "category": "类别",
            "definition_of_done": "完成条件",
            "depth": "深度",
            "date": "日期",
            "start_time": "开始时间",
            "end_time": "结束时间",
        }
        changed = "、".join(names[k] for k in names if k in content)
        return f"修改 {label}：{changed}"

    def _op_cancel_block(self, op: CancelBlockOp) -> str:
        path = f"operations[{self.cur}]"
        row = self._load_editable(op.block_id, path)
        label = f"{row['date']} {row['start_time']}–{row['end_time']}「{row['title']}」"
        if row["status"] in HISTORY_STATUSES:
            raise _OpError(
                "block_has_history",
                f"「{row['title']}」已经标记为「{row['status']}」，不能取消。",
                "取消只用于还没有发生的安排；已发生的请保留原状态。",
                path=f"{path}.block_id",
                details={"block_id": row["id"], "status": row["status"]},
            )
        self.cancel_row(row)
        return f"取消 {label}"

    # ------------------------------------------------------------------ template operation

    def _slot_protected_check(self, slot: Mapping[str, Any], path: str) -> None:
        if slot.get("protected") and not self.allow_protected:
            who = "AI 提案" if self.strict else "这里"
            raise _OpError(
                "protected_block",
                f"模板时段 {slot['slot_key']}（{slot['title']}）是受保护的固定课程，{who}不能修改或移除。",
                "固定课程只能由你在应用界面中明确确认后修改。",
                path=path,
                details={"slot_key": slot["slot_key"]},
            )
        if self.strict and slot["kind"] in ("break", "flex"):
            raise _OpError(
                "protected_block",
                f"模板时段 {slot['slot_key']}（{slot['title']}）是休息或机动时段，AI 提案不能修改或移除。",
                "休息约束由你自己在应用界面中调整；提案只能修改工作时段。",
                path=path,
                details={"slot_key": slot["slot_key"], "kind": slot["kind"]},
            )

    def _op_update_template(self, op: UpdateTemplateOp) -> str:
        path = f"operations[{self.cur}]"
        eff = op.effective_from
        if eff <= self.today:
            raise _OpError(
                "template_effective_date",
                f"模板修改必须从今天之后的日期生效（今天是 {self.today}，你选择了 {eff}）。",
                "请选择明天或更晚的日期；今天和过去的计划不会被模板修改改写。",
                path=f"{path}.effective_from",
                details={"effective_from": eff, "today": self.today},
            )
        if eff < self.plan["start_date"]:
            raise _OpError(
                "template_effective_date",
                f"计划从 {self.plan['start_date']} 才开始，生效日期 {eff} 早于计划起始日，这次修改不会影响任何计划块。",
                f"请选择 {self.plan['start_date']} 或更晚的日期。",
                path=f"{path}.effective_from",
                details={"effective_from": eff, "plan_start": self.plan["start_date"]},
            )
        if eff > timeutil.add_days(self.today, MAX_RANGE_DAYS):
            raise _OpError(
                "out_of_range",
                f"生效日期 {eff} 距今超过 {MAX_RANGE_DAYS} 天。",
                "请选择更近的日期。",
                path=f"{path}.effective_from",
            )
        if self.allowed_range and not (self.allowed_range[0] <= eff <= self.allowed_range[1]):
            raise _OpError(
                "out_of_range",
                f"生效日期 {eff} 不在本次允许修改的范围 {self.allowed_range[0]} 至 {self.allowed_range[1]} 内。",
                "请让生效日期落在允许范围内；注意模板修改会持续影响之后的每一周。",
                path=f"{path}.effective_from",
                details={"allowed_range": list(self.allowed_range)},
            )
        active_sets = template.list_sets(self.conn, active_only=True)
        source = template.active_set_for(self.conn, eff, active_sets) or (
            active_sets[0] if active_sets else None
        )
        if source is None:
            raise _OpError("plan_not_initialized", "没有可用的模板。", "请先初始化计划。", path=path)
        old_slots = template.set_blocks(self.conn, source["id"])
        slots = [dict(s) for s in old_slots]
        by_key = {s["slot_key"]: s for s in slots}
        budget_map = dict(source["budget"])
        counts = Counter()

        for index, change in enumerate(op.changes):
            cpath = f"{path}.changes[{index}]"
            if isinstance(change, TemplateSetChange):
                slot = by_key.get(change.slot_key)
                if slot is None:
                    raise self._slot_missing(change.slot_key, f"{cpath}.slot_key")
                self._slot_protected_check(slot, f"{cpath}.slot_key")
                fields = change.set.model_dump(exclude_unset=True)
                if slot["kind"] != "work" and ("category" in fields or "depth" in fields):
                    raise _OpError(
                        "validation_error",
                        f"时段 {slot['slot_key']} 不是工作时段（{slot['kind']}），不能设置类别或深度。",
                        "休息、机动和课程时段只能修改标题、完成条件或时间。",
                        path=f"{cpath}.set",
                    )
                for key, value in fields.items():
                    slot[key] = (value or None) if key == "definition_of_done" else value
                counts["set"] += 1
            elif isinstance(change, TemplateAddChange):
                fields = change.add
                if fields.slot_key in by_key:
                    raise _OpError(
                        "slot_exists",
                        f"时段编号 {fields.slot_key} 已经存在。",
                        "请换一个新的 slot_key，或改用 set 修改已有时段。",
                        path=f"{cpath}.add.slot_key",
                    )
                slot = {
                    "slot_key": fields.slot_key,
                    "weekday": fields.weekday,
                    "start_time": fields.start_time,
                    "end_time": fields.end_time,
                    "kind": "work",
                    "title": fields.title,
                    "category": fields.category,
                    "definition_of_done": fields.definition_of_done or None,
                    "depth": fields.depth,
                    "protected": False,
                    "course_code": None,
                    "location": None,
                    "note": None,
                    "sort": timeutil.minutes_of_day(fields.start_time),
                }
                slots.append(slot)
                by_key[slot["slot_key"]] = slot
                counts["add"] += 1
            elif isinstance(change, TemplateRemoveChange):
                slot = by_key.get(change.remove)
                if slot is None:
                    raise self._slot_missing(change.remove, f"{cpath}.remove")
                self._slot_protected_check(slot, f"{cpath}.remove")
                slots.remove(slot)
                del by_key[change.remove]
                counts["remove"] += 1
        if op.budget:
            budget_map.update({k: int(v) for k, v in op.budget.items()})

        for slot in slots:
            if timeutil.minutes_of_day(slot["end_time"]) <= timeutil.minutes_of_day(slot["start_time"]):
                raise _OpError(
                    "invalid_time",
                    f"时段 {slot['slot_key']} 的结束时间 {slot['end_time']} 必须晚于开始时间 {slot['start_time']}。",
                    "请调整时间。",
                    path=f"{path}.changes",
                    details={"slot_key": slot["slot_key"]},
                )
        trimmed = template.normalize_flex(slots)
        flex_adjusted = trimmed != slots
        slots = trimmed
        overlaps = template.find_slot_overlaps(slots)
        if overlaps:
            first_a, first_b = overlaps[0]
            raise _OpError(
                "time_conflict",
                f"修改后的模板里，{DAY_LABELS[first_a['weekday']]}的 {first_a['slot_key']}"
                f"（{first_a['start_time']}–{first_a['end_time']}）与 {first_b['slot_key']}"
                f"（{first_b['start_time']}–{first_b['end_time']}）时间重叠。",
                "请调整其中一个的时间；相邻（一个结束、另一个开始）不算冲突。",
                path=f"{path}.changes",
                details={
                    "conflicts": [
                        {"weekday": a["weekday"], "slots": [_slot_brief(a), _slot_brief(b)]}
                        for a, b in overlaps[:MAX_CONFLICT_ERRORS]
                    ]
                },
            )

        self._check_template_dst(eff, old_slots, slots, f"{path}.changes")

        if _slot_signature(slots) == _slot_signature(old_slots) and budget_map == source["budget"]:
            return f"无变化：从 {eff} 起的模板与当前生效的模板完全一致"

        new_id = self.new_set_id(f"template:{self.cur}")
        template.create_set(
            self.conn,
            effective_from=eff,
            budget_map=budget_map,
            slots=slots,
            label=source["label"],
            created_version=self.version,
            now_str=self.now_str,
            set_id=new_id,
            tzname=source["timezone"],
        )
        self.record(
            "template_set",
            new_id,
            "create",
            None,
            {
                "id": new_id,
                "effective_from": eff,
                "active": True,
                "budget": budget_map,
                "based_on": source["id"],
                "slot_changes": {"set": counts["set"], "add": counts["add"], "remove": counts["remove"]},
                "flex_adjusted": flex_adjusted,
            },
        )
        superseded = self.conn.execute(
            "SELECT id, effective_from FROM template_sets WHERE active = 1 AND effective_from = ? AND id != ?",
            (eff, new_id),
        ).fetchall()
        for other in superseded:
            self.conn.execute("UPDATE template_sets SET active = 0 WHERE id = ?", (other["id"],))
            self.record(
                "template_set",
                other["id"],
                "deactivate",
                {"id": other["id"], "effective_from": other["effective_from"], "active": True},
                {"id": other["id"], "effective_from": other["effective_from"], "active": False},
            )

        self._template_warnings(eff, old_slots, slots)
        synced_before = len(self.changes)
        skipped_before = len(self.skipped)
        self._resync_future_blocks(eff, new_id, old_slots, slots)
        synced = len(self.changes) - synced_before
        skipped = len(self.skipped) - skipped_before
        parts = []
        if counts["set"]:
            parts.append(f"调整 {counts['set']} 个时段")
        if counts["add"]:
            parts.append(f"新增 {counts['add']} 个时段")
        if counts["remove"]:
            parts.append(f"移除 {counts['remove']} 个时段")
        if op.budget:
            parts.append("调整预算")
        detail = "、".join(parts) or "无时段变化"
        return f"从 {eff} 起修改每周模板：{detail}；同步 {synced} 处已生成的计划块变动，跳过 {skipped} 个不可自动修改的块"

    def _check_template_dst(
        self, eff: str, old_slots: list[dict[str, Any]], new_slots: list[dict[str, Any]], path: str
    ) -> None:
        """A slot added or moved by this edit repeats weekly, so its times must exist exactly once on every DST day
        it will be generated for (the same rule add_block/update_block apply to one date)."""
        old_times = {s["slot_key"]: (s["weekday"], s["start_time"], s["end_time"]) for s in old_slots}
        changed = [
            s
            for s in new_slots
            if old_times.get(s["slot_key"]) != (s["weekday"], s["start_time"], s["end_time"])
        ]
        if not changed:
            return
        last = timeutil.add_days(self.plan["start_date"], MAX_RANGE_DAYS)
        next_eff = template.next_effective_after(self.conn, eff)
        if next_eff:
            last = min(last, timeutil.add_days(next_eff, -1))
        for date in timeutil.dst_change_dates(eff, last, self.tz):
            weekday = timeutil.weekday_of(date)
            for slot in (s for s in changed if s["weekday"] == weekday):
                for hhmm in (slot["start_time"], slot["end_time"]):
                    try:
                        timeutil.local_to_utc(date, hhmm, self.tz)
                    except AppError as exc:
                        if exc.code not in ("nonexistent_local_time", "ambiguous_local_time"):
                            raise
                        skipped_hour = "被跳过" if exc.code == "nonexistent_local_time" else "出现两次"
                        raise _OpError(
                            exc.code,
                            f"模板时段 {slot['slot_key']}（{DAY_LABELS[weekday]} {slot['start_time']}–{slot['end_time']}）"
                            f"每周重复，会落在夏令时切换日：{exc.message}",
                            f"请把这个时段改到切换日里{skipped_hour}的那一小时之外；"
                            "模板时段无法逐日选择，应用不会替你猜测。",
                            path=path,
                            details={
                                "slot_key": slot["slot_key"],
                                "date": date,
                                "time": hhmm,
                                "timezone": self.tz,
                            },
                        ) from None

    def _template_warnings(
        self, eff: str, old_slots: list[dict[str, Any]], new_slots: list[dict[str, Any]]
    ) -> None:
        """Template edits warn once per finding (date=None), not once per affected week."""
        win_start = timeutil.minutes_of_day(self.window["start"])
        win_end = timeutil.minutes_of_day(self.window["end"])
        old_by_key = {s["slot_key"]: s for s in old_slots}
        outside = []
        for slot in new_slots:
            if slot["kind"] != "work":
                continue
            old = old_by_key.get(slot["slot_key"])
            if old and (old["start_time"], old["end_time"]) == (slot["start_time"], slot["end_time"]):
                continue
            if (
                timeutil.minutes_of_day(slot["start_time"]) < win_start
                or timeutil.minutes_of_day(slot["end_time"]) > win_end
            ):
                outside.append(slot)
        if outside:
            names = "、".join(
                f"{DAY_LABELS[s['weekday']]}「{s['title']}」{s['start_time']}–{s['end_time']}"
                for s in outside
            )
            self.warnings.append(
                ApplyWarning(
                    code="outside_window",
                    message=f"从 {eff} 起，模板里有时段超出每天的可用窗口 {self.window['start']}–{self.window['end']}：{names}。",
                    hint="确认后仍可保存，应用不会自动把它们移到深夜；也可以改到窗口内。",
                    date=None,
                    ack_required=True,
                )
            )
        for weekday, default_type in WEEKDAY_DEFAULT_DAY_TYPE.items():
            if default_type == "focus":
                continue

            added = _slot_work_minutes(new_slots, weekday) - _slot_work_minutes(old_slots, weekday)
            if added > CLASS_DAY_LOAD_LIMIT_MINUTES:
                self.warnings.append(
                    ApplyWarning(
                        code="class_day_load",
                        message=(
                            f"从 {eff} 起，每个{DAY_LABELS[weekday]}（{DAY_TYPE_LABELS[default_type]}）"
                            f"会新增 {added} 分钟的非课程任务（超过 {CLASS_DAY_LOAD_LIMIT_MINUTES} 分钟）。"
                        ),
                        hint="周三、周四默认用于上课和恢复；确认后仍可保存，也可以改到主攻日。",
                        date=None,
                        ack_required=True,
                    )
                )

    def _slot_missing(self, slot_key: str, path: str) -> _OpError:
        return _OpError(
            "slot_not_found",
            f"模板里没有时段 {slot_key}。",
            "请使用导出上下文里「当前周模板」列出的 slot_key。",
            path=path,
            details={"slot_key": slot_key},
        )

    def _resync_future_blocks(
        self, eff: str, new_set_id: str, old_slots: list[dict[str, Any]], new_slots: list[dict[str, Any]]
    ) -> None:
        start = max(eff, self.plan["start_date"])
        next_eff = template.next_effective_after(self.conn, eff)
        end = (
            min(self.plan["horizon_end"], timeutil.add_days(next_eff, -1))
            if next_eff
            else self.plan["horizon_end"]
        )
        if end < start:
            return
        rng = settings_service.course_range(self.conn)
        new_by_day: dict[int, list[dict[str, Any]]] = {}
        old_by_day: dict[int, list[dict[str, Any]]] = {}
        for slot in new_slots:
            new_by_day.setdefault(slot["weekday"], []).append(slot)
        for slot in old_slots:
            old_by_day.setdefault(slot["weekday"], []).append(slot)
        for date in timeutil.daterange(start, end):
            weekday = timeutil.weekday_of(date)
            keys = {s["slot_key"] for s in new_by_day.get(weekday, [])}
            old_by_key = {s["slot_key"]: s for s in old_by_day.get(weekday, [])}
            for slot in new_by_day.get(weekday, []):
                if slot["kind"] == "class" and not _range_allows(rng, date):
                    continue
                self._sync_slot(date, slot, new_set_id, old_by_key.get(slot["slot_key"]))
            for old in old_by_day.get(weekday, []):
                if old["slot_key"] not in keys:
                    self._retire_slot(date, old)

    @staticmethod
    def _slot_values(slot: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "kind": slot["kind"],
            "start_time": slot["start_time"],
            "end_time": slot["end_time"],
            "title": slot["title"],
            "category": slot.get("category"),
            "definition_of_done": slot.get("definition_of_done"),
            "depth": slot.get("depth"),
            "protected": bool(slot.get("protected")),
            "course_code": slot.get("course_code"),
            "location": slot.get("location"),
        }

    def _sync_reason(self, row: Mapping[str, Any]) -> tuple[str, str] | None:
        if row["customized"]:
            return "customized", "这个块被单独修改过，模板修改不会覆盖它。"
        if row["status"] != "planned":
            return "not_planned", f"这个块的状态是「{row['status']}」，模板修改不会改动它。"
        if _record_count(self.conn, row["id"]) > 0:
            return "has_records", "这个块已有投入记录，模板修改不会改动它。"
        return None

    def _sync_slot(
        self, date: str, slot: Mapping[str, Any], set_id: str, old_slot: Mapping[str, Any] | None
    ) -> None:
        """Bring one date's block in line with a template slot, but only where THIS edit changes that slot.

        A block that differs from an untouched slot (e.g. a flex block the user trimmed earlier) is not part of this
        edit: it is neither modified nor reported.
        """
        values = self._slot_values(slot)
        slot_changed = old_slot is None or self._slot_values(old_slot) != values
        row = self.row_at(date, slot["slot_key"])
        if row is None:
            block_id = plan_block_id(date, slot["slot_key"])
            if self.row(block_id) is not None:
                return  # that slot's block was moved to another date; never re-create it
            created = self.insert_block(
                {
                    **values,
                    "id": block_id,
                    "date": date,
                    "origin": "template",
                    "slot_key": slot["slot_key"],
                    "template_set_id": set_id,
                    "note": slot.get("note"),
                }
            )
            if created["kind"] == "work":
                self.changed_ids.add(block_id)
            return
        if row["origin"] != "template":
            return
        if row["status"] == "cancelled":
            if row["customized"] or old_slot is not None:
                return  # cancelled by the user, or a slot this edit does not bring back
            self.update_block_row(
                row, {**values, "status": "planned", "template_set_id": set_id}, op="restore"
            )
            self.changed_ids.add(row["id"])
            return
        if not slot_changed or all(_norm(k, row[k]) == _norm(k, v) for k, v in values.items()):
            return
        blocked = self._sync_reason(row)
        if blocked:
            self.skip(row, *blocked)
            return
        self.update_block_row(row, {**values, "template_set_id": set_id})
        if row["start_time"] != slot["start_time"] or row["end_time"] != slot["end_time"]:
            self.changed_ids.add(row["id"])

    def _retire_slot(self, date: str, old: Mapping[str, Any]) -> None:
        row = self.row_at(date, old["slot_key"])
        if row is None or row["origin"] != "template" or row["status"] == "cancelled":
            return
        blocked = self._sync_reason(row)
        if blocked:
            self.skip(row, *blocked)
            return
        self.cancel_row(row, customize=False)

    # ------------------------------------------------------------------ course range

    def run_course_range(self, valid_from: str, valid_until: str, confirmed: bool) -> str:
        new_range = {"valid_from": valid_from, "valid_until": valid_until, "confirmed": bool(confirmed)}
        old_range = settings_service.course_range(self.conn)
        self.cur = 0
        self.current_reason = "设置课程日期范围"
        if old_range != new_range:
            settings_service.set(self.conn, "course_range", new_range, actor=self.actor)
            self.record("setting", "course_range", "set", old_range, new_range)
        start = max(self.today, self.plan["start_date"])
        end = self.plan["horizon_end"]
        cancelled = restored = created = 0
        if start <= end:
            sets = template.list_sets(self.conn, active_only=True)
            class_slots: dict[str, dict[int, list[dict[str, Any]]]] = {}
            for date in timeutil.daterange(start, end):
                tset = template.active_set_for(self.conn, date, sets)
                if tset is None:
                    continue
                if tset["id"] not in class_slots:
                    by_day: dict[int, list[dict[str, Any]]] = {}
                    for slot in template.set_blocks(self.conn, tset["id"]):
                        if slot["kind"] == "class":
                            by_day.setdefault(slot["weekday"], []).append(slot)
                    class_slots[tset["id"]] = by_day
                allowed = _range_allows(new_range, date)
                for slot in class_slots[tset["id"]].get(timeutil.weekday_of(date), []):
                    row = self.row_at(date, slot["slot_key"])
                    if allowed:
                        if row is None:
                            block_id = plan_block_id(date, slot["slot_key"])
                            if self.row(block_id) is None:
                                self.insert_block(
                                    {
                                        **self._slot_values(slot),
                                        "id": block_id,
                                        "date": date,
                                        "origin": "template",
                                        "slot_key": slot["slot_key"],
                                        "template_set_id": tset["id"],
                                        "note": slot.get("note"),
                                    }
                                )
                                created += 1
                        elif (
                            row["status"] == "cancelled"
                            and not row["customized"]
                            and row["origin"] == "template"
                        ):
                            self.update_block_row(row, {"status": "planned"}, op="restore")
                            restored += 1
                    elif row is not None and row["origin"] == "template" and row["status"] != "cancelled":
                        if self.has_history(row):
                            self.skip(
                                row,
                                "has_history",
                                f"「{row['title']}」已有完成状态或投入记录，虽然在新的课程日期范围之外，仍保留原样。",
                            )
                        else:
                            self.cancel_row(row, customize=False)
                            cancelled += 1
        return (
            f"课程日期范围设为 {valid_from} 至 {valid_until}（{'已确认' if confirmed else '待确认'}）："
            f"恢复 {restored} 个、新增 {created} 个、取消 {cancelled} 个课程块，保留 {len(self.skipped)} 个有记录的课程块"
        )

    # ------------------------------------------------------------------ undo

    def run_undo(self, target: Mapping[str, Any], changes: list[_Change]) -> str:
        self.cur = 0
        self.current_reason = f"撤销版本 {target['version']}"
        for change in reversed(changes):
            sp = f"lo_op_{next(_savepoint_ids)}"
            self.conn.execute(f"SAVEPOINT {sp}")
            n_changes = len(self.changes)
            try:
                if change.entity == "block":
                    self._undo_block(change)
                elif change.entity == "template_set":
                    self._undo_template_set(change)
                else:
                    self._undo_setting(change)
                self.conn.execute(f"RELEASE {sp}")
            except _OpError as exc:
                self.conn.execute(f"ROLLBACK TO {sp}")
                self.conn.execute(f"RELEASE {sp}")
                del self.changes[n_changes:]
                self.error("undo_conflict", exc.message, exc.hint, details=exc.details)
        return f"撤销版本 {target['version']}：{target['summary']}"

    def _undo_conflict(self, message: str, **details: Any) -> _OpError:
        return _OpError(
            "undo_conflict",
            message,
            "这次修改之后相关内容又被改动过，无法安全地自动撤销。请手动调整，或先撤销更晚的修改。",
            details=details,
        )

    def _undo_check_dates(self, *dates: str | None) -> None:
        for date in dates:
            if date is not None and date < self.today:
                raise self._undo_conflict(
                    f"这次修改涉及已经过去的日期 {date}，历史计划不会被改写，无法撤销。", date=date
                )

    def _undo_block(self, change: _Change) -> None:
        cur = self.row(change.entity_id)
        if cur is None:
            raise self._undo_conflict(f"找不到计划块 {change.entity_id}。", block_id=change.entity_id)
        before, after = change.before, change.after
        if change.op == "create":
            if cur["status"] == "cancelled":
                return
            if self.has_history(cur):
                raise self._undo_conflict(
                    f"「{cur['title']}」已经有完成状态或投入记录，不能通过撤销取消它。", block_id=cur["id"]
                )
            self._undo_check_dates(cur["date"])
            self.cancel_row(cur, customize=False)
            return
        assert before is not None and after is not None
        keys = [k for k in SNAPSHOT_KEYS if k != "id" and _norm(k, before.get(k)) != _norm(k, after.get(k))]
        for key in keys:
            if _norm(key, cur[key]) != _norm(key, after.get(key)):
                raise self._undo_conflict(
                    f"「{cur['title']}」的「{key}」在这次修改之后又被改过，无法安全撤销。",
                    block_id=cur["id"],
                    field=key,
                )
        self._undo_check_dates(cur["date"], before.get("date"))
        updates = {k: before[k] for k in keys}
        op = "update"
        if "status" in updates:
            op = "cancel" if updates["status"] == "cancelled" else "restore"
        self.update_block_row(cur, updates, op=op)

    def _undo_template_set(self, change: _Change) -> None:
        cur = template.get_set(self.conn, change.entity_id, with_blocks=False)
        after = change.after or {}
        if cur is None or cur["active"] != bool(after.get("active")):
            raise self._undo_conflict(
                "模板版本的启用状态在这次修改之后又变了，无法撤销。", set_id=change.entity_id
            )
        target_active = bool((change.before or {}).get("active", False))
        self.conn.execute(
            "UPDATE template_sets SET active = ? WHERE id = ?", (1 if target_active else 0, cur["id"])
        )
        snap = {"id": cur["id"], "effective_from": cur["effective_from"]}
        self.record(
            "template_set",
            cur["id"],
            "activate" if target_active else "deactivate",
            {**snap, "active": cur["active"]},
            {**snap, "active": target_active},
        )

    def _undo_setting(self, change: _Change) -> None:
        key = change.entity_id
        if key != "course_range":
            raise self._undo_conflict(f"不支持撤销设置 {key}。", setting=key)
        cur = settings_service.course_range(self.conn)
        if cur != change.after:
            raise self._undo_conflict("课程日期范围在这次修改之后又被改过，无法撤销。", setting=key)
        restored = change.before
        settings_service.set(self.conn, key, restored, actor="user")
        self.record("setting", key, "set", cur, restored)

    # ------------------------------------------------------------------ final-state checks

    def normalize_flex(self, date: str) -> None:
        """Flex capacity yields to concrete blocks: trim, split or soft-cancel it (recorded, so undo restores it)."""
        blocks = self.blocks_on(date)
        others = [
            (timeutil.minutes_of_day(b["start_time"]), timeutil.minutes_of_day(b["end_time"]))
            for b in blocks
            if b["kind"] != "flex"
        ]
        self.cur = self.last_op_for_date.get(date)
        self.current_reason = self.op_reasons.get(self.cur, self.current_reason)
        for flex in [b for b in blocks if b["kind"] == "flex"]:
            start, end = (
                timeutil.minutes_of_day(flex["start_time"]),
                timeutil.minutes_of_day(flex["end_time"]),
            )
            pieces = template.subtract_intervals(start, end, others)
            others.extend(pieces)
            if pieces == [(start, end)]:
                continue
            row = self.row(flex["id"]) or flex
            if self.strict and self.has_history(row):
                self.error(
                    "block_has_history",
                    f"{date} 的机动容量已有执行情况，提案不能占用它。",
                    "请把任务安排在没有执行情况的时段。",
                    details={"date": date, "block_id": flex["id"]},
                )
                continue
            if not pieces:
                self.cancel_row(row)
                continue
            head = pieces[0]
            updates: dict[str, Any] = {
                "start_time": template.hhmm(head[0]),
                "end_time": template.hhmm(head[1]),
            }
            if row["origin"] == "template":
                updates["customized"] = 1
            self.update_block_row(row, updates)
            for n, (p_start, p_end) in enumerate(pieces[1:], start=1):
                self.insert_block(
                    {
                        "id": self.new_block_id(f"flex:{row['id']}:{n}"),
                        "date": date,
                        "start_time": template.hhmm(p_start),
                        "end_time": template.hhmm(p_end),
                        "kind": "flex",
                        "title": row["title"],
                        "definition_of_done": row["definition_of_done"],
                        "origin": "custom",
                    }
                )

    def check_conflicts(self, date: str, touched: set[str]) -> None:
        """Overlaps involving a block this run changed (a pre-existing, untouched pair is not this run's problem)."""
        blocks = sorted(
            (b for b in self.blocks_on(date) if b["kind"] in ("work", "class", "break")),
            key=lambda b: (b["start_time"], b["end_time"], b["id"]),
        )
        cap = MAX_CONFLICT_ERRORS - sum(
            1 for e in self.errors if e.code in ("time_conflict", "undo_conflict")
        )
        for i, first in enumerate(blocks):
            for second in blocks[i + 1 :]:
                if second["start_time"] >= first["end_time"]:
                    break
                if first["id"] not in touched and second["id"] not in touched:
                    continue
                if cap <= 0:
                    return
                cap -= 1
                message = (
                    f"{date} 的「{first['title']}」{first['start_time']}–{first['end_time']} 与"
                    f"「{second['title']}」{second['start_time']}–{second['end_time']} 时间冲突。"
                )
                self.error(
                    "undo_conflict" if self.undo_mode else "time_conflict",
                    message,
                    "请调整其中一个的时间，或先取消其中一个；相邻（一个结束、另一个开始）不算冲突，机动容量会自动让出。",
                    op_index=self.last_op_for_date.get(date),
                    details={"date": date, "blocks": [_block_brief(first), _block_brief(second)]},
                )

    def collect_warnings(self, dates: Iterable[str]) -> None:
        win_start = timeutil.minutes_of_day(self.window["start"])
        win_end = timeutil.minutes_of_day(self.window["end"])
        for date in dates:
            blocks = self.blocks_on(date)
            outside = [
                b
                for b in blocks
                if b["id"] in self.changed_ids
                and b["kind"] == "work"
                and (
                    timeutil.minutes_of_day(b["start_time"]) < win_start
                    or timeutil.minutes_of_day(b["end_time"]) > win_end
                )
            ]
            if outside:
                names = "、".join(f"「{b['title']}」{b['start_time']}–{b['end_time']}" for b in outside)
                self.warnings.append(
                    ApplyWarning(
                        code="outside_window",
                        message=f"{date} 有任务超出每天的可用窗口 {self.window['start']}–{self.window['end']}：{names}。",
                        hint="确认后仍可保存，应用不会自动把任务移到深夜；也可以改到窗口内。",
                        date=date,
                        ack_required=True,
                    )
                )
            kind = planread.day_type(self.conn, date)
            if kind in ("class", "recovery"):
                added = sum(
                    budget.block_minutes(b) for b in blocks if b["kind"] == "work"
                ) - self.day_before.get(date, 0)
                if added > CLASS_DAY_LOAD_LIMIT_MINUTES:
                    self.warnings.append(
                        ApplyWarning(
                            code="class_day_load",
                            message=(
                                f"{date} 是{DAY_TYPE_LABELS[kind]}，这次修改新增了 {added} 分钟的非课程任务"
                                f"（超过 {CLASS_DAY_LOAD_LIMIT_MINUTES} 分钟），负荷明显高于默认。"
                            ),
                            hint="周三、周四默认用于上课和恢复；确认后仍可保存，也可以改到主攻日。",
                            date=date,
                            ack_required=True,
                        )
                    )

    def compute_loads(self) -> None:
        for date in sorted(self.day_before):
            after = self._work_minutes(date)
            before = self.day_before[date]
            self.daily_load.append(
                DailyLoad(
                    date=date,
                    day_type=planread.day_type(self.conn, date),
                    before_minutes=before,
                    after_minutes=after,
                    delta_minutes=after - before,
                )
            )
        for week in sorted(self.week_before):
            before = self.week_before[week]
            after = self._week_load(week)
            self.weekly_load.append(
                WeeklyLoad(
                    week_start=week,
                    before=LoadSide(**before),
                    after=LoadSide(**after),
                    delta_minutes=after["total_minutes"] - before["total_minutes"],
                )
            )

    def finalize(self, acknowledged: Sequence[str], check_warnings: bool) -> None:
        """Final-state checks on every date the working state touched.

        Conflicts are checked even when an earlier operation already failed: a failed operation was rolled back on
        its own, so what remains is real, and the user then sees every problem at once instead of one at a time.
        """
        if not self.changes and not self.errors:
            self.error(
                "no_changes",
                "这些操作没有产生任何实际变化。",
                "请检查内容是否与现有计划完全相同。",
                op_index=None,
            )
            return
        dates = sorted(self.day_before)
        for date in dates:
            self.normalize_flex(date)
        touched = {c.entity_id for c in self.changes if c.entity == "block"}
        for date in dates:
            self.check_conflicts(date, touched)
        if self.errors:
            return
        self.compute_loads()
        if check_warnings:
            self.collect_warnings(d for d in dates if d in self.warn_dates)
            pending = sorted({w.code for w in self.warnings if w.ack_required} - set(acknowledged))
            if pending:
                self.needs_ack = pending
                self.error(
                    "warnings_require_ack",
                    "有需要你明确确认的提醒："
                    + "；".join(sorted({w.message for w in self.warnings if w.code in pending}))[:600],
                    "确认后再次提交并带上 acknowledge_warnings（"
                    + "、".join(pending)
                    + "）；应用不会替你自动放行。",
                    op_index=None,
                    details={"codes": pending},
                )

    # ------------------------------------------------------------------ persistence and result

    def auto_summary(self) -> str:
        counts = Counter(r["op"] for r in self.op_results if r["ok"])
        parts = []
        for name, label in (
            ("add_block", "新增 {n} 个块"),
            ("update_block", "修改 {n} 个块"),
            ("cancel_block", "取消 {n} 个块"),
            ("update_template", "修改模板 {n} 次"),
        ):
            if counts[name]:
                parts.append(label.format(n=counts[name]))
        return "；".join(parts) or "计划调整"

    def persist(self, summary: str, reason: str | None) -> None:
        assert self.version is not None
        self.conn.execute(
            "UPDATE plan_versions SET summary = ?, reason = ? WHERE version = ?",
            (summary[:500], reason, self.version),
        )
        for change in self.changes:
            _insert_change_row(
                self.conn,
                self.version,
                change.seq,
                change.entity,
                change.entity_id,
                change.op,
                change.before,
                change.after,
                change.reason,
            )

    def result(self, *, dry_run: bool, base_version: int, committed: bool) -> ApplyResult:
        operations = []
        for item in self.op_results:
            operations.append(
                OperationResult(
                    index=item["index"],
                    op=item["op"],
                    ok=item["ok"],
                    summary=item["summary"],
                    changes=[
                        ChangeItem(
                            entity=c.entity,  # type: ignore[arg-type]
                            entity_id=c.entity_id,
                            date=c.date,
                            op=c.op,
                            before=c.before,
                            after=c.after,
                        )
                        for c in self.changes
                        if c.op_index == item["index"]
                    ],
                )
            )
        return ApplyResult(
            ok=not self.errors,
            dry_run=dry_run,
            new_version=self.version if committed else None,
            base_version=base_version,
            errors=self.errors,
            warnings=self.warnings,
            needs_ack=self.needs_ack,
            operations=operations,
            daily_load=self.daily_load,
            weekly_load=self.weekly_load,
            skipped=self.skipped,
        )


_SLOT_SIGNATURE_KEYS = (
    "slot_key",
    "weekday",
    "start_time",
    "end_time",
    "kind",
    "title",
    "category",
    "definition_of_done",
    "depth",
    "protected",
    "course_code",
    "location",
    "note",
)


def _slot_signature(slots: Iterable[Mapping[str, Any]]) -> list[tuple]:
    return sorted(
        tuple((k, bool(s[k]) if k == "protected" else s.get(k)) for k in _SLOT_SIGNATURE_KEYS) for s in slots
    )


def _slot_work_minutes(slots: Iterable[Mapping[str, Any]], weekday: int) -> int:
    return sum(budget.block_minutes(s) for s in slots if s["weekday"] == weekday and s["kind"] == "work")


def _block_brief(block: Mapping[str, Any]) -> dict[str, Any]:
    return {k: block[k] for k in ("id", "title", "kind", "date", "start_time", "end_time")}


def _slot_brief(slot: Mapping[str, Any]) -> dict[str, Any]:
    return {k: slot[k] for k in ("slot_key", "title", "kind", "weekday", "start_time", "end_time")}


# =========================================================================== pipeline


def _execute(
    conn: sqlite3.Connection,
    *,
    runner: Callable[[_Engine], None],
    actor: str,
    source: str,
    reason: str | None,
    summary: str | None,
    base_version: int | None,
    acknowledged: Sequence[str],
    allow_protected: bool,
    proposal_id: str | None,
    dry_run: bool,
    now: datetime | None,
    allowed_range: Any,
    undo_of: int | None = None,
    check_warnings: bool = True,
) -> ApplyResult:
    if source not in PLAN_SOURCES:
        raise ValueError(f"未知的计划版本来源：{source}")
    with db.tx(conn):
        current = planread.current_plan_version(conn)
        engine = _Engine(
            conn,
            actor=actor,
            allow_protected=allow_protected,
            now=now,
            allowed_range=allowed_range,
            proposal_id=proposal_id,
            undo_mode=undo_of is not None,
        )
        if not engine.plan:
            engine.error(
                "plan_not_initialized",
                "还没有初始化学习计划。",
                "请先在首次使用引导中选择计划起始日期。",
                op_index=None,
            )
            return engine.result(dry_run=dry_run, base_version=current, committed=False)
        if base_version is not None and base_version != current:
            engine.error(
                "stale_plan_version",
                f"计划已经更新到版本 {current}，而这份修改基于旧版本 {base_version}。为避免覆盖较新的计划，已拒绝。",
                "请重新导出上下文或重新预览后再确认（提案可以使用「基于最新版本重新预览」）。",
                op_index=None,
                details={"base_version": base_version, "current_version": current},
            )
            return engine.result(dry_run=dry_run, base_version=current, committed=False)

        savepoint = f"lo_plan_{next(_savepoint_ids)}"
        conn.execute(f"SAVEPOINT {savepoint}")
        try:
            cur = conn.execute(
                "INSERT INTO plan_versions(created_at, source, actor, summary, reason, proposal_id, undo_of_version) "
                "VALUES (?,?,?,?,?,?,?)",
                (engine.now_str, source, actor, "", None, proposal_id, undo_of),
            )
            engine.version = int(cur.lastrowid or 0)
            runner(engine)
            engine.finalize(acknowledged, check_warnings)
            commit = not engine.errors and not dry_run
            if commit:
                first_reason = next(iter(engine.op_reasons.values()), None)
                engine.persist(summary or engine.auto_summary(), reason or first_reason)
                if undo_of is not None:
                    conn.execute(
                        "UPDATE plan_versions SET undone_by_version = ? WHERE version = ?",
                        (engine.version, undo_of),
                    )
        except BaseException:
            conn.execute(f"ROLLBACK TO {savepoint}")
            conn.execute(f"RELEASE {savepoint}")
            raise
        if not commit:
            conn.execute(f"ROLLBACK TO {savepoint}")
        conn.execute(f"RELEASE {savepoint}")
        return engine.result(dry_run=dry_run, base_version=current, committed=commit)


def apply_operations(
    conn: sqlite3.Connection,
    ops: Any,
    *,
    actor: str,
    source: str,
    reason: str | None = None,
    base_version: int | None = None,
    acknowledged_warnings: Sequence[str] = (),
    allow_protected: bool = False,
    proposal_id: str | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
    allowed_range: Any = None,
    summary: str | None = None,
) -> ApplyResult:
    """Validate and apply (or, with dry_run, preview) a list of plan operations atomically.

    `ops` is the raw JSON list (dicts). Blocking problems are returned in `result.errors` and NOTHING is saved;
    only programmer errors raise. `allow_protected` is honoured only for actor 'user' and is a Python argument set by
    browser-only routers, never read from operation JSON. `acknowledged_warnings` lists warning codes the user
    explicitly confirmed. `allowed_range` ({'start','end'} or a pair) limits which dates may be touched.
    """
    try:
        parsed = parse_operations(ops, actor=actor, default_reason=reason)
    except AppError as exc:
        if exc.code != "validation_error":
            raise
        issues = [
            ApplyIssue(
                code="validation_error",
                message=item["message"],
                hint="请按提示修改对应字段；整批修改不会部分生效。",
                op_index=item["op_index"],
                path=item["path"],
            )
            for item in exc.details.get("errors", [])
        ]
        return ApplyResult(
            ok=False,
            dry_run=dry_run,
            new_version=None,
            base_version=planread.current_plan_version(conn),
            errors=issues,
        )

    def runner(engine: _Engine) -> None:
        for index, op in enumerate(parsed):
            engine.run_op(index, op)

    return _execute(
        conn,
        runner=runner,
        actor=actor,
        source=source,
        reason=reason,
        summary=summary,
        base_version=base_version,
        acknowledged=acknowledged_warnings,
        allow_protected=allow_protected,
        proposal_id=proposal_id,
        dry_run=dry_run,
        now=now,
        allowed_range=allowed_range,
    )


_STANDARD_FAILURES = {
    "plan_not_initialized": (
        "还没有初始化学习计划。",
        "请先在首次使用引导中选择计划起始日期。",
    ),
    "nothing_to_undo": (
        "没有可以撤销的计划修改。",
        "初始化版本、撤销版本和恢复版本不能被撤销，已经撤销过的修改也不会再次撤销。",
    ),
}


def _failed_result(conn: sqlite3.Connection, dry_run: bool, code: str) -> ApplyResult:
    message, hint = _STANDARD_FAILURES[code]
    return ApplyResult(
        ok=False,
        dry_run=dry_run,
        new_version=None,
        base_version=planread.current_plan_version(conn),
        errors=[ApplyIssue(code=code, message=message, hint=hint)],
    )


def raise_for_result(result: ApplyResult) -> None:
    """Turn a failed ApplyResult into the HTTP error contract: 409 for stale/undo conflicts, else 422.

    The full result travels in `details.result`; nothing was persisted.
    """
    if result.ok:
        return
    codes = [e.code for e in result.errors]
    if "stale_plan_version" in codes:
        primary = next(e for e in result.errors if e.code == "stale_plan_version")
    else:
        primary = result.errors[0]
    conflict_codes = {"stale_plan_version", "undo_conflict", "plan_not_initialized", "nothing_to_undo"}
    status = 409 if primary.code in conflict_codes else 422
    extra = len(result.errors) - 1
    message = (
        primary.message
        if extra <= 0
        else f"{primary.message}（另有 {extra} 个问题，见 details.result.errors）"
    )
    raise AppError(
        primary.code,
        message,
        primary.hint,
        status=status,
        details={"result": result.model_dump(mode="json")},
    )


# =========================================================================== operations built on the pipeline


def set_course_range(
    conn: sqlite3.Connection,
    valid_from: str,
    valid_until: str,
    confirmed: bool,
    *,
    dry_run: bool = False,
    now: datetime | None = None,
) -> ApplyResult:
    """Store the course range and re-sync class blocks in ONE plan version (source 'settings').

    Class blocks outside the range are soft-cancelled (kept if they have records or status history, and
    reported); missing class blocks inside it are created; class blocks that an earlier range change cancelled are
    restored. Dates before today are never touched. Undoable like any plan version.
    """
    start, end = _validate_course_range_dates(valid_from, valid_until)
    with db.tx(conn):
        if _plan_setting(conn) is None:
            return _failed_result(conn, dry_run, "plan_not_initialized")
        holder: dict[str, str] = {}

        def runner(engine: _Engine) -> None:
            holder["summary"] = engine.run_course_range(start, end, bool(confirmed))
            engine.op_results.append(
                {"index": 0, "op": "set_course_range", "ok": True, "summary": holder["summary"]}
            )
            engine.op_reasons[0] = "设置课程日期范围"

        result = _execute(
            conn,
            runner=runner,
            actor="user",
            source="settings",
            reason="设置课程日期范围",
            summary=None,
            base_version=None,
            acknowledged=(),
            allow_protected=True,
            proposal_id=None,
            dry_run=dry_run,
            now=now,
            allowed_range=None,
            check_warnings=False,
        )
        if result.new_version is not None and holder.get("summary"):
            conn.execute(
                "UPDATE plan_versions SET summary = ? WHERE version = ?",
                (holder["summary"][:500], result.new_version),
            )
    return result


def stable_phase_ops(conn: sqlite3.Connection, effective_from: str) -> list[dict[str, Any]]:
    """The operation list for '进入稳定阶段' (data comes from seed/default_template.json).

    One update_template op from `effective_from`: the configured slot (Monday D) gets its new title/category and the
    weekly budget moves that slot's minutes from its old budget group to the new one. Past weeks never change.
    """
    date = timeutil.parse_date(effective_from).isoformat()
    require_plan(conn)
    spec = template.stable_phase_definition()
    active_sets = template.list_sets(conn, active_only=True)
    source = template.active_set_for(conn, date, active_sets) or (active_sets[0] if active_sets else None)
    slots = {s["slot_key"]: s for s in template.set_blocks(conn, source["id"])} if source else {}
    slot = slots.get(spec["slot_key"])
    if source is None or slot is None:
        raise AppError(
            "stable_phase_unavailable",
            f"当前模板里找不到时段 {spec['slot_key']}，无法进入稳定阶段。",
            "请先在周计划页把该时段恢复，或直接手动修改每周模板。",
            status=422,
            details={"slot_key": spec["slot_key"]},
        )
    new_fields = dict(spec["set"])
    op: dict[str, Any] = {
        "op": "update_template",
        "effective_from": date,
        "changes": [{"slot_key": spec["slot_key"], "set": new_fields}],
        "reason": spec.get("reason") or "进入稳定阶段",
    }
    new_category = new_fields.get("category")
    old_group = budget.group_of(slot.get("category"))
    new_group = budget.group_of(new_category)
    if old_group and new_group and old_group != new_group:
        current = source["budget"]
        minutes = slot["duration_minutes"]
        op["budget"] = {
            old_group: max(0, int(current.get(old_group, 0)) - minutes),
            new_group: int(current.get(new_group, 0)) + minutes,
        }
    return [op]


def undo_last(conn: sqlite3.Connection, *, dry_run: bool = False, now: datetime | None = None) -> ApplyResult:
    """Undo the most recent plan version that is not a seed, an undo or a restore and is not already undone.

    The inverse is applied as a NEW version (source 'undo', undo_of_version=N); records, logs and execution state are
    never touched. Like apply_operations it RETURNS a failed ApplyResult instead of raising: `nothing_to_undo`, or
    `undo_conflict` when the affected blocks changed since, dates are already past or restoring would overlap.
    """
    with db.tx(conn):
        if _plan_setting(conn) is None:
            return _failed_result(conn, dry_run, "plan_not_initialized")
        target = _undo_target(conn)
        if target is None:
            return _failed_result(conn, dry_run, "nothing_to_undo")
        raw = conn.execute(
            "SELECT * FROM plan_changes WHERE version = ? ORDER BY seq", (target["version"],)
        ).fetchall()
        changes = [
            _Change(
                seq=r["seq"],
                op_index=0,
                entity=r["entity"],
                entity_id=r["entity_id"],
                op=r["op"],
                before=_loads(r["before_json"]),
                after=_loads(r["after_json"]),
                date=None,
                reason=r["reason"],
            )
            for r in raw
        ]
        holder: dict[str, str] = {}

        def runner(engine: _Engine) -> None:
            holder["summary"] = engine.run_undo(target, changes)
            engine.op_results.append(
                {"index": 0, "op": "undo", "ok": not engine.errors, "summary": holder["summary"]}
            )
            engine.op_reasons[0] = f"撤销版本 {target['version']}"

        return _execute(
            conn,
            runner=runner,
            actor="user",
            source="undo",
            reason=f"撤销版本 {target['version']}",
            summary=f"撤销版本 {target['version']}：{target['summary']}",
            base_version=None,
            acknowledged=(),
            allow_protected=True,
            proposal_id=None,
            dry_run=dry_run,
            now=now,
            allowed_range=None,
            undo_of=target["version"],
            check_warnings=False,
        )


# =========================================================================== execution state (not plan versions)


def _clean_text(value: Any, limit: int, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AppError("validation_error", f"{label}必须是文本。", "请输入文字。", status=422)
    text = value.strip()
    if len(text) > limit:
        raise AppError(
            "validation_error", f"{label}太长（最多 {limit} 个字符）。", "请精简后重试。", status=422
        )
    return text or None


def _clean_link(value: Any) -> str | None:
    try:
        return normalize_link(value)
    except ValueError as exc:
        raise AppError(
            "validation_error",
            str(exc),
            "请粘贴完整网址，例如 https://github.com/user/repo/pull/1；不想保留就清空。",
            status=422,
            details={"field": "output_link"},
        ) from None


def _block_or_404(conn: sqlite3.Connection, block_id: str) -> dict[str, Any]:
    block = planread.get_block(conn, block_id)
    if block is None:
        raise AppError(
            "block_not_found",
            f"找不到计划块 {block_id}。",
            "请刷新页面后重试。",
            status=404,
            details={"block_id": block_id},
        )
    return block


def _block_with_count(conn: sqlite3.Connection, block: dict[str, Any]) -> dict[str, Any]:
    return {**block, "record_count": _record_count(conn, block["id"])}


def set_block_status(
    conn: sqlite3.Connection, block_id: str, status: str, note: str | None = None, actor: str = "user"
) -> dict[str, Any]:
    """planned | done | partial | skipped. Audited; NOT a plan version. Never creates records or effort.

    Completion and time spent are independent: marking done does not add minutes, and logging minutes does not
    complete a block. Cancelled blocks cannot change status; only work and class blocks carry a status.
    """
    if status not in BLOCK_STATUS_CHOICES:
        raise AppError(
            "validation_error",
            f"状态 {status!r} 不合法。",
            f"可选：{', '.join(BLOCK_STATUS_CHOICES)}。",
            status=422,
        )
    note = _clean_text(note, 500, "说明")
    with db.tx(conn):
        block = _block_or_404(conn, block_id)
        if block["status"] == "cancelled":
            raise AppError(
                "block_cancelled",
                f"「{block['title']}」已经取消，不能再改变状态。",
                "如需恢复，请撤销取消它的那次修改，或新增一个块。",
                status=409,
                details={"block_id": block_id},
            )
        if block["kind"] not in STATUS_KINDS:
            raise AppError(
                "invalid_block_kind",
                f"「{block['title']}」是{block['kind']}时段，不能标记完成状态。",
                "只有工作块和课程块可以标记完成、部分完成或跳过。",
                status=422,
                details={"kind": block["kind"]},
            )
        if block["status"] != status:
            stamp = timeutil.now_utc_str()
            conn.execute(
                "UPDATE plan_blocks SET status = ?, status_updated_at = ?, updated_at = ? WHERE id = ?",
                (status, stamp, stamp, block_id),
            )
            audit.log(
                conn,
                "block_status",
                block_id,
                "update",
                actor,
                before={"status": block["status"]},
                after={"status": status},
                note=note,
            )
        return _block_with_count(conn, _block_or_404(conn, block_id))


def set_annotations(
    conn: sqlite3.Connection,
    block_id: str,
    note: Any = UNSET,
    output_link: Any = UNSET,
    actor: str = "user",
) -> dict[str, Any]:
    """Private note / output link of a block. Audited, not a plan version, never editable by proposals."""
    with db.tx(conn):
        block = _block_or_404(conn, block_id)
        updates: dict[str, Any] = {}
        if note is not UNSET:
            updates["note"] = _clean_text(note, MAX_TEXT_LEN, "备注")
        if output_link is not UNSET:
            updates["output_link"] = _clean_link(output_link)
        changed = {k: v for k, v in updates.items() if block[k] != v}
        if changed:
            assignments = ", ".join(f"{k} = ?" for k in changed)
            conn.execute(
                f"UPDATE plan_blocks SET {assignments}, updated_at = ? WHERE id = ?",
                (*changed.values(), timeutil.now_utc_str(), block_id),
            )
            audit.log(
                conn,
                "block_annotation",
                block_id,
                "update",
                actor,
                before={k: block[k] for k in changed},
                after=changed,
            )
        return _block_with_count(conn, _block_or_404(conn, block_id))


# =========================================================================== versions


def _version_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "version": row["version"],
        "created_at": row["created_at"],
        "source": row["source"],
        "actor": row["actor"],
        "summary": row["summary"],
        "reason": row["reason"],
        "proposal_id": row["proposal_id"],
        "undo_of_version": row["undo_of_version"],
        "undone_by_version": row["undone_by_version"],
        "undone": row["undone_by_version"] is not None,
        "is_undo": row["source"] == "undo",
        "change_count": row["change_count"],
    }


def _changes_of(conn: sqlite3.Connection, version: int) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM plan_changes WHERE version = ? ORDER BY seq", (version,)).fetchall()
    return [
        {
            "seq": r["seq"],
            "entity": r["entity"],
            "entity_id": r["entity_id"],
            "op": r["op"],
            "before": _loads(r["before_json"]),
            "after": _loads(r["after_json"]),
            "reason": r["reason"],
        }
        for r in rows
    ]


_VERSION_SELECT = "SELECT v.*, (SELECT COUNT(*) FROM plan_changes c WHERE c.version = v.version) AS change_count FROM plan_versions v"


def list_versions(
    conn: sqlite3.Connection, limit: int = 20, include_changes: bool = False
) -> list[dict[str, Any]]:
    """Newest first. Changes are only included on request (the seed version can be large)."""
    rows = conn.execute(
        f"{_VERSION_SELECT} ORDER BY v.version DESC LIMIT ?", (max(1, min(int(limit), 200)),)
    ).fetchall()
    items = [_version_dict(r) for r in rows]
    if include_changes:
        for item in items:
            item["changes"] = _changes_of(conn, item["version"])
    return items


def get_version(conn: sqlite3.Connection, version: int) -> dict[str, Any]:
    row = conn.execute(f"{_VERSION_SELECT} WHERE v.version = ?", (version,)).fetchone()
    if row is None:
        raise AppError(
            "version_not_found",
            f"没有计划版本 {version}。",
            "请从版本列表中选择存在的版本。",
            status=404,
            details={"version": version},
        )
    item = _version_dict(row)
    item["changes"] = _changes_of(conn, version)
    return item


# =========================================================================== reads (never write)


def get_day(conn: sqlite3.Connection, date: str) -> dict[str, Any]:
    day = _check_supported_date(timeutil.parse_date(date).isoformat())
    plan = _plan_setting(conn)
    materialized = bool(plan) and plan["start_date"] <= day <= plan["horizon_end"]
    blocks: list[dict[str, Any]] = []
    if materialized:
        counts = {
            r["block_id"]: r["n"]
            for r in conn.execute(
                "SELECT block_id, COUNT(*) AS n FROM records WHERE deleted_at IS NULL AND block_id IN "
                "(SELECT id FROM plan_blocks WHERE date = ?) GROUP BY block_id",
                (day,),
            )
        }
        blocks = [{**b, "record_count": counts.get(b["id"], 0)} for b in planread.list_blocks(conn, day, day)]
    totals = budget.kind_totals(blocks)
    weekday = timeutil.weekday_of(day)
    return {
        "date": day,
        "weekday": weekday,
        "weekday_label": DAY_LABELS[weekday],
        "day_type": planread.day_type(conn, day),
        "materialized": materialized,
        "plan_version": planread.current_plan_version(conn),
        "course_range_confirmed": settings_service.course_range(conn)["confirmed"],
        "blocks": blocks,
        "totals": {
            "planned_work_minutes": totals["work_minutes"],
            "class_minutes": totals["class_minutes"],
            "flex_minutes": totals["flex_minutes"],
            "break_minutes": totals["break_minutes"],
        },
    }


def get_week(conn: sqlite3.Connection, week_start: str) -> dict[str, Any]:
    start = _check_supported_date(timeutil.parse_date(week_start).isoformat())
    if timeutil.weekday_of(start) != 0:
        raise AppError(
            "invalid_week_start",
            f"{start} 不是周一，周计划必须从周一开始。",
            f"请使用 {timeutil.week_start(start)}（该周的周一）。",
            status=422,
            details={"suggested": timeutil.week_start(start)},
        )
    end = timeutil.add_days(start, 6)
    days = [get_day(conn, d) for d in timeutil.daterange(start, end)]
    all_blocks = [b for day in days for b in day["blocks"]]
    totals = budget.kind_totals(all_blocks)
    active_sets = template.list_sets(conn, active_only=True)
    tset = template.active_set_for(conn, start, active_sets) or template.active_set_for(
        conn, end, active_sets
    )
    groups = budget.compare_to_budget(
        budget.work_minutes_by_group(all_blocks), tset["budget"] if tset else None
    )
    return {
        "week_start": start,
        "week_end": end,
        "plan_version": planread.current_plan_version(conn),
        "course_range_confirmed": settings_service.course_range(conn)["confirmed"],
        "days": days,
        "totals": {
            **totals,
            "by_group": groups,
            "target_total_minutes": sum(g["target_minutes"] for g in groups.values()),
        },
        "template_set_id": tset["id"] if tset else None,
    }
