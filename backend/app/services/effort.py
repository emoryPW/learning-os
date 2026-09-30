"""Effort statistics (ARCHITECTURE.md 3.3): read-only, computed from confirmed records only.

raw seconds      = sum of segment seconds of records whose level is not 'rest'
weighted seconds = sum of segment seconds x the record's weight_snapshot
Segments are split at local midnights (23/24/25-hour days included) and summed before anything is rounded.
Plan data (blocks, status) is shown next to the numbers but never feeds into them, and days without
records are reported as zeros: nothing is invented.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

from .. import timeutil
from ..constants import CATEGORY_KEYS, DAY_LABELS, DAY_TYPE_LABELS
from ..errors import AppError
from . import planread
from . import settings as settings_service

Instant = datetime | str


def record_day_parts(segments: Iterable[tuple[Instant, Instant]], tzname: str) -> list[tuple[str, float]]:
    """Active seconds per local date over all segments of one record, chronological."""
    totals: dict[str, float] = {}
    for start, end in segments:
        for day, seconds in timeutil.split_by_local_date(start, end, tzname):
            totals[day] = totals.get(day, 0.0) + seconds
    return sorted(totals.items())


def check_category(category: str | None) -> str | None:
    if category is not None and category not in CATEGORY_KEYS:
        raise AppError(
            "invalid_category",
            f"不认识的类别：{category!r}。",
            f"类别只能是：{', '.join(CATEGORY_KEYS)}。",
            status=422,
            details={"category": category, "allowed": list(CATEGORY_KEYS)},
        )
    return category


def _contribution(level: str, weight: float, seconds: float) -> tuple[float, float]:
    """(raw, effort) seconds of one slice. Level 'rest' never counts, whatever its snapshot says."""
    if level == "rest":
        return 0.0, 0.0
    return seconds, seconds * weight


def _segment_rows(
    conn: sqlite3.Connection,
    lo: str,
    hi: str,
    category: str | None = None,
    include_class: bool = True,
) -> list[sqlite3.Row]:
    sql = (
        "SELECT rs.start_utc AS seg_start, rs.end_utc AS seg_end, r.id AS record_id, r.category, r.level, "
        "r.weight_snapshot, r.is_class FROM record_segments rs JOIN records r ON r.id = rs.record_id "
        "WHERE r.deleted_at IS NULL AND rs.end_utc > ? AND rs.start_utc < ?"
    )
    params: list[Any] = [lo, hi]
    if category is not None:
        sql += " AND r.category = ?"
        params.append(category)
    if not include_class:
        sql += " AND r.is_class = 0"
    sql += " ORDER BY rs.start_utc, rs.id"
    return conn.execute(sql, params).fetchall()


class _DayAcc:
    __slots__ = ("raw", "effort", "by_category", "record_ids")

    def __init__(self) -> None:
        self.raw = 0.0
        self.effort = 0.0
        self.by_category: dict[str, dict[str, float]] = {}
        self.record_ids: set[str] = set()

    def add(self, record_id: str, category: str, raw: float, effort: float) -> None:
        self.record_ids.add(record_id)
        self.raw += raw
        self.effort += effort
        if raw > 0 or effort > 0:
            cat = self.by_category.setdefault(category, {"raw_seconds": 0.0, "effort_seconds": 0.0})
            cat["raw_seconds"] += raw
            cat["effort_seconds"] += effort


def _accumulate(rows: Iterable[sqlite3.Row], tzname: str, keep: Any = None) -> dict[str, _DayAcc]:
    per_day: dict[str, _DayAcc] = {}
    for row in rows:
        for day, seconds in timeutil.split_by_local_date(row["seg_start"], row["seg_end"], tzname):
            if keep is not None and not keep(day):
                continue
            raw, effort = _contribution(row["level"], row["weight_snapshot"], seconds)
            per_day.setdefault(day, _DayAcc()).add(row["record_id"], row["category"], raw, effort)
    return per_day


def _merge_categories(target: dict[str, dict[str, float]], source: dict[str, dict[str, float]]) -> None:
    for key, values in source.items():
        cat = target.setdefault(key, {"raw_seconds": 0.0, "effort_seconds": 0.0})
        cat["raw_seconds"] += values["raw_seconds"]
        cat["effort_seconds"] += values["effort_seconds"]


def plan_counts(blocks: Sequence[dict[str, Any]]) -> dict[str, int]:
    """Planned minutes and completion-status counts of one day's (non-cancelled) blocks."""
    counts = {
        "planned_work_minutes": 0,
        "planned_class_minutes": 0,
        "flex_minutes": 0,
        "blocks_done": 0,
        "blocks_partial": 0,
        "blocks_skipped": 0,
    }
    for block in blocks:
        kind = block["kind"]
        if kind == "work":
            counts["planned_work_minutes"] += block["duration_minutes"]
        elif kind == "class":
            counts["planned_class_minutes"] += block["duration_minutes"]
        elif kind == "flex":
            counts["flex_minutes"] += block["duration_minutes"]
        if kind in ("work", "class") and block["status"] in ("done", "partial", "skipped"):
            counts[f"blocks_{block['status']}"] += 1
    return counts


def _day_logs(conn: sqlite3.Connection, start: str, end: str) -> dict[str, sqlite3.Row]:
    rows = conn.execute(
        "SELECT date, done_text, blocked_text, tomorrow_text, day_type_override FROM day_logs "
        "WHERE date >= ? AND date <= ?",
        (start, end),
    ).fetchall()
    return {r["date"]: r for r in rows}


def _has_review(log: sqlite3.Row | None) -> bool:
    if log is None:
        return False
    return any((log[key] or "").strip() for key in ("done_text", "blocked_text", "tomorrow_text"))


def _range_bounds(start: str, end: str, tzname: str) -> tuple[str, str]:
    lo = timeutil.to_utc_str(timeutil.local_day_start_utc(start, tzname))
    hi = timeutil.to_utc_str(timeutil.local_day_start_utc(timeutil.add_days(end, 1), tzname))
    return lo, hi


def summary(
    conn: sqlite3.Connection,
    start: str,
    end: str,
    include_class: bool | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    """One row per local date in [start, end] plus totals. Range limit: 400 days.

    With a category filter the planned minutes and block counts are limited to blocks of that category too, so plan
    and actual stay comparable. Planned numbers never depend on records and never feed into the effort numbers.
    """
    start, end = timeutil.check_range(start, end)
    check_category(category)
    tzname = settings_service.timezone(conn)
    if include_class is None:
        include_class = settings_service.include_class_default(conn)
    lo, hi = _range_bounds(start, end, tzname)
    rows = _segment_rows(conn, lo, hi, category, include_class)
    per_day = _accumulate(rows, tzname, keep=lambda d: start <= d <= end)

    blocks_by_day: dict[str, list[dict[str, Any]]] = {}
    for block in planread.list_blocks(conn, start, end):
        if category is None or block["category"] == category:
            blocks_by_day.setdefault(block["date"], []).append(block)
    logs = _day_logs(conn, start, end)
    today = timeutil.local_today(tzname)

    days: list[dict[str, Any]] = []
    totals_categories: dict[str, dict[str, float]] = {}
    all_records: set[str] = set()
    totals = {
        "raw_seconds": 0.0,
        "effort_seconds": 0.0,
        "active_days": 0,
        "planned_work_minutes": 0,
        "planned_class_minutes": 0,
        "blocks_done": 0,
        "blocks_partial": 0,
        "blocks_skipped": 0,
    }
    for day in timeutil.daterange(start, end):
        acc = per_day.get(day) or _DayAcc()
        counts = plan_counts(blocks_by_day.get(day, ()))
        log = logs.get(day)
        override = log["day_type_override"] if log is not None else None
        days.append(
            {
                "date": day,
                "raw_seconds": acc.raw,
                "effort_seconds": acc.effort,
                "by_category": acc.by_category,
                "record_count": len(acc.record_ids),
                "planned_work_minutes": counts["planned_work_minutes"],
                "planned_class_minutes": counts["planned_class_minutes"],
                "blocks_done": counts["blocks_done"],
                "blocks_partial": counts["blocks_partial"],
                "blocks_skipped": counts["blocks_skipped"],
                "day_type": planread.day_type(conn, day),
                "is_rest_day": override == "recovery",
                "is_future": day > today,
                "has_review": _has_review(log),
            }
        )
        totals["raw_seconds"] += acc.raw
        totals["effort_seconds"] += acc.effort
        totals["active_days"] += 1 if (acc.raw > 0 or acc.effort > 0) else 0
        for key in (
            "planned_work_minutes",
            "planned_class_minutes",
            "blocks_done",
            "blocks_partial",
            "blocks_skipped",
        ):
            totals[key] += counts[key]
        _merge_categories(totals_categories, acc.by_category)
        all_records |= acc.record_ids
    return {
        "start": start,
        "end": end,
        "timezone": tzname,
        "include_class": include_class,
        "category": category,
        "days": days,
        "totals": {**totals, "by_category": totals_categories, "record_count": len(all_records)},
    }


def block_stats(conn: sqlite3.Connection, block_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Actual raw/effort seconds and record count of the records linked to each block (all their time)."""
    stats = {
        block_id: {"actual_seconds": 0.0, "effort_seconds": 0.0, "record_count": 0} for block_id in block_ids
    }
    ids = tuple(block_ids)
    for offset in range(0, len(ids), 500):
        chunk = ids[offset : offset + 500]
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(
            "SELECT block_id, COUNT(*) AS n, "
            "SUM(CASE WHEN level != 'rest' THEN duration_seconds ELSE 0 END) AS raw, "
            "SUM(CASE WHEN level != 'rest' THEN duration_seconds * weight_snapshot ELSE 0 END) AS effort "
            f"FROM records WHERE deleted_at IS NULL AND block_id IN ({marks}) GROUP BY block_id",
            chunk,
        ).fetchall()
        for row in rows:
            stats[row["block_id"]] = {
                "actual_seconds": float(row["raw"] or 0.0),
                "effort_seconds": float(row["effort"] or 0.0),
                "record_count": int(row["n"]),
            }
    return stats


def _review(conn: sqlite3.Connection, date: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT done_text, blocked_text, tomorrow_text, focus_json FROM day_logs WHERE date = ?", (date,)
    ).fetchone()
    if row is None:
        return {
            "done_text": "",
            "blocked_text": "",
            "tomorrow_text": "",
            "focus_block_ids": [],
            "has_review": False,
        }
    return {
        "done_text": row["done_text"] or "",
        "blocked_text": row["blocked_text"] or "",
        "tomorrow_text": row["tomorrow_text"] or "",
        "focus_block_ids": json.loads(row["focus_json"] or "[]"),
        "has_review": _has_review(row),
    }


def day_detail(conn: sqlite3.Connection, date: str, include_class: bool | None = None) -> dict[str, Any]:
    """Everything behind one heatmap cell: plan, the day's slices of records, by-category time and the review.

    Records of a class are always listed; `counted` says whether the include_class switch lets them into the totals.
    """
    timeutil.parse_date(date)
    tzname = settings_service.timezone(conn)
    if include_class is None:
        include_class = settings_service.include_class_default(conn)
    lo, hi = _range_bounds(date, date, tzname)

    blocks = planread.list_blocks(conn, date, date)
    stats = block_stats(conn, [b["id"] for b in blocks])
    plan_blocks = [
        {
            "id": b["id"],
            "date": b["date"],
            "start_time": b["start_time"],
            "end_time": b["end_time"],
            "kind": b["kind"],
            "title": b["title"],
            "category": b["category"],
            "definition_of_done": b["definition_of_done"],
            "status": b["status"],
            "protected": b["protected"],
            "duration_minutes": b["duration_minutes"],
            **stats[b["id"]],
        }
        for b in blocks
    ]

    rows = _segment_rows(conn, lo, hi, None, True)
    slices: dict[str, dict[str, Any]] = {}
    for row in rows:
        for day, seconds in timeutil.split_by_local_date(row["seg_start"], row["seg_end"], tzname):
            if day != date:
                continue
            item = slices.setdefault(row["record_id"], {"seconds": 0.0, "raw": 0.0, "effort": 0.0})
            raw, effort = _contribution(row["level"], row["weight_snapshot"], seconds)
            item["seconds"] += seconds
            item["raw"] += raw
            item["effort"] += effort

    records: list[dict[str, Any]] = []
    acc = _DayAcc()
    if slices:
        ids = tuple(slices)
        marks = ",".join("?" * len(ids))
        found = conn.execute(
            "SELECT r.*, b.title AS block_title FROM records r LEFT JOIN plan_blocks b ON b.id = r.block_id "
            f"WHERE r.id IN ({marks}) ORDER BY r.start_utc, r.id",
            ids,
        ).fetchall()
        bounds = {
            r["record_id"]: (r["min_start"], r["max_end"])
            for r in conn.execute(
                "SELECT record_id, MIN(start_utc) AS min_start, MAX(end_utc) AS max_end "
                f"FROM record_segments WHERE record_id IN ({marks}) GROUP BY record_id",
                ids,
            )
        }
        for row in found:
            part = slices[row["id"]]
            counted = include_class or not row["is_class"]
            first, last = bounds.get(row["id"], (row["start_utc"], row["end_utc"]))
            records.append(
                {
                    "id": row["id"],
                    "block_id": row["block_id"],
                    "block_title": row["block_title"],
                    "title": row["title"],
                    "category": row["category"],
                    "level": row["level"],
                    "weight_snapshot": row["weight_snapshot"],
                    "source": row["source"],
                    "is_class": bool(row["is_class"]),
                    "tags": json.loads(row["tags_json"] or "[]"),
                    "note": row["note"],
                    "output_link": row["output_link"],
                    "start_utc": first,
                    "end_utc": last,
                    "local_start": local_point(timeutil.parse_utc(first), tzname),
                    "local_end": local_point(timeutil.parse_utc(last), tzname),
                    "seconds": part["seconds"],
                    "raw_seconds": part["raw"],
                    "effort_seconds": part["effort"],
                    "counted": counted,
                }
            )
            if counted:
                acc.add(row["id"], row["category"], part["raw"], part["effort"])

    counts = plan_counts(blocks)
    weekday = timeutil.weekday_of(date)
    log = _day_logs(conn, date, date).get(date)
    day_type = planread.day_type(conn, date)
    return {
        "date": date,
        "weekday": weekday,
        "weekday_label": DAY_LABELS[weekday],
        "timezone": tzname,
        "day_type": day_type,
        "day_type_label": DAY_TYPE_LABELS[day_type],
        "is_rest_day": bool(log is not None and log["day_type_override"] == "recovery"),
        "is_future": date > timeutil.local_today(tzname),
        "include_class": include_class,
        "plan_blocks": plan_blocks,
        "records": records,
        "by_category": acc.by_category,
        "completed_blocks": [b for b in plan_blocks if b["status"] == "done"],
        "partial_blocks": [b for b in plan_blocks if b["status"] == "partial"],
        "review": _review(conn, date),
        "totals": {
            "raw_seconds": acc.raw,
            "effort_seconds": acc.effort,
            "record_count": len(acc.record_ids),
            **counts,
        },
    }


def local_point(instant: datetime, tzname: str) -> dict[str, Any]:
    """A stored instant as local wall-clock; `fold` is present only when that local time occurs twice."""
    zone = timeutil.tz(tzname)
    local = instant.astimezone(zone)
    naive = local.replace(tzinfo=None)
    first = naive.replace(tzinfo=zone, fold=0).astimezone(timeutil.UTC)
    second = naive.replace(tzinfo=zone, fold=1).astimezone(timeutil.UTC)
    return {
        "date": local.date().isoformat(),
        "time": local.strftime("%H:%M"),
        "fold": local.fold if first != second else None,
    }
