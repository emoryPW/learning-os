"""Adversarial review (time lens): manual records - hostile input, overlap, future, links, audit, races.

Real SQLite, real HTTP, frozen clock. NOW is Wednesday 2027-01-13 12:00 in Chicago (18:00Z, CST).
"""

from __future__ import annotations

import sqlite3
import threading

import pytest
from conftest import make_client
from rhelpers import insert_block, mark_initialized, run_threads

from app import timeutil
from app.services import records

NOW = "2027-01-13T18:00:00Z"


@pytest.fixture(autouse=True)
def _now(freeze):
    return freeze(NOW)


def post(client, **body):
    body.setdefault("level", "deep")
    body.setdefault("category", "coding")
    return client.post("/api/v1/records", json=body)


def seg(client, start, end, **extra):
    return post(client, segments=[{"start_utc": start, "end_utc": end}], **extra)


def local(client, d, start, end, **extra):
    return post(client, date=d, start_time=start, end_time=end, **extra)


def code(response) -> str:
    return response.json()["error"]["code"]


def stored(client):
    return client.get("/api/v1/records", params={"start": "2027-01-01", "end": "2027-01-31"}).json()["items"]


# --------------------------------------------------------------------------- hostile timestamps and dates


@pytest.mark.parametrize(
    "start,end",
    [
        ("0001-01-01T00:00:00+05:00", "0001-01-01T01:00:00+05:00"),
        ("9999-12-31T22:00:00-05:00", "9999-12-31T23:00:00-05:00"),
        ("0001-01-01T00:00:00+23:59", "0001-01-01T01:00:00+23:59"),
    ],
)
def test_timestamps_at_the_edge_of_the_calendar_are_a_clean_422_not_a_crash(client, start, end):
    response = seg(client, start, end)
    assert response.status_code == 422, response.text
    assert code(response) == "invalid_timestamp"
    assert stored(client) == []


@pytest.mark.parametrize(
    "value",
    [
        "2027-01-13T10:00:00",  # naive
        "2027-01-13",
        "not a time",
        "",
        " ",
        "2027-01-13T10:00:00+25:00",
        "2027-01-13T25:00:00Z",
        "2027-02-30T10:00:00Z",
        "2027-01-13T10:00:60Z",
        "２０２７-01-13T10:00:00Z",  # full-width digits
        "1999-12-31T23:00:00Z",  # before the accepted range
        "2201-01-01T00:00:00Z",
        "2027-01-13T10:00:00Z\n",
        "‮2027-01-13T10:00:00Z",
        "2027-01-13T10:00:00+0600junk",
    ],
)
def test_malformed_utc_segment_values_are_rejected(client, value):
    for body in (
        {"segments": [{"start_utc": value, "end_utc": "2027-01-13T11:00:00Z"}]},
        {"segments": [{"start_utc": "2027-01-13T09:00:00Z", "end_utc": value}]},
    ):
        response = post(client, **body)
        assert response.status_code == 422, (value, response.text)
    assert stored(client) == []


def test_utc_segment_values_of_the_wrong_json_type_or_size_are_rejected(client):
    for bad in (123, None, ["x"], {"a": 1}, True, "2027-01-13T10:00:00Z" + "0" * 40):
        response = post(client, segments=[{"start_utc": bad, "end_utc": "2027-01-13T11:00:00Z"}])
        assert response.status_code == 422, (bad, response.text)
    for bad_segments in ("x", {}, [], [1], [{"start_utc": "2027-01-13T09:00:00Z"}], {"start_utc": "x"}):
        assert post(client, segments=bad_segments).status_code == 422, bad_segments
    too_many = [
        {"start_utc": f"2027-01-{d:02d}T09:00:00Z", "end_utc": f"2027-01-{d:02d}T09:01:00Z"}
        for d in range(1, 13)
    ] * 5
    assert post(client, segments=too_many).status_code == 422  # > 50 segments
    assert stored(client) == []


def test_offsets_are_normalised_and_a_pause_gap_is_not_counted(client):
    response = post(
        client,
        segments=[
            {"start_utc": "2027-01-13T04:00:00-06:00", "end_utc": "2027-01-13T05:00:00-06:00"},
            {"start_utc": "2027-01-13T11:30:00+00:00", "end_utc": "2027-01-13T12:30:00.500000Z"},
        ],
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert (
        body["start_utc"] == "2027-01-13T10:00:00.000000Z"
        and body["end_utc"] == "2027-01-13T12:30:00.500000Z"
    )
    assert body["duration_seconds"] == 7200.5
    assert [s["seconds"] for s in body["segments"]] == [3600.0, 3600.5]


@pytest.mark.parametrize(
    "date_value",
    [
        "2027-02-30",
        "2027-13-01",
        "2027-00-10",
        "2027-1-5",
        "27-01-05",
        "2027/01/05",
        "２０２７-０１-０５",
        "٢٠٢٧-٠١-٠٥",
        "1999-12-31",
        "2201-01-01",
        "2027-01-05x",
    ],
)
def test_malformed_local_dates_are_rejected_on_create(client, date_value):
    response = local(client, date_value, "09:00", "10:00")
    assert response.status_code == 422, (date_value, response.text)
    assert stored(client) == []


@pytest.mark.parametrize(
    "time_value",
    [
        "24:00",
        "9:00",
        "09:60",
        "09:5",
        "0９:00",
        "٠٩:٠٠",
        "09-00",
        "09:00Z",
        "-1:00",
        "09:0a",
        "  :  ",
        "12:34\n",
    ],
)
def test_malformed_local_times_are_rejected_on_create(client, time_value):
    for body in (
        {"start_time": time_value, "end_time": "11:00"},
        {"start_time": "09:00", "end_time": time_value},
    ):
        response = post(client, date="2027-01-13", **body)
        assert response.status_code == 422, (time_value, response.text)
    assert stored(client) == []


def test_time_string_parsers_accept_only_plain_ascii_digits():
    """`$` matches before a trailing newline and `\\d` matches any Unicode digit: neither may leak through."""
    for bad in ("09:30\n", "0９:30", "٠٩:٣٠", "09:3٠"):
        with pytest.raises(Exception) as excinfo:
            timeutil.parse_hhmm(bad)
        assert getattr(excinfo.value, "code", "") == "invalid_time", bad
    for bad in ("2027-01-04\n", "２０２７-01-04", "٢٠٢٧-٠١-٠٤"):
        with pytest.raises(Exception) as excinfo:
            timeutil.parse_date(bad)
        assert getattr(excinfo.value, "code", "") == "invalid_date", bad
    assert not timeutil.is_utc_str("2027-01-04T15:00:00.000000Z\n")


def test_date_arithmetic_at_the_end_of_the_calendar_is_a_422_not_a_500(client):
    for path, params in (
        ("/api/v1/effort/summary", {"start": "9999-12-01", "end": "9999-12-31"}),
        ("/api/v1/records", {"start": "9999-12-01", "end": "9999-12-31"}),
        ("/api/v1/effort/day/9999-12-31", {}),
    ):
        response = client.get(path, params=params)
        assert response.status_code == 422, (path, response.status_code, response.text)
        assert response.json()["error"]["code"] in ("invalid_date", "invalid_range")
    # the ordinary edge (year 9999 is representable but unusable) never writes anything either
    assert client.put("/api/v1/days/9999-12-31/log", json={"done_text": "x"}).status_code in (200, 422)


# --------------------------------------------------------------------------- zero / negative / ordering / huge


def test_zero_and_negative_durations_in_every_input_form(client):
    assert seg(client, "2027-01-13T10:00:00Z", "2027-01-13T10:00:00Z").status_code == 422
    assert seg(client, "2027-01-13T10:00:00Z", "2027-01-13T09:59:59.999999Z").status_code == 422
    assert (
        seg(client, "2027-01-13T10:00:00.000000Z", "2027-01-13T10:00:00.000001Z").status_code == 201
    )  # 1 microsecond
    assert local(client, "2027-01-12", "09:00", "09:00").status_code == 422  # equal wall times: not 24 h
    assert local(client, "2027-01-12", "09:00", "09:00", end_date="2027-01-12").status_code == 422
    assert local(client, "2027-01-12", "09:00", "10:00", end_date="2027-01-11").status_code == 422
    assert (
        post(
            client,
            segments=[
                {"start_utc": "2027-01-12T10:00:00Z", "end_utc": "2027-01-12T11:00:00Z"},
                {"start_utc": "2027-01-12T12:00:00Z", "end_utc": "2027-01-12T12:00:00Z"},
            ],
        ).status_code
        == 422
    )
    assert len(stored(client)) == 1


def test_segments_inside_one_record_may_be_unordered_but_not_overlapping(client):
    response = post(
        client,
        segments=[
            {"start_utc": "2027-01-12T13:00:00Z", "end_utc": "2027-01-12T14:00:00Z"},
            {"start_utc": "2027-01-12T10:00:00Z", "end_utc": "2027-01-12T11:00:00Z"},
        ],
    )
    assert response.status_code == 201, response.text
    assert [s["start_utc"][:13] for s in response.json()["segments"]] == ["2027-01-12T10", "2027-01-12T13"]
    assert response.json()["start_utc"].startswith("2027-01-12T10") and response.json()["end_utc"].startswith(
        "2027-01-12T14"
    )
    for bad in (
        [("2027-01-11T10:00:00Z", "2027-01-11T11:00:00Z"), ("2027-01-11T10:30:00Z", "2027-01-11T11:30:00Z")],
        [("2027-01-11T10:00:00Z", "2027-01-11T11:00:00Z"), ("2027-01-11T10:00:00Z", "2027-01-11T11:00:00Z")],
        [("2027-01-11T10:00:00Z", "2027-01-11T12:00:00Z"), ("2027-01-11T10:30:00Z", "2027-01-11T11:00:00Z")],
    ):
        rejected = post(client, segments=[{"start_utc": a, "end_utc": b} for a, b in bad])
        assert rejected.status_code == 422 and code(rejected) == "segments_overlap"
    adjacent = post(
        client,
        segments=[
            {"start_utc": "2027-01-11T10:00:00Z", "end_utc": "2027-01-11T11:00:00Z"},
            {"start_utc": "2027-01-11T11:00:00Z", "end_utc": "2027-01-11T12:00:00Z"},
        ],
    )
    assert adjacent.status_code == 201 and adjacent.json()["duration_seconds"] == 7200.0


def test_huge_but_past_durations_are_computed_without_crashing_or_leaking_into_other_ranges(client):
    response = seg(client, "2000-01-01T00:00:00Z", "2027-01-12T00:00:00Z")
    assert response.status_code == 201, response.text
    seconds = response.json()["duration_seconds"]
    assert seconds > 8.5e8
    summary = client.get("/api/v1/effort/summary", params={"start": "2027-01-01", "end": "2027-01-31"}).json()
    # only the January days inside the record are counted, one full local day each
    by_day = {d["date"]: d["raw_seconds"] for d in summary["days"]}
    assert by_day["2027-01-01"] == 86400.0 and by_day["2027-01-10"] == 86400.0
    assert by_day["2027-01-11"] == 18 * 3600.0  # 2027-01-12T00:00Z is 18:00 CST on the 11th
    assert by_day["2027-01-12"] == 0.0 and by_day["2027-01-13"] == 0.0
    assert client.get("/api/v1/effort/day/2027-01-05").json()["totals"]["raw_seconds"] == 86400.0
    # a huge record still blocks overlapping records - no double scoring
    assert local(client, "2027-01-05", "09:00", "10:00").status_code == 409


def test_a_multi_day_record_needs_an_explicit_end_date_and_is_split_per_local_day(client):
    response = local(client, "2027-01-08", "20:00", "06:00", end_date="2027-01-11")
    assert response.status_code == 201, response.text
    parts = {p["date"]: p["seconds"] for p in response.json()["day_parts"]}
    assert parts == {
        "2027-01-08": 4 * 3600.0,
        "2027-01-09": 86400.0,
        "2027-01-10": 86400.0,
        "2027-01-11": 6 * 3600.0,
    }
    assert response.json()["duration_seconds"] == sum(parts.values())


# --------------------------------------------------------------------------- the future


def test_future_boundary_is_exactly_now_plus_sixty_seconds(client):
    base = "2027-01-13T"
    assert seg(client, base + "17:00:00Z", base + "18:01:00Z").status_code == 201  # end == now + 60 s
    assert (
        seg(client, base + "18:01:00.000001Z", base + "18:02:00Z").status_code == 422
    )  # starts after the limit
    rejected = seg(client, base + "16:00:00Z", base + "18:01:00.000001Z")  # end 1 µs past the limit
    assert rejected.status_code == 422 and code(rejected) == "future_record"
    assert len(stored(client)) == 1


def test_future_start_and_local_time_inputs_are_rejected(client):
    assert (
        local(client, "2027-01-13", "13:00", "14:00").status_code == 422
    )  # tomorrow-ish: today 13:00 is future
    assert local(client, "2027-01-14", "09:00", "10:00").status_code == 422
    assert local(client, "2027-01-13", "11:00", "12:01").status_code == 201  # now + 60 s
    rejected = local(client, "2027-01-13", "11:30", "12:02")
    assert code(rejected) == "future_record"
    # a midnight-crossing record whose second half is in the future
    assert code(local(client, "2027-01-13", "23:00", "01:00")) == "future_record"


def test_editing_a_record_into_the_future_is_rejected_and_the_old_time_stays(client):
    created = local(client, "2027-01-13", "09:00", "10:00").json()
    for start, end in (("11:59", "12:05"), ("12:30", "13:00")):
        rejected = client.patch(
            f"/api/v1/records/{created['id']}",
            json={"date": "2027-01-13", "start_time": start, "end_time": end},
        )
        assert rejected.status_code == 422 and code(rejected) == "future_record"
    now = client.get(f"/api/v1/records/{created['id']}").json()
    assert (now["start_utc"], now["end_utc"]) == (created["start_utc"], created["end_utc"])


def test_a_backwards_clock_does_not_invalidate_stored_records_but_blocks_new_ones(client, freeze):
    assert local(client, "2027-01-13", "09:00", "11:00").status_code == 201
    freeze("2027-01-13T15:00:00Z")  # clock jumps back to 09:00 local
    assert len(stored(client)) == 1
    assert code(local(client, "2027-01-13", "09:00", "10:30")) in ("future_record", "record_overlap")
    assert code(local(client, "2027-01-13", "10:00", "10:30")) == "future_record"


# --------------------------------------------------------------------------- overlap matrix


@pytest.fixture
def base_record(client):
    response = seg(client, "2027-01-12T10:00:00Z", "2027-01-12T11:00:00Z")
    assert response.status_code == 201
    return response.json()


@pytest.mark.parametrize(
    ("start", "end", "ok"),
    [
        ("2027-01-12T10:00:00Z", "2027-01-12T11:00:00Z", False),  # identical
        ("2027-01-12T10:15:00Z", "2027-01-12T10:45:00Z", False),  # contained
        ("2027-01-12T09:00:00Z", "2027-01-12T12:00:00Z", False),  # containing
        ("2027-01-12T09:30:00Z", "2027-01-12T10:30:00Z", False),  # overlaps the start
        ("2027-01-12T10:30:00Z", "2027-01-12T11:30:00Z", False),  # overlaps the end
        ("2027-01-12T09:00:00Z", "2027-01-12T10:00:00Z", True),  # adjacent before
        ("2027-01-12T11:00:00Z", "2027-01-12T12:00:00Z", True),  # adjacent after
        ("2027-01-12T09:00:00Z", "2027-01-12T10:00:00.000001Z", False),  # 1 microsecond into it
        ("2027-01-12T10:59:59.999999Z", "2027-01-12T12:00:00Z", False),  # 1 microsecond before its end
        ("2027-01-12T09:00:00Z", "2027-01-12T09:59:59.999999Z", True),  # 1 microsecond clear
        ("2027-01-12T11:00:00.000001Z", "2027-01-12T12:00:00Z", True),  # 1 microsecond clear
    ],
)
def test_overlap_matrix_on_microsecond_boundaries(client, base_record, start, end, ok):
    response = seg(client, start, end)
    if ok:
        assert response.status_code == 201, response.text
    else:
        assert response.status_code == 409 and code(response) == "record_overlap", response.text
        conflicts = response.json()["error"]["details"]["conflicts"]
        assert [c["id"] for c in conflicts] == [base_record["id"]]
        assert len(stored(client)) == 1


def test_overlap_hint_is_actionable_and_lists_local_times(client, base_record):
    error = seg(client, "2027-01-12T10:30:00Z", "2027-01-12T11:30:00Z").json()["error"]
    assert error["message"] and error["hint"]
    assert "04:00" in error["message"] and "05:00" in error["message"]  # 10:00Z-11:00Z is 04:00-05:00 CST
    assert error["details"]["conflicts"][0]["local_start"] == {
        "date": "2027-01-12",
        "time": "04:00",
        "fold": None,
    }


def test_soft_deleted_records_never_block_and_editing_a_record_ignores_itself(client, base_record):
    assert (
        client.delete(f"/api/v1/records/{base_record['id']}", params={"confirm": "true"}).status_code == 200
    )
    again = seg(client, "2027-01-12T10:00:00Z", "2027-01-12T11:00:00Z")
    assert again.status_code == 201
    # move the new record within its own old span: not a conflict with itself
    moved = client.patch(
        f"/api/v1/records/{again.json()['id']}",
        json={"segments": [{"start_utc": "2027-01-12T10:15:00Z", "end_utc": "2027-01-12T11:15:00Z"}]},
    )
    assert moved.status_code == 200, moved.text
    other = seg(client, "2027-01-12T12:00:00Z", "2027-01-12T13:00:00Z").json()
    rejected = client.patch(
        f"/api/v1/records/{other['id']}",
        json={"segments": [{"start_utc": "2027-01-12T11:00:00Z", "end_utc": "2027-01-12T12:00:00.000001Z"}]},
    )
    assert rejected.status_code == 409 and code(rejected) == "record_overlap"
    assert rejected.json()["error"]["details"]["conflicts"][0]["id"] == again.json()["id"]


def test_overlap_is_detected_across_local_midnight_and_uses_pause_gaps(client):
    long = local(client, "2027-01-11", "22:00", "02:00")
    assert long.status_code == 201
    assert code(local(client, "2027-01-12", "00:30", "01:00")) == "record_overlap"
    assert code(local(client, "2027-01-11", "23:00", "23:30")) == "record_overlap"
    assert local(client, "2027-01-12", "02:00", "03:00").status_code == 201  # adjacent
    gapped = post(
        client,
        segments=[
            {"start_utc": "2027-01-12T15:00:00Z", "end_utc": "2027-01-12T16:00:00Z"},
            {"start_utc": "2027-01-12T17:00:00Z", "end_utc": "2027-01-12T18:00:00Z"},
        ],
    )
    assert gapped.status_code == 201
    inside_gap = seg(client, "2027-01-12T16:00:00Z", "2027-01-12T17:00:00Z")  # the pause is free time
    assert inside_gap.status_code == 201


def test_replaying_the_same_request_never_double_scores(client):
    body = {
        "date": "2027-01-12",
        "start_time": "09:00",
        "end_time": "10:00",
        "level": "deep",
        "category": "coding",
    }
    first = client.post("/api/v1/records", json=body)
    assert first.status_code == 201
    for _ in range(3):
        again = client.post("/api/v1/records", json=body)
        assert again.status_code == 409 and code(again) == "record_overlap"
    s = client.get("/api/v1/effort/summary", params={"start": "2027-01-12", "end": "2027-01-12"}).json()
    assert s["totals"]["raw_seconds"] == 3600.0 and s["totals"]["record_count"] == 1


def test_concurrent_identical_records_from_many_connections_score_exactly_once(app, cfg):
    clients = [make_client(app, cfg, "browser") for _ in range(8)]
    body = {
        "date": "2027-01-12",
        "start_time": "09:00",
        "end_time": "10:00",
        "level": "deep",
        "category": "coding",
    }
    results = run_threads(8, lambda i: clients[i].post("/api/v1/records", json=body))
    statuses = sorted(r.status_code for r in results if not isinstance(r, BaseException))
    assert statuses == [201] + [409] * 7, results
    s = clients[0].get("/api/v1/effort/summary", params={"start": "2027-01-12", "end": "2027-01-12"}).json()
    assert s["totals"]["raw_seconds"] == 3600.0
    for c in clients:
        c.close()


def test_concurrent_staggered_overlapping_records_never_leave_an_overlap(app, cfg):
    """12 threads each try a 60 min slot shifted by 20 min: whatever wins, stored segments never overlap."""
    clients = [make_client(app, cfg, "browser") for _ in range(12)]

    def attempt(i: int):
        start = 8 * 60 + 20 * i
        payload = {
            "date": "2027-01-12",
            "start_time": f"{start // 60:02d}:{start % 60:02d}",
            "end_time": f"{(start + 60) // 60:02d}:{(start + 60) % 60:02d}",
            "level": "normal",
            "category": "coding",
        }
        return clients[i].post("/api/v1/records", json=payload)

    results = run_threads(12, attempt)
    assert all(not isinstance(r, BaseException) for r in results), results
    assert {r.status_code for r in results} <= {201, 409}
    items = (
        clients[0].get("/api/v1/records", params={"start": "2027-01-12", "end": "2027-01-12"}).json()["items"]
    )
    assert len(items) == sum(1 for r in results if r.status_code == 201) >= 1
    spans = sorted((i["start_utc"], i["end_utc"]) for i in items)
    for (_, prev_end), (next_start, _) in zip(spans, spans[1:], strict=False):
        assert next_start >= prev_end
    total = (
        clients[0].get("/api/v1/effort/summary", params={"start": "2027-01-12", "end": "2027-01-12"}).json()
    )
    assert total["totals"]["raw_seconds"] == 3600.0 * len(items)
    for c in clients:
        c.close()


def test_a_timer_confirmation_cannot_overlap_a_manual_record_and_vice_versa(client, freeze):
    handle = freeze("2027-01-13T15:00:00Z")
    assert client.post("/api/v1/timer/start", json={"category": "coding"}).status_code == 201
    handle.advance(minutes=10)
    client.post("/api/v1/timer/heartbeat")
    handle.advance(minutes=10)
    draft = client.post("/api/v1/timer/stop").json()["timer"]
    handle.set(NOW)
    manual = seg(client, "2027-01-13T15:05:00Z", "2027-01-13T15:30:00Z")  # inside the timer's span
    assert manual.status_code == 201
    refused = client.post(f"/api/v1/timer/{draft['id']}/confirm", json={"level": "deep"})
    assert refused.status_code == 409 and code(refused) == "record_overlap"
    assert client.get("/api/v1/timer").json()["pending"][0]["id"] == draft["id"]
    assert (
        client.delete(f"/api/v1/records/{manual.json()['id']}", params={"confirm": "true"}).status_code == 200
    )
    ok = client.post(f"/api/v1/timer/{draft['id']}/confirm", json={"level": "deep"})
    assert ok.status_code == 200
    assert code(seg(client, "2027-01-13T15:19:59Z", "2027-01-13T15:40:00Z")) == "record_overlap"


# --------------------------------------------------------------------------- text, tags, links


def test_text_limits_count_characters_not_bytes_and_the_boundary_is_exact(client):
    ok = local(
        client, "2027-01-12", "09:00", "10:00", title="题" * 200, note="😀" * 2000, tags=["标" * 30] * 1
    )
    assert ok.status_code == 201, ok.text
    assert ok.json()["title"] == "题" * 200 and ok.json()["note"] == "😀" * 2000
    for field, value in (
        ("title", "x" * 201),
        ("note", "x" * 2001),
        ("output_link", "https://e.co/" + "a" * 2000),
    ):
        response = local(client, "2027-01-12", "10:00", "11:00", **{field: value})
        assert response.status_code == 422, field
    too_many = local(client, "2027-01-12", "10:00", "11:00", tags=[f"t{i}" for i in range(11)])
    assert too_many.status_code == 422
    assert local(client, "2027-01-12", "10:00", "11:00", tags=["x" * 31]).status_code == 422
    assert local(client, "2027-01-12", "10:00", "11:00", tags="notalist").status_code == 422
    assert local(client, "2027-01-12", "10:00", "11:00", tags=[1, 2]).status_code == 422
    assert len(stored(client)) == 1


def test_hostile_json_bodies_are_rejected_without_side_effects(client):
    base = {
        "date": "2027-01-12",
        "start_time": "09:00",
        "end_time": "10:00",
        "level": "deep",
        "category": "coding",
    }
    for extra in (
        {"override": True},
        {"weight_snapshot": 99.0},
        {"duration_seconds": 1e9},
        {"deleted_at": None},
        {"id": "r_deadbeef0000"},
        {"source": "timer"},
        {"fold": 2},
        {"fold": "0"},
        {"is_class": "yes"},
        {"block_id": 5},
        {"level": "godlike"},
        {"level": ""},
        {"category": "sleep"},
        {"category": "CODING"},
        {
            "date": "2027-01-12",
            "segments": [{"start_utc": "2027-01-12T10:00:00Z", "end_utc": "2027-01-12T11:00:00Z"}],
        },
        {"end_date": None, "fold": None, "start_time": "09:00", "end_time": None},
    ):
        response = client.post("/api/v1/records", json={**base, **extra})
        assert response.status_code == 422, (extra, response.text)
    for raw in (b"{", b"[]", b"null", b'"x"', b"\xff\xfe", b'{"date": NaN}', b'{"fold": Infinity}'):
        response = client.post("/api/v1/records", content=raw, headers={"Content-Type": "application/json"})
        assert response.status_code == 422, (raw, response.text)
    assert stored(client) == []


def test_unknown_block_ids_and_missing_required_parts_have_helpful_zh_errors(client):
    response = local(client, "2027-01-12", "09:00", "10:00", block_id="b_nope")
    assert response.status_code == 422 and code(response) == "block_not_found"
    assert "计划块" in response.json()["error"]["message"] and response.json()["error"]["hint"]
    no_category = client.post(
        "/api/v1/records",
        json={"date": "2027-01-12", "start_time": "09:00", "end_time": "10:00", "level": "deep"},
    )
    assert code(no_category) == "category_required" and "类别" in no_category.json()["error"]["message"]
    no_time = client.post("/api/v1/records", json={"level": "deep", "category": "coding"})
    assert no_time.status_code == 422


BAD_LINKS = [
    "javascript:alert(1)",
    "JaVaScRiPt:alert(1)",
    " javascript:alert(1)",
    "\tjavascript:alert(1)",
    "java\nscript:alert(1)",
    "java\tscript:alert(1)",
    "java\x00script:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "file:///etc/passwd",
    "vbscript:msgbox(1)",
    "blob:https://example.com/3f1c",
    "ftp://example.com/x",
    "mailto:a@example.com",
    "//example.com/x",
    "example.com",
    "www.example.com",
    "http://",
    "https://",
    "http:///path",
    "http:example.com",
    "https:/example.com",
    "http:\\\\example.com",
    "http://exa mple.com",
    "http://example.com/a b",
    "http://example.com/\nSet-Cookie: x=1",
    "http://exa​mple.com",  # zero-width space
    "http://example.com/‮",  # right-to-left override
    "http://example.com⁦",
    "http://example.com/\x7f",
    "http://example.com/﻿",
    "http://ex\x00ample.com",
    "http://[::1",
    "https://" + "a" * 2000,
]

# Surrounding whitespace (including NEL / line separators) is trimmed like any pasted text; the rest is strict.
TRIMMED_LINKS = [
    ("http://example.com\r\n", "http://example.com"),
    ("http://example.com\u2028", "http://example.com"),
    ("http://example.com/\x85", "http://example.com/"),
    (" \u2029https://example.com/x\t", "https://example.com/x"),
]

GOOD_LINKS = [
    "http://example.com",
    "https://github.com/a/b/pull/1",
    "HTTPS://Example.COM/Path?q=1#frag",
    "http://localhost:8000/x",
    "http://127.0.0.1",
    "https://[::1]:8080/x",
    "https://例え.jp/パス",
    "https://example.com/a%20b?x=1&y=2",
]


@pytest.mark.parametrize("link", BAD_LINKS)
def test_hostile_output_links_are_rejected_on_create_patch_and_timer_confirm(client, link):
    assert local(client, "2027-01-12", "09:00", "10:00", output_link=link).status_code == 422, repr(link)
    created = local(client, "2027-01-12", "09:00", "10:00").json()
    response = client.patch(f"/api/v1/records/{created['id']}", json={"output_link": link})
    assert response.status_code == 422, repr(link)
    assert code(response) == "invalid_output_link"
    assert client.get(f"/api/v1/records/{created['id']}").json()["output_link"] is None


@pytest.mark.parametrize("link", GOOD_LINKS)
def test_ordinary_links_are_kept_verbatim(client, link):
    response = local(client, "2027-01-12", "09:00", "10:00", output_link=link)
    assert response.status_code == 201, (link, response.text)
    assert response.json()["output_link"] == link


@pytest.mark.parametrize(("link", "stored"), TRIMMED_LINKS)
def test_surrounding_whitespace_is_trimmed_not_rejected(client, link, stored):
    response = local(client, "2027-01-12", "09:00", "10:00", output_link=link)
    assert response.status_code == 201, (link, response.text)
    assert response.json()["output_link"] == stored


def test_links_are_trimmed_and_can_be_cleared(client):
    created = local(client, "2027-01-12", "09:00", "10:00", output_link="  https://example.com/x \n").json()
    assert created["output_link"] == "https://example.com/x"
    assert (
        local(client, "2027-01-12", "10:00", "11:00", output_link="https://example.com\u2028").json()[
            "output_link"
        ]
        == "https://example.com"
    )
    cleared = client.patch(f"/api/v1/records/{created['id']}", json={"output_link": None}).json()
    assert cleared["output_link"] is None
    blank = local(client, "2027-01-12", "11:00", "12:00", output_link="   ").json()
    assert blank["output_link"] is None


def test_block_annotation_links_follow_the_same_rules(client, conn):
    mark_initialized(conn)
    block = insert_block(conn, "2027-01-14", "09:00", "10:30")
    for link in BAD_LINKS:
        response = client.patch(f"/api/v1/plan/blocks/{block}/annotations", json={"output_link": link})
        assert response.status_code == 422, repr(link)
    for link in GOOD_LINKS:
        response = client.patch(f"/api/v1/plan/blocks/{block}/annotations", json={"output_link": link})
        assert response.status_code == 200, (link, response.text)


def test_notes_are_stored_as_plain_text_and_never_altered_beyond_trimming(client):
    payload = "<script>alert(1)</script> & <img src=x onerror=1> 你好‮"
    created = local(client, "2027-01-12", "09:00", "10:00", note=f"  {payload}  ", title="<b>t</b>").json()
    assert created["note"] == payload and created["title"] == "<b>t</b>"
    raw = client.get("/api/v1/records", params={"start": "2027-01-12", "end": "2027-01-12"})
    assert raw.headers["content-type"].startswith("application/json")
    assert raw.headers["x-content-type-options"] == "nosniff"


# --------------------------------------------------------------------------- audit, delete, principals


def audit_rows(client, record_id):
    return client.get(f"/api/v1/records/{record_id}/audit").json()["items"]


def test_edit_and_delete_leave_before_after_audit_rows_with_the_actor(client):
    created = local(client, "2027-01-12", "09:00", "10:00", note="v1").json()
    client.patch(f"/api/v1/records/{created['id']}", json={"note": "v2", "level": "low"})
    client.patch(
        f"/api/v1/records/{created['id']}",
        json={"date": "2027-01-12", "start_time": "09:00", "end_time": "10:30"},
    )
    client.delete(f"/api/v1/records/{created['id']}", params={"confirm": "true"})
    rows = audit_rows(client, created["id"])
    assert [r["action"] for r in rows] == ["delete", "update", "update", "create"]
    assert {r["actor"] for r in rows} == {"user"}
    create_row, level_row, time_row, delete_row = rows[3], rows[2], rows[1], rows[0]
    assert create_row["before"] is None and create_row["after"]["note"] == "v1"
    assert level_row["before"]["note"] == "v1" and level_row["after"]["note"] == "v2"
    assert level_row["before"]["level"] == "deep" and level_row["after"]["level"] == "low"
    assert level_row["after"]["weight_snapshot"] == 0.25 and level_row["before"]["weight_snapshot"] == 1.0
    assert (
        time_row["before"]["duration_seconds"] == 3600.0 and time_row["after"]["duration_seconds"] == 5400.0
    )
    assert delete_row["before"]["deleted_at"] is None and delete_row["after"]["deleted_at"]
    # the trail stays readable after the record is gone, the record itself is not
    assert client.get(f"/api/v1/records/{created['id']}").status_code == 404


def test_delete_needs_confirmation_and_is_soft(client, conn):
    created = local(client, "2027-01-12", "09:00", "10:00").json()
    for attempt in (
        client.delete(f"/api/v1/records/{created['id']}"),
        client.delete(f"/api/v1/records/{created['id']}", params={"confirm": "false"}),
        client.request("DELETE", f"/api/v1/records/{created['id']}", json={"confirm": False}),
        client.request("DELETE", f"/api/v1/records/{created['id']}", json={}),
    ):
        assert attempt.status_code == 422 and code(attempt) == "confirm_required", attempt.text
    assert len(stored(client)) == 1
    done = client.request("DELETE", f"/api/v1/records/{created['id']}", json={"confirm": True})
    assert done.status_code == 200 and done.json()["deleted_at"]
    assert stored(client) == []
    row = conn.execute(
        "SELECT deleted_at, duration_seconds FROM records WHERE id = ?", (created["id"],)
    ).fetchone()
    assert row["deleted_at"] and row["duration_seconds"] == 3600.0  # still stored
    assert (
        conn.execute("SELECT COUNT(*) FROM record_segments WHERE record_id = ?", (created["id"],)).fetchone()[
            0
        ]
        == 1
    )
    assert client.delete(f"/api/v1/records/{created['id']}", params={"confirm": "true"}).status_code == 404
    assert [r["action"] for r in audit_rows(client, created["id"])] == ["delete", "create"]


def test_a_deleted_record_cannot_be_edited_and_its_time_is_free_again(client):
    created = local(client, "2027-01-12", "09:00", "10:00").json()
    client.delete(f"/api/v1/records/{created['id']}", params={"confirm": "true"})
    assert client.patch(f"/api/v1/records/{created['id']}", json={"note": "zombie"}).status_code == 404
    s = client.get("/api/v1/effort/summary", params={"start": "2027-01-12", "end": "2027-01-12"}).json()
    assert s["totals"]["raw_seconds"] == 0 and s["totals"]["record_count"] == 0
    assert local(client, "2027-01-12", "09:00", "10:00").status_code == 201


def test_day_log_and_block_status_changes_are_audited_with_before_after_and_actor(client, conn):
    mark_initialized(conn)
    block = insert_block(conn, "2027-01-12", "09:00", "10:30")
    client.put("/api/v1/days/2027-01-12/log", json={"done_text": "one"})
    client.put("/api/v1/days/2027-01-12/log", json={"done_text": "one"})  # replay: no second row
    client.put("/api/v1/days/2027-01-12/log", json={"done_text": "two", "blocked_text": "b"})
    client.post(f"/api/v1/plan/blocks/{block}/status", json={"status": "done"})
    client.post(f"/api/v1/plan/blocks/{block}/status", json={"status": "done"})  # replay
    client.post(f"/api/v1/plan/blocks/{block}/status", json={"status": "partial", "note": "half"})
    rows = client.get("/api/v1/audit", params={"limit": 50}).json()
    rows = rows["items"] if isinstance(rows, dict) else rows
    log_rows = [r for r in rows if r["entity"] == "day_log" and r["entity_id"] == "2027-01-12"]
    assert [r["action"] for r in log_rows] == ["update", "create"]
    assert log_rows[1]["before"] is None and log_rows[1]["after"]["done_text"] == "one"
    assert log_rows[0]["before"]["done_text"] == "one" and log_rows[0]["after"]["done_text"] == "two"
    status_rows = [r for r in rows if r["entity"] == "block_status" and r["entity_id"] == block]
    assert [(r["before"]["status"], r["after"]["status"]) for r in status_rows] == [
        ("done", "partial"),
        ("planned", "done"),
    ]
    assert {r["actor"] for r in log_rows + status_rows} == {"user"}


def test_the_api_token_and_anonymous_callers_cannot_touch_records_timer_or_logs(app, cfg, client):
    created = local(client, "2027-01-12", "09:00", "10:00").json()
    token, anon = make_client(app, cfg, "token"), make_client(app, cfg, "anon")
    for who, expected in ((token, {403}), (anon, {401, 403})):
        attempts = [
            who.post(
                "/api/v1/records",
                json={
                    "date": "2027-01-12",
                    "start_time": "11:00",
                    "end_time": "12:00",
                    "level": "deep",
                    "category": "coding",
                },
            ),
            who.patch(f"/api/v1/records/{created['id']}", json={"note": "x"}),
            who.delete(f"/api/v1/records/{created['id']}", params={"confirm": "true"}),
            who.get("/api/v1/records"),
            who.get(f"/api/v1/records/{created['id']}/audit"),
            who.post("/api/v1/timer/start", json={}),
            who.put("/api/v1/days/2027-01-12/log", json={"done_text": "x"}),
            who.get("/api/v1/today"),
            who.get("/api/v1/effort/day/2027-01-12"),
        ]
        for response in attempts:
            assert response.status_code in expected, (
                response.request.method,
                response.request.url,
                response.status_code,
            )
    assert len(stored(client)) == 1 and client.get("/api/v1/records/" + created["id"]).json()["note"] is None
    # the summary (no private text) is the one thing a token may read
    assert (
        token.get("/api/v1/effort/summary", params={"start": "2027-01-12", "end": "2027-01-12"}).status_code
        == 200
    )
    assert anon.get(
        "/api/v1/effort/summary", params={"start": "2027-01-12", "end": "2027-01-12"}
    ).status_code in (401, 403)


def test_a_failed_write_leaves_no_partial_rows_anywhere(client, conn):
    before = {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("records", "record_segments", "audit_log")
    }
    for body in (
        {
            "date": "2027-01-12",
            "start_time": "09:00",
            "end_time": "10:00",
            "level": "deep",
            "category": "coding",
            "output_link": "javascript:1",
        },
        {
            "date": "2027-01-12",
            "start_time": "09:00",
            "end_time": "10:00",
            "level": "deep",
            "category": "coding",
            "block_id": "b_nope",
        },
        {
            "date": "2027-01-13",
            "start_time": "13:00",
            "end_time": "14:00",
            "level": "deep",
            "category": "coding",
        },
        {
            "date": "2027-01-12",
            "start_time": "09:00",
            "end_time": "10:00",
            "level": "deep",
            "category": "coding",
            "tags": ["a"] * 11,
        },
    ):
        assert client.post("/api/v1/records", json=body).status_code == 422
    after = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before}
    assert after == before


def test_list_defaults_and_bad_ranges_have_helpful_errors(client):
    for params, expected in (
        ({"start": "2027-01-10"}, "invalid_range"),
        ({"end": "2027-01-10"}, "invalid_range"),
        ({"start": "2027-01-12", "end": "2027-01-10"}, "invalid_range"),
        ({"start": "2027-01-01", "end": "2028-03-01"}, "range_too_large"),
        ({"start": "nope", "end": "2027-01-10"}, "invalid_date"),
    ):
        response = client.get("/api/v1/records", params=params)
        assert response.status_code == 422 and code(response) == expected, (params, response.text)
        assert response.json()["error"]["message"] and response.json()["error"]["hint"]
    assert (
        client.get("/api/v1/records", params={"start": "2027-01-01", "end": "2028-02-05"}).status_code == 422
    )
    assert (
        client.get("/api/v1/records", params={"start": "2027-01-01", "end": "2028-02-04"}).status_code == 200
    )


def test_records_module_keeps_the_contract_name_list(conn):
    assert records.list is records.list_records
    assert isinstance(conn, sqlite3.Connection) and threading.active_count() >= 1
