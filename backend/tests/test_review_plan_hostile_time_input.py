"""Attack: non-ASCII digits and other look-alike time/date strings in operations, on BOTH channels.

Regression for a real defect: `\\d` in the HH:MM pattern matched Unicode digits, so "1٤:00" passed validation, was
stored verbatim, and then broke the string-ordered overlap check: a proposal could put a block on top of a
protected class (Wed 14:00-17:00) and the conflict was never seen.
"""

from __future__ import annotations

import pytest
from plan_helpers import add_op, by_slot, propose_ops, template_op, update_op
from review_plan_support import (
    NOW,
    PLAN_START,
    PLAN_URL,
    PROPOSALS_URL,
    bid,
    error,
    fingerprint_all,
    make_proposal,
    start_plan,
)

from app import timeutil
from app.services import planread

WED = "2026-10-14"  # class day: 14:00-17:00 Python (51046), 17:00-19:30 Databases (53001)

BAD_TIMES = [
    "0٩:00",  # Arabic-Indic nine
    "1٤:00",  # Arabic-Indic four (the class-overlap exploit)
    "1１:30",  # fullwidth one
    "0९:00",  # Devanagari nine
    "09:00\n",  # trailing newline
    "\n09:00",
    " 09:00",
    "09:00 ",
    "9:00",
    "24:00",
    "09:60",
    "09:00:00",
    "٠٩:٠٠",
    "09：00",  # fullwidth colon
]
BAD_DATES = [
    "２０２６-１０-１４",  # fullwidth digits
    "٢٠٢٦-١٠-١٤",  # Arabic-Indic digits
    "2026-10-14\n",
    " 2026-10-14",
    "2026-1-14",
    "20261014",
    "2026-02-30",
    "2026-13-01",
    "0000-01-01",
]


def _mangled_ops(bad: str) -> list[tuple[str, dict]]:
    """One operation per kind of field that carries a time, each with `bad` in that field."""
    return [
        ("add.start", add_op(WED, bad, "15:00")),
        ("add.end", add_op("2026-10-15", "20:00", bad)),
        ("update.start", update_op(bid("2026-10-13", "tue-E1"), start_time=bad)),
        ("update.end", update_op(bid("2026-10-13", "tue-E1"), end_time=bad)),
        (
            "template.set.start",
            template_op("2026-10-19", [{"slot_key": "mon-E", "set": {"start_time": bad}}]),
        ),
        (
            "template.add.end",
            template_op(
                "2026-10-19",
                [
                    {
                        "add": {
                            "slot_key": "mon-X",
                            "weekday": 0,
                            "start_time": "20:00",
                            "end_time": bad,
                            "kind": "work",
                            "title": "夜间",
                            "category": "coding",
                        }
                    }
                ],
            ),
        ),
    ]


def _mangled_date_ops(bad: str) -> list[tuple[str, dict]]:
    return [
        ("add.date", add_op(bad, "20:00", "20:30")),
        ("update.date", update_op(bid("2026-10-13", "tue-E1"), date=bad)),
        ("template.effective_from", template_op(bad, [{"slot_key": "mon-E", "set": {"title": "x"}}])),
    ]


@pytest.fixture
def started(client, freeze):
    start_plan(client, freeze)
    return client


# =========================================================================== the parsers themselves


@pytest.mark.parametrize("bad", BAD_TIMES)
def test_hhmm_parser_is_ascii_only_and_exact(bad):
    with pytest.raises(timeutil.AppError) as excinfo:
        timeutil.parse_hhmm(bad)
    assert excinfo.value.code == "invalid_time"
    with pytest.raises(timeutil.AppError):
        timeutil.minutes_of_day(bad)


@pytest.mark.parametrize("bad", BAD_DATES)
def test_date_parser_is_ascii_only_and_exact(bad):
    with pytest.raises(timeutil.AppError) as excinfo:
        timeutil.parse_date(bad)
    assert excinfo.value.code == "invalid_date"


def test_utc_string_check_rejects_lookalikes():
    good = "2026-10-12T15:00:00.000000Z"
    assert timeutil.is_utc_str(good)
    assert not timeutil.is_utc_str(good + "\n")
    assert not timeutil.is_utc_str("２０２６-10-12T15:00:00.000000Z")
    assert not timeutil.is_utc_str("2026-10-12T１5:00:00.000000Z")


# =========================================================================== channel 1: the browser endpoint


@pytest.mark.parametrize("bad", BAD_TIMES)
def test_manual_endpoint_rejects_odd_times_and_writes_nothing(started, conn, bad):
    before = fingerprint_all(conn)
    for label, op in _mangled_ops(bad):
        for dry in (False, True):
            response = started.post(f"{PLAN_URL}/operations", json={"operations": [op], "dry_run": dry})
            body = response.json()
            if dry:
                assert response.status_code == 200 and body["ok"] is False, (label, bad, body)
            else:
                assert response.status_code == 422, (label, bad, response.text)
            codes = [
                e["code"] for e in (body["errors"] if dry else body["error"]["details"]["result"]["errors"])
            ]
            assert "validation_error" in codes, (label, bad, codes)
    assert fingerprint_all(conn) == before


@pytest.mark.parametrize("bad", BAD_DATES)
def test_manual_endpoint_rejects_odd_dates_and_writes_nothing(started, conn, bad):
    before = fingerprint_all(conn)
    for label, op in _mangled_date_ops(bad):
        response = started.post(f"{PLAN_URL}/operations", json={"operations": [op]})
        assert response.status_code == 422, (label, bad, response.text)
    assert fingerprint_all(conn) == before


def test_a_lookalike_time_can_never_be_stored_on_a_block(started, conn):
    started.post(f"{PLAN_URL}/operations", json={"operations": [add_op(WED, "1٤:00", "15:00")]})
    odd = [
        r["id"]
        for r in conn.execute("SELECT id, start_time, end_time FROM plan_blocks")
        if not (r["start_time"].isascii() and r["end_time"].isascii())
    ]
    assert odd == []


# =========================================================================== channel 2: proposals (the untrusted one)


@pytest.mark.parametrize("bad", BAD_TIMES)
def test_proposals_with_odd_times_are_refused_and_not_stored(started, token_client, conn, bad):
    before = fingerprint_all(conn)
    for label, op in _mangled_ops(bad):
        body = make_proposal(1, [op | {"reason": "测试"}])
        response = token_client.post(PROPOSALS_URL, json=body)
        assert response.status_code == 422, (label, bad, response.text)
        assert error(response)["code"] == "invalid_proposal", (label, bad)
    assert fingerprint_all(conn) == before


@pytest.mark.parametrize("bad", BAD_DATES)
def test_proposals_with_odd_dates_are_refused_and_not_stored(started, token_client, conn, bad):
    before = fingerprint_all(conn)
    for label, op in _mangled_date_ops(bad):
        response = token_client.post(PROPOSALS_URL, json=make_proposal(1, [op | {"reason": "测试"}]))
        assert response.status_code == 422, (label, bad, response.text)
    for field in ("start_date", "end_date"):
        body = make_proposal(1, [add_op("2026-10-15", "20:00", "20:30", reason="r")])
        body["allowed_range"][field] = bad
        assert token_client.post(PROPOSALS_URL, json=body).status_code == 422
    assert fingerprint_all(conn) == before


def test_the_class_overlap_exploit_is_closed(started, token_client, conn):
    """A look-alike '14:00' must not let a proposal slip a block over a protected class."""
    class_before = [
        (r["id"], r["start_time"], r["end_time"], r["status"])
        for r in conn.execute("SELECT * FROM plan_blocks WHERE kind='class' ORDER BY id")
    ]
    fp = fingerprint_all(conn)
    exploit = make_proposal(1, [add_op(WED, "1٤:00", "15:00", reason="r")])
    response = token_client.post(PROPOSALS_URL, json=exploit)
    assert response.status_code == 422
    assert fingerprint_all(conn) == fp
    # the same request with an honest ASCII time is stored, and judged invalid because of the class conflict
    honest = make_proposal(1, [add_op(WED, "14:00", "15:00", reason="r")])
    stored = token_client.post(PROPOSALS_URL, json=honest)
    assert stored.status_code == 201
    codes = [e["code"] for e in stored.json()["preview"]["errors"]]
    assert "time_conflict" in codes and stored.json()["validity"] == "invalid"
    assert class_before == [
        (r["id"], r["start_time"], r["end_time"], r["status"])
        for r in conn.execute("SELECT * FROM plan_blocks WHERE kind='class' ORDER BY id")
    ]


def test_service_level_proposals_reject_lookalike_times_too(conn, freeze):
    from plan_helpers import init_default_plan

    freeze(NOW)
    init_default_plan(conn, PLAN_START)
    fp = fingerprint_all(conn)
    result = propose_ops(conn, [add_op(WED, "1٤:00", "15:00", reason="r")])
    assert not result.ok and [e.code for e in result.errors] == ["validation_error"]
    assert fingerprint_all(conn) == fp
    assert planread.current_plan_version(conn) == 1
    assert by_slot(conn, WED, "wed-51046")["start_time"] == "14:00"


def test_overlap_detection_still_works_for_ascii_times(conn, freeze):
    """Control: the honest version of the exploit is a conflict, adjacency is not."""
    from plan_helpers import apply_ops, init_default_plan

    freeze(NOW)
    init_default_plan(conn, PLAN_START)
    assert [e.code for e in apply_ops(conn, [add_op(WED, "13:30", "14:01")]).errors] == ["time_conflict"]
    adjacent = apply_ops(conn, [add_op(WED, "13:00", "14:00")])
    assert adjacent.ok, adjacent.errors
