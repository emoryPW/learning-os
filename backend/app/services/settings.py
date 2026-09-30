"""Key/value settings stored as JSON in the `settings` table.

Unset keys fall back to constants.DEFAULT_SETTINGS (deep copies), so a fresh database needs no seeding.
Internal keys written by other services (e.g. 'plan', 'course_range') live in the same table.
`set` audits every real change; call it inside db.tx so the write and its audit row commit together.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable, Iterable
from typing import Any

from .. import timeutil
from ..constants import DEFAULT_EFFORT_LEVELS, DEFAULT_SETTINGS, EFFORT_LEVEL_KEYS, default_setting
from ..errors import AppError
from . import audit

_MISSING = object()

# Shared by PUT /settings and the backup check (validate_value) so the two cannot drift apart.
LABEL_MAX_LEN = 20
WEIGHT_MIN = 0
WEIGHT_MAX = 2
STALE_MINUTES_MIN = 5
STALE_MINUTES_MAX = 240
REST_WEIGHT_MESSAGE = "「休息/纯等待」的权重固定为 0，不能修改。"

MAX_GOALS_BYTES = 16 * 1024
MAX_GOALS_DEPTH = 4
MAX_GOALS_STRING = 2000
MAX_GOALS_LIST = 50
MAX_GOALS_KEYS = 30
MAX_GOALS_KEY_LEN = 60


def check_timezone(value: str) -> str:
    if not timeutil.is_valid_timezone(value):
        raise ValueError("不认识的时区，请使用 IANA 时区名称，例如 America/Chicago。")
    return value


def check_label(value: str) -> str:
    value = value.strip()
    if not 1 <= len(value) <= LABEL_MAX_LEN:
        raise ValueError(f"名称不能为空，且不能超过 {LABEL_MAX_LEN} 个字。")
    return value


def check_weight(value: float) -> float:
    if not WEIGHT_MIN <= value <= WEIGHT_MAX:  # also False for NaN
        raise ValueError(f"权重必须在 {WEIGHT_MIN} 到 {WEIGHT_MAX} 之间。")
    return value


def check_level_names(names: Iterable[str]) -> None:
    unknown = [k for k in names if k not in EFFORT_LEVEL_KEYS]
    if unknown:
        raise ValueError(
            f"投入等级只有 {', '.join(EFFORT_LEVEL_KEYS)}，不能新增或改名：{', '.join(map(str, unknown))}。"
        )


def check_rest_weight(value: float) -> None:
    if value != 0:
        raise ValueError(REST_WEIGHT_MESSAGE)


def check_day_window(start: str, end: str) -> None:
    try:
        first, last = timeutil.minutes_of_day(start), timeutil.minutes_of_day(end)
    except AppError as exc:
        raise ValueError("时间格式应为 24 小时制 HH:MM，例如 09:00。") from exc
    if first >= last:
        raise ValueError("窗口的开始时间必须早于结束时间。")


def check_stale_minutes(value: int) -> int:
    if not STALE_MINUTES_MIN <= value <= STALE_MINUTES_MAX:
        raise ValueError(f"必须是 {STALE_MINUTES_MIN} 到 {STALE_MINUTES_MAX} 之间的整数分钟。")
    return value


def _check_goal_value(value: Any, depth: int = 0) -> None:
    if depth > MAX_GOALS_DEPTH:
        raise ValueError(f"目标的嵌套层数不能超过 {MAX_GOALS_DEPTH} 层。")
    if isinstance(value, dict):
        if len(value) > MAX_GOALS_KEYS:
            raise ValueError(f"单个对象最多 {MAX_GOALS_KEYS} 个字段。")
        for key, item in value.items():
            if not isinstance(key, str) or not 1 <= len(key) <= MAX_GOALS_KEY_LEN:
                raise ValueError(f"字段名必须是 1 到 {MAX_GOALS_KEY_LEN} 个字符的文本。")
            _check_goal_value(item, depth + 1)
    elif isinstance(value, list):
        if len(value) > MAX_GOALS_LIST:
            raise ValueError(f"单个列表最多 {MAX_GOALS_LIST} 项。")
        for item in value:
            _check_goal_value(item, depth + 1)
    elif isinstance(value, str):
        if len(value) > MAX_GOALS_STRING:
            raise ValueError(f"单段文字不能超过 {MAX_GOALS_STRING} 个字符。")
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("数字必须是有限的。")
    elif value is not None and not isinstance(value, bool | int):
        raise ValueError("只支持文本、数字、布尔值、列表和对象。")


def check_goals(value: dict[str, Any]) -> dict[str, Any]:
    _check_goal_value(value)
    if len(json.dumps(value, ensure_ascii=False)) > MAX_GOALS_BYTES:
        raise ValueError(f"目标内容太长，请精简到 {MAX_GOALS_BYTES // 1024} KB 以内。")
    return value


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _shown(value: Any, limit: int = 40) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _cause(exc: ValueError) -> str:
    return str(exc).rstrip("。")


def _validate_timezone(value: Any) -> None:
    if not isinstance(value, str):
        raise ValueError(f"时区必须是文本，例如 America/Chicago（实际为 {_shown(value)}）。")
    check_timezone(value)


def _validate_effort_levels(value: Any) -> None:
    if not isinstance(value, dict):
        raise ValueError('应为对象，形如 {"deep": {"label": "深度投入", "weight": 1.0}, ...}。')
    check_level_names(value)
    for level, item in value.items():
        if not isinstance(item, dict):
            raise ValueError(f"{level} 应为 {{label, weight}} 对象（实际为 {_shown(item)}）。")
        extra = sorted(frozenset(item) - {"label", "weight"})
        if extra:
            raise ValueError(f"{level} 含有不认识的字段：{', '.join(extra)}；只能有 label 和 weight。")
        if "label" in item:
            label = item["label"]
            if not isinstance(label, str):
                raise ValueError(f"{level} 的名称必须是文本（实际为 {_shown(label)}）。")
            try:
                check_label(label)
            except ValueError as exc:
                raise ValueError(f"{level}：{_cause(exc)}（实际为 {_shown(label)}）。") from None
        if "weight" in item:
            weight = item["weight"]
            if not _is_number(weight):
                raise ValueError(
                    f"{level} 的权重必须是 {WEIGHT_MIN} 到 {WEIGHT_MAX} 之间的数字（实际为 {_shown(weight)}）。"
                )
            try:
                check_weight(weight)
                if level == "rest":
                    check_rest_weight(weight)
            except ValueError as exc:
                raise ValueError(f"{level}：{_cause(exc)}（实际为 {_shown(weight)}）。") from None


def _validate_day_window(value: Any) -> None:
    if not isinstance(value, dict) or frozenset(value) != {"start", "end"}:
        raise ValueError('应为 {"start": "HH:MM", "end": "HH:MM"}，两项都要有。')
    start, end = value["start"], value["end"]
    if not isinstance(start, str) or not isinstance(end, str):
        raise ValueError(f"start 和 end 都必须是 HH:MM 文本（实际为 {_shown(start)}、{_shown(end)}）。")
    try:
        check_day_window(start, end)
    except ValueError as exc:
        raise ValueError(f"{_cause(exc)}（实际为 {start}–{end}）。") from None


def _validate_stale_minutes(value: Any) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(
            f"必须是 {STALE_MINUTES_MIN} 到 {STALE_MINUTES_MAX} 之间的整数分钟（实际为 {_shown(value)}）。"
        )
    try:
        check_stale_minutes(value)
    except ValueError as exc:
        raise ValueError(f"{_cause(exc)}（实际为 {value}）。") from None


def _validate_bool(value: Any) -> None:
    if not isinstance(value, bool):
        raise ValueError(f"必须是 true 或 false（实际为 {_shown(value)}）。")


def _validate_course_range(value: Any) -> None:
    if not isinstance(value, dict):
        raise ValueError("应为 {valid_from, valid_until, confirmed} 对象。")
    extra = sorted(frozenset(value) - {"valid_from", "valid_until", "confirmed"})
    if extra:
        raise ValueError(f"含有不认识的字段：{', '.join(extra)}。")
    for name in ("valid_from", "valid_until"):
        if value.get(name) is not None:
            try:
                timeutil.parse_date(value[name])
            except AppError:
                raise ValueError(
                    f"{name} 必须是 YYYY-MM-DD 日期或 null（实际为 {_shown(value[name])}）。"
                ) from None
    if "confirmed" in value:
        _validate_bool(value["confirmed"])
    lo, hi = value.get("valid_from"), value.get("valid_until")
    if lo is not None and hi is not None and hi < lo:
        raise ValueError(f"课程结束日期 {hi} 早于开始日期 {lo}。")


def _validate_plan_marker(value: Any) -> None:
    if not isinstance(value, dict) or "start_date" not in value:
        raise ValueError("应为含有 start_date 的对象：{start_date, weeks, horizon_end}。")
    for name in ("start_date", "horizon_end"):
        if name in value:
            try:
                timeutil.parse_date(value[name])
            except AppError:
                raise ValueError(f"{name} 必须是 YYYY-MM-DD 日期（实际为 {_shown(value[name])}）。") from None
    if "weeks" in value:
        weeks = value["weeks"]
        if isinstance(weeks, bool) or not isinstance(weeks, int) or not 1 <= weeks <= 52:
            raise ValueError(f"weeks 必须是 1 到 52 之间的整数（实际为 {_shown(weeks)}）。")
    if "horizon_end" in value and value["horizon_end"] < value["start_date"]:
        raise ValueError(f"计划结束日 {value['horizon_end']} 早于开始日 {value['start_date']}。")


def _validate_goals(value: Any) -> None:
    if not isinstance(value, dict):
        raise ValueError('应为对象，例如 {"targets": [...]}。')
    check_goals(value)


_VALIDATORS: dict[str, Callable[[Any], None]] = {
    "timezone": _validate_timezone,
    "effort_levels": _validate_effort_levels,
    "day_window": _validate_day_window,
    "timer_stale_minutes": _validate_stale_minutes,
    "include_class_default": _validate_bool,
    "course_range": _validate_course_range,
    "goals": _validate_goals,
    "plan": _validate_plan_marker,
}


def validate_value(key: str, value: Any) -> str | None:
    """Why `value` cannot be stored under the user-facing setting `key` (zh-CN, states the rule), else None.

    Applies the same rules PUT /settings enforces, to a value in its stored (fully merged) form.
    Keys without a rule are not judged here.
    """
    checker = _VALIDATORS.get(key)
    if checker is None:
        return None
    try:
        checker(value)
    except ValueError as exc:
        return str(exc)
    return None


def _stored(conn: sqlite3.Connection, key: str) -> Any:
    row = conn.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
    return _MISSING if row is None else json.loads(row["value_json"])


def has(conn: sqlite3.Connection, key: str) -> bool:
    return conn.execute("SELECT 1 FROM settings WHERE key = ?", (key,)).fetchone() is not None


def get(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    """Stored value, else `default` when given, else the built-in default, else None."""
    value = _stored(conn, key)
    if value is not _MISSING:
        return value
    if default is not None:
        return default
    return default_setting(key) if key in DEFAULT_SETTINGS else None


def set(conn: sqlite3.Connection, key: str, value: Any, actor: str = "user") -> bool:  # noqa: A001
    """Upsert one setting and audit it. Returns False (and writes nothing) when the value is unchanged."""
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    before = _stored(conn, key)
    normalized = json.loads(encoded)
    if before is not _MISSING and before == normalized:
        return False
    conn.execute(
        "INSERT INTO settings(key, value_json, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
        (key, encoded, timeutil.now_utc_str()),
    )
    audit.log(
        conn,
        "setting",
        key,
        "update" if before is not _MISSING else "create",
        actor,
        before=None if before is _MISSING else before,
        after=normalized,
    )
    return True


def all(conn: sqlite3.Connection) -> dict[str, Any]:  # noqa: A001
    """Defaults overlaid with every stored key (including internal ones such as 'plan')."""
    merged = {k: default_setting(k) for k in DEFAULT_SETTINGS}
    for row in conn.execute("SELECT key, value_json FROM settings"):
        merged[row["key"]] = json.loads(row["value_json"])
    return merged


# --------------------------------------------------------------------------- typed getters


def timezone(conn: sqlite3.Connection) -> str:
    value = get(conn, "timezone")
    return (
        value
        if isinstance(value, str) and timeutil.is_valid_timezone(value)
        else DEFAULT_SETTINGS["timezone"]
    )


def effort_levels(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """{'deep': {'label': str, 'weight': float}, ...} with every level present; 'rest' weight is always 0."""
    stored = get(conn, "effort_levels")
    stored = stored if isinstance(stored, dict) else {}
    levels: dict[str, dict[str, Any]] = {}
    for key, default in DEFAULT_EFFORT_LEVELS.items():
        current = stored.get(key) if isinstance(stored.get(key), dict) else {}
        weight = current.get("weight", default["weight"])
        levels[key] = {
            "label": str(current.get("label") or default["label"]),
            # a weight PUT /settings would refuse (text, NaN, out of range) is never used
            "weight": float(weight)
            if _is_number(weight) and WEIGHT_MIN <= weight <= WEIGHT_MAX
            else float(default["weight"]),
        }
    levels["rest"]["weight"] = 0.0
    return levels


def day_window(conn: sqlite3.Connection) -> dict[str, str]:
    stored = get(conn, "day_window")
    base = default_setting("day_window")
    if isinstance(stored, dict):
        merged = {**base, **{k: stored[k] for k in ("start", "end") if isinstance(stored.get(k), str)}}
        try:
            check_day_window(merged["start"], merged["end"])
        except ValueError:
            return base
        return merged
    return base


def timer_stale_minutes(conn: sqlite3.Connection) -> int:
    value = get(conn, "timer_stale_minutes")
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool)
        else DEFAULT_SETTINGS["timer_stale_minutes"]
    )


def course_range(conn: sqlite3.Connection) -> dict[str, Any]:
    """{'valid_from': str|None, 'valid_until': str|None, 'confirmed': bool}"""
    stored = get(conn, "course_range")
    base = default_setting("course_range")
    if isinstance(stored, dict):
        base.update({k: stored[k] for k in base if k in stored})
    base["confirmed"] = bool(base["confirmed"])
    return base


def goals(conn: sqlite3.Connection) -> dict[str, Any]:
    value = get(conn, "goals")
    return value if isinstance(value, dict) else default_setting("goals")


def include_class_default(conn: sqlite3.Connection) -> bool:
    value = get(conn, "include_class_default")
    return value if isinstance(value, bool) else True
