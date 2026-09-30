"""Effort statistics: raw vs weighted, snapshots, class toggle, category filter, no fabricated data."""

from __future__ import annotations

import pytest
from rhelpers import add_record, err_code, insert_block, set_block_status

from app import timeutil
from app.errors import AppError
from app.services import daylog, effort, records
from app.services import settings as settings_service

NOW = "2027-02-01T20:00:00Z"  # Monday 2027-02-01 14:00 in Chicago


@pytest.fixture(autouse=True)
def _now(freeze):
    return freeze(NOW)


def day(summary, date):
    return next(d for d in summary["days"] if d["date"] == date)


def numbers(summary):
    return [(d["date"], d["raw_seconds"], d["effort_seconds"], d["by_category"]) for d in summary["days"]]


def log_spec_example(conn, date="2027-01-04"):
    add_record(conn, date, "09:00", "10:30", level="deep")  # 90 min x 1.0
    add_record(conn, date, "10:45", "12:45", level="normal")  # 120 min x 0.5
    add_record(conn, date, "13:00", "14:00", level="low")  # 60 min x 0.25


# --------------------------------------------------------------------------- the spec numbers


def test_spec_example_270_raw_minutes_and_165_effort_minutes(conn):
    log_spec_example(conn)
    summary = effort.summary(conn, "2027-01-04", "2027-01-04")
    d = day(summary, "2027-01-04")
    assert d["raw_seconds"] == 16200 and d["effort_seconds"] == 9900
    assert d["raw_seconds"] / 60 == 270 and d["effort_seconds"] / 60 == 165
    assert d["record_count"] == 3
    assert summary["totals"]["raw_seconds"] == 16200 and summary["totals"]["effort_seconds"] == 9900
    assert summary["totals"]["active_days"] == 1 and summary["totals"]["record_count"] == 3


def test_fresh_install_has_zero_everything_and_invents_nothing(conn):
    summary = effort.summary(conn, "2027-01-01", "2027-01-31")
    assert len(summary["days"]) == 31
    for d in summary["days"]:
        assert d["raw_seconds"] == 0 and d["effort_seconds"] == 0
        assert d["by_category"] == {} and d["record_count"] == 0
        assert d["planned_work_minutes"] == 0 and d["blocks_done"] == 0
        assert d["has_review"] is False and d["is_rest_day"] is False
    totals = summary["totals"]
    assert totals["raw_seconds"] == 0 and totals["effort_seconds"] == 0
    assert totals["by_category"] == {} and totals["active_days"] == 0 and totals["record_count"] == 0
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM record_segments").fetchone()[0] == 0


def test_summary_rows_are_dense_and_flag_future_days(conn):
    summary = effort.summary(conn, "2027-01-30", "2027-02-03")
    assert [d["date"] for d in summary["days"]] == [
        "2027-01-30",
        "2027-01-31",
        "2027-02-01",
        "2027-02-02",
        "2027-02-03",
    ]
    assert [d["is_future"] for d in summary["days"]] == [False, False, False, True, True]
    assert (
        summary["timezone"] == "America/Chicago"
        and summary["include_class"] is True
        and summary["category"] is None
    )


def test_rest_level_counts_zero_raw_and_zero_effort(conn):
    add_record(conn, "2027-01-04", "09:00", "10:00", level="rest")
    add_record(conn, "2027-01-04", "10:00", "11:00", level="deep")
    d = day(effort.summary(conn, "2027-01-04", "2027-01-04"), "2027-01-04")
    assert d["raw_seconds"] == 3600 and d["effort_seconds"] == 3600
    assert d["record_count"] == 2  # the rest record exists but adds no time
    only_rest = effort.summary(conn, "2027-01-05", "2027-01-05")
    add_record(conn, "2027-01-05", "09:00", "10:00", level="rest", category="review")
    d = day(effort.summary(conn, "2027-01-05", "2027-01-05"), "2027-01-05")
    assert only_rest["totals"]["raw_seconds"] == 0
    assert d["raw_seconds"] == 0 and d["effort_seconds"] == 0 and d["by_category"] == {}
    listed = records.list(conn, "2027-01-05", "2027-01-05")["items"][0]
    assert listed["duration_seconds"] == 3600 and listed["raw_seconds"] == 0 and listed["effort_seconds"] == 0


def test_a_rest_snapshot_never_counts_even_if_the_row_says_otherwise(conn):
    rec = add_record(conn, "2027-01-04", "09:00", "10:00", level="rest")
    conn.execute("UPDATE records SET weight_snapshot = 1.0 WHERE id = ?", (rec["id"],))
    d = day(effort.summary(conn, "2027-01-04", "2027-01-04"), "2027-01-04")
    assert d["raw_seconds"] == 0 and d["effort_seconds"] == 0


def test_sums_are_exact_not_rounded_per_record(conn):
    for i in range(3):
        records.create_manual(
            conn,
            {
                "level": "normal",
                "category": "coding",
                "segments": [
                    {
                        "start_utc": f"2027-01-04T15:{i * 10:02d}:00Z",
                        "end_utc": f"2027-01-04T15:{i * 10:02d}:20.500000Z",
                    }
                ],
            },
        )
    d = day(effort.summary(conn, "2027-01-04", "2027-01-04"), "2027-01-04")
    assert d["raw_seconds"] == 61.5 and d["effort_seconds"] == 30.75  # 3 x 20.5 s; minutes would hide this


def test_by_category_keeps_ai_application_separate_and_never_double_counts(conn):
    add_record(conn, "2027-01-04", "09:00", "10:00", level="deep", category="personal_project")
    add_record(
        conn,
        "2027-01-04",
        "10:00",
        "11:00",
        level="normal",
        category="ai_application",
        tags=["personal_project"],
    )
    d = day(effort.summary(conn, "2027-01-04", "2027-01-04"), "2027-01-04")
    assert d["by_category"] == {
        "personal_project": {"raw_seconds": 3600, "effort_seconds": 3600},
        "ai_application": {"raw_seconds": 3600, "effort_seconds": 1800},
    }
    assert d["raw_seconds"] == 7200 and d["effort_seconds"] == 5400


# --------------------------------------------------------------------------- snapshots


def test_changing_weights_later_never_changes_old_records(conn):
    log_spec_example(conn)
    before = numbers(effort.summary(conn, "2027-01-04", "2027-01-04"))
    levels = settings_service.effort_levels(conn)
    settings_service.set(
        conn,
        "effort_levels",
        {
            **levels,
            "deep": {"label": "深度", "weight": 0.1},
            "normal": {"label": "普通", "weight": 0.9},
            "low": {"label": "低", "weight": 0.9},
        },
    )
    assert numbers(effort.summary(conn, "2027-01-04", "2027-01-04")) == before
    add_record(conn, "2027-01-05", "09:00", "10:00", level="deep")
    new_day = day(effort.summary(conn, "2027-01-05", "2027-01-05"), "2027-01-05")
    assert new_day["effort_seconds"] == pytest.approx(360)  # the new weight applies only to new records
    assert day(effort.summary(conn, "2027-01-04", "2027-01-04"), "2027-01-04")["effort_seconds"] == 9900


# --------------------------------------------------------------------------- completion is not effort


def test_marking_blocks_done_creates_no_effort_and_recording_completes_nothing(conn):
    a = insert_block(conn, "2027-01-04", "09:00", "10:30", title="A")
    b = insert_block(conn, "2027-01-04", "10:45", "12:15", title="B", category="coursework")
    set_block_status(conn, a, "done")
    set_block_status(conn, b, "partial")
    d = day(effort.summary(conn, "2027-01-04", "2027-01-04"), "2027-01-04")
    assert d["blocks_done"] == 1 and d["blocks_partial"] == 1
    assert d["raw_seconds"] == 0 and d["effort_seconds"] == 0 and d["record_count"] == 0
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0

    c = insert_block(conn, "2027-01-05", "09:00", "10:30", title="C")
    records.create_manual(
        conn,
        {"date": "2027-01-05", "start_time": "09:00", "end_time": "10:30", "level": "deep", "block_id": c},
    )
    assert conn.execute("SELECT status FROM plan_blocks WHERE id = ?", (c,)).fetchone()[0] == "planned"
    d = day(effort.summary(conn, "2027-01-05", "2027-01-05"), "2027-01-05")
    assert d["raw_seconds"] == 5400 and d["blocks_done"] == 0 and d["planned_work_minutes"] == 90


def test_plan_numbers_are_independent_of_records_and_of_cancelled_blocks(conn):
    insert_block(conn, "2027-01-04", "09:00", "10:30", status="done")
    insert_block(conn, "2027-01-04", "10:45", "12:15", status="partial", category="coursework")
    insert_block(conn, "2027-01-04", "13:00", "14:30", status="skipped")
    insert_block(conn, "2027-01-04", "14:45", "16:15")
    insert_block(conn, "2027-01-04", "17:00", "18:00", status="cancelled")
    insert_block(conn, "2027-01-04", "10:30", "10:45", kind="break", title="休息", category=None)
    insert_block(conn, "2027-01-04", "19:00", "21:00", kind="flex", title="机动容量", category=None)
    d = day(effort.summary(conn, "2027-01-04", "2027-01-04"), "2027-01-04")
    assert d["planned_work_minutes"] == 360  # breaks, flex capacity and cancelled blocks are not planned work
    assert (d["blocks_done"], d["blocks_partial"], d["blocks_skipped"]) == (1, 1, 1)
    assert d["raw_seconds"] == 0


def test_class_blocks_are_reported_separately_from_planned_work(conn):
    insert_block(
        conn, "2027-01-06", "14:00", "17:00", kind="class", title="Python", category="coursework", protected=1
    )
    insert_block(
        conn,
        "2027-01-06",
        "17:00",
        "19:30",
        kind="class",
        title="Databases",
        category="coursework",
        protected=1,
    )
    d = day(effort.summary(conn, "2027-01-06", "2027-01-06"), "2027-01-06")
    assert d["planned_class_minutes"] == 330 and d["planned_work_minutes"] == 0
    assert d["day_type"] == "class" and d["raw_seconds"] == 0  # no auto check-in from the timetable


def test_changing_the_plan_never_changes_effort_numbers(conn):
    block = insert_block(conn, "2027-01-04", "09:00", "10:30", title="A")
    records.create_manual(
        conn,
        {
            "date": "2027-01-04",
            "start_time": "09:00",
            "end_time": "10:30",
            "level": "deep",
            "block_id": block,
        },
    )
    add_record(conn, "2027-01-05", "09:00", "10:00", level="normal", category="review")
    before = effort.summary(conn, "2027-01-04", "2027-01-05")
    conn.execute(
        "UPDATE plan_blocks SET start_time = '14:00', end_time = '15:00', title = 'moved', category = 'review' WHERE id = ?",
        (block,),
    )
    moved = effort.summary(conn, "2027-01-04", "2027-01-05")
    conn.execute("UPDATE plan_blocks SET status = 'cancelled' WHERE id = ?", (block,))
    cancelled = effort.summary(conn, "2027-01-04", "2027-01-05")
    conn.execute("DELETE FROM plan_blocks WHERE id = ?", (block,))
    removed = effort.summary(conn, "2027-01-04", "2027-01-05")
    for after in (moved, cancelled, removed):
        assert numbers(after) == numbers(before)
        assert after["totals"]["raw_seconds"] == before["totals"]["raw_seconds"] == 9000
    assert day(before, "2027-01-04")["planned_work_minutes"] == 90
    assert day(moved, "2027-01-04")["planned_work_minutes"] == 60
    assert day(cancelled, "2027-01-04")["planned_work_minutes"] == 0


# --------------------------------------------------------------------------- class toggle and category filter


def test_include_class_toggle_and_setting_default(conn):
    class_block = insert_block(
        conn, "2027-01-06", "14:00", "17:00", kind="class", title="Python", category="coursework"
    )
    records.create_manual(
        conn,
        {
            "date": "2027-01-06",
            "start_time": "14:00",
            "end_time": "16:00",
            "level": "normal",
            "block_id": class_block,
        },
    )
    add_record(conn, "2027-01-06", "20:00", "21:00", level="deep", category="coding")
    with_class = effort.summary(conn, "2027-01-06", "2027-01-06")
    assert day(with_class, "2027-01-06")["raw_seconds"] == 3 * 3600  # default: confirmed class time counts
    assert day(with_class, "2027-01-06")["effort_seconds"] == 3600 + 3600
    without = effort.summary(conn, "2027-01-06", "2027-01-06", include_class=False)
    assert (
        day(without, "2027-01-06")["raw_seconds"] == 3600
        and day(without, "2027-01-06")["effort_seconds"] == 3600
    )
    assert without["include_class"] is False and "coursework" not in day(without, "2027-01-06")["by_category"]
    assert (
        day(effort.summary(conn, "2027-01-06", "2027-01-06", include_class=True), "2027-01-06")["raw_seconds"]
        == 3 * 3600
    )
    settings_service.set(conn, "include_class_default", False)
    by_default = effort.summary(conn, "2027-01-06", "2027-01-06")
    assert by_default["include_class"] is False and day(by_default, "2027-01-06")["raw_seconds"] == 3600
    assert (
        effort.summary(conn, "2027-01-06", "2027-01-06", include_class=True)["totals"]["raw_seconds"]
        == 3 * 3600
    )


def test_class_time_counts_only_when_recorded_never_from_the_timetable(conn):
    insert_block(conn, "2027-01-06", "14:00", "17:00", kind="class", title="Python", category="coursework")
    assert effort.summary(conn, "2027-01-06", "2027-01-06")["totals"]["raw_seconds"] == 0


def test_category_filter_applies_to_effort_and_to_plan_numbers(conn):
    insert_block(conn, "2027-01-04", "09:00", "10:30", category="coding")
    insert_block(conn, "2027-01-04", "10:45", "12:15", category="review", status="done", title="复盘")
    add_record(conn, "2027-01-04", "09:00", "10:00", level="deep", category="coding")
    add_record(conn, "2027-01-04", "10:45", "11:45", level="normal", category="review")
    only_review = effort.summary(conn, "2027-01-04", "2027-01-04", category="review")
    d = day(only_review, "2027-01-04")
    assert d["raw_seconds"] == 3600 and d["effort_seconds"] == 1800 and list(d["by_category"]) == ["review"]
    assert d["planned_work_minutes"] == 90 and d["blocks_done"] == 1 and only_review["category"] == "review"
    everything = day(effort.summary(conn, "2027-01-04", "2027-01-04"), "2027-01-04")
    assert everything["raw_seconds"] == 7200 and everything["planned_work_minutes"] == 180
    assert (
        effort.summary(conn, "2027-01-04", "2027-01-04", category="open_source")["totals"]["raw_seconds"] == 0
    )
    with pytest.raises(AppError) as exc:
        effort.summary(conn, "2027-01-04", "2027-01-04", category="gaming")
    assert exc.value.code == "invalid_category"


def test_deleted_records_leave_the_statistics(conn):
    keep = add_record(conn, "2027-01-04", "09:00", "10:00")
    gone = add_record(conn, "2027-01-04", "10:00", "12:00")
    records.delete(conn, gone["id"], confirm=True)
    d = day(effort.summary(conn, "2027-01-04", "2027-01-04"), "2027-01-04")
    assert d["raw_seconds"] == 3600 and d["record_count"] == 1
    assert keep["id"] != gone["id"]


# --------------------------------------------------------------------------- dates, midnight, DST


def test_days_outside_the_range_do_not_leak_in_and_midnight_records_are_cut(conn):
    add_record(conn, "2027-01-03", "23:00", "01:00")  # 23:00 on the 3rd to 01:00 on the 4th
    add_record(conn, "2027-01-10", "09:00", "10:00")
    summary = effort.summary(conn, "2027-01-04", "2027-01-05")
    assert [d["raw_seconds"] for d in summary["days"]] == [3600, 0]
    assert summary["totals"]["raw_seconds"] == 3600 and summary["totals"]["record_count"] == 1
    wide = effort.summary(conn, "2027-01-03", "2027-01-04")
    assert [d["raw_seconds"] for d in wide["days"]] == [3600, 3600]
    assert wide["totals"]["record_count"] == 1  # one record, two days


def test_dst_days_have_25_and_23_hours_and_totals_add_up(conn, freeze):
    with timeutil.freeze("2027-12-01T18:00:00Z"):
        add_record(conn, "2026-11-01", "00:00", "00:00", level="deep", end_date="2026-11-02")
        add_record(conn, "2027-03-14", "00:00", "00:00", level="normal", end_date="2027-03-15")
        fall = effort.summary(conn, "2026-10-31", "2026-11-02")
        spring = effort.summary(conn, "2027-03-13", "2027-03-15")
    assert [d["raw_seconds"] for d in fall["days"]] == [0, 25 * 3600, 0]
    assert [d["raw_seconds"] for d in spring["days"]] == [0, 23 * 3600, 0]
    assert day(spring, "2027-03-14")["effort_seconds"] == 23 * 3600 * 0.5


def test_cross_midnight_weighted_effort_is_split_per_day(conn):
    add_record(conn, "2027-01-04", "23:00", "02:00", level="normal")
    summary = effort.summary(conn, "2027-01-04", "2027-01-05")
    assert [(d["raw_seconds"], d["effort_seconds"]) for d in summary["days"]] == [(3600, 1800), (7200, 3600)]


def test_range_limits_and_bad_dates(conn):
    assert len(effort.summary(conn, "2026-01-01", "2027-02-04")["days"]) == 400
    with pytest.raises(AppError) as exc:
        effort.summary(conn, "2026-01-01", "2027-02-05")
    assert exc.value.code == "range_too_large"
    with pytest.raises(AppError) as exc:
        effort.summary(conn, "2027-02-02", "2027-02-01")
    assert exc.value.code == "invalid_range"
    with pytest.raises(AppError) as exc:
        effort.summary(conn, "2027-02-30", "2027-03-01")
    assert exc.value.code == "invalid_date"


# --------------------------------------------------------------------------- day type, review flag


def test_day_types_rest_day_flag_and_review_flag(conn):
    summary = effort.summary(conn, "2027-01-04", "2027-01-10")
    assert [d["day_type"] for d in summary["days"]] == [
        "focus",
        "focus",
        "class",
        "class",
        "focus",
        "focus",
        "focus",
    ]
    assert not any(d["is_rest_day"] or d["has_review"] for d in summary["days"])
    daylog.put_log(conn, "2027-01-04", {"day_type_override": "recovery"})
    daylog.put_log(conn, "2027-01-05", {"done_text": "  刷了两道题  "})
    daylog.put_log(conn, "2027-01-06", {"day_type_override": "focus", "blocked_text": ""})
    summary = effort.summary(conn, "2027-01-04", "2027-01-10")
    assert (
        day(summary, "2027-01-04")["is_rest_day"] is True
        and day(summary, "2027-01-04")["day_type"] == "recovery"
    )
    assert day(summary, "2027-01-04")["has_review"] is False
    assert (
        day(summary, "2027-01-05")["has_review"] is True
        and day(summary, "2027-01-05")["is_rest_day"] is False
    )
    assert (
        day(summary, "2027-01-06")["day_type"] == "focus"
        and day(summary, "2027-01-06")["is_rest_day"] is False
    )
    assert day(summary, "2027-01-06")["has_review"] is False


# --------------------------------------------------------------------------- day detail


def test_day_detail_lists_plan_records_categories_and_review(conn):
    a = insert_block(
        conn, "2027-01-04", "09:00", "10:30", title="独立编码", status="done", definition_of_done="做 3 题"
    )
    b = insert_block(
        conn, "2027-01-04", "10:45", "12:15", title="作业", category="coursework", status="partial"
    )
    insert_block(conn, "2027-01-04", "13:00", "14:30", title="没做", status="planned")
    insert_block(conn, "2027-01-04", "14:45", "15:45", title="取消了", status="cancelled")
    records.create_manual(
        conn,
        {
            "date": "2027-01-04",
            "start_time": "09:00",
            "end_time": "10:30",
            "level": "deep",
            "block_id": a,
            "note": "顺利",
        },
    )
    records.create_manual(
        conn,
        {"date": "2027-01-04", "start_time": "10:45", "end_time": "11:45", "level": "normal", "block_id": b},
    )
    add_record(conn, "2027-01-03", "23:00", "00:30", level="low", category="review")  # 30 min fall on the 4th
    daylog.put_log(
        conn,
        "2027-01-04",
        {
            "done_text": "完成了编码",
            "blocked_text": "DP 卡住",
            "tomorrow_text": "复习 DP",
            "focus_block_ids": [a],
        },
    )

    detail = effort.day_detail(conn, "2027-01-04")
    assert (
        detail["date"] == "2027-01-04" and detail["weekday_label"] == "周一" and detail["day_type"] == "focus"
    )
    assert detail["is_future"] is False and detail["is_rest_day"] is False
    assert [blk["id"] for blk in detail["plan_blocks"]][:2] == [a, b] and len(detail["plan_blocks"]) == 3
    first = detail["plan_blocks"][0]
    assert first["actual_seconds"] == 5400 and first["effort_seconds"] == 5400 and first["record_count"] == 1
    assert [blk["id"] for blk in detail["completed_blocks"]] == [a] and [
        blk["id"] for blk in detail["partial_blocks"]
    ] == [b]
    assert [(r["category"], r["seconds"], r["effort_seconds"]) for r in detail["records"]] == [
        ("review", 1800, 450.0),
        ("coding", 5400, 5400.0),
        ("coursework", 3600, 1800.0),
    ]
    assert (
        detail["records"][0]["seconds"] == 1800
    )  # only the slice of the midnight-crossing record on this date
    assert detail["records"][1]["note"] == "顺利" and detail["records"][1]["block_title"] == "独立编码"
    assert detail["by_category"] == {
        "review": {"raw_seconds": 1800, "effort_seconds": 450},
        "coding": {"raw_seconds": 5400, "effort_seconds": 5400},
        "coursework": {"raw_seconds": 3600, "effort_seconds": 1800},
    }
    assert detail["totals"]["raw_seconds"] == 10800 and detail["totals"]["effort_seconds"] == 7650
    assert detail["totals"]["planned_work_minutes"] == 270 and detail["totals"]["blocks_done"] == 1
    assert detail["review"] == {
        "done_text": "完成了编码",
        "blocked_text": "DP 卡住",
        "tomorrow_text": "复习 DP",
        "focus_block_ids": [a],
        "has_review": True,
    }


def test_day_detail_of_an_empty_and_a_future_day_is_empty_not_invented(conn):
    empty = effort.day_detail(conn, "2027-01-04")
    assert empty["plan_blocks"] == [] and empty["records"] == [] and empty["by_category"] == {}
    assert empty["totals"]["raw_seconds"] == 0 and empty["review"]["has_review"] is False
    future = effort.day_detail(conn, "2027-02-10")
    assert future["is_future"] is True and future["records"] == []
    with pytest.raises(AppError) as exc:
        effort.day_detail(conn, "not-a-date")
    assert exc.value.code == "invalid_date"


def test_day_detail_class_toggle_marks_uncounted_records(conn):
    class_block = insert_block(
        conn, "2027-01-06", "14:00", "17:00", kind="class", title="Python", category="coursework"
    )
    records.create_manual(
        conn,
        {
            "date": "2027-01-06",
            "start_time": "14:00",
            "end_time": "16:00",
            "level": "normal",
            "block_id": class_block,
        },
    )
    counted = effort.day_detail(conn, "2027-01-06")
    assert counted["records"][0]["is_class"] is True and counted["records"][0]["counted"] is True
    assert counted["totals"]["raw_seconds"] == 7200 and counted["day_type"] == "class"
    excluded = effort.day_detail(conn, "2027-01-06", include_class=False)
    assert excluded["records"][0]["counted"] is False and len(excluded["records"]) == 1
    assert excluded["totals"]["raw_seconds"] == 0 and excluded["by_category"] == {}
    assert excluded["include_class"] is False


# --------------------------------------------------------------------------- HTTP API


def test_api_summary_shape_and_parameters(client):
    client.post(
        "/api/v1/records",
        json={
            "date": "2027-01-04",
            "start_time": "09:00",
            "end_time": "10:30",
            "level": "deep",
            "category": "coding",
        },
    )
    response = client.get("/api/v1/effort/summary", params={"start": "2027-01-03", "end": "2027-01-05"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert [d["date"] for d in body["days"]] == ["2027-01-03", "2027-01-04", "2027-01-05"]
    mid = body["days"][1]
    assert mid["raw_seconds"] == 5400.0 and mid["effort_seconds"] == 5400.0
    assert mid["by_category"] == {"coding": {"raw_seconds": 5400.0, "effort_seconds": 5400.0}}
    assert set(mid) >= {
        "date", "raw_seconds", "effort_seconds", "by_category", "planned_work_minutes", "blocks_done",
        "blocks_partial", "blocks_skipped", "day_type", "is_rest_day", "is_future", "has_review",
    }  # fmt: skip
    assert body["totals"]["raw_seconds"] == 5400.0
    filtered = client.get(
        "/api/v1/effort/summary",
        params={"start": "2027-01-04", "end": "2027-01-04", "category": "review", "include_class": "false"},
    ).json()
    assert filtered["totals"]["raw_seconds"] == 0 and filtered["include_class"] is False


def test_api_summary_errors(client):
    for params, code in [
        ({"start": "2025-01-01", "end": "2027-01-01"}, "range_too_large"),
        ({"start": "2027-01-05", "end": "2027-01-01"}, "invalid_range"),
        ({"start": "2027-01-01", "end": "2027-01-05", "category": "nope"}, "invalid_category"),
        ({"start": "2027-13-01", "end": "2027-01-05"}, "invalid_date"),
        ({"start": "2027-01-01"}, "validation_error"),
        ({"start": "2027-01-01", "end": "2027-01-05", "include_class": "maybe"}, "validation_error"),
    ]:
        response = client.get("/api/v1/effort/summary", params=params)
        assert response.status_code == 422 and err_code(response) == code, params
        assert response.json()["error"]["message"] and response.json()["error"]["hint"]


def test_api_summary_is_readable_with_the_token_but_day_detail_is_browser_only(
    client, token_client, anon_client
):
    client.post(
        "/api/v1/records",
        json={
            "date": "2027-01-04",
            "start_time": "09:00",
            "end_time": "10:00",
            "level": "deep",
            "category": "coding",
            "note": "私人备注",
        },
    )
    params = {"start": "2027-01-04", "end": "2027-01-04"}
    via_token = token_client.get("/api/v1/effort/summary", params=params)
    assert via_token.status_code == 200 and via_token.json()["totals"]["raw_seconds"] == 3600
    assert "私人备注" not in via_token.text
    assert anon_client.get("/api/v1/effort/summary", params=params).status_code in (401, 403)
    detail = token_client.get("/api/v1/effort/day/2027-01-04")
    assert detail.status_code == 403 and err_code(detail) == "token_scope"
    browser_detail = client.get("/api/v1/effort/day/2027-01-04")
    assert browser_detail.status_code == 200 and browser_detail.json()["records"][0]["note"] == "私人备注"
    assert client.get("/api/v1/effort/day/2027-02-30").status_code == 422


def test_api_never_invents_history(client, conn):
    body = client.get("/api/v1/effort/summary", params={"start": "2027-01-01", "end": "2027-01-31"}).json()
    assert body["totals"]["raw_seconds"] == 0 and all(d["record_count"] == 0 for d in body["days"])
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
    assert client.get("/api/v1/records", params={"start": "2027-01-01", "end": "2027-01-31"}).json() == {
        "items": []
    }
