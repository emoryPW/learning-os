"""update_template, 进入稳定阶段 and course-range changes: future-only, in place, ids stable, history untouched."""

from __future__ import annotations

import json

import pytest
from plan_helpers import (
    DEFAULT_NOW,
    MID_PLAN_NOW,
    acked,
    add_op,
    apply_ops,
    blocks_on,
    by_slot,
    cancel_op,
    codes,
    count,
    db_fingerprint,
    get_block,
    init_default_plan,
    insert_record_row,
    propose_ops,
    record_snapshot,
    template_op,
    update_op,
)

from app.errors import AppError
from app.services import plan as plan_service
from app.services import planread, template

ADD_WED = {
    "add": {
        "slot_key": "wed-X",
        "weekday": 2,
        "start_time": "09:00",
        "end_time": "10:30",
        "kind": "work",
        "title": "周三晨间加练",
        "category": "coding",
    }
}


def set_title(slot: str, title: str) -> dict:
    return {"slot_key": slot, "set": {"title": title}}


@pytest.fixture
def planned(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    return conn


def titles(conn, slot: str, dates: list[str]) -> list[str]:
    return [by_slot(conn, d, slot)["title"] for d in dates]


MONDAYS = ["2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26", "2026-11-02", "2026-11-09"]


# =========================================================================== update_template


def test_template_change_from_a_future_date_updates_in_place_and_keeps_past_and_ids(planned):
    ids_before = {d: by_slot(planned, d, "mon-A")["id"] for d in MONDAYS}
    result = apply_ops(planned, [template_op("2026-10-19", [set_title("mon-A", "新的周一 A")])])
    assert result.ok, [e.message for e in result.errors]
    assert titles(planned, "mon-A", MONDAYS) == ["独立编码 / 算法"] * 2 + ["新的周一 A"] * 4
    assert {d: by_slot(planned, d, "mon-A")["id"] for d in MONDAYS} == ids_before, "ids are stable"
    sets = template.list_sets(planned)
    assert len(sets) == 2 and sets[0]["id"] == "ts_default" and sets[0]["effective_from"] == "2026-10-05"
    assert sets[1]["effective_from"] == "2026-10-19" and sets[1]["active"] is True
    assert template.active_set_for(planned, "2026-10-12")["id"] == "ts_default"
    assert template.active_set_for(planned, "2026-10-19")["id"] == sets[1]["id"]
    assert by_slot(planned, "2026-10-19", "mon-A")["customized"] is False, (
        "template sync is not an individual edit"
    )
    kinds = {(c.entity, c.op) for c in result.operations[0].changes}
    assert kinds == {("template_set", "create"), ("block", "update")}
    assert sorted(d.date for d in result.daily_load) == MONDAYS[2:]
    assert planread.current_plan_version(planned) == 2


def test_template_change_never_touches_the_past_or_today(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    freeze(MID_PLAN_NOW)  # Wed 2026-10-14
    assert codes(apply_ops(conn, [template_op("2026-10-14", [set_title("mon-A", "x")])])) == [
        "template_effective_date"
    ]
    assert codes(apply_ops(conn, [template_op("2026-10-13", [set_title("mon-A", "x")])])) == [
        "template_effective_date"
    ]
    tomorrow = apply_ops(conn, [template_op("2026-10-15", [set_title("mon-A", "以后的")])])
    assert tomorrow.ok
    assert titles(conn, "mon-A", MONDAYS[:3]) == ["独立编码 / 算法"] * 2 + ["以后的"]
    assert by_slot(conn, "2026-10-12", "mon-A")["title"] == "独立编码 / 算法", "the past stays as it was"


def test_customized_recorded_and_completed_blocks_are_skipped_and_reported(planned):
    assert apply_ops(
        planned, [update_op(by_slot(planned, "2026-10-26", "mon-A")["id"], title="我单独改的")]
    ).ok
    plan_service.set_block_status(planned, by_slot(planned, "2026-11-02", "mon-A")["id"], "done")
    recorded = by_slot(planned, "2026-11-09", "mon-A")
    insert_record_row(planned, block=recorded["id"])
    snapshot = record_snapshot(planned)
    result = apply_ops(planned, [template_op("2026-10-19", [set_title("mon-A", "新标题")])])
    assert result.ok
    reasons = {(s.date, s.code) for s in result.skipped}
    assert reasons == {
        ("2026-10-26", "customized"),
        ("2026-11-02", "not_planned"),
        ("2026-11-09", "has_records"),
    }
    assert all(s.message for s in result.skipped)
    assert get_block(planned, by_slot(planned, "2026-10-26", "mon-A")["id"])["title"] == "我单独改的"
    assert by_slot(planned, "2026-11-02", "mon-A")["title"] == "独立编码 / 算法"
    assert by_slot(planned, "2026-11-09", "mon-A")["title"] == "独立编码 / 算法"
    assert by_slot(planned, "2026-10-19", "mon-A")["title"] == "新标题"
    assert record_snapshot(planned) == snapshot
    assert by_slot(planned, "2026-11-02", "mon-A")["status"] == "done", "completion state is untouched"


def test_skipped_report_ignores_blocks_the_edit_does_not_concern(planned):
    """A flex block trimmed earlier differs from its slot, but an edit of another slot is not about it."""
    assert apply_ops(planned, [add_op("2026-10-26", "19:00", "20:00", "晚间任务")]).ok
    trimmed = by_slot(planned, "2026-10-26", "mon-flex")
    assert (trimmed["start_time"], trimmed["customized"]) == ("20:00", True)
    result = apply_ops(planned, [template_op("2026-10-19", [set_title("mon-A", "别的时段")])])
    assert result.ok and result.skipped == []
    assert by_slot(planned, "2026-10-26", "mon-flex")["start_time"] == "20:00", "the trim survives"


def test_skipped_report_names_a_customised_block_when_its_own_slot_is_edited(planned):
    assert apply_ops(planned, [add_op("2026-10-26", "19:00", "20:00", "晚间任务")]).ok
    edit = {"slot_key": "mon-flex", "set": {"title": "机动（改名）"}}
    result = apply_ops(planned, [template_op("2026-10-19", [edit])])
    assert result.ok
    assert [(s.date, s.code) for s in result.skipped] == [("2026-10-26", "customized")]
    assert by_slot(planned, "2026-10-19", "mon-flex")["title"] == "机动（改名）"


def test_skipped_report_ignores_blocks_that_already_match(planned):
    assert apply_ops(planned, [update_op(by_slot(planned, "2026-10-26", "mon-A")["id"], title="新标题")]).ok
    result = apply_ops(planned, [template_op("2026-10-19", [set_title("mon-A", "新标题")])])
    assert result.ok and result.skipped == [], "the customised block already equals the new template"


def test_adding_a_slot_on_a_class_day_requires_acknowledging_the_load(planned):
    op = template_op("2026-10-19", [ADD_WED])
    preview = apply_ops(planned, [op], dry_run=True)
    assert acked(preview) == ["class_day_load"] and preview.needs_ack == ["class_day_load"]
    assert planread.current_plan_version(planned) == 1
    assert not apply_ops(planned, [op]).ok
    result = apply_ops(planned, [op], acknowledged_warnings=["class_day_load"])
    assert result.ok, [e.message for e in result.errors]
    created = [
        b
        for d in ("2026-10-21", "2026-10-28", "2026-11-04", "2026-11-11")
        for b in blocks_on(planned, d)
        if b["slot_key"] == "wed-X"
    ]
    assert [b["id"] for b in created] == [
        f"b_{d.replace('-', '')}_wed_X" for d in ("2026-10-21", "2026-10-28", "2026-11-04", "2026-11-11")
    ]
    assert not [b for b in blocks_on(planned, "2026-10-14") if b["slot_key"] == "wed-X"], (
        "before the effective date"
    )
    assert count(planned, "plan_blocks", "kind='class'") == 6 * 3, "the classes themselves are untouched"


def test_new_work_slot_over_flex_trims_the_flex_slot_and_the_blocks(planned):
    add = {
        "add": {
            "slot_key": "mon-X2",
            "weekday": 0,
            "start_time": "19:00",
            "end_time": "20:00",
            "kind": "work",
            "title": "晚间复习",
            "category": "review",
        }
    }
    result = apply_ops(planned, [template_op("2026-10-19", [add])])
    assert result.ok, [e.message for e in result.errors]
    for date, expected in (("2026-10-12", 120), ("2026-10-19", 60), ("2026-11-09", 60)):
        assert plan_service.get_day(planned, date)["totals"]["flex_minutes"] == expected, date
    flex = by_slot(planned, "2026-10-19", "mon-flex")
    assert (flex["start_time"], flex["end_time"]) == ("20:00", "21:00")
    new_set = template.active_set_for(planned, "2026-10-19")
    slots = {s["slot_key"]: s for s in template.set_blocks(planned, new_set["id"])}
    assert (slots["mon-flex"]["start_time"], slots["mon-flex"]["end_time"]) == ("20:00", "21:00")
    assert slots["mon-X2"]["duration_minutes"] == 60


def test_removing_a_slot_soft_cancels_future_blocks_only(planned):
    result = apply_ops(planned, [template_op("2026-10-19", [{"remove": "sat-E"}])])
    assert result.ok
    saturdays = ["2026-10-10", "2026-10-17", "2026-10-24", "2026-10-31", "2026-11-07", "2026-11-14"]
    assert [by_slot(planned, d, "sat-E")["status"] for d in saturdays] == ["planned"] * 2 + ["cancelled"] * 4
    assert all(by_slot(planned, d, "sat-E")["customized"] is False for d in saturdays)
    assert count(planned, "plan_blocks", "slot_key='sat-E'") == 6, "no block is ever deleted"


def test_budget_override_is_merged_into_the_new_set(planned):
    result = apply_ops(
        planned, [template_op("2026-10-19", [set_title("mon-A", "x")], budget={"coding": 480, "review": 90})]
    )
    assert result.ok
    new_set = template.active_set_for(planned, "2026-10-19")
    assert new_set["budget"]["coding"] == 480 and new_set["budget"]["review"] == 90
    assert new_set["budget"]["coursework"] == 630
    assert template.get_set(planned, "ts_default")["budget"]["coding"] == 450, "older sets keep their budget"
    week = plan_service.get_week(planned, "2026-10-19")
    assert week["totals"]["by_group"]["coding"]["target_minutes"] == 480
    assert (
        plan_service.get_week(planned, "2026-10-12")["totals"]["by_group"]["coding"]["target_minutes"] == 450
    )


def test_budget_only_change_is_a_valid_template_change(planned):
    result = apply_ops(planned, [template_op("2026-10-19", budget={"coding": 500})])
    assert result.ok and result.skipped == []
    assert template.active_set_for(planned, "2026-10-19")["budget"]["coding"] == 500


def test_a_template_change_that_changes_nothing_creates_nothing(planned):
    result = apply_ops(planned, [template_op("2026-10-19", [set_title("mon-A", "独立编码 / 算法")])])
    assert codes(result) == ["no_changes"]
    assert count(planned, "template_sets") == 1 and planread.current_plan_version(planned) == 1


def test_two_changes_with_the_same_effective_date_replace_the_older_set(planned):
    first = apply_ops(planned, [template_op("2026-10-19", [set_title("mon-A", "第一次")])])
    second = apply_ops(planned, [template_op("2026-10-19", [set_title("fri-A", "第二次")])])
    assert first.ok and second.ok
    sets = template.list_sets(planned)
    assert [s["active"] for s in sets] == [True, False, True], (
        "the older set with the same date is deactivated"
    )
    assert template.active_set_for(planned, "2026-10-19")["id"] == sets[2]["id"]
    assert titles(planned, "mon-A", MONDAYS[2:]) == ["第一次"] * 4, "the second set was cloned from the first"
    assert titles(planned, "fri-A", ["2026-10-23"]) == ["第二次"]
    changes = second.operations[0].changes
    assert ("template_set", "deactivate") in {(c.entity, c.op) for c in changes}
    assert plan_service.undo_last(planned).ok
    sets = template.list_sets(planned)
    assert [s["active"] for s in sets] == [True, True, False]
    assert titles(planned, "mon-A", MONDAYS[2:]) == ["第一次"] * 4
    assert titles(planned, "fri-A", ["2026-10-23"]) == ["独立编码 / 算法"]


def test_later_template_sets_keep_their_own_range(planned):
    assert apply_ops(planned, [template_op("2026-10-26", [set_title("tue-A", "从 10-26 起")])]).ok
    assert apply_ops(planned, [template_op("2026-10-19", [set_title("fri-A", "从 10-19 起")])]).ok
    assert titles(planned, "fri-A", ["2026-10-16", "2026-10-23", "2026-10-30", "2026-11-06"]) == [
        "独立编码 / 算法",
        "从 10-19 起",
        "独立编码 / 算法",
        "独立编码 / 算法",
    ], "10-30 and later are governed by the later set, which the newer edit does not touch"
    assert titles(planned, "tue-A", ["2026-10-20", "2026-10-27", "2026-11-03"]) == [
        "独立编码 / 算法",
        "从 10-26 起",
        "从 10-26 起",
    ]


def test_blocks_beyond_the_horizon_use_the_new_template_when_generated(planned):
    assert apply_ops(planned, [template_op("2026-10-19", [set_title("mon-A", "新周一")])]).ok
    plan_service.ensure_materialized(planned, "2026-10-05", "2026-12-06")
    assert by_slot(planned, "2026-11-23", "mon-A")["title"] == "新周一"
    assert by_slot(planned, "2026-10-12", "mon-A")["title"] == "独立编码 / 算法"


@pytest.mark.parametrize(
    "changes, code",
    [
        ([set_title("nope-Z", "x")], "slot_not_found"),
        ([{"remove": "nope-Z"}], "slot_not_found"),
        ([{"add": {**ADD_WED["add"], "slot_key": "mon-A", "weekday": 0}}], "slot_exists"),
        ([{"slot_key": "mon-A", "set": {"end_time": "08:00"}}], "invalid_time"),
        ([{"slot_key": "mon-B", "set": {"start_time": "10:00"}}], "time_conflict"),
        ([{"slot_key": "mon-brk1", "set": {"category": "coding"}}], "validation_error"),
    ],
)
def test_invalid_template_changes_are_rejected_and_nothing_is_saved(planned, changes, code):
    before = db_fingerprint(planned)
    result = apply_ops(planned, [template_op("2026-10-19", changes)])
    assert codes(result) == [code] and result.errors[0].path
    assert db_fingerprint(planned) == before


def test_template_conflict_lists_both_slots(planned):
    result = apply_ops(
        planned, [template_op("2026-10-19", [{"slot_key": "mon-B", "set": {"start_time": "10:00"}}])]
    )
    conflict = result.errors[0]
    slots = {s["slot_key"] for s in conflict.details["conflicts"][0]["slots"]}
    assert slots == {"mon-A", "mon-B"} and "周一" in conflict.message


def test_template_changes_far_in_the_future_are_limited(planned):
    result = apply_ops(planned, [template_op("2028-01-03", [set_title("mon-A", "x")])])
    assert codes(result) == ["out_of_range"]


def test_outside_window_in_a_template_warns_once_not_per_week(planned):
    op = template_op(
        "2026-10-19", [{"slot_key": "mon-E", "set": {"start_time": "17:00", "end_time": "18:00"}}]
    )
    assert codes(apply_ops(planned, [op], dry_run=True)) == ["no_changes"]
    late = template_op(
        "2026-10-19",
        [
            {"slot_key": "mon-E", "set": {"start_time": "20:00", "end_time": "21:30"}},
        ],
    )
    result = apply_ops(planned, [late], dry_run=True)
    assert acked(result) == ["outside_window"] and len(result.warnings) == 1
    assert result.warnings[0].date is None


def test_template_change_that_collides_with_a_custom_block_lists_the_date(planned):
    """A slot edit is checked against the REAL blocks of every affected date, not just the template."""
    assert apply_ops(planned, [add_op("2026-10-26", "19:45", "20:15", "临时加的")]).ok
    add = {
        "add": {
            "slot_key": "mon-X",
            "weekday": 0,
            "start_time": "19:30",
            "end_time": "20:00",
            "kind": "work",
            "title": "新增固定时段",
            "category": "review",
        }
    }
    before = db_fingerprint(planned)
    result = apply_ops(planned, [template_op("2026-10-19", [add])])
    assert codes(result) == ["time_conflict"]
    conflict = result.errors[0]
    assert conflict.details["date"] == "2026-10-26" and "2026-10-26" in conflict.message
    assert {b["title"] for b in conflict.details["blocks"]} == {"临时加的", "新增固定时段"}
    assert db_fingerprint(planned) == before, "the whole template change is refused, nothing half-applied"


def test_reapplying_a_proposal_id_after_undo_does_not_collide(planned):
    ops = [template_op("2026-10-19", [set_title("mon-A", "提案改名")])]
    assert propose_ops(planned, ops).ok
    assert plan_service.undo_last(planned).ok
    again = propose_ops(planned, ops)
    assert again.ok, [e.message for e in again.errors]
    assert len(template.list_sets(planned)) == 3


# ----- who may change templates


def test_proposals_cannot_edit_or_remove_course_or_rest_slots(planned):
    for change in (
        set_title("wed-51046", "x"),
        {"remove": "wed-53001"},
        {"remove": "thu-50103"},
        set_title("mon-brk2", "x"),
        {"remove": "mon-flex"},
    ):
        result = propose_ops(planned, [template_op("2026-10-19", [change])], dry_run=True)
        assert codes(result) == ["protected_block"], change
    ok = propose_ops(planned, [template_op("2026-10-19", [set_title("mon-A", "面试专项")])], reason="r")
    assert ok.ok


def test_user_needs_confirmation_to_change_course_slots(planned):
    op = template_op("2026-10-19", [set_title("wed-51046", "Python（新教室）")])
    assert codes(apply_ops(planned, [op])) == ["protected_block"]
    assert codes(propose_ops(planned, [op], allow_protected=True)) == ["protected_block"]
    result = apply_ops(planned, [op], allow_protected=True)
    assert result.ok
    block = by_slot(planned, "2026-10-21", "wed-51046")
    assert block["title"] == "Python（新教室）" and block["protected"] is True
    assert by_slot(planned, "2026-10-14", "wed-51046")["title"] == "Intermediate Python Programming"


# =========================================================================== 进入稳定阶段


def test_stable_phase_ops_are_derived_from_seed_data(planned):
    (op,) = plan_service.stable_phase_ops(planned, "2026-10-19")
    assert op["op"] == "update_template" and op["effective_from"] == "2026-10-19"
    (change,) = op["changes"]
    assert change["slot_key"] == "mon-D"
    assert change["set"]["title"] == "求职批处理" and change["set"]["category"] == "job_search"
    assert op["budget"] == {"resume_website": 30, "job_search": 390}
    seed = json.loads(template.SEED_PATH.read_text(encoding="utf-8"))
    assert seed["stable_phase"]["set"]["title"] == "求职批处理", "the edit itself lives in the seed file"


def test_stable_phase_preview_then_apply(planned):
    ops = plan_service.stable_phase_ops(planned, "2026-10-19")
    before = db_fingerprint(planned)
    preview = apply_ops(planned, ops, source="stable_phase", dry_run=True)
    assert preview.ok and preview.dry_run and db_fingerprint(planned) == before
    assert (
        sorted(op_change.date for op_change in preview.operations[0].changes if op_change.entity == "block")
        == MONDAYS[2:]
    )
    real = apply_ops(planned, ops, source="stable_phase", summary="进入稳定阶段")
    assert real.ok and real.new_version == 2
    version = planread.current_plan_version(planned)
    row = planned.execute("SELECT source, summary FROM plan_versions WHERE version=?", (version,)).fetchone()
    assert (row["source"], row["summary"]) == ("stable_phase", "进入稳定阶段")
    for date in MONDAYS[:2]:
        block = by_slot(planned, date, "mon-D")
        assert (block["title"], block["category"]) == ("个人网站 / 简历建设", "resume_website"), (
            "past weeks unchanged"
        )
    for date in MONDAYS[2:]:
        block = by_slot(planned, date, "mon-D")
        assert (block["title"], block["category"]) == ("求职批处理", "job_search")
    for date in ("2026-10-06", "2026-10-20", "2026-11-10"):
        block = by_slot(planned, date, "tue-E1")
        assert (block["title"], block["category"], block["start_time"], block["end_time"]) == (
            "简历 / 网站资料维护",
            "resume_website",
            "17:00",
            "17:30",
        ), "Tuesday's half hour of resume/website upkeep stays"


def test_stable_phase_keeps_weekly_totals_consistent_with_the_new_budget(planned):
    assert apply_ops(planned, plan_service.stable_phase_ops(planned, "2026-10-19"), source="stable_phase").ok
    before = plan_service.get_week(planned, "2026-10-12")["totals"]["by_group"]
    after = plan_service.get_week(planned, "2026-10-19")["totals"]
    assert before["resume_website"] == {"scheduled_minutes": 120, "target_minutes": 120}
    assert before["job_search"] == {"scheduled_minutes": 300, "target_minutes": 300}
    assert after["by_group"]["resume_website"] == {"scheduled_minutes": 30, "target_minutes": 30}
    assert after["by_group"]["job_search"] == {"scheduled_minutes": 390, "target_minutes": 390}
    assert after["work_minutes"] == 2100 == after["target_total_minutes"]


def test_stable_phase_undo_restores_the_previous_template(planned):
    assert apply_ops(planned, plan_service.stable_phase_ops(planned, "2026-10-19"), source="stable_phase").ok
    undone = plan_service.undo_last(planned)
    assert undone.ok
    assert titles(planned, "mon-D", MONDAYS) == ["个人网站 / 简历建设"] * 6
    assert (
        plan_service.get_week(planned, "2026-10-19")["totals"]["by_group"]["resume_website"]["target_minutes"]
        == 120
    )


def test_stable_phase_needs_a_future_date_and_cannot_be_applied_twice(planned):
    today = apply_ops(planned, plan_service.stable_phase_ops(planned, "2026-09-29"), source="stable_phase")
    assert codes(today) == ["template_effective_date"]
    ops = plan_service.stable_phase_ops(planned, "2026-10-19")
    assert apply_ops(planned, ops, source="stable_phase").ok
    again = plan_service.stable_phase_ops(planned, "2026-10-19")
    assert "budget" not in again[0], "already stable: the budget does not move twice"
    assert codes(apply_ops(planned, again, source="stable_phase")) == ["no_changes"]


def test_stable_phase_is_unavailable_when_the_slot_was_removed(planned):
    assert apply_ops(planned, [template_op("2026-10-19", [{"remove": "mon-D"}])]).ok
    with pytest.raises(AppError) as exc:
        plan_service.stable_phase_ops(planned, "2026-10-19")
    assert exc.value.code == "stable_phase_unavailable"


def test_stable_phase_on_a_customised_monday_is_reported_not_forced(planned):
    assert apply_ops(planned, [update_op(by_slot(planned, "2026-10-26", "mon-D")["id"], title="面试冲刺")]).ok
    result = apply_ops(planned, plan_service.stable_phase_ops(planned, "2026-10-19"), source="stable_phase")
    assert result.ok and [(s.date, s.code) for s in result.skipped] == [("2026-10-26", "customized")]
    assert by_slot(planned, "2026-10-26", "mon-D")["title"] == "面试冲刺"


# =========================================================================== course range


CLASS_SLOTS = ("wed-51046", "wed-53001", "thu-50103")


def class_status(conn, date, slot):
    return by_slot(conn, date, slot)["status"]


def test_first_use_marks_the_course_schedule_as_unconfirmed(planned):
    day = plan_service.get_day(planned, "2026-10-07")
    assert day["course_range_confirmed"] is False
    assert plan_service.get_week(planned, "2026-10-05")["course_range_confirmed"] is False
    status = plan_service.get_status(planned)
    assert status["course_range"] == {"valid_from": None, "valid_until": None, "confirmed": False}
    assert status["course_range_confirmed"] is False


def test_setting_the_course_range_cancels_classes_outside_and_is_one_version(planned):
    result = plan_service.set_course_range(planned, "2026-10-05", "2026-10-30", True)
    assert result.ok and result.new_version == 2
    assert plan_service.get_status(planned)["course_range_confirmed"] is True
    cancelled = planned.execute(
        "SELECT date, slot_key FROM plan_blocks WHERE kind='class' AND status='cancelled' ORDER BY date"
    ).fetchall()
    assert [(r["date"], r["slot_key"]) for r in cancelled] == [
        ("2026-11-04", "wed-51046"),
        ("2026-11-04", "wed-53001"),
        ("2026-11-05", "thu-50103"),
        ("2026-11-11", "wed-51046"),
        ("2026-11-11", "wed-53001"),
        ("2026-11-12", "thu-50103"),
    ]
    assert class_status(planned, "2026-10-28", "wed-51046") == "planned"
    row = planned.execute("SELECT source, actor FROM plan_versions WHERE version=2").fetchone()
    assert (row["source"], row["actor"]) == ("settings", "user")
    entities = {
        (c["entity"], c["entity_id"]) for c in planned.execute("SELECT * FROM plan_changes WHERE version=2")
    }
    assert ("setting", "course_range") in entities
    assert plan_service.get_day(planned, "2026-10-07")["course_range_confirmed"] is True


def test_course_range_undo_restores_blocks_and_setting(planned):
    assert plan_service.set_course_range(planned, "2026-10-05", "2026-10-30", True).ok
    undone = plan_service.undo_last(planned)
    assert undone.ok
    assert count(planned, "plan_blocks", "kind='class' AND status='cancelled'") == 0
    assert plan_service.get_status(planned)["course_range"] == {
        "valid_from": None,
        "valid_until": None,
        "confirmed": False,
    }


def test_class_blocks_with_records_are_kept_and_reported(planned):
    recorded = by_slot(planned, "2026-11-04", "wed-51046")
    insert_record_row(planned, block=recorded["id"])
    plan_service.set_block_status(planned, by_slot(planned, "2026-11-05", "thu-50103")["id"], "done")
    result = plan_service.set_course_range(planned, "2026-10-05", "2026-10-30", True)
    assert result.ok
    assert {(s.date, s.code) for s in result.skipped} == {
        ("2026-11-04", "has_history"),
        ("2026-11-05", "has_history"),
    }
    assert class_status(planned, "2026-11-04", "wed-51046") == "planned"
    assert class_status(planned, "2026-11-04", "wed-53001") == "cancelled"
    assert class_status(planned, "2026-11-05", "thu-50103") == "done"


def test_widening_the_range_restores_range_cancelled_classes_but_not_user_cancelled_ones(planned):
    assert apply_ops(
        planned, [cancel_op(by_slot(planned, "2026-11-11", "wed-53001")["id"])], allow_protected=True
    ).ok
    assert plan_service.set_course_range(planned, "2026-10-05", "2026-10-30", True).ok
    widened = plan_service.set_course_range(planned, "2026-10-05", "2026-11-15", True)
    assert widened.ok
    assert class_status(planned, "2026-11-04", "wed-51046") == "planned", "cancelled by the range: restored"
    assert class_status(planned, "2026-11-12", "thu-50103") == "planned"
    assert class_status(planned, "2026-11-11", "wed-53001") == "cancelled", (
        "cancelled by the user: stays cancelled"
    )


def test_missing_class_blocks_inside_a_widened_range_are_created(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(
        conn, course_range={"valid_from": "2026-10-05", "valid_until": "2026-10-16", "confirmed": True}
    )
    before = count(conn, "plan_blocks", "kind='class'")
    assert before == 6, "Wed 10-07 (2), Thu 10-08 (1), Wed 10-14 (2), Thu 10-15 (1)"
    result = plan_service.set_course_range(conn, "2026-10-05", "2026-10-30", False)
    assert result.ok
    assert count(conn, "plan_blocks", "kind='class'") == before + 6
    assert plan_service.get_status(conn)["course_range_confirmed"] is False
    assert by_slot(conn, "2026-10-28", "wed-53001")["protected"] is True


def test_course_range_never_touches_dates_before_today(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    freeze(MID_PLAN_NOW)  # Wed 2026-10-14: 10-07/10-08 are past, 10-14 is today
    result = plan_service.set_course_range(conn, "2026-10-19", "2026-11-15", True)
    assert result.ok
    assert class_status(conn, "2026-10-07", "wed-51046") == "planned", "past classes stay as they were"
    assert class_status(conn, "2026-10-08", "thu-50103") == "planned"
    assert class_status(conn, "2026-10-14", "wed-51046") == "cancelled", "today is before the new start"
    assert class_status(conn, "2026-10-21", "wed-51046") == "planned"


def test_course_range_preview_writes_nothing_and_input_is_validated(planned):
    before = db_fingerprint(planned)
    preview = plan_service.set_course_range(planned, "2026-10-05", "2026-10-30", True, dry_run=True)
    assert preview.ok and preview.new_version is None and db_fingerprint(planned) == before
    with pytest.raises(AppError) as exc:
        plan_service.set_course_range(planned, "2026-10-30", "2026-10-05", True)
    assert exc.value.code == "invalid_range"
    with pytest.raises(AppError):
        plan_service.set_course_range(planned, "2026-10-05", "not-a-date", True)


def test_course_range_requires_a_plan(conn):
    result = plan_service.set_course_range(conn, "2026-10-05", "2026-10-30", True)
    assert codes(result) == ["plan_not_initialized"]
    with pytest.raises(AppError) as exc:
        plan_service.raise_for_result(result)
    assert exc.value.status == 409


def test_course_range_changing_only_the_confirmation_is_still_a_version(planned):
    assert plan_service.set_course_range(planned, "2026-10-05", "2026-11-15", False).ok
    assert plan_service.get_status(planned)["course_range_confirmed"] is False
    confirm = plan_service.set_course_range(planned, "2026-10-05", "2026-11-15", True)
    assert confirm.ok and confirm.new_version == 3
    nothing = plan_service.set_course_range(planned, "2026-10-05", "2026-11-15", True)
    assert codes(nothing) == ["no_changes"]
