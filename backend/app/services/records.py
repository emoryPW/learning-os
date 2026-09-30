"""Actual effort records (ARCHITECTURE.md 3.2): the only place where confirmed time enters the statistics.

Manual entry, editing and timer confirmation all end in create_record()/update(), so every rule (range, future,
overlap, category, level, link) lives in exactly one code path. Plan operations never touch this table, and
completing a plan block never creates a record.

`records.list` (the contract name) is served by a module-level __getattr__ so the builtin stays usable here.
"""

from __future__ import annotations

import json
import math
import secrets
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ValidationError

from .. import timeutil
from ..constants import CATEGORY_KEYS
from ..db import tx
from ..errors import AppError
from ..links import normalize_link
from ..schemas.records import MAX_TAG_LEN, MAX_TAGS, RecordContent, RecordCreate, RecordPatch, TimeInput
from . import audit, effort, planread
from . import settings as settings_service

Segment = tuple[datetime, datetime]

FUTURE_GRACE = timedelta(seconds=60)
MIN_YEAR = 2000
MAX_YEAR = 2200
DEFAULT_LIST_DAYS = 30
MAX_LIST_ROWS = 2000


# --------------------------------------------------------------------------- input coercion


def coerce_model(model_cls: type[BaseModel], payload: Any) -> Any:
    """Accept a model instance or a plain dict; invalid dicts become a uniform 422 AppError."""
    if isinstance(payload, model_cls):
        return payload
    data = payload.model_dump(exclude_unset=True) if isinstance(payload, BaseModel) else payload
    try:
        return model_cls.model_validate(data)
    except ValidationError as exc:
        items = [
            {
                "loc": [str(p) for p in e.get("loc", ())],
                "type": e.get("type", ""),
                "msg": str(e.get("msg", "")),
            }
            for e in exc.errors()
        ]
        first = items[0] if items else {"loc": [], "msg": "输入不合法"}
        where = ".".join(first["loc"])
        raise AppError(
            "validation_error",
            f"输入有误：{where + '：' if where else ''}{first['msg'].removeprefix('Value error, ')}",
            "请按提示修改对应字段后重试。",
            status=422,
            details={"errors": items},
        ) from None


def clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.replace("\x00", "").strip()
    return text or None


def _clean_link(value: str | None) -> str | None:
    try:
        return normalize_link(value)
    except ValueError as exc:
        raise AppError(
            "invalid_output_link",
            str(exc),
            "例如 https://github.com/you/repo/pull/1；不填也可以。",
            status=422,
        ) from None


def _clean_tags(values: Sequence[str] | None) -> list[str]:
    tags: dict[str, None] = {}
    for raw in values or ():
        tag = raw.replace("\x00", "").strip()
        if tag:
            tags[tag] = None
    if len(tags) > MAX_TAGS or any(len(t) > MAX_TAG_LEN for t in tags):
        raise AppError(
            "invalid_tags",
            f"标签最多 {MAX_TAGS} 个，每个不超过 {MAX_TAG_LEN} 个字符。",
            "请删减或缩短标签。",
            status=422,
        )
    return [*tags]


def _check_category(category: str | None) -> str:
    if category is None:
        raise AppError(
            "category_required",
            "需要选择一个类别。",
            "请选择主类别；从计划块记录时，可使用该计划块自带的类别。",
            status=422,
            details={"allowed": [*CATEGORY_KEYS]},
        )
    effort.check_category(category)
    return category


def _check_level(conn: sqlite3.Connection, level: str) -> dict[str, Any]:
    levels = settings_service.effort_levels(conn)
    if level not in levels:
        raise AppError(
            "invalid_level",
            f"不认识的投入等级：{level!r}。",
            f"投入等级只能是：{', '.join(levels)}。",
            status=422,
            details={"level": level, "allowed": [*levels]},
        )
    return levels[level]


def check_block(conn: sqlite3.Connection, block_id: str | None) -> dict[str, Any] | None:
    if block_id is None:
        return None
    block = planread.get_block(conn, block_id)
    if block is None:
        raise AppError(
            "block_not_found",
            f"找不到关联的计划块：{block_id}。",
            "请从今日页或周计划页选择真实存在的计划块；不关联计划的临时工作请留空。",
            status=422,
            details={"block_id": block_id},
        )
    return block


# --------------------------------------------------------------------------- time resolution and validation


def _parse_instant(value: str) -> datetime:
    try:
        parsed = timeutil.parse_utc(value)
    except ValueError:
        parsed = None
    if parsed is None or not MIN_YEAR <= parsed.year <= MAX_YEAR:
        raise AppError(
            "invalid_timestamp",
            f"时间戳不合法：{str(value)[:40]!r}。",
            "请使用带 Z 或时区偏移的 ISO-8601 时间，例如 2027-01-04T15:00:00Z。",
            status=422,
            details={"value": str(value)[:40]},
        )
    return parsed


def _check_local_date(value: str) -> str:
    year = timeutil.parse_date(value).year
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise AppError("invalid_date", f"日期超出合理范围：{value}。", "请检查年份是否正确。", status=422)
    return value


def _bad_range(message: str, hint: str, details: dict[str, Any] | None = None) -> AppError:
    return AppError("record_invalid_range", message, hint, status=422, details=details)


def resolve_time(time_input: TimeInput, tzname: str) -> list[Segment] | None:
    """Turn the request's time fields into UTC segments, or None when the request carries no time input.

    Local input: `end_time <= start_time` (and no explicit end_date) means the record crosses midnight. Equal
    times without an end_date are rejected as zero duration rather than read as 24 hours. Nonexistent or
    ambiguous local times raise (the caller must give `fold`), nothing is guessed.
    """
    if time_input.segments is not None:
        return [(_parse_instant(s.start_utc), _parse_instant(s.end_utc)) for s in time_input.segments]
    if time_input.date is None or time_input.start_time is None or time_input.end_time is None:
        return None
    _check_local_date(time_input.date)
    start = timeutil.local_to_utc(time_input.date, time_input.start_time, tzname, time_input.fold)
    end_fold = time_input.end_fold if time_input.end_fold is not None else time_input.fold
    if time_input.end_date is not None:
        end_date = _check_local_date(time_input.end_date)
    else:
        start_min = timeutil.minutes_of_day(time_input.start_time)
        end_min = timeutil.minutes_of_day(time_input.end_time)
        if end_min > start_min:
            end_date = time_input.date
        elif _same_day_end_after(time_input, tzname, start, end_fold):
            # Fall-back hour: 01:45 (first pass) -> 01:15 (second pass) is 30 real minutes on the SAME date,
            # not a midnight crossing. Only reachable when the caller says which pass the end belongs to.
            end_date = time_input.date
        elif end_min == start_min:
            raise _bad_range(
                "开始和结束时间相同，时长为 0。",
                "请填写不同的结束时间；确实跨越整整 24 小时请同时提供 end_date。",
                {"start_time": time_input.start_time, "end_time": time_input.end_time},
            )
        else:
            end_date = timeutil.add_days(time_input.date, 1)
    end = timeutil.local_to_utc(end_date, time_input.end_time, tzname, end_fold)
    return [(start, end)]


def _same_day_end_after(time_input: TimeInput, tzname: str, start: datetime, end_fold: int | None) -> bool:
    """True when the same-date end wall time is a real later instant (only possible inside a repeated hour)."""
    assert time_input.date is not None and time_input.end_time is not None
    try:
        same_day = timeutil.local_to_utc(time_input.date, time_input.end_time, tzname, end_fold)
    except AppError:
        return False  # nonexistent / ambiguous without a fold: keep the ordinary next-day reading
    return same_day > start


def normalize_segments(segments: Sequence[Segment]) -> list[Segment]:
    """Sorted, each strictly positive, no two overlapping."""
    if not segments:
        raise _bad_range("没有可记录的时间段。", "请至少提供一段结束晚于开始的时间。")
    ordered = sorted(segments)
    for start, end in ordered:
        if end <= start:
            raise _bad_range(
                "结束时间必须晚于开始时间，时长不能为 0 或负数。",
                "请检查开始和结束时间；跨午夜的记录请让结束日期晚一天（或省略 end_date，结束时刻早于开始时刻即视为次日）。",
                {"start_utc": timeutil.to_utc_str(start), "end_utc": timeutil.to_utc_str(end)},
            )
    for (_, prev_end), (next_start, _) in zip(ordered, ordered[1:], strict=False):
        if next_start < prev_end:
            raise AppError(
                "segments_overlap",
                "同一条记录里的时间段互相重叠。",
                "请合并或调整这些时间段，使它们首尾相接或彼此分开。",
                status=422,
            )
    return ordered


def _fmt_local(instant: datetime, tzname: str) -> str:
    point = effort.local_point(instant, tzname)
    return f"{point['date']} {point['time']}"


def find_overlaps(
    conn: sqlite3.Connection, segments: Sequence[Segment], exclude_record_id: str | None, tzname: str
) -> list[dict[str, Any]]:
    """Non-deleted records (other than exclude_record_id) whose segments overlap any of `segments`. Adjacent is fine."""
    found: dict[str, dict[str, Any]] = {}
    for start, end in segments:
        rows = conn.execute(
            "SELECT DISTINCT r.id, r.title, r.category, r.level FROM record_segments rs "
            "JOIN records r ON r.id = rs.record_id "
            "WHERE r.deleted_at IS NULL AND r.id != ? AND rs.start_utc < ? AND rs.end_utc > ?",
            (exclude_record_id or "", timeutil.to_utc_str(end), timeutil.to_utc_str(start)),
        ).fetchall()
        for row in rows:
            if row["id"] in found:
                continue
            bounds = conn.execute(
                "SELECT MIN(start_utc) AS s, MAX(end_utc) AS e FROM record_segments WHERE record_id = ?",
                (row["id"],),
            ).fetchone()
            first, last = timeutil.parse_utc(bounds["s"]), timeutil.parse_utc(bounds["e"])
            found[row["id"]] = {
                "id": row["id"],
                "title": row["title"],
                "category": row["category"],
                "level": row["level"],
                "start_utc": bounds["s"],
                "end_utc": bounds["e"],
                "local_start": effort.local_point(first, tzname),
                "local_end": effort.local_point(last, tzname),
            }
    return [*found.values()]


def validate_segments(
    conn: sqlite3.Connection,
    segments: Sequence[Segment],
    *,
    exclude_record_id: str | None = None,
    tzname: str | None = None,
) -> list[Segment]:
    """The one validation path for record time: positive ranges, nothing in the future, no overlap."""
    tzname = tzname or settings_service.timezone(conn)
    ordered = normalize_segments(segments)
    limit = timeutil.utcnow() + FUTURE_GRACE
    for _, end in ordered:
        if end > limit:
            raise AppError(
                "future_record",
                f"结束时间 {_fmt_local(end, tzname)} 晚于现在，不能把还没发生的投入记为已完成。",
                "请把结束时间改到现在或更早；正在进行的工作请使用计时器。",
                status=422,
                details={"end_utc": timeutil.to_utc_str(end), "now_utc": timeutil.now_utc_str()},
            )
    conflicts = find_overlaps(conn, ordered, exclude_record_id, tzname)
    if conflicts:
        names = "、".join(
            f"{c['local_start']['date']} {c['local_start']['time']}–{c['local_end']['time']}"
            + (f"（{c['title']}）" if c["title"] else "")
            for c in conflicts[:3]
        )
        raise AppError(
            "record_overlap",
            f"这段时间与已有的投入记录重叠：{names}。同一时刻只能记一次投入，重叠部分不会重复计分。",
            "请修改本次记录的起止时间，或先修正/删除与之重叠的记录。",
            status=409,
            details={"conflicts": conflicts},
        )
    return ordered


# --------------------------------------------------------------------------- reading


_SELECT = "SELECT r.*, b.title AS block_title FROM records r LEFT JOIN plan_blocks b ON b.id = r.block_id"


def _segments_by_record(conn: sqlite3.Connection, ids: Sequence[str]) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {i: [] for i in ids}
    for offset in range(0, len(ids), 500):
        chunk = tuple(ids[offset : offset + 500])
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(
            f"SELECT record_id, start_utc, end_utc FROM record_segments WHERE record_id IN ({marks}) "
            "ORDER BY start_utc, id",
            chunk,
        )
        for row in rows:
            out[row["record_id"]].append((row["start_utc"], row["end_utc"]))
    return out


def _to_dict(row: sqlite3.Row, segs: Sequence[tuple[str, str]], tzname: str) -> dict[str, Any]:
    counts = row["level"] != "rest"
    weight = row["weight_snapshot"] if counts else 0.0
    duration = float(row["duration_seconds"])
    parts = [
        {
            "date": day,
            "seconds": seconds,
            "raw_seconds": seconds if counts else 0.0,
            "effort_seconds": seconds * weight,
        }
        for day, seconds in effort.record_day_parts(segs, tzname)
    ]
    return {
        "id": row["id"],
        "block_id": row["block_id"],
        "block_title": row["block_title"] if "block_title" in row.keys() else None,
        "timer_id": row["timer_id"],
        "category": row["category"],
        "title": row["title"],
        "tags": json.loads(row["tags_json"] or "[]"),
        "level": row["level"],
        "weight_snapshot": row["weight_snapshot"],
        "start_utc": row["start_utc"],
        "end_utc": row["end_utc"],
        "duration_seconds": duration,
        "raw_seconds": duration if counts else 0.0,
        "effort_seconds": duration * weight,
        "source": row["source"],
        "is_class": bool(row["is_class"]),
        "note": row["note"],
        "output_link": row["output_link"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "deleted_at": row["deleted_at"],
        "segments": [
            {
                "start_utc": s,
                "end_utc": e,
                "seconds": (timeutil.parse_utc(e) - timeutil.parse_utc(s)).total_seconds(),
            }
            for s, e in segs
        ],
        "day_parts": parts,
        "local_start": effort.local_point(timeutil.parse_utc(row["start_utc"]), tzname),
        "local_end": effort.local_point(timeutil.parse_utc(row["end_utc"]), tzname),
    }


def _audit_view(row: sqlite3.Row, segs: Sequence[tuple[str, str]]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "block_id": row["block_id"],
        "timer_id": row["timer_id"],
        "category": row["category"],
        "title": row["title"],
        "tags": json.loads(row["tags_json"] or "[]"),
        "level": row["level"],
        "weight_snapshot": row["weight_snapshot"],
        "start_utc": row["start_utc"],
        "end_utc": row["end_utc"],
        "duration_seconds": row["duration_seconds"],
        "source": row["source"],
        "is_class": bool(row["is_class"]),
        "note": row["note"],
        "output_link": row["output_link"],
        "deleted_at": row["deleted_at"],
        "segments": [{"start_utc": s, "end_utc": e} for s, e in segs],
    }


def _load(
    conn: sqlite3.Connection, where: str, params: Sequence[Any], limit: int | None = None
) -> list[tuple[sqlite3.Row, list[tuple[str, str]]]]:
    sql = f"{_SELECT} WHERE {where} ORDER BY r.start_utc, r.id"
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    rows = conn.execute(sql, tuple(params)).fetchall()
    segs = _segments_by_record(conn, [r["id"] for r in rows])
    return [(r, segs[r["id"]]) for r in rows]


def _not_found(record_id: str) -> AppError:
    return AppError(
        "record_not_found",
        f"找不到投入记录：{record_id}（可能已被删除）。",
        "请刷新列表后重试。",
        status=404,
        details={"record_id": record_id},
    )


def _row(conn: sqlite3.Connection, record_id: str, include_deleted: bool = False):
    where = "r.id = ?" + ("" if include_deleted else " AND r.deleted_at IS NULL")
    loaded = _load(conn, where, (record_id,))
    if not loaded:
        raise _not_found(record_id)
    return loaded[0]


def get(conn: sqlite3.Connection, record_id: str, include_deleted: bool = False) -> dict[str, Any]:
    row, segs = _row(conn, record_id, include_deleted)
    return _to_dict(row, segs, settings_service.timezone(conn))


def list_records(
    conn: sqlite3.Connection,
    start: str | None = None,
    end: str | None = None,
    block_id: str | None = None,
    limit: int = MAX_LIST_ROWS,
) -> dict[str, Any]:
    """Records that have time on local dates [start, end], oldest first; optionally only those linked to a block.

    Without a range and without block_id the last 30 days are returned; with only block_id, all of that block's records.
    """
    tzname = settings_service.timezone(conn)
    where = ["r.deleted_at IS NULL"]
    params: Any = []
    if (start is None) != (end is None):
        raise AppError(
            "invalid_range", "start 和 end 需要同时提供。", "请同时给出开始和结束日期。", status=422
        )
    if start is None and end is None and block_id is None:
        end = timeutil.local_today(tzname)
        start = timeutil.add_days(end, -(DEFAULT_LIST_DAYS - 1))
    if start is not None and end is not None:
        start, end = timeutil.check_range(start, end)
        lo = timeutil.to_utc_str(timeutil.local_day_start_utc(start, tzname))
        hi = timeutil.to_utc_str(timeutil.local_day_start_utc(timeutil.add_days(end, 1), tzname))
        where.append(
            "EXISTS (SELECT 1 FROM record_segments s WHERE s.record_id = r.id AND s.end_utc > ? AND s.start_utc < ?)"
        )
        params += [lo, hi]
    if block_id is not None:
        where.append("r.block_id = ?")
        params.append(block_id)
    loaded = _load(conn, " AND ".join(where), params, max(1, min(int(limit), MAX_LIST_ROWS)))
    return {"items": [_to_dict(row, segs, tzname) for row, segs in loaded]}


def audit_trail(conn: sqlite3.Connection, record_id: str) -> dict[str, Any]:
    """Audit rows of a record (also after it was deleted), newest first."""
    _row(conn, record_id, include_deleted=True)
    return {"items": audit.recent(conn, 500, "record", record_id)}


# --------------------------------------------------------------------------- writing


def _content_for_create(
    conn: sqlite3.Connection, content: RecordContent, defaults: dict[str, Any]
) -> dict[str, Any]:
    """Resolve descriptive fields. `defaults` (from a timer) apply only to fields the form did not mention."""
    provided = content.model_fields_set
    block_id = content.block_id if "block_id" in provided else defaults.get("block_id")
    block = check_block(conn, block_id)
    block_category = block["category"] if block and block["category"] in CATEGORY_KEYS else None
    category = _check_category(content.category or defaults.get("category") or block_category)
    title = clean_text(content.title if "title" in provided else defaults.get("title"))
    if content.is_class is not None:
        is_class = content.is_class
    else:
        is_class = bool(block and block["kind"] == "class")
    return {
        "block_id": block_id,
        "category": category,
        "title": title,
        "tags_json": json.dumps(_clean_tags(content.tags), ensure_ascii=False),
        "note": clean_text(content.note),
        "output_link": _clean_link(content.output_link),
        "is_class": 1 if is_class else 0,
    }


def _span(segments: Sequence[Segment]) -> tuple[str, str, float]:
    """(first start, last end, total active seconds) of validated, ordered segments."""
    duration = math.fsum((e - s).total_seconds() for s, e in segments)
    return timeutil.to_utc_str(segments[0][0]), timeutil.to_utc_str(segments[-1][1]), duration


def _write_segments(conn: sqlite3.Connection, record_id: str, segments: Sequence[Segment]) -> None:
    conn.execute("DELETE FROM record_segments WHERE record_id = ?", (record_id,))
    conn.executemany(
        "INSERT INTO record_segments(record_id, start_utc, end_utc) VALUES (?,?,?)",
        [(record_id, timeutil.to_utc_str(s), timeutil.to_utc_str(e)) for s, e in segments],
    )


def create_record(
    conn: sqlite3.Connection,
    *,
    segments: Sequence[Segment],
    level: str,
    content: RecordContent,
    defaults: dict[str, Any] | None = None,
    source: str,
    timer_id: str | None = None,
    actor: str = "user",
) -> dict[str, Any]:
    """Validate and store one record atomically (record + segments + audit). Used by manual entry and timer confirm."""
    tzname = settings_service.timezone(conn)
    weight = float(_check_level(conn, level)["weight"])
    with tx(conn):
        fields = _content_for_create(conn, content, defaults or {})
        ordered = validate_segments(conn, segments, tzname=tzname)
        record_id = f"r_{secrets.token_hex(6)}"
        now = timeutil.now_utc_str()
        first, last, duration = _span(ordered)
        conn.execute(
            "INSERT INTO records(id, block_id, timer_id, category, title, tags_json, level, weight_snapshot, "
            "start_utc, end_utc, duration_seconds, source, is_class, note, output_link, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                record_id,
                fields["block_id"],
                timer_id,
                fields["category"],
                fields["title"],
                fields["tags_json"],
                level,
                weight,
                first,
                last,
                duration,
                source,
                fields["is_class"],
                fields["note"],
                fields["output_link"],
                now,
                now,
            ),
        )
        _write_segments(conn, record_id, ordered)
        row, segs = _row(conn, record_id)
        audit.log(conn, "record", record_id, "create", actor, after=_audit_view(row, segs))
    return _to_dict(row, segs, tzname)


def create_manual(conn: sqlite3.Connection, payload: Any, actor: str = "user") -> dict[str, Any]:
    """Manual entry: local date/start/end (+ end_date, fold) or explicit UTC segments."""
    form = coerce_model(RecordCreate, payload)
    tzname = settings_service.timezone(conn)
    segments = resolve_time(form, tzname)
    assert segments is not None  # RecordCreate guarantees a time input
    return create_record(
        conn, segments=segments, level=form.level, content=form, source="manual", actor=actor
    )


def update(conn: sqlite3.Connection, record_id: str, payload: Any, actor: str = "user") -> dict[str, Any]:
    """PATCH semantics. A changed level takes the CURRENT weight of that level; an unchanged level keeps its snapshot."""
    patch = coerce_model(RecordPatch, payload)
    tzname = settings_service.timezone(conn)
    provided = patch.model_fields_set
    with tx(conn):
        row, old_segs = _row(conn, record_id)
        before = _audit_view(row, old_segs)
        changes: dict[str, Any] = {}

        if "block_id" in provided:
            check_block(conn, patch.block_id)
            changes["block_id"] = patch.block_id
        if "category" in provided:
            changes["category"] = _check_category(patch.category)
        if "title" in provided:
            changes["title"] = clean_text(patch.title)
        if "note" in provided:
            changes["note"] = clean_text(patch.note)
        if "output_link" in provided:
            changes["output_link"] = _clean_link(patch.output_link)
        if "tags" in provided:
            changes["tags_json"] = json.dumps(_clean_tags(patch.tags), ensure_ascii=False)
        if "is_class" in provided:
            changes["is_class"] = 1 if patch.is_class else 0
        if "level" in provided and patch.level != row["level"]:
            assert patch.level is not None
            changes["level"] = patch.level
            changes["weight_snapshot"] = float(_check_level(conn, patch.level)["weight"])
        elif "level" in provided and patch.level is not None:
            _check_level(conn, patch.level)

        changes = {k: v for k, v in changes.items() if row[k] != v}

        new_segments = resolve_time(patch, tzname)
        if new_segments is not None:
            ordered = validate_segments(conn, new_segments, exclude_record_id=record_id, tzname=tzname)
            new_pairs = [(timeutil.to_utc_str(s), timeutil.to_utc_str(e)) for s, e in ordered]
            if new_pairs != [*old_segs]:
                first, last, duration = _span(ordered)
                _write_segments(conn, record_id, ordered)
                changes.update({"start_utc": first, "end_utc": last, "duration_seconds": duration})

        if not changes:
            return _to_dict(row, old_segs, tzname)

        changes["updated_at"] = timeutil.now_utc_str()
        assignments = ", ".join(f"{column} = ?" for column in changes)
        conn.execute(f"UPDATE records SET {assignments} WHERE id = ?", (*changes.values(), record_id))
        row, segs = _row(conn, record_id)
        audit.log(conn, "record", record_id, "update", actor, before=before, after=_audit_view(row, segs))
    return _to_dict(row, segs, tzname)


def delete(
    conn: sqlite3.Connection, record_id: str, confirm: bool = False, actor: str = "user"
) -> dict[str, Any]:
    """Soft delete (deleted_at). Needs confirm=True. The row stays for the audit trail but leaves every statistic."""
    if confirm is not True:
        raise AppError(
            "confirm_required",
            "删除投入记录需要确认。",
            "请确认要删除这条记录后重试（confirm=true）；删除后它会从统计中消失，但审计里仍保留痕迹。",
            status=422,
            details={"record_id": record_id},
        )
    tzname = settings_service.timezone(conn)
    with tx(conn):
        row, segs = _row(conn, record_id)
        before = _audit_view(row, segs)
        now = timeutil.now_utc_str()
        conn.execute(
            "UPDATE records SET deleted_at = ?, updated_at = ? WHERE id = ? AND deleted_at IS NULL",
            (now, now, record_id),
        )
        row, segs = _row(conn, record_id, include_deleted=True)
        audit.log(conn, "record", record_id, "delete", actor, before=before, after=_audit_view(row, segs))
    return _to_dict(row, segs, tzname)


def __getattr__(name: str) -> Any:
    if name == "list":
        return list_records
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
