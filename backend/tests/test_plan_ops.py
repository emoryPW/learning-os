"""Plan operations: schema, validation, conflicts, flex, warnings, protection, atomicity, dry-run parity."""

from __future__ import annotations

import pytest
from plan_helpers import (
    DEFAULT_NOW,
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
    propose_ops,
    update_op,
)

from app.errors import AppError
from app.schemas.ops import parse_operations
from app.services import plan as plan_service
from app.services import planread


@pytest.fixture
def planned(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    return conn


def state(conn, date):
    """Active blocks of a date as comparable tuples."""
    return [(b["id"], b["kind"], b["start_time"], b["end_time"], b["title"]) for b in blocks_on(conn, date)]


def flex_minutes(conn, date):
    return plan_service.get_day(conn, date)["totals"]["flex_minutes"]


# =========================================================================== schema / parsing


def test_parse_accepts_all_four_operation_types():
    ops = parse_operations(
        [
            add_op("2026-10-12", "09:00", "10:00"),
            update_op("b_20261012_mon_A", title="新标题", start_time="09:15"),
            cancel_op("b_20261012_mon_B"),
            {
                "op": "update_template",
                "effective_from": "2026-10-19",
                "changes": [
                    {"slot_key": "mon-A", "set": {"title": "改名"}},
                    {
                        "add": {
                            "slot_key": "mon-X",
                            "weekday": 0,
                            "start_time": "20:00",
                            "end_time": "20:30",
                            "kind": "work",
                            "title": "新时段",
                            "category": "review",
                        }
                    },
                    {"remove": "mon-E"},
                ],
                "budget": {"coding": 480},
                "reason": "调整",
            },
        ]
    )
    assert [o.op for o in ops] == ["add_block", "update_block", "cancel_block", "update_template"]


@pytest.mark.parametrize(
    "op",
    [
        {**add_op("2026-10-12", "09:00", "10:00"), "override": True},
        {**add_op("2026-10-12", "09:00", "10:00"), "allow_protected": True},
        {**cancel_op("b_20261007_wed_51046"), "allow_protected": True},
        update_op("b_20261012_mon_A", title="x", override=True),
        {
            "op": "update_template",
            "effective_from": "2026-10-19",
            "changes": [{"slot_key": "wed-51046", "set": {"title": "x"}, "override": True}],
            "reason": "r",
        },
        {
            "op": "update_template",
            "effective_from": "2026-10-19",
            "changes": [{"slot_key": "mon-A", "set": {"title": "x", "protected": False}}],
            "reason": "r",
        },
    ],
)
def test_privilege_style_keys_are_rejected_not_ignored(planned, op):
    before = db_fingerprint(planned)
    with pytest.raises(AppError) as exc:
        parse_operations([op])
    assert exc.value.code == "validation_error"
    assert any("不被允许" in e["message"] for e in exc.value.details["errors"])
    result = apply_ops(planned, [op], allow_protected=True)
    assert not result.ok and codes(result) == ["validation_error"]
    assert db_fingerprint(planned) == before


def test_parse_reports_every_bad_path_in_one_error():
    with pytest.raises(AppError) as exc:
        parse_operations(
            [
                add_op("2026-02-30", "9:00", "10:00", title="  ", category="nope"),
                {"op": "teleport", "reason": "x"},
                update_op("not-a-block-id", title="ok"),
                {"op": "cancel_block", "block_id": "b_1", "reason": "r", "junk": 1},
                "not an object",
            ]
        )
    err = exc.value
    assert err.code == "validation_error" and err.status == 422
    paths = [e["path"] for e in err.details["errors"]]
    for expected in (
        "operations[0].date",
        "operations[0].start_time",
        "operations[0].title",
        "operations[0].category",
        "operations[1].op",
        "operations[2].block_id",
        "operations[3].junk",
        "operations[4]",
    ):
        assert expected in paths, (expected, paths)
    assert "处错误" in err.message


def test_reason_is_required_for_proposals_and_defaulted_for_users():
    raw = {"op": "cancel_block", "block_id": "b_20261012_mon_A"}
    (op,) = parse_operations([raw], actor="user")
    assert op.reason == "手动修改"
    (op,) = parse_operations([raw], actor="user", default_reason="本周有面试")
    assert op.reason == "本周有面试"
    with pytest.raises(AppError) as exc:
        parse_operations([raw], actor="proposal")
    assert exc.value.details["errors"][0]["path"] == "operations[0].reason"
    with pytest.raises(AppError):
        parse_operations([{**raw, "reason": ""}], actor="user")
    with pytest.raises(AppError):
        parse_operations([{**raw, "reason": "x" * 501}], actor="user")


@pytest.mark.parametrize(
    "patch, path",
    [
        ({"title": ""}, "title"),
        ({"title": "x" * 201}, "title"),
        ({"title": "换行\n标题"}, "title"),
        ({"category": "sleeping"}, "category"),
        ({"depth": "medium"}, "depth"),
        ({"start_time": "24:00"}, "start_time"),
        ({"end_time": "9:00"}, "end_time"),
        ({"date": "2026-13-01"}, "date"),
        ({"definition_of_done": "x" * 2001}, "definition_of_done"),
    ],
)
def test_add_block_field_validation(patch, path):
    with pytest.raises(AppError) as exc:
        parse_operations([{**add_op("2026-10-12", "09:00", "10:00"), **patch}])
    assert exc.value.details["errors"][0]["path"] == f"operations[0].{path}"


@pytest.mark.parametrize(
    "op",
    [
        update_op("b_20261012_mon_A"),
        update_op("b_20261012_mon_A", title=None),
        {"op": "update_template", "effective_from": "2026-10-19", "changes": [], "reason": "r"},
        {
            "op": "update_template",
            "effective_from": "2026-10-19",
            "changes": [{"nonsense": 1}],
            "reason": "r",
        },
        {
            "op": "update_template",
            "effective_from": "2026-10-19",
            "budget": {"ai_application": 10},
            "reason": "r",
        },
        {"op": "update_template", "effective_from": "2026-10-19", "budget": {"coding": -5}, "reason": "r"},
        {"op": "update_template", "reason": "r", "changes": [{"remove": "mon-A"}]},
    ],
)
def test_other_shapes_that_must_not_parse(op):
    with pytest.raises(AppError):
        parse_operations([op])


def test_operation_count_is_limited():
    with pytest.raises(AppError):
        parse_operations([])
    with pytest.raises(AppError) as exc:
        parse_operations([cancel_op("b_1")] * 201)
    assert "200" in exc.value.message or any("200" in e["message"] for e in exc.value.details["errors"])


# =========================================================================== add_block


def test_add_block_creates_one_version_with_audit_fields(planned):
    result = apply_ops(
        planned, [add_op("2026-10-07", "09:00", "09:45", "面试准备", "coding", "收到面试邀请")]
    )
    assert result.ok and result.new_version == 2 and result.base_version == 1 and not result.dry_run
    (op,) = result.operations
    assert op.ok and op.changes[0].op == "create" and op.changes[0].before is None
    new_id = op.changes[0].entity_id
    block = get_block(planned, new_id)
    assert (block["origin"], block["protected"], block["status"], block["kind"]) == (
        "custom",
        False,
        "planned",
        "work",
    )
    version = planned.execute("SELECT * FROM plan_versions WHERE version=2").fetchone()
    assert (version["source"], version["actor"], version["reason"]) == ("manual", "user", "收到面试邀请")
    changes = planned.execute("SELECT * FROM plan_changes WHERE version=2").fetchall()
    assert [(c["entity"], c["entity_id"], c["op"]) for c in changes] == [("block", new_id, "create")]
    assert planread.current_plan_version(planned) == 2


def test_proposal_versions_record_source_actor_and_proposal_id(planned):
    result = propose_ops(planned, [add_op("2026-10-12", "20:00", "20:45", "面试准备")], reason="面试")
    assert result.ok
    row = planned.execute("SELECT * FROM plan_versions WHERE version=2").fetchone()
    assert (row["source"], row["actor"], row["proposal_id"]) == (
        "proposal",
        "proposal",
        "00000000-0000-4000-8000-000000000001",
    )


def test_adjacent_blocks_are_not_a_conflict_but_overlap_is(planned):
    # Wed 2026-10-07: class 14:00-17:00 then 17:00-19:30 (adjacent, both already fine).
    adjacent = apply_ops(
        planned, [add_op("2026-10-07", "09:00", "14:00", "上课前")], acknowledged_warnings=["class_day_load"]
    )
    assert adjacent.ok, [e.message for e in adjacent.errors]
    overlap = apply_ops(
        planned,
        [add_op("2026-10-07", "19:00", "19:45", "晚课后")],
        acknowledged_warnings=["class_day_load"],
    )
    assert codes(overlap) == ["time_conflict"], "19:00 overlaps the Databases class that ends 19:30"
    conflict = overlap.errors[0]
    ids = {b["id"] for b in conflict.details["blocks"]}
    assert "b_20261007_wed_53001" in ids and len(ids) == 2
    assert "冲突" in conflict.message and conflict.hint
    touching = apply_ops(
        planned, [add_op("2026-10-07", "19:30", "20:15", "下课后")], acknowledged_warnings=["class_day_load"]
    )
    assert touching.ok, [e.message for e in touching.errors]


def test_overlap_with_a_break_is_a_conflict_and_lists_every_pair(planned):
    result = apply_ops(planned, [add_op("2026-10-12", "10:00", "10:40", "挤进休息")], dry_run=True)
    assert not result.ok
    conflicts = [e for e in result.errors if e.code == "time_conflict"]
    titles = {tuple(sorted(b["title"] for b in e.details["blocks"])) for e in conflicts}
    assert ("挤进休息", "独立编码 / 算法") in titles and ("休息", "挤进休息") in titles


def test_conflicts_are_never_saveable_even_when_everything_is_acknowledged(planned):
    before = db_fingerprint(planned)
    result = apply_ops(
        planned,
        [add_op("2026-10-12", "09:30", "11:00", "重叠")],
        acknowledged_warnings=["outside_window", "class_day_load"],
    )
    assert not result.ok and "time_conflict" in codes(result)
    assert db_fingerprint(planned) == before


def test_end_must_be_after_start(planned):
    result = apply_ops(planned, [add_op("2026-10-12", "20:00", "20:00")])
    assert codes(result) == ["invalid_time"] and result.errors[0].op_index == 0
    result = apply_ops(planned, [add_op("2026-10-12", "20:30", "20:00")])
    assert codes(result) == ["invalid_time"]


def test_dst_gap_and_overlap_are_reported_never_guessed(conn, freeze):
    freeze("2027-03-01T15:00:00Z")
    init_default_plan(conn, start="2027-03-08", weeks=2)
    gap = apply_ops(
        conn, [add_op("2027-03-14", "02:30", "03:30", "夏令时空档")], acknowledged_warnings=["outside_window"]
    )
    assert codes(gap) == ["nonexistent_local_time"], "02:30 does not exist on 2027-03-14 in America/Chicago"
    assert count(conn, "plan_blocks", "title='夏令时空档'") == 0
    ok = apply_ops(conn, [add_op("2027-03-14", "19:00", "19:45", "正常时间")])
    assert ok.ok, [e.message for e in ok.errors]


def test_dst_fall_back_ambiguous_time_is_reported(conn, freeze):
    freeze("2026-10-20T15:00:00Z")
    init_default_plan(conn, start="2026-10-26", weeks=2)
    result = apply_ops(
        conn, [add_op("2026-11-01", "01:30", "02:30", "重复时刻")], acknowledged_warnings=["outside_window"]
    )
    assert codes(result) == ["ambiguous_local_time"]
    assert "fold" in (result.errors[0].hint or "")


# =========================================================================== flex trimming


def test_adding_at_the_edge_of_flex_trims_it_and_undo_restores(planned):
    date = "2026-10-12"  # Monday: flex 19:00-21:00
    original = state(planned, date)
    result = apply_ops(planned, [add_op(date, "19:00", "20:00", "晚间任务")])
    assert result.ok, [e.message for e in result.errors]
    flex = by_slot(planned, date, "mon-flex")
    assert (flex["start_time"], flex["end_time"], flex["customized"]) == ("20:00", "21:00", True)
    assert flex_minutes(planned, date) == 60
    changes = result.operations[0].changes
    assert {c.entity_id for c in changes} >= {flex["id"]}, "the flex trim is recorded so undo can restore it"
    undone = plan_service.undo_last(planned)
    assert undone.ok, [e.message for e in undone.errors]
    assert state(planned, date) == original
    assert flex_minutes(planned, date) == 120


def test_a_task_inside_flex_splits_it_without_double_counting(planned):
    date = "2026-10-12"
    original = state(planned, date)
    result = apply_ops(planned, [add_op(date, "19:30", "20:00", "半小时")])
    assert result.ok
    flexes = sorted((b["start_time"], b["end_time"]) for b in blocks_on(planned, date) if b["kind"] == "flex")
    assert flexes == [("19:00", "19:30"), ("20:00", "21:00")]
    assert flex_minutes(planned, date) == 90
    assert plan_service.undo_last(planned).ok
    assert state(planned, date) == original


def test_covering_all_flex_soft_cancels_it(planned):
    date = "2026-10-12"
    original = state(planned, date)
    result = apply_ops(planned, [add_op(date, "19:00", "21:00", "整晚")])
    assert result.ok
    assert flex_minutes(planned, date) == 0
    flex = get_block(planned, "b_20261012_mon_flex")
    assert flex["status"] == "cancelled", "soft-cancelled, never deleted"
    assert count(planned, "plan_blocks", "id='b_20261012_mon_flex'") == 1
    assert plan_service.undo_last(planned).ok
    assert state(planned, date) == original


def test_moving_a_block_over_flex_trims_it_too(planned):
    date = "2026-10-12"
    block = by_slot(planned, date, "mon-E")
    result = apply_ops(planned, [update_op(block["id"], start_time="19:30", end_time="20:30")])
    assert result.ok, [e.message for e in result.errors]
    assert flex_minutes(planned, date) == 60, "19:30-20:30 split the 120 flex minutes into 30 + 30"


def test_flex_never_causes_a_time_conflict(planned):
    result = apply_ops(planned, [add_op("2026-10-12", "18:30", "19:30", "跨过休息和机动")], dry_run=True)
    assert "time_conflict" in codes(result), "18:30-19:00 is dinner (a break), that is a real conflict"
    result = apply_ops(planned, [add_op("2026-10-12", "19:00", "19:01", "一分钟")], dry_run=True)
    assert result.ok


def test_proposals_may_add_over_flex_but_not_edit_or_cancel_flex_and_breaks_directly(planned):
    assert propose_ops(planned, [add_op("2026-10-12", "19:00", "20:00", "面试模拟")], reason="r").ok
    for slot in ("mon-flex", "mon-brk2"):
        blk = by_slot(planned, "2026-10-13", slot.replace("mon", "tue"))
        result = propose_ops(planned, [cancel_op(blk["id"])], dry_run=True)
        assert codes(result) == ["protected_block"], slot


# =========================================================================== warnings


def test_outside_window_needs_acknowledgement_and_is_never_moved(planned):
    op = add_op("2026-10-12", "21:00", "22:00", "深夜任务")
    dry = apply_ops(planned, [op], dry_run=True)
    assert acked(dry) == ["outside_window"] and dry.needs_ack == ["outside_window"]
    assert codes(dry) == ["warnings_require_ack"] and dry.warnings[0].date == "2026-10-12"
    blocked = apply_ops(planned, [op])
    assert not blocked.ok and blocked.new_version is None
    assert count(planned, "plan_blocks", "title='深夜任务'") == 0
    wrong = apply_ops(planned, [op], acknowledged_warnings=["class_day_load"])
    assert not wrong.ok, "acknowledging a different warning does not help"
    done = apply_ops(planned, [op], acknowledged_warnings=["outside_window"])
    assert done.ok
    block = get_block(planned, done.operations[0].changes[0].entity_id)
    assert (block["start_time"], block["end_time"]) == ("21:00", "22:00"), (
        "the time is what the user asked for"
    )


def test_early_morning_is_outside_the_window_too(planned):
    result = apply_ops(planned, [add_op("2026-10-12", "07:00", "08:00", "早起")], dry_run=True)
    assert acked(result) == ["outside_window"]


def test_window_comes_from_settings(planned):
    from app.services import settings

    settings.set(planned, "day_window", {"start": "08:00", "end": "22:00"})
    result = apply_ops(planned, [add_op("2026-10-12", "21:00", "22:00", "晚一点")], dry_run=True)
    assert result.ok and not result.warnings


def test_warnings_apply_only_to_what_changed(planned):
    """Editing only the title of a block that is outside the window later does not warn again."""
    added = apply_ops(
        planned,
        [add_op("2026-10-12", "21:00", "22:00", "深夜任务")],
        acknowledged_warnings=["outside_window"],
    )
    bid = added.operations[0].changes[0].entity_id
    renamed = apply_ops(planned, [update_op(bid, title="改个名")])
    assert renamed.ok and not renamed.warnings


def test_recovery_day_override_also_triggers_the_load_warning(planned):
    planned.execute(
        "INSERT INTO day_logs(date, day_type_override, created_at, updated_at) VALUES "
        "('2026-10-12','recovery','2026-10-01T00:00:00.000000Z','2026-10-01T00:00:00.000000Z')"
    )
    assert planread.day_type(planned, "2026-10-12") == "recovery"
    one = apply_ops(planned, [add_op("2026-10-12", "20:00", "21:00", "多做一点")], dry_run=True)
    assert one.ok and not one.warnings, "60 minutes is not above the line"
    two = apply_ops(
        planned,
        [
            add_op("2026-10-12", "20:00", "21:00", "多做一点"),
            add_op("2026-10-12", "19:00", "19:30", "再多一点"),
        ],
        dry_run=True,
    )
    assert acked(two) == ["class_day_load"]
