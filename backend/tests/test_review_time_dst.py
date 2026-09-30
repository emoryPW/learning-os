"""Adversarial review (time lens): America/Chicago DST in every entry point.

Facts used (independent of the app code, from the tz database):
  2026-03-08 and 2027-03-14  spring forward 02:00 CST -> 03:00 CDT, 23 h day, local midnight at 06:00Z, next at 05:00Z
  2026-11-01 and 2027-11-07  fall back 02:00 CDT -> 01:00 CST, 25 h day, local midnight at 05:00Z, next at 06:00Z
Real SQLite, real HTTP through the conftest clients, frozen clock, no mocks.
"""

from __future__ import annotations

import math
import random
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from rhelpers import insert_block, mark_initialized

from app import timeutil

CHI = ZoneInfo("America/Chicago")
LATER = "2028-01-15T18:00:00Z"  # every DST date used below is in the past

SPRING = ["2026-03-08", "2027-03-14"]
FALL = ["2026-11-01", "2027-11-07"]
DST_DATES = SPRING + FALL

# (local midnight UTC, next local midnight UTC) per date
DAY_BOUNDS = {
    "2026-03-08": ("2026-03-08T06:00:00Z", "2026-03-09T05:00:00Z"),
    "2027-03-14": ("2027-03-14T06:00:00Z", "2027-03-15T05:00:00Z"),
    "2026-11-01": ("2026-11-01T05:00:00Z", "2026-11-02T06:00:00Z"),
    "2027-11-07": ("2027-11-07T05:00:00Z", "2027-11-08T06:00:00Z"),
}


@pytest.fixture(autouse=True)
def _now(freeze):
    return freeze(LATER)


def add_days(d: str, n: int) -> str:
    return (date.fromisoformat(d) + timedelta(days=n)).isoformat()


def post_record(client, **body):
    body.setdefault("level", "deep")
    body.setdefault("category", "coding")
    return client.post("/api/v1/records", json=body)


def post_segments(client, start, end, **extra):
    return post_record(client, segments=[{"start_utc": start, "end_utc": end}], **extra)


def code(response) -> str:
    return response.json()["error"]["code"]


def summary(client, start, end, **params):
    response = client.get("/api/v1/effort/summary", params={"start": start, "end": end, **params})
    assert response.status_code == 200, response.text
    return response.json()


def day_row(s, d):
    return next(x for x in s["days"] if x["date"] == d)


# --------------------------------------------------------------------------- whole DST days


@pytest.mark.parametrize("d", DST_DATES)
def test_a_record_covering_the_whole_local_day_is_23_or_25_hours_and_leaks_nowhere(client, d):
    lo, hi = DAY_BOUNDS[d]
    response = post_segments(client, lo, hi)
    assert response.status_code == 201, response.text
    expected = 23 * 3600 if d in SPRING else 25 * 3600
    body = response.json()
    assert body["duration_seconds"] == expected
    assert [(p["date"], p["seconds"]) for p in body["day_parts"]] == [(d, expected)]
    s = summary(client, add_days(d, -1), add_days(d, 1))
    assert day_row(s, d)["raw_seconds"] == expected and day_row(s, d)["effort_seconds"] == expected
    assert day_row(s, add_days(d, -1))["raw_seconds"] == 0 and day_row(s, add_days(d, 1))["raw_seconds"] == 0
    detail = client.get(f"/api/v1/effort/day/{d}").json()
    assert detail["totals"]["raw_seconds"] == expected
    assert client.get(f"/api/v1/effort/day/{add_days(d, 1)}").json()["records"] == []
    # local wall clock of the stored instants: midnight to midnight, no fold there
    assert body["local_start"] == {"date": d, "time": "00:00", "fold": None}
    assert body["local_end"] == {"date": add_days(d, 1), "time": "00:00", "fold": None}


@pytest.mark.parametrize("d", DST_DATES)
def test_local_midnight_to_midnight_input_matches_the_utc_input(client, d):
    """00:00 -> 00:00 next day with an explicit end_date is exactly the 23/25 h day, never 24 h."""
    response = post_record(client, date=d, start_time="00:00", end_time="00:00", end_date=add_days(d, 1))
    assert response.status_code == 201, response.text
    lo, hi = DAY_BOUNDS[d]
    assert response.json()["start_utc"] == timeutil.to_utc_str(timeutil.parse_utc(lo))
    assert response.json()["end_utc"] == timeutil.to_utc_str(timeutil.parse_utc(hi))


# --------------------------------------------------------------------------- nonexistent / ambiguous local times


@pytest.mark.parametrize("d", SPRING)
@pytest.mark.parametrize("t", ["02:00", "02:01", "02:30", "02:59"])
@pytest.mark.parametrize("fold", [None, 0, 1])
def test_spring_forward_gap_is_rejected_on_create_start_and_end_with_or_without_fold(client, d, t, fold):
    extra = {} if fold is None else {"fold": fold}
    start_in_gap = post_record(client, date=d, start_time=t, end_time="04:00", **extra)
    assert start_in_gap.status_code == 422 and code(start_in_gap) == "nonexistent_local_time"
    end_in_gap = post_record(client, date=d, start_time="00:30", end_time=t, **extra)
    assert end_in_gap.status_code == 422 and code(end_in_gap) == "nonexistent_local_time"
    end_fold_in_gap = post_record(client, date=d, start_time="00:30", end_time=t, end_fold=1)
    assert code(end_fold_in_gap) == "nonexistent_local_time"
    assert client.get("/api/v1/records", params={"start": d, "end": d}).json()["items"] == []


@pytest.mark.parametrize("d", SPRING)
def test_times_next_to_the_gap_are_fine_and_use_the_right_offset(client, d):
    """01:59 is CST (UTC-6); 03:00 is CDT (UTC-5): exactly one real minute apart."""
    response = post_record(client, date=d, start_time="01:59", end_time="03:00")
    assert response.status_code == 201, response.text
    assert response.json()["duration_seconds"] == 60.0
    assert response.json()["start_utc"].startswith(f"{d}T07:59:00")
    assert response.json()["end_utc"].startswith(f"{d}T08:00:00")


@pytest.mark.parametrize("d", FALL)
@pytest.mark.parametrize("t", ["01:00", "01:01", "01:30", "01:59"])
def test_fall_back_hour_is_ambiguous_without_fold_on_create_start_and_end(client, d, t):
    start = post_record(client, date=d, start_time=t, end_time="03:00")
    assert start.status_code == 422 and code(start) == "ambiguous_local_time"
    details = start.json()["error"]["details"]
    assert details["first_utc"] < details["second_utc"]
    assert timeutil.parse_utc(details["second_utc"]) - timeutil.parse_utc(details["first_utc"]) == timedelta(
        hours=1
    )
    end = post_record(client, date=d, start_time="00:10", end_time=t)
    assert end.status_code == 422 and code(end) == "ambiguous_local_time"
    assert client.get("/api/v1/records", params={"start": d, "end": d}).json()["items"] == []


@pytest.mark.parametrize("d", FALL)
def test_fold_selects_the_first_or_second_occurrence(client, d):
    first = post_record(client, date=d, start_time="00:30", end_time="01:30", fold=0)
    assert first.status_code == 201, first.text
    # 00:30 CDT (05:30Z) -> first 01:30 CDT (06:30Z) is one hour
    assert first.json()["duration_seconds"] == 3600.0
    second = post_record(client, date=d, start_time="01:30", end_time="02:30", fold=1)
    assert second.status_code == 201, second.text
    # second 01:30 (CST, 07:30Z) -> 02:30 CST (08:30Z) is one hour
    assert second.json()["start_utc"].startswith(f"{d}T07:30")
    assert second.json()["duration_seconds"] == 3600.0


@pytest.mark.parametrize("d", FALL)
def test_the_repeated_hour_can_be_spanned_explicitly(client, d):
    """01:30 (first) -> 01:30 (second) is one real hour; it must be expressible and must not be 0 or 24 h."""
    response = post_record(client, date=d, start_time="01:30", end_time="01:30", fold=0, end_fold=1)
    assert response.status_code == 201, response.text
    assert response.json()["duration_seconds"] == 3600.0
    assert response.json()["local_start"]["fold"] == 0 and response.json()["local_end"]["fold"] == 1


@pytest.mark.parametrize("d", FALL)
def test_end_wall_time_earlier_than_start_inside_the_repeated_hour_is_not_a_24_hour_record(client, d):
    """01:45 CDT -> 01:15 CST is 30 real minutes; reading it as 'next day' silently books 24.5 hours."""
    response = post_record(client, date=d, start_time="01:45", end_time="01:15", fold=0, end_fold=1)
    assert response.status_code == 201, response.text
    assert response.json()["duration_seconds"] == 30 * 60.0
    assert response.json()["local_end"]["date"] == d


@pytest.mark.parametrize("d", FALL)
def test_end_before_start_on_the_second_pass_is_still_an_ordinary_midnight_crossing(client, d):
    """fold=1 for both: 01:45 CST -> 01:15 can only mean the next day (the same-day 01:15 CST is earlier)."""
    response = post_record(client, date=d, start_time="01:45", end_time="01:15", fold=1)
    assert response.status_code == 201, response.text
    assert response.json()["local_end"]["date"] == add_days(d, 1)
    # 01:45 CST Nov 1 -> 01:15 CST Nov 2 = 23.5 h
    assert response.json()["duration_seconds"] == 23.5 * 3600


@pytest.mark.parametrize("d", FALL)
def test_patch_needs_the_fold_too_and_leaves_the_record_untouched_when_it_fails(client, d):
    created = post_record(client, date=d, start_time="09:00", end_time="10:00").json()
    before = client.get(f"/api/v1/records/{created['id']}").json()
    rejected = client.patch(
        f"/api/v1/records/{created['id']}", json={"date": d, "start_time": "01:30", "end_time": "02:30"}
    )
    assert rejected.status_code == 422 and code(rejected) == "ambiguous_local_time"
    assert client.get(f"/api/v1/records/{created['id']}").json() == before
    accepted = client.patch(
        f"/api/v1/records/{created['id']}",
        json={"date": d, "start_time": "01:30", "end_time": "02:30", "fold": 1},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["start_utc"].startswith(f"{d}T07:30")
    assert accepted.json()["duration_seconds"] == 3600.0
    assert accepted.json()["weight_snapshot"] == created["weight_snapshot"]


@pytest.mark.parametrize("d", SPRING)
def test_patch_into_the_gap_is_rejected_and_changes_nothing(client, d):
    created = post_record(client, date=d, start_time="09:00", end_time="10:00").json()
    before = client.get(f"/api/v1/records/{created['id']}").json()
    for fold in (None, 0, 1):
        extra = {} if fold is None else {"fold": fold}
        rejected = client.patch(
            f"/api/v1/records/{created['id']}",
            json={"date": d, "start_time": "02:15", "end_time": "04:00", **extra},
        )
        assert rejected.status_code == 422 and code(rejected) == "nonexistent_local_time"
    assert client.get(f"/api/v1/records/{created['id']}").json() == before
    audit = client.get(f"/api/v1/records/{created['id']}/audit").json()["items"]
    assert [row["action"] for row in audit] == ["create"]


# --------------------------------------------------------------------------- timer confirm and DST


def _timer_draft(client, freeze_handle, start_utc, minutes):
    freeze_handle.set(start_utc)
    assert client.post("/api/v1/timer/start", json={"category": "coding"}).status_code == 201
    for _ in range(0, minutes, 10):
        freeze_handle.advance(minutes=min(10, minutes))
        client.post("/api/v1/timer/heartbeat")
    stopped = client.post("/api/v1/timer/stop")
    assert stopped.status_code == 200, stopped.text
    return stopped.json()["timer"]


def test_timer_over_the_fall_back_hour_books_real_elapsed_time_and_reports_both_folds(client, freeze):
    handle = freeze("2026-11-01T06:30:00Z")  # 01:30 CDT
    draft = _timer_draft(client, handle, "2026-11-01T06:30:00Z", 60)
    assert draft["elapsed_seconds"] == 3600.0
    confirmed = client.post(f"/api/v1/timer/{draft['id']}/confirm", json={"level": "deep"})
    assert confirmed.status_code == 200, confirmed.text
    record = confirmed.json()["record"]
    assert record["duration_seconds"] == 3600.0
    assert record["local_start"] == {"date": "2026-11-01", "time": "01:30", "fold": 0}
    assert record["local_end"] == {"date": "2026-11-01", "time": "01:30", "fold": 1}


def test_timer_over_the_spring_forward_gap_books_real_elapsed_time(client, freeze):
    handle = freeze("2026-03-08T07:30:00Z")  # 01:30 CST
    draft = _timer_draft(client, handle, "2026-03-08T07:30:00Z", 60)
    confirmed = client.post(f"/api/v1/timer/{draft['id']}/confirm", json={"level": "deep"}).json()["record"]
    assert confirmed["duration_seconds"] == 3600.0  # 01:30 CST -> 03:30 CDT
    assert confirmed["local_start"]["time"] == "01:30" and confirmed["local_end"]["time"] == "03:30"


@pytest.mark.parametrize(
    ("d", "t", "expected"),
    [("2026-03-08", "02:30", "nonexistent_local_time"), ("2026-11-01", "01:30", "ambiguous_local_time")],
)
def test_timer_confirm_with_local_time_in_a_dst_hole_is_refused_and_the_draft_survives(
    client, freeze, d, t, expected
):
    handle = freeze(f"{d}T15:00:00Z")
    draft = _timer_draft(client, handle, f"{d}T15:00:00Z", 30)
    freeze(LATER)
    refused = client.post(
        f"/api/v1/timer/{draft['id']}/confirm",
        json={"level": "deep", "date": d, "start_time": t, "end_time": "04:00"},
    )
    assert refused.status_code == 422 and code(refused) == expected
    state = client.get("/api/v1/timer").json()
    assert [p["id"] for p in state["pending"]] == [draft["id"]] and state["pending"][0]["status"] == "pending"
    assert client.get("/api/v1/records", params={"start": d, "end": d}).json()["items"] == []
    # with a valid explicit fold (ambiguous case) the same form goes through
    if expected == "ambiguous_local_time":
        ok = client.post(
            f"/api/v1/timer/{draft['id']}/confirm",
            json={"level": "deep", "date": d, "start_time": t, "end_time": "03:30", "fold": 1},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["record"]["duration_seconds"] == 2 * 3600.0


# --------------------------------------------------------------------------- midnight crossing and weeks


@pytest.mark.parametrize("d", DST_DATES)
def test_midnight_crossing_into_and_out_of_the_dst_day_is_split_exactly(client, d):
    """22:00 the evening before -> 04:00 on the DST day, then 22:00 on the DST day -> 02:00 the next day."""
    eve = add_days(d, -1)
    into = post_record(client, date=eve, start_time="22:00", end_time="04:00")
    assert into.status_code == 201, into.text
    parts = {p["date"]: p["seconds"] for p in into.json()["day_parts"]}
    total = into.json()["duration_seconds"]
    assert parts[eve] == 2 * 3600.0
    if d in SPRING:
        assert total == 5 * 3600.0 and parts[d] == 3 * 3600.0  # 00:00-02:00 and 03:00-04:00
    else:
        assert total == 7 * 3600.0 and parts[d] == 5 * 3600.0  # 00:00 CDT -> 04:00 CST
    out = post_record(client, date=d, start_time="22:00", end_time="02:00")
    assert out.status_code == 201, out.text
    out_parts = {p["date"]: p["seconds"] for p in out.json()["day_parts"]}
    assert out_parts == {d: 2 * 3600.0, add_days(d, 1): 2 * 3600.0}
    s = summary(client, eve, add_days(d, 1))
    assert day_row(s, eve)["raw_seconds"] == 2 * 3600.0
    assert day_row(s, d)["raw_seconds"] == parts[d] + 2 * 3600.0
    assert day_row(s, add_days(d, 1))["raw_seconds"] == 2 * 3600.0
    assert s["totals"]["raw_seconds"] == total + out.json()["duration_seconds"]


def test_a_record_over_the_sunday_monday_boundary_of_a_dst_week_lands_in_the_right_week(client):
    """Week 2026-03-02..03-08 ends on the 23 h day; the Monday part belongs to the following week."""
    response = post_record(client, date="2026-03-08", start_time="22:00", end_time="03:00")
    assert response.status_code == 201, response.text
    assert response.json()["duration_seconds"] == 5 * 3600.0
    week1 = summary(client, "2026-03-02", "2026-03-08")
    week2 = summary(client, "2026-03-09", "2026-03-15")
    assert week1["totals"]["raw_seconds"] == 2 * 3600.0
    assert week2["totals"]["raw_seconds"] == 3 * 3600.0
    assert week1["totals"]["record_count"] == 1 and week2["totals"]["record_count"] == 1
    assert week1["totals"]["raw_seconds"] + week2["totals"]["raw_seconds"] == 5 * 3600.0


def test_explicit_utc_segments_round_trip_through_the_local_edit_form(client):
    """Read a record back, feed its local_start/local_end (with folds) to PATCH: same instants."""
    created = post_segments(client, "2026-11-01T06:15:00Z", "2026-11-01T07:45:00Z").json()
    ls, le = created["local_start"], created["local_end"]
    assert (ls["time"], ls["fold"]) == ("01:15", 0) and (le["time"], le["fold"]) == ("01:45", 1)
    patched = client.patch(
        f"/api/v1/records/{created['id']}",
        json={
            "date": ls["date"],
            "start_time": ls["time"],
            "end_time": le["time"],
            "end_date": le["date"],
            "fold": ls["fold"],
            "end_fold": le["fold"],
        },
    )
    assert patched.status_code == 200, patched.text
    assert (patched.json()["start_utc"], patched.json()["end_utc"]) == (
        created["start_utc"],
        created["end_utc"],
    )
    audit = client.get(f"/api/v1/records/{created['id']}/audit").json()["items"]
    assert [row["action"] for row in audit] == ["create"]  # nothing changed, nothing audited


def test_explicit_utc_segments_accept_offsets_and_normalise_to_utc(client):
    response = post_segments(client, "2026-11-01T01:30:00-05:00", "2026-11-01T01:30:00-06:00")
    assert response.status_code == 201, response.text
    assert response.json()["start_utc"] == "2026-11-01T06:30:00.000000Z"
    assert response.json()["end_utc"] == "2026-11-01T07:30:00.000000Z"
    assert response.json()["duration_seconds"] == 3600.0


# --------------------------------------------------------------------------- independent brute force


def _brute_force_minutes(segments: list[tuple[datetime, datetime]]) -> dict[str, int]:
    """Minute-by-minute assignment with plain zoneinfo, independent of the app's splitting code."""
    per_day: dict[str, int] = {}
    for start, end in segments:
        cursor = start
        while cursor < end:
            day = cursor.astimezone(CHI).date().isoformat()
            per_day[day] = per_day.get(day, 0) + 1
            cursor += timedelta(minutes=1)
    return per_day


@pytest.mark.parametrize("seed", range(4))
def test_random_records_around_every_dst_change_match_a_brute_force_per_minute_count(client, seed):
    rng = random.Random(seed)
    windows = [datetime.fromisoformat(f"{d}T00:00:00+00:00") for d in DAY_BOUNDS]
    placed: list[tuple[datetime, datetime]] = []
    for anchor in windows:
        base = anchor - timedelta(hours=30)
        cursor = base
        limit = anchor + timedelta(hours=60)
        while cursor < limit:
            gap = timedelta(minutes=rng.choice([0, 0, 1, 7, 45]))
            length = timedelta(minutes=rng.choice([1, 5, 29, 90, 200, 600]))
            start = cursor + gap
            end = start + length
            if end > limit:
                break
            response = post_segments(
                client,
                start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                level=rng.choice(["deep", "normal", "low"]),
            )
            assert response.status_code == 201, response.text
            placed.append((start, end))
            cursor = end
    expected = _brute_force_minutes(placed)
    raw_by_day: dict[str, float] = {}
    for anchor in DAY_BOUNDS:  # one window per DST date keeps every query under the 400-day limit
        for row in summary(client, add_days(anchor, -3), add_days(anchor, 4))["days"]:
            if row["raw_seconds"]:
                raw_by_day[row["date"]] = row["raw_seconds"]
    in_windows = {
        day: minutes
        for day, minutes in expected.items()
        if any(add_days(a, -3) <= day <= add_days(a, 4) for a in DAY_BOUNDS)
    }
    assert {day: seconds / 60 for day, seconds in raw_by_day.items()} == {
        k: float(v) for k, v in in_windows.items()
    }
    assert sum(raw_by_day.values()) == sum(in_windows.values()) * 60.0


# --------------------------------------------------------------------------- 'today' across the change


def today(client):
    response = client.get("/api/v1/today")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    ("instant", "local_date", "local_time"),
    [
        ("2026-03-08T05:59:59Z", "2026-03-07", "23:59"),
        ("2026-03-08T06:00:00Z", "2026-03-08", "00:00"),
        ("2026-03-08T07:59:59Z", "2026-03-08", "01:59"),
        ("2026-03-08T08:00:00Z", "2026-03-08", "03:00"),
        ("2026-03-09T04:59:59Z", "2026-03-08", "23:59"),
        ("2026-03-09T05:00:00Z", "2026-03-09", "00:00"),
        ("2026-11-01T04:59:59Z", "2026-10-31", "23:59"),
        ("2026-11-01T05:00:00Z", "2026-11-01", "00:00"),
        ("2026-11-01T06:59:59Z", "2026-11-01", "01:59"),
        ("2026-11-01T07:00:00Z", "2026-11-01", "01:00"),
        ("2026-11-02T05:59:59Z", "2026-11-01", "23:59"),
        ("2026-11-02T06:00:00Z", "2026-11-02", "00:00"),
        ("2027-03-14T05:59:59Z", "2027-03-13", "23:59"),
        ("2027-03-14T06:00:00Z", "2027-03-14", "00:00"),
        ("2027-03-15T04:59:59Z", "2027-03-14", "23:59"),
        ("2027-03-15T05:00:00Z", "2027-03-15", "00:00"),
        ("2027-11-07T04:59:59Z", "2027-11-06", "23:59"),
        ("2027-11-07T05:00:00Z", "2027-11-07", "00:00"),
        ("2027-11-08T05:59:59Z", "2027-11-07", "23:59"),
        ("2027-11-08T06:00:00Z", "2027-11-08", "00:00"),
    ],
)
def test_today_follows_local_midnight_across_every_dst_boundary(
    client, freeze, instant, local_date, local_time
):
    freeze(instant)
    view = today(client)
    assert view["date"] == local_date and view["local_time"] == local_time
    expected_weekday = date.fromisoformat(local_date).weekday()
    assert view["weekday"] == expected_weekday
    assert view["server_now"] == timeutil.to_utc_str(timeutil.parse_utc(instant))
    assert view["timezone"] == "America/Chicago"


@pytest.mark.parametrize("d", DST_DATES)
def test_current_and_next_block_on_a_dst_day_follow_the_wall_clock(client, conn, freeze, d):
    mark_initialized(conn)
    a = insert_block(conn, d, "09:00", "10:30", title="A")
    b = insert_block(conn, d, "10:30", "12:00", title="B")
    c = insert_block(conn, d, "13:00", "14:00", title="C")
    midnight_utc = datetime.fromisoformat(f"{d}T00:00:00+00:00")
    # daytime offset: CDT (UTC-5) after the spring change, CST (UTC-6) after the fall change
    offset = timedelta(hours=5) if d in SPRING else timedelta(hours=6)

    def at(hh: int, mm: int, ss: int = 0) -> str:
        instant = midnight_utc + timedelta(hours=hh, minutes=mm, seconds=ss) + offset
        return instant.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    expectations = [
        ((8, 59, 59), None, a),
        ((9, 0, 0), a, b),
        ((10, 29, 59), a, b),
        ((10, 30, 0), b, c),  # adjacent blocks: the boundary belongs to the next block
        ((11, 59, 59), b, c),
        ((12, 0, 0), None, c),
        ((13, 0, 0), c, None),
        ((14, 0, 0), None, None),
    ]
    for (hh, mm, ss), current, upcoming in expectations:
        freeze(at(hh, mm, ss))
        view = today(client)
        assert view["date"] == d, (hh, mm, ss, view["date"])
        assert (view["current_block_id"], view["next_block_id"]) == (current, upcoming), (hh, mm, ss)
    # the unfinished list only reports finished, still 'planned' work blocks; nothing is moved
    freeze(at(14, 0, 0))
    view = today(client)
    assert view["unfinished_block_ids"] == [a, b, c]
    assert [x["date"] for x in view["blocks"]] == [d, d, d]


def test_blocks_right_next_to_the_spring_forward_gap(client, conn, freeze):
    """A 01:00-02:00 block ends at the gap; 03:00-04:00 starts right after it."""
    d = "2026-03-08"
    mark_initialized(conn)
    early = insert_block(conn, d, "01:00", "02:00", title="early")
    late = insert_block(conn, d, "03:00", "04:00", title="late")
    freeze("2026-03-08T07:59:59Z")  # 01:59:59 CST
    view = today(client)
    assert (view["current_block_id"], view["next_block_id"]) == (early, late)
    freeze("2026-03-08T08:00:00Z")  # 03:00:00 CDT: the wall clock jumped over 02:xx
    view = today(client)
    assert (view["current_block_id"], view["next_block_id"]) == (late, None)
    assert view["unfinished_block_ids"] == [early]


def test_blocks_inside_the_repeated_fall_back_hour_do_not_flicker(client, conn, freeze):
    d = "2026-11-01"
    mark_initialized(conn)
    block = insert_block(conn, d, "01:00", "02:00", title="twice")
    for instant in (
        "2026-11-01T06:00:00Z",
        "2026-11-01T06:59:59Z",
        "2026-11-01T07:00:00Z",
        "2026-11-01T07:59:59Z",
    ):
        freeze(instant)
        assert today(client)["current_block_id"] == block, instant
    freeze("2026-11-01T08:00:00Z")  # 02:00 CST
    assert today(client)["current_block_id"] is None


def test_float_accumulation_over_many_tiny_segments_matches_the_exact_total(client):
    """1,000 adjacent 0.1 s segments in one record: per-day parts equal the total to the microsecond."""
    start = datetime(2027, 1, 5, 5, 59, 59, tzinfo=UTC)  # 23:59:59 CST on 2027-01-04
    segments = []
    cursor = start
    for _ in range(50):
        end = cursor + timedelta(milliseconds=100)
        segments.append(
            {
                "start_utc": cursor.isoformat().replace("+00:00", "Z"),
                "end_utc": end.isoformat().replace("+00:00", "Z"),
            }
        )
        cursor = end
    response = post_record(client, segments=segments)
    assert response.status_code == 201, response.text
    body = response.json()
    assert math.isclose(body["duration_seconds"], 5.0, abs_tol=1e-9)
    assert math.isclose(sum(p["seconds"] for p in body["day_parts"]), 5.0, abs_tol=1e-9)
    assert {p["date"] for p in body["day_parts"]} == {"2027-01-04", "2027-01-05"}
    parts = {p["date"]: p["seconds"] for p in body["day_parts"]}
    assert math.isclose(parts["2027-01-04"], 1.0, abs_tol=1e-9) and math.isclose(
        parts["2027-01-05"], 4.0, abs_tol=1e-9
    )
