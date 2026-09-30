"""Plan-engine audit fixes, all on a real SQLite database and the real routes:

- update_template needs an effective date on/after the plan start (an earlier one used to be a silent no-op);
- template slots that are added or moved must exist exactly once on every DST day they will be generated for;
- flex-capacity side effects carry the reason of the operation that caused them.
"""

from __future__ import annotations

import pytest
from plan_helpers import (
    DEFAULT_NOW,
    acked,
    add_op,
    apply_ops,
    blocks_on,
    by_slot,
    codes,
    db_fingerprint,
    init_default_plan,
    propose_ops,
    template_op,
)
from test_ai_support import make_proposal

from app import timeutil
from app.services import planread

BASE = "/api/v1/plan"
FUTURE_START = "2026-10-12"  # plan has not started yet on DEFAULT_NOW (2026-09-29)
SPRING_NOW = "2026-02-20T18:00:00Z"


def set_title(slot: str, title: str) -> dict:
    return {"slot_key": slot, "set": {"title": title}}


def sunday_slot(key: str, start: str, end: str) -> dict:
    return {
        "add": {
            "slot_key": key,
            "weekday": 6,
            "start_time": start,
            "end_time": end,
            "kind": "work",
            "title": "夜间练习",
            "category": "coding",
        }
    }


@pytest.fixture
def future_plan(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn, FUTURE_START)
    return conn


# =========================================================================== finding 4: effective date vs plan start


@pytest.mark.parametrize("eff", ["2026-10-05", "2026-10-01", "2026-09-30"])
def test_template_edit_before_the_plan_start_is_rejected_not_silently_ignored(future_plan, eff):
    before = db_fingerprint(future_plan)
    result = apply_ops(future_plan, [template_op(eff, [set_title("mon-A", "NEW A")])])
    assert not result.ok and result.new_version is None
    assert codes(result) == ["template_effective_date"]
    issue = result.errors[0]
    assert issue.path == "operations[0].effective_from"
    assert FUTURE_START in issue.message and FUTURE_START in (issue.hint or "")
    assert db_fingerprint(future_plan) == before, "nothing was recorded: no version, no template set"
    assert by_slot(future_plan, FUTURE_START, "mon-A")["title"] == "独立编码 / 算法"


@pytest.mark.parametrize(
    ("eff", "changed", "unchanged"),
    [
        (FUTURE_START, ["2026-10-12", "2026-10-19"], []),
        ("2026-10-13", ["2026-10-19"], ["2026-10-12"]),
        ("2026-10-19", ["2026-10-19"], ["2026-10-12"]),
    ],
)
def test_template_edit_on_or_after_the_plan_start_still_takes_effect(future_plan, eff, changed, unchanged):
    result = apply_ops(future_plan, [template_op(eff, [set_title("mon-A", "NEW A")])])
    assert result.ok, [e.message for e in result.errors]
    assert [by_slot(future_plan, d, "mon-A")["title"] for d in changed] == ["NEW A"] * len(changed)
    assert [by_slot(future_plan, d, "mon-A")["title"] for d in unchanged] == ["独立编码 / 算法"] * len(
        unchanged
    )


def test_proposal_template_edit_before_the_plan_start_is_rejected(future_plan):
    before = db_fingerprint(future_plan)
    result = propose_ops(future_plan, [template_op("2026-10-05", [set_title("mon-A", "NEW A")])])
    assert not result.ok and codes(result) == ["template_effective_date"]
    assert db_fingerprint(future_plan) == before


def test_proposal_over_http_reports_the_plan_start_error_and_cannot_be_applied(client, freeze, conn):
    freeze(DEFAULT_NOW)
    assert client.post(f"{BASE}/init", json={"start_date": FUTURE_START}).status_code == 200
    body = make_proposal(
        1,
        [template_op("2026-10-05", [set_title("mon-A", "NEW A")])],
        allowed=("2026-09-30", "2026-11-30"),
    )
    submitted = client.post("/api/v1/ai/proposals", json=body)
    assert submitted.status_code in (200, 201), submitted.text
    data = submitted.json()
    assert data["validity"] == "invalid"
    assert data["preview"]["errors"][0]["code"] == "template_effective_date"
    applied = client.post(f"/api/v1/ai/proposals/{body['proposal_id']}/apply", json={"confirm": True})
    assert applied.status_code == 422
    assert planread.current_plan_version(conn) == 1
    assert by_slot(conn, FUTURE_START, "mon-A")["title"] == "独立编码 / 算法"


def test_stable_phase_before_the_plan_start_is_rejected_and_the_start_date_works(client, freeze, conn):
    freeze(DEFAULT_NOW)
    assert client.post(f"{BASE}/init", json={"start_date": FUTURE_START}).status_code == 200
    before = db_fingerprint(conn)
    preview = client.post(f"{BASE}/stable-phase/preview", json={"effective_from": "2026-10-05"})
    assert preview.status_code == 200
    assert preview.json()["ok"] is False
    assert preview.json()["errors"][0]["code"] == "template_effective_date"
    applied = client.post(f"{BASE}/stable-phase/apply", json={"effective_from": "2026-10-05"})
    assert applied.status_code == 422
    assert applied.json()["error"]["code"] == "template_effective_date"
    assert db_fingerprint(conn) == before

    on_start = client.post(f"{BASE}/stable-phase/apply", json={"effective_from": FUTURE_START})
    assert on_start.status_code == 200, on_start.text
    assert by_slot(conn, FUTURE_START, "mon-D")["title"] == "求职批处理"


# =========================================================================== finding 5: DST wall-clock times in templates


@pytest.fixture
def spring_plan(conn, freeze):
    """Plan starting 2026-03-02 for two weeks: it contains the spring-forward Sunday 2026-03-08."""
    freeze(SPRING_NOW)
    init_default_plan(conn, "2026-03-02", 2)
    return conn


def test_dst_change_dates_are_found_from_the_tz_database_not_a_fixed_offset():
    assert timeutil.dst_change_dates("2026-01-01", "2026-12-31", "America/Chicago") == [
        "2026-03-08",
        "2026-11-01",
    ]
    assert timeutil.dst_change_dates("2026-01-01", "2026-12-31", "Australia/Sydney") == [
        "2026-04-05",
        "2026-10-04",
    ]
    assert timeutil.dst_change_dates("2026-01-01", "2026-12-31", "UTC") == []
    assert timeutil.dst_change_dates("2026-03-08", "2026-03-08", "America/Chicago") == ["2026-03-08"]
    assert timeutil.dst_change_dates("2026-03-09", "2026-03-08", "America/Chicago") == []


def test_template_slot_in_the_spring_forward_gap_is_rejected_like_a_one_off_block(spring_plan):
    one_off = apply_ops(
        spring_plan, [add_op("2026-03-08", "02:30", "03:30")], acknowledged_warnings=["outside_window"]
    )
    assert codes(one_off) == ["nonexistent_local_time"]

    before = db_fingerprint(spring_plan)
    op = template_op("2026-03-02", [sunday_slot("sun-gap", "02:30", "03:30")])
    preview = apply_ops(spring_plan, [op], dry_run=True)
    assert codes(preview) == ["nonexistent_local_time"]
    result = apply_ops(spring_plan, [op], acknowledged_warnings=["outside_window"])
    assert not result.ok and result.new_version is None
    assert codes(result) == ["nonexistent_local_time"]
    issue = result.errors[0]
    assert issue.path == "operations[0].changes"
    assert issue.details["date"] == "2026-03-08" and issue.details["slot_key"] == "sun-gap"
    assert "sun-gap" in issue.message and "2026-03-08" in issue.message
    assert issue.hint
    assert db_fingerprint(spring_plan) == before
    assert [b for b in blocks_on(spring_plan, "2026-03-08") if b["slot_key"] == "sun-gap"] == []


def test_template_slot_on_the_fall_back_day_is_rejected_even_beyond_the_generated_weeks(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn, "2026-10-05", 2)  # generated through 2026-10-18; 2026-11-01 is created later
    before = db_fingerprint(conn)
    for start, end in [("01:10", "01:50"), ("00:30", "01:00")]:
        result = apply_ops(
            conn,
            [template_op("2026-10-12", [sunday_slot("sun-night", start, end)])],
            acknowledged_warnings=["outside_window"],
        )
        assert codes(result) == ["ambiguous_local_time"], (start, end)
        assert result.errors[0].details["date"] == "2026-11-01"
    assert db_fingerprint(conn) == before


def test_moving_an_existing_slot_into_the_dst_hour_is_rejected_and_untouched_slots_are_not_rechecked(
    spring_plan,
):
    move = {"slot_key": "sun-A", "set": {"start_time": "01:30", "end_time": "02:30"}}
    result = apply_ops(
        spring_plan, [template_op("2026-03-02", [move])], acknowledged_warnings=["outside_window"]
    )
    assert codes(result) == ["nonexistent_local_time"]
    retitle = apply_ops(spring_plan, [template_op("2026-03-02", [set_title("sun-A", "只改标题")])])
    assert retitle.ok, [e.message for e in retitle.errors]
    assert by_slot(spring_plan, "2026-03-08", "sun-A")["title"] == "只改标题"


def test_template_slots_outside_dst_hours_or_days_still_save(spring_plan):
    monday = {**sunday_slot("mon-night", "02:30", "03:30")["add"], "weekday": 0}
    after_gap = sunday_slot("sun-late", "03:00", "04:00")
    result = apply_ops(spring_plan, [template_op("2026-03-02", [{"add": monday}, after_gap])])
    assert acked(result) == ["outside_window"], (
        "outside the 09:00-21:00 window still needs its own acknowledgement"
    )
    saved = apply_ops(
        spring_plan,
        [template_op("2026-03-02", [{"add": monday}, after_gap])],
        acknowledged_warnings=["outside_window"],
    )
    assert saved.ok, [e.message for e in saved.errors]
    assert by_slot(spring_plan, "2026-03-09", "mon-night")["start_time"] == "02:30"
    assert by_slot(spring_plan, "2026-03-08", "sun-late")["start_time"] == "03:00"


def test_dst_check_only_covers_the_dates_the_new_template_set_governs(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn, "2026-10-05", 6)
    first = apply_ops(conn, [template_op("2026-10-26", [set_title("mon-A", "十月底起")])])
    assert first.ok
    result = apply_ops(
        conn,
        [template_op("2026-10-12", [sunday_slot("sun-night", "01:10", "01:50")])],
        acknowledged_warnings=["outside_window"],
    )
    assert result.ok, "this set only governs 2026-10-12..2026-10-25, which has no DST change"
    assert by_slot(conn, "2026-10-18", "sun-night")["start_time"] == "01:10"
    assert [b for b in blocks_on(conn, "2026-11-01") if b["slot_key"] == "sun-night"] == []


def test_proposal_template_slot_in_the_gap_is_rejected(spring_plan):
    before = db_fingerprint(spring_plan)
    result = propose_ops(spring_plan, [template_op("2026-03-02", [sunday_slot("sun-gap", "02:30", "03:30")])])
    assert not result.ok and "nonexistent_local_time" in codes(result)
    assert db_fingerprint(spring_plan) == before


def test_default_template_is_unaffected_across_both_dst_days(conn, freeze):
    freeze(SPRING_NOW)
    init_default_plan(conn, "2026-03-02", 2)
    assert by_slot(conn, "2026-03-08", "sun-A")["start_time"] == "09:00"
    freeze(DEFAULT_NOW)
    result = apply_ops(conn, [template_op("2026-10-19", [set_title("sun-A", "十月起")])])
    assert result.ok, [e.message for e in result.errors]


# =========================================================================== finding 6: reason of flex side effects


def _flex_change_rows(conn, version: int) -> list[tuple[str, str, str]]:
    rows = conn.execute(
        "SELECT c.entity_id, c.op, c.reason FROM plan_changes c JOIN plan_blocks b ON b.id = c.entity_id "
        "WHERE c.version = ? AND c.entity = 'block' AND b.kind = 'flex' ORDER BY c.seq",
        (version,),
    ).fetchall()
    return [tuple(r) for r in rows]


@pytest.mark.parametrize("run", [apply_ops, propose_ops], ids=["manual", "proposal"])
@pytest.mark.parametrize(
    ("start", "end", "expected_ops"),
    [
        ("20:00", "20:30", ["update", "create"]),  # split: 19:00-20:00 stays, 20:30-21:00 is new
        ("19:00", "21:00", ["cancel"]),  # fully covered: the flex block is cancelled
        ("19:00", "19:30", ["update"]),  # trimmed at the start
    ],
)
def test_flex_side_effects_carry_the_reason_of_the_operation_that_caused_them(
    conn, freeze, run, start, end, expected_ops
):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    result = run(
        conn,
        [
            add_op("2026-10-13", start, end, "晚间练习", reason="REASON_INTO_FLEX"),
            add_op("2026-10-14", "10:00", "10:30", "别的日子", reason="REASON_OTHER_DAY"),
        ],
    )
    assert result.ok, [e.message for e in result.errors]
    flex = _flex_change_rows(conn, result.new_version)
    assert [op for _, op, _ in flex] == expected_ops
    assert {reason for _, _, reason in flex} == {"REASON_INTO_FLEX"}
    rows = conn.execute(
        "SELECT b.date, c.reason FROM plan_changes c JOIN plan_blocks b ON b.id = c.entity_id "
        "WHERE c.version = ? AND c.entity = 'block' AND b.kind = 'work' AND c.op = 'create'",
        (result.new_version,),
    ).fetchall()
    assert {r["date"]: r["reason"] for r in rows} == {
        "2026-10-13": "REASON_INTO_FLEX",
        "2026-10-14": "REASON_OTHER_DAY",
    }
    assert (
        conn.execute("SELECT reason FROM plan_versions WHERE version = ?", (result.new_version,)).fetchone()[
            0
        ]
        == "REASON_INTO_FLEX"
    )
