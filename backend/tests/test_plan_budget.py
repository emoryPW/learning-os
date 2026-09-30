"""Weekly totals: work vs class vs flex vs break are always reported separately and never mixed."""

from __future__ import annotations

import pytest
from plan_helpers import (
    DEFAULT_NOW,
    acked,
    add_op,
    apply_ops,
    by_slot,
    cancel_op,
    codes,
    init_default_plan,
    update_op,
)

from app import constants
from app.services import budget
from app.services import plan as plan_service


@pytest.fixture
def planned(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    return conn


def test_full_default_week_is_35_hours_and_per_group_equals_budget(planned):
    week = plan_service.get_week(planned, "2026-10-05")
    totals = week["totals"]
    assert totals["work_minutes"] == 2100 == 35 * 60
    assert totals["target_total_minutes"] == 2100
    for group, target in constants.DEFAULT_BUDGET_MINUTES.items():
        assert totals["by_group"][group] == {"scheduled_minutes": target, "target_minutes": target}


def test_class_time_is_8h20_reported_separately(planned):
    week = plan_service.get_week(planned, "2026-10-05")
    assert week["totals"]["class_minutes"] == 500 == 8 * 60 + 20
    wed, thu = week["days"][2], week["days"][3]
    assert [b["duration_minutes"] for b in wed["blocks"]] == [180, 150]
    assert [b["duration_minutes"] for b in thu["blocks"]] == [170]
    assert wed["totals"] == {
        "planned_work_minutes": 0,
        "class_minutes": 330,
        "flex_minutes": 0,
        "break_minutes": 0,
    }
    assert thu["totals"]["class_minutes"] == 170 and thu["totals"]["planned_work_minutes"] == 0


def test_flex_is_600_minutes_and_never_counted_as_work(planned):
    week = plan_service.get_week(planned, "2026-10-05")
    assert week["totals"]["flex_minutes"] == 600
    assert week["totals"]["break_minutes"] == 900
    monday = week["days"][0]
    assert monday["totals"] == {
        "planned_work_minutes": 420,
        "class_minutes": 0,
        "flex_minutes": 120,
        "break_minutes": 180,
    }
    # work + break + flex fill exactly the 09:00-21:00 window on a focus day
    assert sum(monday["totals"].values()) == 12 * 60


def test_breaks_and_flex_never_add_to_scheduled_work(planned):
    blocks = planned.execute("SELECT * FROM plan_blocks WHERE kind IN ('break','flex')").fetchall()
    assert blocks
    assert budget.work_minutes_by_group([dict(b) for b in blocks]) == budget.empty_groups()


def test_wed_thu_have_no_work_blocks(planned):
    for date in ("2026-10-07", "2026-10-08"):
        day = plan_service.get_day(planned, date)
        assert all(b["kind"] == "class" for b in day["blocks"])
        assert day["day_type"] == "class"


def test_day_types_follow_the_weekdays(planned):
    kinds = [plan_service.get_day(planned, f"2026-10-{d:02d}")["day_type"] for d in range(5, 12)]
    assert kinds == ["focus", "focus", "class", "class", "focus", "focus", "focus"]


def test_adding_over_flex_never_double_counts_capacity(planned):
    before = plan_service.get_day(planned, "2026-10-09")["totals"]  # Friday
    result = apply_ops(planned, [add_op("2026-10-09", "19:00", "20:00", "面试复盘")])
    assert result.ok, result.errors
    after = plan_service.get_day(planned, "2026-10-09")["totals"]
    assert after["planned_work_minutes"] == before["planned_work_minutes"] + 60
    assert after["flex_minutes"] == before["flex_minutes"] - 60
    assert sum(after.values()) == sum(before.values()) == 720


def test_cancelled_blocks_leave_the_totals(planned):
    result = apply_ops(planned, [cancel_op(by_slot(planned, "2026-10-06", "tue-D")["id"])])
    assert result.ok, result.errors
    tuesday = plan_service.get_day(planned, "2026-10-06")
    assert tuesday["totals"]["planned_work_minutes"] == 420 - 90
    week = plan_service.get_week(planned, "2026-10-05")
    assert week["totals"]["by_group"]["engineering"]["scheduled_minutes"] == 0
    assert week["totals"]["by_group"]["engineering"]["target_minutes"] == 90


def test_ai_application_counts_in_the_personal_project_group(planned):
    result = apply_ops(
        planned, [update_op(by_slot(planned, "2026-10-10", "sat-C")["id"], category="ai_application")]
    )
    assert result.ok, result.errors
    groups = plan_service.get_week(planned, "2026-10-05")["totals"]["by_group"]
    assert groups["personal_project"]["scheduled_minutes"] == 180, "no double counting, no loss"
    assert "ai_application" not in groups
    assert budget.group_of("ai_application") == "personal_project"


def test_weekly_load_delta_is_reported_with_groups(planned):
    result = apply_ops(
        planned, [add_op("2026-10-09", "19:00", "20:00", "面试复盘", "interview_soft_skills")], dry_run=True
    )
    assert result.ok, codes(result)
    (week,) = result.weekly_load
    assert week.week_start == "2026-10-05"
    assert (week.before.total_minutes, week.after.total_minutes, week.delta_minutes) == (2100, 2160, 60)
    assert week.after.by_group["interview_soft_skills"] == 150
    (day,) = result.daily_load
    assert (day.date, day.day_type, day.before_minutes, day.after_minutes, day.delta_minutes) == (
        "2026-10-09",
        "focus",
        420,
        480,
        60,
    )


def test_daily_load_excludes_class_time(planned):
    result = apply_ops(planned, [add_op("2026-10-08", "09:00", "09:30", "小任务")], dry_run=True)
    (day,) = result.daily_load
    assert (day.day_type, day.before_minutes, day.after_minutes) == ("class", 0, 30)
    assert result.ok and not result.warnings, "30 minutes on a class day is below the 60-minute warning line"


def test_class_day_warning_only_above_60_minutes(planned):
    ok60 = apply_ops(planned, [add_op("2026-10-08", "09:00", "10:00", "刚好一小时")], dry_run=True)
    assert ok60.ok and not ok60.warnings
    over = apply_ops(planned, [add_op("2026-10-08", "09:00", "10:01", "多一分钟")], dry_run=True)
    assert acked(over) == ["class_day_load"]


def test_week_beyond_the_horizon_is_empty_not_generated(planned):
    week = plan_service.get_week(planned, "2027-03-01")
    assert all(d["materialized"] is False and d["blocks"] == [] for d in week["days"])
    assert week["totals"]["work_minutes"] == 0
    assert planned.execute("SELECT COUNT(*) FROM plan_blocks WHERE date >= '2027-03-01'").fetchone()[0] == 0


def test_budget_helpers_are_pure_and_total():
    blocks = [
        {
            "kind": "work",
            "category": "coding",
            "start_time": "09:00",
            "end_time": "10:30",
            "status": "planned",
        },
        {
            "kind": "work",
            "category": "coding",
            "start_time": "11:00",
            "end_time": "11:30",
            "status": "cancelled",
        },
        {
            "kind": "class",
            "category": "coursework",
            "start_time": "14:00",
            "end_time": "17:00",
            "status": "planned",
        },
        {"kind": "flex", "category": None, "start_time": "19:00", "end_time": "21:00", "status": "planned"},
    ]
    assert budget.block_minutes(blocks[0]) == 90
    groups = budget.work_minutes_by_group(blocks)
    assert groups["coding"] == 90 and sum(groups.values()) == 90
    assert budget.kind_totals(blocks) == {
        "work_minutes": 90,
        "class_minutes": 180,
        "flex_minutes": 120,
        "break_minutes": 0,
    }
    assert set(budget.empty_groups()) == set(constants.BUDGET_GROUPS)
