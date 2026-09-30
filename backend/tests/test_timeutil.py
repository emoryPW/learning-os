"""timeutil: clock, UTC codec, DST-safe local/UTC conversion and midnight splitting (America/Chicago)."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app import timeutil
from app.errors import AppError

CHI = "America/Chicago"
# (date the clocks change, kind, length of that local date in hours)
DST_DAYS = [
    ("2026-03-08", "spring", 23),
    ("2027-03-14", "spring", 23),
    ("2026-11-01", "fall", 25),
    ("2027-11-07", "fall", 25),
]


def utc(y, mo, d, h=0, mi=0, s=0, us=0) -> datetime:
    return datetime(y, mo, d, h, mi, s, us, tzinfo=UTC)


# --------------------------------------------------------------------------- clock


def test_utcnow_is_aware_utc_and_real_by_default():
    now = timeutil.utcnow()
    assert now.tzinfo is not None and now.utcoffset() == timedelta(0)
    assert abs((datetime.now(UTC) - now).total_seconds()) < 5


def test_freeze_as_context_manager_restores_previous_clock():
    with timeutil.freeze(utc(2026, 5, 1, 12)):
        assert timeutil.utcnow() == utc(2026, 5, 1, 12)
        with timeutil.freeze(utc(2030, 1, 1)):
            assert timeutil.utcnow() == utc(2030, 1, 1)
        assert timeutil.utcnow() == utc(2026, 5, 1, 12)
    assert timeutil.utcnow().year >= 2026 and timeutil.utcnow() != utc(2026, 5, 1, 12)


def test_freeze_accepts_iso_string_and_converts_offsets_to_utc():
    handle = timeutil.freeze("2026-05-01T12:00:00-05:00")
    try:
        assert timeutil.utcnow() == utc(2026, 5, 1, 17)
        assert timeutil.utcnow().utcoffset() == timedelta(0)
    finally:
        handle.stop()


def test_freeze_handle_can_set_and_advance():
    with timeutil.freeze(utc(2026, 1, 1)) as clock:
        clock.advance(minutes=5, seconds=30)
        assert timeutil.utcnow() == utc(2026, 1, 1, 0, 5, 30)
        clock.set(utc(2027, 2, 2))
        assert timeutil.utcnow() == utc(2027, 2, 2)


def test_freeze_rejects_naive_datetime():
    with pytest.raises(ValueError):
        timeutil.freeze(datetime(2026, 1, 1, 12))


def test_freeze_fixture_restores_clock_between_tests(freeze):
    freeze(utc(2001, 1, 1))
    assert timeutil.utcnow().year == 2001


def test_clock_is_restored_after_previous_test():
    assert timeutil.utcnow().year >= 2026


# --------------------------------------------------------------------------- UTC string codec


def test_to_utc_str_is_fixed_width_with_microseconds():
    assert timeutil.to_utc_str(utc(2026, 3, 8, 9, 5, 7)) == "2026-03-08T09:05:07.000000Z"
    assert timeutil.to_utc_str(utc(2026, 3, 8, 9, 5, 7, 123)) == "2026-03-08T09:05:07.000123Z"
    assert len(timeutil.to_utc_str(utc(2026, 3, 8))) == len(timeutil.to_utc_str(utc(2026, 3, 8, 1, 1, 1, 1)))


def test_to_utc_str_converts_other_offsets():
    dt = datetime(2026, 7, 1, 9, 0, tzinfo=timezone(timedelta(hours=-5)))
    assert timeutil.to_utc_str(dt) == "2026-07-01T14:00:00.000000Z"


def test_to_utc_str_rejects_naive_datetimes():
    with pytest.raises(ValueError):
        timeutil.to_utc_str(datetime(2026, 1, 1, 9, 0))


def test_parse_utc_accepts_z_and_offsets():
    assert timeutil.parse_utc("2026-03-08T09:05:07.000123Z") == utc(2026, 3, 8, 9, 5, 7, 123)
    assert timeutil.parse_utc("2026-03-08T09:05:07Z") == utc(2026, 3, 8, 9, 5, 7)
    assert timeutil.parse_utc("2026-03-08T04:05:07-05:00") == utc(2026, 3, 8, 9, 5, 7)
    assert timeutil.parse_utc("2026-03-08T09:05:07+00:00").utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "bad", ["", "nope", "2026-03-08", "2026-03-08T09:05:07", "2026-13-01T00:00:00Z", None, 5]
)
def test_parse_utc_rejects_garbage_and_naive_values(bad):
    with pytest.raises(ValueError):
        timeutil.parse_utc(bad)


def test_utc_codec_round_trips_and_string_order_is_time_order():
    rng = random.Random(7)
    base = utc(2026, 1, 1)
    instants = [base + timedelta(seconds=rng.uniform(0, 3 * 365 * 86400)) for _ in range(500)]
    instants += [
        base,
        base + timedelta(microseconds=1),
        base + timedelta(seconds=1),
        utc(2026, 12, 31, 23, 59, 59, 999999),
    ]
    for dt in instants:
        assert timeutil.parse_utc(timeutil.to_utc_str(dt)) == dt
    by_time = sorted(instants)
    by_string = sorted(instants, key=timeutil.to_utc_str)
    assert by_time == by_string


def test_is_utc_str_only_accepts_canonical_format():
    assert timeutil.is_utc_str("2026-03-08T09:05:07.000000Z")
    assert not timeutil.is_utc_str("2026-03-08T09:05:07Z")
    assert not timeutil.is_utc_str("2026-03-08T09:05:07.000000+00:00")
    assert not timeutil.is_utc_str("2026-13-08T09:05:07.000000Z")
    assert not timeutil.is_utc_str(None)


def test_now_utc_str_follows_frozen_clock():
    with timeutil.freeze(utc(2026, 9, 29, 8, 30)):
        assert timeutil.now_utc_str() == "2026-09-29T08:30:00.000000Z"


# --------------------------------------------------------------------------- timezones


def test_tz_accepts_iana_names_and_rejects_others():
    assert str(timeutil.tz(CHI)) == CHI
    assert timeutil.is_valid_timezone("UTC")
    for bad in ["Mars/Olympus", "", "../../etc/passwd", "america/chicago ", None, 5]:
        assert not timeutil.is_valid_timezone(bad)
    with pytest.raises(AppError) as err:
        timeutil.tz("Mars/Olympus")
    assert err.value.code == "invalid_timezone" and err.value.status == 422


def test_local_today_uses_the_timezone_not_utc():
    with timeutil.freeze(utc(2026, 3, 9, 4, 30)):  # 23:30 CDT on the 8th
        assert timeutil.local_today(CHI) == "2026-03-08"
        assert timeutil.local_today("UTC") == "2026-03-09"
    with timeutil.freeze(utc(2026, 3, 9, 5, 0)):  # exactly local midnight (CDT)
        assert timeutil.local_today(CHI) == "2026-03-09"
    with timeutil.freeze(utc(2026, 1, 9, 5, 59)):  # CST: still the 8th
        assert timeutil.local_today(CHI) == "2026-01-08"
    with timeutil.freeze(utc(2026, 1, 9, 6, 0)):
        assert timeutil.local_today(CHI) == "2026-01-09"


def test_utc_to_local_follows_dst_offsets():
    assert timeutil.utc_to_local(utc(2026, 1, 15, 15), CHI).utcoffset() == timedelta(hours=-6)
    assert timeutil.utc_to_local(utc(2026, 7, 15, 14), CHI).utcoffset() == timedelta(hours=-5)
    with pytest.raises(ValueError):
        timeutil.utc_to_local(datetime(2026, 1, 1), CHI)


# --------------------------------------------------------------------------- local dates and times


def test_parse_date_and_time_validation():
    assert timeutil.parse_date("2028-02-29").day == 29
    for bad in ["2027-02-29", "2026-1-1", "2026/01/01", "", "20260101", None, "2026-01-01T00:00"]:
        with pytest.raises(AppError) as err:
            timeutil.parse_date(bad)
        assert err.value.code == "invalid_date" and err.value.status == 422
    assert timeutil.minutes_of_day("09:30") == 570
    assert timeutil.minutes_of_day("00:00") == 0 and timeutil.minutes_of_day("23:59") == 1439
    for bad in ["9:00", "24:00", "09:60", "0900", "", "09:00:00", None, 900]:
        with pytest.raises(AppError) as err:
            timeutil.parse_hhmm(bad)
        assert err.value.code == "invalid_time"


def test_week_start_is_monday_for_every_weekday():
    monday = "2027-01-04"
    for offset in range(7):
        assert timeutil.week_start(timeutil.add_days(monday, offset)) == monday
    assert timeutil.week_start("2027-01-03") == "2026-12-28"  # Sunday belongs to the week before
    assert timeutil.week_start("2027-01-01") == "2026-12-28"  # across the year boundary
    assert timeutil.week_start("2028-02-29") == "2028-02-28"
    assert timeutil.weekday_of("2027-01-04") == 0 and timeutil.weekday_of("2027-01-10") == 6
    with pytest.raises(AppError):
        timeutil.week_start("nonsense")


def test_daterange_is_inclusive_and_handles_edges():
    assert timeutil.daterange("2027-01-04", "2027-01-04") == ["2027-01-04"]
    assert timeutil.daterange("2027-01-05", "2027-01-04") == []
    assert timeutil.daterange("2028-02-28", "2028-03-01") == ["2028-02-28", "2028-02-29", "2028-03-01"]
    assert len(timeutil.daterange("2026-03-01", "2026-03-31")) == 31
    assert timeutil.daterange("2026-03-07", "2026-03-09") == ["2026-03-07", "2026-03-08", "2026-03-09"]


def test_add_days_is_calendar_arithmetic_across_dst():
    assert timeutil.add_days("2026-03-07", 2) == "2026-03-09"
    assert timeutil.add_days("2026-11-01", -1) == "2026-10-31"
    assert timeutil.add_days("2026-12-31", 1) == "2027-01-01"


def test_check_range_limits():
    assert timeutil.check_range("2026-01-01", "2026-01-01") == ("2026-01-01", "2026-01-01")
    end_400 = timeutil.add_days("2026-01-01", 399)
    assert timeutil.check_range("2026-01-01", end_400) == ("2026-01-01", end_400)
    with pytest.raises(AppError) as too_big:
        timeutil.check_range("2026-01-01", timeutil.add_days("2026-01-01", 400))
    assert too_big.value.code == "range_too_large" and too_big.value.details["max_days"] == 400
    with pytest.raises(AppError) as reversed_range:
        timeutil.check_range("2026-02-01", "2026-01-01")
    assert reversed_range.value.code == "invalid_range"


# --------------------------------------------------------------------------- local -> UTC


def test_local_to_utc_uses_standard_and_daylight_offsets():
    assert timeutil.local_to_utc("2027-01-04", "09:00", CHI) == utc(2027, 1, 4, 15)  # CST = UTC-6
    assert timeutil.local_to_utc("2026-07-01", "09:00", CHI) == utc(2026, 7, 1, 14)  # CDT = UTC-5
    assert timeutil.local_to_utc("2026-07-01", "09:00", CHI).utcoffset() == timedelta(0)


@pytest.mark.parametrize("day", ["2026-03-08", "2027-03-14"])
def test_spring_forward_gap_raises_nonexistent_and_neighbours_work(day):
    for hhmm in ["02:00", "02:30", "02:59"]:
        with pytest.raises(AppError) as err:
            timeutil.local_to_utc(day, hhmm, CHI)
        assert err.value.code == "nonexistent_local_time" and err.value.status == 422
    for fold in (0, 1):
        with pytest.raises(AppError):
            timeutil.local_to_utc(day, "02:30", CHI, fold=fold)
    before = timeutil.local_to_utc(day, "01:59", CHI)
    after = timeutil.local_to_utc(day, "03:00", CHI)
    assert before + timedelta(minutes=1) == after  # 01:59 CST is one real minute before 03:00 CDT
    assert after == timeutil.parse_utc(f"{day}T08:00:00Z")


@pytest.mark.parametrize("day", ["2026-11-01", "2027-11-07"])
def test_fall_back_overlap_requires_explicit_fold(day):
    for hhmm in ["01:00", "01:30", "01:59"]:
        with pytest.raises(AppError) as err:
            timeutil.local_to_utc(day, hhmm, CHI)
        assert err.value.code == "ambiguous_local_time" and err.value.status == 422
        assert "first_utc" in err.value.details and "second_utc" in err.value.details
    first = timeutil.local_to_utc(day, "01:30", CHI, fold=0)
    second = timeutil.local_to_utc(day, "01:30", CHI, fold=1)
    assert second - first == timedelta(hours=1)
    assert first == timeutil.parse_utc(f"{day}T06:30:00Z")  # still CDT (UTC-5)
    assert second == timeutil.parse_utc(f"{day}T07:30:00Z")  # CST (UTC-6)
    assert timeutil.local_to_utc(day, "00:59", CHI) == timeutil.parse_utc(f"{day}T05:59:00Z")
    assert timeutil.local_to_utc(day, "02:00", CHI) == timeutil.parse_utc(f"{day}T08:00:00Z")


def test_fold_is_irrelevant_for_unambiguous_times_and_validated():
    assert timeutil.local_to_utc("2027-01-04", "09:00", CHI, fold=1) == timeutil.local_to_utc(
        "2027-01-04", "09:00", CHI
    )
    with pytest.raises(ValueError):
        timeutil.local_to_utc("2027-01-04", "09:00", CHI, fold=2)


def test_local_to_utc_validates_inputs():
    with pytest.raises(AppError):
        timeutil.local_to_utc("2027-01-04", "25:00", CHI)
    with pytest.raises(AppError):
        timeutil.local_to_utc("2027-02-30", "09:00", CHI)
    with pytest.raises(AppError):
        timeutil.local_to_utc("2027-01-04", "09:00", "Mars/Olympus")


def test_local_to_utc_and_back_is_identity_for_every_valid_minute_around_dst():
    for day, _kind, _hours in DST_DAYS:
        for minute in range(0, 24 * 60):
            hhmm = f"{minute // 60:02d}:{minute % 60:02d}"
            try:
                instant = timeutil.local_to_utc(day, hhmm, CHI)
            except AppError as err:
                assert err.code in {"nonexistent_local_time", "ambiguous_local_time"}
                continue
            local = timeutil.utc_to_local(instant, CHI)
            assert (local.date().isoformat(), local.strftime("%H:%M")) == (day, hhmm)


# --------------------------------------------------------------------------- day bounds


@pytest.mark.parametrize(("day", "kind", "hours"), DST_DAYS)
def test_local_day_bounds_are_23_or_25_hours_on_dst_days(day, kind, hours):
    start, end = timeutil.local_day_bounds(day, CHI)
    assert (end - start) == timedelta(hours=hours)
    assert timeutil.utc_to_local(start, CHI).strftime("%H:%M") == "00:00"


def test_local_day_bounds_are_24_hours_on_ordinary_days():
    for day in ["2026-03-07", "2026-03-09", "2026-10-31", "2026-11-02", "2027-01-04", "2026-07-01"]:
        start, end = timeutil.local_day_bounds(day, CHI)
        assert end - start == timedelta(hours=24), day


# --------------------------------------------------------------------------- splitting at local midnight


def test_split_within_one_local_day():
    parts = timeutil.split_by_local_date(utc(2027, 1, 4, 15), utc(2027, 1, 4, 16, 30), CHI)
    assert parts == [("2027-01-04", 5400.0)]


def test_split_across_local_midnight_in_standard_time():
    start = timeutil.local_to_utc("2027-01-04", "23:00", CHI)
    end = timeutil.local_to_utc("2027-01-05", "01:30", CHI)
    assert timeutil.split_by_local_date(start, end, CHI) == [("2027-01-04", 3600.0), ("2027-01-05", 5400.0)]


def test_split_uses_local_midnight_not_utc_midnight():
    # 22:00-23:30 local (CST) is 04:00-05:30Z the next UTC day, yet it is all one local date.
    start, end = utc(2027, 1, 5, 4), utc(2027, 1, 5, 5, 30)
    assert timeutil.split_by_local_date(start, end, CHI) == [("2027-01-04", 5400.0)]


def test_split_across_spring_forward_night_counts_real_elapsed_time():
    start = timeutil.local_to_utc("2026-03-07", "23:00", CHI)  # 05:00Z
    end = timeutil.local_to_utc("2026-03-08", "04:00", CHI)  # 09:00Z, after the skipped hour
    assert end - start == timedelta(hours=4)
    parts = timeutil.split_by_local_date(start, end, CHI)
    assert parts == [("2026-03-07", 3600.0), ("2026-03-08", 3 * 3600.0)]


def test_split_across_fall_back_night_counts_the_repeated_hour():
    start = timeutil.local_to_utc("2026-10-31", "23:00", CHI)  # 04:00Z
    end = timeutil.local_to_utc("2026-11-01", "04:00", CHI)  # 10:00Z
    assert end - start == timedelta(hours=6)
    assert timeutil.split_by_local_date(start, end, CHI) == [
        ("2026-10-31", 3600.0),
        ("2026-11-01", 5 * 3600.0),
    ]


@pytest.mark.parametrize(("day", "kind", "hours"), DST_DAYS)
def test_split_of_a_whole_dst_day_is_23_or_25_hours(day, kind, hours):
    start, end = timeutil.local_day_bounds(day, CHI)
    assert timeutil.split_by_local_date(start, end, CHI) == [(day, hours * 3600.0)]


def test_split_spanning_several_days_including_a_dst_change():
    start = timeutil.local_to_utc("2026-03-07", "12:00", CHI)
    end = timeutil.local_to_utc("2026-03-10", "12:00", CHI)
    parts = timeutil.split_by_local_date(start, end, CHI)
    assert [d for d, _ in parts] == ["2026-03-07", "2026-03-08", "2026-03-09", "2026-03-10"]
    assert [s / 3600 for _, s in parts] == [12.0, 23.0, 24.0, 12.0]
    assert sum(s for _, s in parts) == (end - start).total_seconds()


def test_split_empty_reversed_and_string_inputs():
    assert timeutil.split_by_local_date(utc(2027, 1, 4, 15), utc(2027, 1, 4, 15), CHI) == []
    with pytest.raises(ValueError):
        timeutil.split_by_local_date(utc(2027, 1, 4, 16), utc(2027, 1, 4, 15), CHI)
    parts = timeutil.split_by_local_date("2027-01-05T05:30:00.000000Z", "2027-01-05T06:30:00.000000Z", CHI)
    assert parts == [("2027-01-04", 1800.0), ("2027-01-05", 1800.0)]
    with pytest.raises(ValueError):
        timeutil.split_by_local_date(datetime(2027, 1, 4, 9), datetime(2027, 1, 4, 10), CHI)


def test_split_keeps_sub_second_precision_and_sums_exactly():
    start = utc(2027, 1, 5, 5, 59, 59, 250000)  # 23:59:59.25 local
    end = utc(2027, 1, 5, 6, 0, 0, 750000)
    parts = timeutil.split_by_local_date(start, end, CHI)
    assert parts == [("2027-01-04", 0.75), ("2027-01-05", 0.75)]


@pytest.mark.parametrize(("day", "kind", "hours"), DST_DAYS)
def test_split_matches_brute_force_minute_assignment_around_each_dst_change(day, kind, hours):
    zone = timeutil.tz(CHI)
    window_start, _ = timeutil.local_day_bounds(timeutil.add_days(day, -2), CHI)
    window_end, _ = timeutil.local_day_bounds(timeutil.add_days(day, 3), CHI)
    expected: dict[str, float] = {}
    cursor = window_start
    while cursor < window_end:
        key = cursor.astimezone(zone).date().isoformat()
        expected[key] = expected.get(key, 0.0) + 60.0
        cursor += timedelta(minutes=1)
    actual = dict(timeutil.split_by_local_date(window_start, window_end, CHI))
    assert actual == expected
    assert actual[day] == hours * 3600


def test_split_random_ranges_always_sum_to_the_elapsed_time():
    rng = random.Random(42)
    lo = utc(2026, 1, 1)
    for _ in range(300):
        start = lo + timedelta(seconds=rng.uniform(0, 2 * 365 * 86400))
        end = start + timedelta(seconds=rng.uniform(0, 4 * 86400))
        parts = timeutil.split_by_local_date(start, end, CHI)
        assert sum(s for _, s in parts) == pytest.approx((end - start).total_seconds(), abs=1e-6)
        dates = [d for d, _ in parts]
        assert dates == sorted(set(dates))
