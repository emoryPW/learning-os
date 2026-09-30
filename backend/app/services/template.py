"""Weekly template: the seed file, template sets (versioned by local effective date) and their slots.

Nothing about the default weekly plan lives in code: `seed/default_template.json` is loaded, validated and copied
into `template_sets` / `template_blocks` exactly once (idempotent). Later edits create NEW sets (never rewrite an
old one), so older weeks keep the template they were generated from.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
from pathlib import Path
from typing import Any

from .. import timeutil
from ..constants import (
    BLOCK_DEPTHS,
    BLOCK_KINDS,
    BUDGET_GROUPS,
    CATEGORY_KEYS,
    DAY_LABELS,
    MAX_TEXT_LEN,
    MAX_TITLE_LEN,
    WEEKDAY_KEYS,
)
from ..errors import AppError
from . import budget
from . import settings as settings_service

SEED_PATH = Path(__file__).resolve().parent.parent / "seed" / "default_template.json"
SLOT_KEY_RE = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
MAX_SLOT_KEY_LEN = 40
MAX_BUDGET_MINUTES = 7 * 24 * 60

SLOT_FIELDS = (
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
    "sort",
)


def _seed_error(message: str) -> AppError:
    return AppError(
        "template_seed_invalid",
        f"默认模板文件有问题：{message}",
        "请检查 backend/app/seed/default_template.json 的格式（说明见文件开头的 _comment 和 README）。",
        status=500,
        details={"path": str(SEED_PATH)},
    )


# --------------------------------------------------------------------------- seed file


def validate_slots(slots: list[dict[str, Any]], *, where: str = "模板") -> None:
    """Structural checks shared by the seed file and edited sets. Raises AppError with the offending slot named."""
    seen: set[str] = set()
    for slot in slots:
        key = slot.get("slot_key")
        if not isinstance(key, str) or not SLOT_KEY_RE.fullmatch(key) or len(key) > MAX_SLOT_KEY_LEN:
            raise _slot_error(where, f"时段编号 {key!r} 不合法（只能用字母、数字和连字符）。")
        if key in seen:
            raise _slot_error(where, f"时段编号 {key} 重复。")
        seen.add(key)
        if not isinstance(slot.get("weekday"), int) or not 0 <= slot["weekday"] <= 6:
            raise _slot_error(where, f"{key} 的星期不合法。")
        if slot.get("kind") not in BLOCK_KINDS:
            raise _slot_error(where, f"{key} 的类型 {slot.get('kind')!r} 不在 {', '.join(BLOCK_KINDS)} 中。")
        title = slot.get("title")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= MAX_TITLE_LEN:
            raise _slot_error(where, f"{key} 的标题必须是 1 到 {MAX_TITLE_LEN} 个字。")
        if slot["kind"] in ("work", "class") and slot.get("category") not in CATEGORY_KEYS:
            raise _slot_error(where, f"{key} 的类别 {slot.get('category')!r} 不在允许范围内。")
        if slot.get("category") is not None and slot["category"] not in CATEGORY_KEYS:
            raise _slot_error(where, f"{key} 的类别 {slot.get('category')!r} 不在允许范围内。")
        if slot.get("depth") is not None and slot["depth"] not in BLOCK_DEPTHS:
            raise _slot_error(where, f"{key} 的深度 {slot.get('depth')!r} 只能是 deep 或 regular。")
        done = slot.get("definition_of_done")
        if done is not None and (not isinstance(done, str) or len(done) > MAX_TEXT_LEN):
            raise _slot_error(where, f"{key} 的完成条件太长。")
        try:
            start = timeutil.minutes_of_day(slot["start_time"])
            end = timeutil.minutes_of_day(slot["end_time"])
        except (AppError, KeyError, TypeError):
            raise _slot_error(where, f"{key} 的时间必须是 24 小时制 HH:MM。") from None
        if end <= start:
            raise _slot_error(where, f"{key} 的结束时间必须晚于开始时间。")
    overlaps = find_slot_overlaps(slots)
    if overlaps:
        first, second = overlaps[0]
        raise _slot_error(
            where,
            f"{DAY_LABELS[first['weekday']]}的 {first['slot_key']}（{first['start_time']}–{first['end_time']}）"
            f"与 {second['slot_key']}（{second['start_time']}–{second['end_time']}）时间重叠。",
        )


def find_slot_overlaps(slots: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Overlapping pairs of non-flex slots on one weekday (adjacent slots do not overlap; flex yields, see below)."""
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for weekday in range(7):
        day = sorted(
            (s for s in slots if s["weekday"] == weekday and s["kind"] != "flex"),
            key=lambda s: (s["start_time"], s["end_time"], s["slot_key"]),
        )
        for index, first in enumerate(day):
            for second in day[index + 1 :]:
                if second["start_time"] >= first["end_time"]:
                    break
                pairs.append((first, second))
    return pairs


def _slot_error(where: str, message: str) -> AppError:
    return AppError(
        "template_invalid",
        f"{where}有问题：{message}",
        "请调整对应时段的时间或编号；相邻（结束时间等于下一段开始时间）不算重叠。",
        status=422,
        details={"where": where},
    )


def validate_budget(budget_map: Any, *, where: str = "预算") -> dict[str, int]:
    if not isinstance(budget_map, dict):
        raise _slot_error(where, "预算必须是 {类别: 分钟数} 的对象。")
    clean: dict[str, int] = {}
    for group, minutes in budget_map.items():
        if group not in BUDGET_GROUPS:
            raise _slot_error(
                where,
                f"预算类别 {group!r} 不存在（可用：{', '.join(BUDGET_GROUPS)}；AI 应用计入 personal_project）。",
            )
        if (
            isinstance(minutes, bool)
            or not isinstance(minutes, int)
            or not 0 <= minutes <= MAX_BUDGET_MINUTES
        ):
            raise _slot_error(where, f"{group} 的预算必须是 0 到 {MAX_BUDGET_MINUTES} 之间的整数分钟。")
        clean[group] = minutes
    return clean


def load_seed(path: Path | None = None) -> dict[str, Any]:
    """Read and validate the default template. Weekday keys become indexes; defaults are filled in."""
    path = path or SEED_PATH
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise _seed_error("找不到文件。") from None
    except (OSError, ValueError) as exc:
        raise _seed_error(f"无法读取或解析 JSON（{exc}）。") from None
    if not isinstance(raw, dict) or not isinstance(raw.get("blocks"), list):
        raise _seed_error("缺少 blocks 列表。")
    slots: list[dict[str, Any]] = []
    for index, item in enumerate(raw["blocks"]):
        if not isinstance(item, dict):
            raise _seed_error(f"blocks[{index}] 不是对象。")
        weekday_key = item.get("weekday")
        if weekday_key not in WEEKDAY_KEYS:
            raise _seed_error(f"blocks[{index}] 的 weekday 必须是 {', '.join(WEEKDAY_KEYS)} 之一。")
        slot = {name: item.get(name) for name in SLOT_FIELDS}
        slot["weekday"] = WEEKDAY_KEYS.index(weekday_key)
        slot["protected"] = bool(item.get("protected", item.get("kind") == "class"))
        slot["sort"] = int(item.get("sort") or (index + 1) * 10)
        slots.append(slot)
    try:
        validate_slots(slots, where="默认模板")
        budget_map = validate_budget(raw.get("budget_minutes_per_week"), where="默认模板预算")
    except AppError as exc:
        raise _seed_error(exc.message) from None
    stable = raw.get("stable_phase")
    if stable is not None:
        if (
            not isinstance(stable, dict)
            or not isinstance(stable.get("set"), dict)
            or not stable.get("slot_key")
        ):
            raise _seed_error("stable_phase 需要 slot_key 和 set。")
        if stable["slot_key"] not in {s["slot_key"] for s in slots}:
            raise _seed_error(f"stable_phase 指向的时段 {stable['slot_key']} 不存在。")
    return {
        "label": str(raw.get("label") or "默认周模板"),
        "budget": budget_map,
        "slots": normalize_flex(slots),
        "stable_phase": stable,
    }


# --------------------------------------------------------------------------- sets


def _row_to_slot(row: sqlite3.Row) -> dict[str, Any]:
    slot = {name: row[name] for name in SLOT_FIELDS}
    slot["protected"] = bool(slot["protected"])
    slot["duration_minutes"] = timeutil.minutes_of_day(slot["end_time"]) - timeutil.minutes_of_day(
        slot["start_time"]
    )
    return slot


def _row_to_set(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "effective_from": row["effective_from"],
        "active": bool(row["active"]),
        "budget": json.loads(row["budget_json"]),
        "timezone": row["timezone"],
        "label": row["label"],
        "created_version": row["created_version"],
        "created_at": row["created_at"],
    }


def new_set_id() -> str:
    return f"ts_{secrets.token_hex(6)}"


def set_blocks(conn: sqlite3.Connection, set_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM template_blocks WHERE set_id = ? ORDER BY weekday, start_time, sort, slot_key",
        (set_id,),
    ).fetchall()
    return [_row_to_slot(r) for r in rows]


def get_set(conn: sqlite3.Connection, set_id: str, *, with_blocks: bool = True) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM template_sets WHERE id = ?", (set_id,)).fetchone()
    if row is None:
        return None
    result = _row_to_set(row)
    if with_blocks:
        result["blocks"] = set_blocks(conn, set_id)
    return result


def list_sets(conn: sqlite3.Connection, *, active_only: bool = False) -> list[dict[str, Any]]:
    """Sets ordered by effective date (oldest first); inactive (superseded/undone) sets included unless asked."""
    sql = "SELECT * FROM template_sets"
    if active_only:
        sql += " WHERE active = 1"
    sql += " ORDER BY effective_from, COALESCE(created_version, 0), created_at, id"
    return [_row_to_set(r) for r in conn.execute(sql)]


def active_set_for(
    conn: sqlite3.Connection, date: str, sets: list[dict[str, Any]] | None = None
) -> dict[str, Any] | None:
    """The active set with the greatest effective_from <= date (None when no set applies yet)."""
    candidates = sets if sets is not None else list_sets(conn, active_only=True)
    chosen = None
    for tset in candidates:
        if tset["active"] and tset["effective_from"] <= date:
            chosen = tset
    return chosen


def next_effective_after(conn: sqlite3.Connection, date: str) -> str | None:
    """Smallest effective_from among active sets that is strictly after `date`."""
    row = conn.execute(
        "SELECT MIN(effective_from) FROM template_sets WHERE active = 1 AND effective_from > ?", (date,)
    ).fetchone()
    return row[0]


def create_set(
    conn: sqlite3.Connection,
    *,
    effective_from: str,
    budget_map: dict[str, int],
    slots: list[dict[str, Any]],
    label: str | None,
    created_version: int | None,
    now_str: str | None = None,
    set_id: str | None = None,
    tzname: str | None = None,
) -> str:
    timeutil.parse_date(effective_from)
    validate_slots(slots, where="模板")
    set_id = set_id or new_set_id()
    stamp = now_str or timeutil.now_utc_str()
    conn.execute(
        "INSERT INTO template_sets(id, effective_from, active, budget_json, timezone, label, created_version, "
        "created_at) VALUES (?,?,?,?,?,?,?,?)",
        (
            set_id,
            effective_from,
            1,
            json.dumps(budget_map, ensure_ascii=False, sort_keys=True),
            tzname or settings_service.timezone(conn),
            label,
            created_version,
            stamp,
        ),
    )
    for slot in slots:
        conn.execute(
            "INSERT INTO template_blocks(id, set_id, slot_key, weekday, start_time, end_time, kind, title, "
            "category, definition_of_done, depth, protected, course_code, location, note, sort) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"tb_{set_id[3:]}_{slot['slot_key']}",
                set_id,
                slot["slot_key"],
                slot["weekday"],
                slot["start_time"],
                slot["end_time"],
                slot["kind"],
                slot["title"].strip(),
                slot.get("category"),
                slot.get("definition_of_done"),
                slot.get("depth"),
                1 if slot.get("protected") else 0,
                slot.get("course_code"),
                slot.get("location"),
                slot.get("note"),
                int(slot.get("sort") or 0),
            ),
        )
    return set_id


def ensure_default_template(
    conn: sqlite3.Connection, effective_from: str, *, created_version: int | None = None
) -> str:
    """Create the seeded template set once. Returns its id; calling it again (init, restart) changes nothing.

    Idempotence key: *any* template set already exists. The first set found (oldest effective date) is returned.
    """
    existing = conn.execute(
        "SELECT id FROM template_sets ORDER BY effective_from, created_at, id LIMIT 1"
    ).fetchone()
    if existing is not None:
        return str(existing["id"])
    seed = load_seed()
    return create_set(
        conn,
        effective_from=effective_from,
        budget_map=seed["budget"],
        slots=seed["slots"],
        label=seed["label"],
        created_version=created_version,
        set_id="ts_default",
    )


def stable_phase_definition() -> dict[str, Any]:
    """The 'enter stable phase' edit, as data from the seed file (slot_key, set{...}, reason)."""
    stable = load_seed().get("stable_phase")
    if not stable:
        raise AppError(
            "stable_phase_missing",
            "默认模板文件里没有定义「进入稳定阶段」的调整。",
            "请在 default_template.json 中添加 stable_phase（slot_key、set、reason）。",
            status=500,
        )
    return stable


# --------------------------------------------------------------------------- flex normalisation


def subtract_intervals(start: int, end: int, others: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """[start, end) minus the union of `others`, as ordered non-empty pieces (minutes of day)."""
    pieces = [(start, end)]
    for o_start, o_end in sorted(others):
        next_pieces: list[tuple[int, int]] = []
        for p_start, p_end in pieces:
            if o_end <= p_start or o_start >= p_end:
                next_pieces.append((p_start, p_end))
                continue
            if p_start < o_start:
                next_pieces.append((p_start, o_start))
            if o_end < p_end:
                next_pieces.append((o_end, p_end))
        pieces = next_pieces
    return [p for p in pieces if p[1] > p[0]]


def hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def normalize_flex(slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Make flex capacity yield to concrete slots so a template never double counts time.

    Edge overlaps shorten the flex slot, full cover drops it, a slot in the middle splits it (the remainder gets
    the key `<slot_key>-r<n>`). Slots that do not overlap anything are returned unchanged.
    """
    result: list[dict[str, Any]] = []
    taken = {s["slot_key"] for s in slots}
    kept_flex: dict[int, list[tuple[int, int]]] = {}
    for slot in slots:
        if slot["kind"] != "flex":
            result.append(slot)
            continue
        others = [
            (timeutil.minutes_of_day(o["start_time"]), timeutil.minutes_of_day(o["end_time"]))
            for o in slots
            if o["weekday"] == slot["weekday"] and o["kind"] != "flex"
        ] + kept_flex.setdefault(slot["weekday"], [])
        start, end = timeutil.minutes_of_day(slot["start_time"]), timeutil.minutes_of_day(slot["end_time"])
        pieces = subtract_intervals(start, end, others)
        kept_flex[slot["weekday"]].extend(pieces)
        if pieces == [(start, end)]:
            result.append(slot)
            continue
        for index, (p_start, p_end) in enumerate(pieces):
            piece = dict(slot)
            piece["start_time"], piece["end_time"] = hhmm(p_start), hhmm(p_end)
            if index > 0:
                n = 1
                while f"{slot['slot_key']}-r{n}" in taken:
                    n += 1
                piece["slot_key"] = f"{slot['slot_key']}-r{n}"
                taken.add(piece["slot_key"])
                piece["sort"] = int(slot.get("sort") or 0) + index
            result.append(piece)
    return result


# --------------------------------------------------------------------------- read view


def template_view(conn: sqlite3.Connection, resolved_for: str | None = None) -> dict[str, Any]:
    """All sets with their slots, budgets and one-week totals, plus the set resolved for a date.

    Default date: today, or the plan start date while the plan has not started yet.
    """
    tzname = settings_service.timezone(conn)
    plan = settings_service.get(conn, "plan")
    date = resolved_for or timeutil.local_today(tzname)
    if resolved_for is None and isinstance(plan, dict) and plan.get("start_date", "") > date:
        date = plan["start_date"]  # before the plan starts, show the set that will govern its first day
    sets = list_sets(conn)
    active = active_set_for(conn, date, [s for s in sets if s["active"]])
    out_sets = []
    for tset in sets:
        blocks = set_blocks(conn, tset["id"])
        out_sets.append(
            {
                **tset,
                "blocks": [{**b, "weekday_label": DAY_LABELS[b["weekday"]]} for b in blocks],
                "totals": budget.template_weekly_report(blocks, tset["budget"]),
            }
        )
    return {
        "resolved_for": date,
        "active_set_id": active["id"] if active else None,
        "sets": out_sets,
    }
