"""Clock, UTC string codec and timezone helpers.

Instants are aware datetimes in code and fixed-width UTC strings (YYYY-MM-DDTHH:MM:SS.ffffffZ) in the database.
Local dates are 'YYYY-MM-DD', local wall-clock times 'HH:MM', both interpreted in an IANA timezone.
Nothing here hard-codes a UTC offset: daylight saving comes from the tz database.
"""

from __future__ import annotations

import re
import zoneinfo
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from types import TracebackType
from typing import Any
from zoneinfo import ZoneInfo

from .constants import MAX_RANGE_DAYS
from .errors import AppError

UTC = UTC

# ASCII digits only and always fullmatch(): `\d` matches any Unicode digit ("1٤:00") and `$` matches before a
# trailing newline. Either would let a look-alike string be stored and break string-ordered overlap checks.
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME_RE = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
_UTC_STR_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z")

_clock: dict[str, datetime | None] = {"frozen": None}


# --------------------------------------------------------------------------- clock


def utcnow() -> datetime:
    """Current instant as an aware UTC datetime. Services must use this, never datetime.now()."""
    frozen = _clock["frozen"]
    return frozen if frozen is not None else datetime.now(UTC)


def _coerce_instant(value: datetime | str) -> datetime:
    if isinstance(value, str):
        return parse_utc(value)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("冻结时钟需要带时区的 datetime。")
    return value.astimezone(UTC)


class freeze:  # noqa: N801 - used as `with freeze(dt):` / `f = freeze(dt); f.advance(...)`
    """Freeze utcnow(). Takes effect immediately; use as a context manager or call .stop().

    f = freeze(dt); f.set(dt2); f.advance(minutes=5)   # move the frozen clock (for timer tests)
    """

    def __init__(self, dt: datetime | str) -> None:
        self._previous = _clock["frozen"]
        _clock["frozen"] = _coerce_instant(dt)

    def set(self, dt: datetime | str) -> None:
        _clock["frozen"] = _coerce_instant(dt)

    def advance(self, **delta: float) -> datetime:
        current = _clock["frozen"]
        if current is None:
            raise RuntimeError("时钟未冻结。")
        _clock["frozen"] = current + timedelta(**delta)
        return _clock["frozen"]

    def stop(self) -> None:
        _clock["frozen"] = self._previous

    def __enter__(self) -> freeze:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.stop()


def unfreeze() -> None:
    _clock["frozen"] = None


# --------------------------------------------------------------------------- UTC string codec


def to_utc_str(dt: datetime) -> str:
    """Aware datetime -> fixed-width UTC string. String order equals time order."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("需要带时区的 datetime，不能使用无时区的本地时间。")
    u = dt.astimezone(UTC)
    return f"{u.year:04d}-{u.month:02d}-{u.day:02d}T{u.hour:02d}:{u.minute:02d}:{u.second:02d}.{u.microsecond:06d}Z"


def parse_utc(s: str) -> datetime:
    """Parse an ISO-8601 timestamp that carries 'Z' or an offset; returns an aware UTC datetime."""
    if not isinstance(s, str) or len(s) > 40 or not s.isascii():
        raise ValueError(f"不是合法的 UTC 时间戳：{s!r}")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise ValueError(f"不是合法的 UTC 时间戳：{s!r}") from None
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"时间戳缺少 'Z' 或时区偏移：{s!r}")
    try:
        return dt.astimezone(UTC)
    except OverflowError:  # e.g. 0001-01-01T00:00:00+05:00 has no UTC representation
        raise ValueError(f"时间戳超出可表示的范围：{s!r}") from None


def is_utc_str(s: Any) -> bool:
    """True only for the canonical fixed-width format that to_utc_str produces."""
    if not isinstance(s, str) or not _UTC_STR_RE.fullmatch(s):
        return False
    try:
        parse_utc(s)
    except ValueError:
        return False
    return True


def now_utc_str() -> str:
    return to_utc_str(utcnow())


# --------------------------------------------------------------------------- timezones


@lru_cache(maxsize=1)
def _available_timezones() -> frozenset[str]:
    return frozenset(zoneinfo.available_timezones())


def is_valid_timezone(name: Any) -> bool:
    return isinstance(name, str) and name in _available_timezones()


@lru_cache(maxsize=64)
def _load_tz(name: str) -> ZoneInfo:
    return ZoneInfo(name)


def tz(name: str) -> ZoneInfo:
    if not is_valid_timezone(name):
        raise AppError(
            "invalid_timezone",
            f"不认识的时区：{name!r}。",
            "请使用 IANA 时区名称，例如 America/Chicago。",
            status=422,
            details={"timezone": name if isinstance(name, str) else None},
        )
    return _load_tz(name)


def utc_to_local(dt: datetime, tzname: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("需要带时区的 datetime。")
    return dt.astimezone(tz(tzname))


def local_today(tzname: str) -> str:
    return utc_to_local(utcnow(), tzname).date().isoformat()


# --------------------------------------------------------------------------- local dates / times


def _out_of_calendar(date_str: str) -> AppError:
    return AppError(
        "invalid_date",
        f"日期 {date_str} 太接近日历的边界，无法计算。",
        "请使用正常范围内的日期，例如 2027-01-04。",
        status=422,
        details={"value": date_str},
    )


def parse_date(s: str) -> date:
    if not isinstance(s, str) or not _DATE_RE.fullmatch(s):
        raise AppError(
            "invalid_date",
            f"日期格式不正确：{s!r}。",
            "请使用 YYYY-MM-DD，例如 2027-01-04。",
            status=422,
            details={"value": s if isinstance(s, str) else None},
        )
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise AppError(
            "invalid_date",
            f"日期不存在：{s}。",
            "请检查年月日是否正确。",
            status=422,
            details={"value": s},
        ) from None


def parse_hhmm(s: str) -> time:
    if not isinstance(s, str):
        raise AppError(
            "invalid_time", f"时间格式不正确：{s!r}。", "请使用 24 小时制 HH:MM，例如 09:30。", status=422
        )
    m = _TIME_RE.fullmatch(s)
    if not m:
        raise AppError(
            "invalid_time",
            f"时间格式不正确：{s!r}。",
            "请使用 24 小时制 HH:MM，例如 09:30。",
            status=422,
            details={"value": s},
        )
    return time(int(m.group(1)), int(m.group(2)))


def minutes_of_day(hhmm: str) -> int:
    t = parse_hhmm(hhmm)
    return t.hour * 60 + t.minute


def add_days(date_str: str, n: int) -> str:
    try:
        return (parse_date(date_str) + timedelta(days=n)).isoformat()
    except OverflowError:
        raise _out_of_calendar(date_str) from None


def weekday_of(date_str: str) -> int:
    """0 = Monday .. 6 = Sunday."""
    return parse_date(date_str).weekday()


def week_start(date_str: str) -> str:
    d = parse_date(date_str)
    return (d - timedelta(days=d.weekday())).isoformat()


def daterange(start: str, end: str) -> list[str]:
    """Inclusive on both ends; empty when end < start."""
    s, e = parse_date(start), parse_date(end)
    return [(s + timedelta(days=i)).isoformat() for i in range((e - s).days + 1)]


def check_range(start: str, end: str, max_days: int = MAX_RANGE_DAYS) -> tuple[str, str]:
    """Validate an inclusive date range for a query. Returns the normalized (start, end)."""
    s, e = parse_date(start), parse_date(end)
    if e < s:
        raise AppError(
            "invalid_range",
            f"结束日期 {end} 早于开始日期 {start}。",
            "请把开始日期设为不晚于结束日期。",
            status=422,
            details={"start": start, "end": end},
        )
    days = (e - s).days + 1
    if days > max_days:
        raise AppError(
            "range_too_large",
            f"查询范围 {days} 天，超过上限 {max_days} 天。",
            f"请缩小日期范围到 {max_days} 天以内，或分多次查询。",
            status=422,
            details={"start": start, "end": end, "days": days, "max_days": max_days},
        )
    return s.isoformat(), e.isoformat()


# --------------------------------------------------------------------------- local <-> UTC


def _fold_arg(fold: int | None) -> int | None:
    if fold is None or fold in (0, 1):
        return fold
    raise ValueError("fold 只能是 None、0（第一次出现）或 1（第二次出现）。")


def local_to_utc(date_str: str, time_str: str, tzname: str, fold: int | None = None) -> datetime:
    """Local wall-clock -> aware UTC datetime.

    Raises AppError('nonexistent_local_time') for a spring-forward gap and AppError('ambiguous_local_time')
    for a fall-back overlap unless fold (0 = first occurrence, 1 = second) is given. Never guesses.
    """
    fold = _fold_arg(fold)
    zone = tz(tzname)
    d, t = parse_date(date_str), parse_hhmm(time_str)
    naive = datetime.combine(d, t)
    first = naive.replace(tzinfo=zone, fold=0)
    second = naive.replace(tzinfo=zone, fold=1)
    utc_first, utc_second = first.astimezone(UTC), second.astimezone(UTC)
    if utc_first.astimezone(zone).replace(tzinfo=None) != naive:
        raise AppError(
            "nonexistent_local_time",
            f"{date_str} {time_str}（{tzname}）在夏令时开始的当天并不存在（时钟从 02:00 直接跳到 03:00）。",
            "请改用存在的时刻（例如 03:00 或更晚，或 01:59 及更早）；应用不会替你猜测。",
            status=422,
            details={"date": date_str, "time": time_str, "timezone": tzname},
        )
    if utc_first != utc_second and fold is None:
        raise AppError(
            "ambiguous_local_time",
            f"{date_str} {time_str}（{tzname}）在夏令时结束的当天出现了两次。",
            "请明确选择：fold=0 表示第一次出现（夏令时），fold=1 表示第二次出现（标准时间）。",
            status=422,
            details={
                "date": date_str,
                "time": time_str,
                "timezone": tzname,
                "first_utc": to_utc_str(utc_first),
                "second_utc": to_utc_str(utc_second),
            },
        )
    return utc_second if fold == 1 else utc_first


def dst_change_dates(start: str, end: str, tzname: str) -> list[str]:
    """Local dates in [start, end] on which the UTC offset changes (a DST start or end). Empty when end < start."""
    zone = tz(tzname)
    day, last = parse_date(start), parse_date(end)
    found: list[str] = []
    if last < day:
        return found
    before = datetime.combine(day, time(0, 0), tzinfo=zone).utcoffset()
    while day <= last:
        after = datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=zone).utcoffset()
        if after != before:
            found.append(day.isoformat())
        before = after
        day += timedelta(days=1)
    return found


def local_day_start_utc(date_str: str, tzname: str) -> datetime:
    """The first instant of a local calendar date (00:00, or the first valid time if midnight is skipped)."""
    zone = tz(tzname)
    naive = datetime.combine(parse_date(date_str), time(0, 0))
    try:
        return naive.replace(tzinfo=zone, fold=0).astimezone(UTC)
    except OverflowError:
        raise _out_of_calendar(date_str) from None


def local_day_bounds(date_str: str, tzname: str) -> tuple[datetime, datetime]:
    """[start, end) UTC instants of a local date. Its length is 23, 24 or 25 hours across DST changes."""
    return local_day_start_utc(date_str, tzname), local_day_start_utc(add_days(date_str, 1), tzname)


def split_by_local_date(start: datetime | str, end: datetime | str, tzname: str) -> list[tuple[str, float]]:
    """Split [start, end) at local midnights of tzname -> [(local_date, seconds)], in chronological order."""
    zone = tz(tzname)
    s = parse_utc(start) if isinstance(start, str) else start
    e = parse_utc(end) if isinstance(end, str) else end
    if s.tzinfo is None or e.tzinfo is None:
        raise ValueError("需要带时区的 datetime。")
    s, e = s.astimezone(UTC), e.astimezone(UTC)
    if e < s:
        raise ValueError("结束时间早于开始时间。")
    parts: list[tuple[str, float]] = []
    cursor = s
    while cursor < e:
        local_date = cursor.astimezone(zone).date()
        next_start = local_day_start_utc((local_date + timedelta(days=1)).isoformat(), tzname)
        if next_start <= cursor:
            raise RuntimeError(f"无法在 {tzname} 中确定 {local_date} 的日界线。")
        seg_end = min(e, next_start)
        seconds = (seg_end - cursor).total_seconds()
        key = local_date.isoformat()
        if parts and parts[-1][0] == key:
            parts[-1] = (key, parts[-1][1] + seconds)
        else:
            parts.append((key, seconds))
        cursor = seg_end
    return parts
