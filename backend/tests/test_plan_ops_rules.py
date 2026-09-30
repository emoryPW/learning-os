"""Plan operation rules: protection, history, past dates, range, atomicity, stale versions, parity, materialisation."""

from __future__ import annotations

import pytest
from plan_helpers import (
    DEFAULT_NOW,
    HORIZON_END,
    MID_PLAN_NOW,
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
    update_op,
)

from app import timeutil
from app.errors import AppError
from app.services import plan as plan_service
from app.services import planread

CLASS_ID = "b_20261007_wed_51046"


@pytest.fixture
def planned(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    return conn


# =========================================================================== update_block / cancel_block


def test_update_block_is_this_time_only_and_keeps_the_id(planned):
    block = by_slot(planned, "2026-10-12", "mon-B")
    result = apply_ops(
        planned,
        [
            update_op(
                block["id"],
                title="SWE 面试专项准备",
                category="coding",
                definition_of_done="做一次限时模拟并复盘",
            )
        ],
    )
    assert result.ok, [e.message for e in result.errors]
    after = get_block(planned, block["id"])
    assert (after["title"], after["category"], after["definition_of_done"]) == (
        "SWE 面试专项准备",
        "coding",
        "做一次限时模拟并复盘",
    )
    assert after["customized"] is True and after["id"] == block["id"]
    other_week = by_slot(planned, "2026-10-19", "mon-B")
    assert other_week["title"] == "Intermediate Python 作业", "only this occurrence changed"
    change = result.operations[0].changes[0]
    assert (
        change.before["title"] == "Intermediate Python 作业" and change.after["title"] == "SWE 面试专项准备"
    )
    assert "note" not in change.before and "output_link" not in change.before, (
        "private annotations never enter versions"
    )


def test_moving_a_block_to_another_date_keeps_its_id_and_never_resurrects_the_slot(planned):
    block = by_slot(planned, "2026-10-12", "mon-A")
    result = apply_ops(
        planned, [update_op(block["id"], date="2026-10-16", start_time="19:00", end_time="20:30")]
    )
    assert result.ok, [e.message for e in result.errors]
    moved = get_block(planned, block["id"])
    assert (moved["date"], moved["start_time"]) == ("2026-10-16", "19:00") and moved["id"] == block["id"]
    assert not [b for b in blocks_on(planned, "2026-10-12") if b["title"] == "独立编码 / 算法"]
    # neither extension nor a repeated materialisation may bring the original occurrence back
    plan_service.ensure_materialized(planned, "2026-10-05", "2026-12-31")
    plan_service.ensure_materialized(planned, "2026-10-05", "2026-10-31")
    assert plan_service._materialize(planned, "2026-10-05", HORIZON_END, version=1) == 0, (
        "even a forced re-run"
    )
    assert not [b for b in blocks_on(planned, "2026-10-12") if b["title"] == "独立编码 / 算法"]
    assert count(planned, "plan_blocks", "id=?", (block["id"],)) == 1


def test_update_that_changes_nothing_is_reported(planned):
    block = by_slot(planned, "2026-10-12", "mon-B")
    result = apply_ops(planned, [update_op(block["id"], title=block["title"])])
    assert codes(result) == ["no_changes"]
    assert planread.current_plan_version(planned) == 1


def test_break_and_flex_blocks_cannot_take_category_and_flex_cannot_move(planned):
    brk = by_slot(planned, "2026-10-12", "mon-brk1")
    assert codes(apply_ops(planned, [update_op(brk["id"], category="coding")])) == ["validation_error"]
    flex = by_slot(planned, "2026-10-12", "mon-flex")
    assert codes(apply_ops(planned, [update_op(flex["id"], start_time="20:00")])) == ["validation_error"]
    assert apply_ops(planned, [update_op(brk["id"], start_time="10:30", end_time="10:50")]).ok is False, (
        "would overlap B"
    )
    assert apply_ops(planned, [update_op(flex["id"], title="留白")]).ok


def test_cancel_is_a_soft_cancel_and_never_deletes(planned):
    block = by_slot(planned, "2026-10-12", "mon-D")
    before_rows = count(planned, "plan_blocks")
    result = apply_ops(planned, [cancel_op(block["id"], "本周不做网站")])
    assert result.ok
    gone = get_block(planned, block["id"])
    assert gone["status"] == "cancelled" and gone["customized"] is True
    assert count(planned, "plan_blocks") == before_rows
    again = apply_ops(planned, [cancel_op(block["id"])])
    assert codes(again) == ["block_not_found"], (
        "an already cancelled block cannot be cancelled or edited again"
    )
    assert codes(apply_ops(planned, [update_op(block["id"], title="x")])) == ["block_not_found"]


def test_cancelling_a_done_block_is_refused(planned):
    block = by_slot(planned, "2026-10-12", "mon-A")
    plan_service.set_block_status(planned, block["id"], "done")
    assert codes(apply_ops(planned, [cancel_op(block["id"])])) == ["block_has_history"]


def test_unknown_block_id_is_reported_with_its_path(planned):
    result = apply_ops(planned, [update_op("b_deadbeef0000", title="x")])
    assert codes(result) == ["block_not_found"] and result.errors[0].path == "operations[0].block_id"


# =========================================================================== protection and history


def test_user_needs_explicit_confirmation_to_edit_a_class_block(planned):
    denied = apply_ops(planned, [update_op(CLASS_ID, title="改名的课")])
    assert codes(denied) == ["protected_block"]
    assert get_block(planned, CLASS_ID)["title"] == "Intermediate Python Programming"
    allowed = apply_ops(planned, [update_op(CLASS_ID, title="改名的课")], allow_protected=True)
    assert allowed.ok
    block = get_block(planned, CLASS_ID)
    assert block["title"] == "改名的课" and block["protected"] is True, "protection itself is never removed"


@pytest.mark.parametrize(
    "op",
    [
        update_op(CLASS_ID, title="x"),
        cancel_op(CLASS_ID),
        update_op("b_20261008_thu_50103", start_time="12:00", end_time="14:50"),
    ],
)
def test_proposals_can_never_touch_course_blocks_even_if_the_flag_is_passed(planned, op):
    before = db_fingerprint(planned)
    for flag in (False, True):
        result = propose_ops(planned, [op], allow_protected=flag)
        assert codes(result) == ["protected_block"] and "AI 提案" in result.errors[0].message
    assert db_fingerprint(planned) == before


def test_proposals_cannot_touch_blocks_with_history(planned):
    done = by_slot(planned, "2026-10-12", "mon-A")
    partial = by_slot(planned, "2026-10-12", "mon-B")
    skipped = by_slot(planned, "2026-10-12", "mon-C")
    recorded = by_slot(planned, "2026-10-12", "mon-D")
    plan_service.set_block_status(planned, done["id"], "done")
    plan_service.set_block_status(planned, partial["id"], "partial")
    plan_service.set_block_status(planned, skipped["id"], "skipped")
    insert_record_row(planned, block=recorded["id"])
    for block in (done, partial, skipped, recorded):
        for op in (update_op(block["id"], title="偷改"), cancel_op(block["id"])):
            result = propose_ops(planned, [op], dry_run=True)
            assert codes(result) == ["block_has_history"], (block["slot_key"], op["op"])
    assert planread.current_plan_version(planned) == 1


def test_proposals_can_edit_untouched_planned_blocks(planned):
    block = by_slot(planned, "2026-10-12", "mon-E")
    result = propose_ops(
        planned, [update_op(block["id"], title="面试专项", category="coding")], reason="面试"
    )
    assert result.ok, [e.message for e in result.errors]
    assert get_block(planned, block["id"])["title"] == "面试专项"


def test_users_may_edit_blocks_that_have_records_but_records_are_untouched(planned):
    block = by_slot(planned, "2026-10-12", "mon-B")
    rid = insert_record_row(planned, block=block["id"])
    snapshot = record_snapshot(planned)
    assert apply_ops(
        planned, [update_op(block["id"], title="换个标题", start_time="10:50", end_time="12:15")]
    ).ok
    assert apply_ops(planned, [cancel_op(block["id"])]).ok
    assert plan_service.undo_last(planned).ok
    assert plan_service.undo_last(planned).ok
    assert record_snapshot(planned) == snapshot
    row = planned.execute("SELECT block_id FROM records WHERE id=?", (rid,)).fetchone()
    assert row["block_id"] == block["id"], "cancelling never detaches or deletes the actual record"


def test_cancelling_never_cascades_into_records(planned):
    block = by_slot(planned, "2026-10-12", "mon-C")
    rid = insert_record_row(planned, block=block["id"])
    assert apply_ops(planned, [cancel_op(block["id"])]).ok
    assert count(planned, "records", "id=? AND block_id=?", (rid, block["id"])) == 1
    assert count(planned, "record_segments", "record_id=?", (rid,)) == 1


# =========================================================================== dates and ranges


def test_past_dates_cannot_be_changed_by_anyone(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    freeze(MID_PLAN_NOW)  # Wed 2026-10-14
    past = by_slot(conn, "2026-10-13", "tue-A")
    before = db_fingerprint(conn)
    attempts = [
        add_op("2026-10-13", "20:00", "20:30"),
        update_op(past["id"], title="改历史"),
        update_op(past["id"], start_time="09:15", end_time="10:30"),
        cancel_op(past["id"]),
        update_op(by_slot(conn, "2026-10-15", "thu-50103")["id"], date="2026-10-13"),
    ]
    for op in attempts:
        result = apply_ops(conn, [op], allow_protected=True)
        assert codes(result) == ["past_date"], (op, codes(result))
    for op in attempts[:-1]:
        assert codes(propose_ops(conn, [op])) == ["past_date"], op
    assert codes(propose_ops(conn, [attempts[-1]])) == ["protected_block"]
    result = apply_ops(conn, [update_op(past["id"], title="改历史")])
    assert codes(result) == ["past_date"] and result.errors[0].details["today"] == "2026-10-14"
    assert db_fingerprint(conn) == before


def test_today_and_future_are_editable(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    freeze(MID_PLAN_NOW)
    assert apply_ops(conn, [add_op("2026-10-14", "09:00", "09:30", "今天的小任务")]).ok
    assert apply_ops(conn, [add_op("2026-10-16", "20:00", "20:30", "周五晚上")]).ok


def test_status_and_annotations_still_work_on_past_blocks(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    freeze(MID_PLAN_NOW)
    past = by_slot(conn, "2026-10-13", "tue-A")
    assert plan_service.set_block_status(conn, past["id"], "done")["status"] == "done"
    assert plan_service.set_annotations(conn, past["id"], note="补记")["note"] == "补记"


def test_out_of_range_dates_explain_how_to_extend(planned):
    beyond = apply_ops(planned, [add_op("2026-11-16", "20:00", "20:30")])
    assert codes(beyond) == ["out_of_range"] and "延长" in beyond.errors[0].hint
    assert beyond.errors[0].details["horizon_end"] == HORIZON_END
    before_start = apply_ops(planned, [add_op("2026-10-01", "20:00", "20:30")])
    assert codes(before_start) == ["out_of_range"] and "起始" in before_start.errors[0].message
    assert codes(apply_ops(planned, [add_op("2026-09-28", "20:00", "20:30")])) == ["past_date"]


def test_allowed_range_limits_which_dates_a_proposal_may_touch(planned):
    window = {"start": "2026-10-12", "end": "2026-10-18"}
    inside = propose_ops(planned, [add_op("2026-10-13", "20:00", "20:30", reason="r")], allowed_range=window)
    assert inside.ok
    outside = propose_ops(planned, [add_op("2026-10-20", "20:00", "20:30", reason="r")], allowed_range=window)
    assert codes(outside) == ["out_of_range"] and "允许修改的范围" in outside.errors[0].message
    move_out = propose_ops(
        planned,
        [update_op(by_slot(planned, "2026-10-13", "tue-E2")["id"], date="2026-10-25", reason="r")],
        allowed_range=(window["start"], window["end"]),
    )
    assert codes(move_out) == ["out_of_range"]


def test_extend_materialises_new_weeks_once_and_keeps_ids_stable(planned):
    ids_before = {r[0] for r in planned.execute("SELECT id FROM plan_blocks")}
    created = plan_service.ensure_materialized(planned, "2026-10-05", "2026-12-06")
    assert created == 3 * (5 * 11 + 1 + 3), "three new weeks (2026-11-16 .. 2026-12-06)"
    total = count(planned, "plan_blocks")
    assert plan_service.ensure_materialized(planned, "2026-10-05", "2026-12-06") == 0
    assert plan_service.ensure_materialized(planned, "2026-11-01", "2026-12-01") == 0
    assert count(planned, "plan_blocks") == total
    ids_after = {r[0] for r in planned.execute("SELECT id FROM plan_blocks")}
    assert ids_before < ids_after and len(ids_after) == total
    assert plan_service.get_status(planned)["horizon_end"] == "2026-12-06"
    assert plan_service.get_day(planned, "2026-12-01")["materialized"] is True


def test_materialisation_is_clamped_to_400_days_from_the_plan_start(planned):
    plan_service.ensure_materialized(planned, "2026-10-05", "2035-01-01")
    last = planned.execute("SELECT MAX(date) FROM plan_blocks").fetchone()[0]
    assert last == timeutil.add_days("2026-10-05", 400)
    assert plan_service.ensure_materialized(planned, "2026-10-05", "2035-01-01") == 0


def test_materialisation_never_recreates_edited_or_cancelled_blocks(planned):
    edited = by_slot(planned, "2026-11-09", "mon-A")
    cancelled = by_slot(planned, "2026-11-10", "tue-B")
    assert apply_ops(planned, [update_op(edited["id"], title="我改过"), cancel_op(cancelled["id"])]).ok
    plan_service.ensure_materialized(planned, "2026-10-05", "2027-01-31")
    assert get_block(planned, edited["id"])["title"] == "我改过"
    assert get_block(planned, cancelled["id"])["status"] == "cancelled"
    assert count(planned, "plan_blocks", "date='2026-11-10' AND slot_key='tue-B'") == 1


def test_ensure_materialized_before_init_is_a_no_op(conn):
    assert plan_service.ensure_materialized(conn, "2026-10-05", "2026-10-31") == 0
    assert count(conn, "plan_blocks") == 0


# =========================================================================== atomicity, versions, dry run


def test_a_batch_with_one_bad_operation_changes_nothing(planned):
    before = db_fingerprint(planned)
    good = add_op("2026-10-12", "20:00", "20:30", "好的")
    bad = add_op("2026-10-12", "09:30", "10:00", "冲突的")
    missing = update_op("b_000000000000", title="x")
    result = apply_ops(planned, [good, bad, missing])
    assert not result.ok and result.new_version is None
    assert sorted(codes(result)) == ["block_not_found", "time_conflict"]
    assert [o.ok for o in result.operations] == [True, True, False]
    assert planread.current_plan_version(planned) == 1
    assert db_fingerprint(planned) == before, "no part of the batch was saved"


def test_conflicts_are_judged_on_the_final_state_regardless_of_operation_order(planned):
    a = by_slot(planned, "2026-10-12", "mon-A")
    move_away = update_op(a["id"], date="2026-10-16", start_time="19:00", end_time="20:30")
    take_its_place = add_op("2026-10-12", "09:00", "10:30", "接手原来的位置")
    for ops in ([take_its_place, move_away], [move_away, take_its_place]):
        assert apply_ops(planned, ops, dry_run=True).ok, "the intermediate overlap does not matter"
    assert apply_ops(planned, [take_its_place, move_away]).ok
    titles = [b["title"] for b in blocks_on(planned, "2026-10-12") if b["start_time"] == "09:00"]
    assert titles == ["接手原来的位置"]
    assert get_block(planned, a["id"])["date"] == "2026-10-16"


def test_swapping_two_blocks_in_one_batch_is_fine(planned):
    a, b = by_slot(planned, "2026-10-12", "mon-A"), by_slot(planned, "2026-10-12", "mon-C")
    result = apply_ops(
        planned,
        [
            update_op(a["id"], start_time="13:00", end_time="14:30"),
            update_op(b["id"], start_time="09:00", end_time="10:30"),
        ],
    )
    assert result.ok, [e.message for e in result.errors]
    assert (get_block(planned, a["id"])["start_time"], get_block(planned, b["id"])["start_time"]) == (
        "13:00",
        "09:00",
    )


def test_the_now_argument_decides_what_is_past(planned):
    later = timeutil.parse_utc("2026-10-14T15:00:00Z")
    refused = apply_ops(planned, [add_op("2026-10-13", "20:00", "20:30")], now=later, dry_run=True)
    assert codes(refused) == ["past_date"]
    fine = apply_ops(planned, [add_op("2026-10-13", "20:00", "20:30")], now=timeutil.parse_utc(DEFAULT_NOW))
    assert fine.ok
    created = planned.execute(
        "SELECT created_at FROM plan_versions WHERE version = ?", (fine.new_version,)
    ).fetchone()
    assert created["created_at"] == "2026-09-29T15:00:00.000000Z"


def test_a_failing_operation_does_not_leak_partial_state_into_the_next_ones(planned):
    """A failed operation is rolled back on its own; later operations and the final checks see what remains."""
    result = apply_ops(
        planned,
        [
            add_op("2026-10-12", "20:00", "20:30", "A"),
            update_op("b_000000000000", title="x"),
            add_op("2026-10-12", "20:00", "20:30", "B-conflicts-with-A"),
        ],
        dry_run=True,
    )
    assert "time_conflict" in codes(result) and "block_not_found" in codes(result)


def test_multiple_operations_share_one_version(planned):
    result = apply_ops(
        planned,
        [
            add_op("2026-10-12", "20:00", "20:30", "一"),
            add_op("2026-10-13", "20:00", "20:30", "二"),
            update_op(by_slot(planned, "2026-10-12", "mon-E")["id"], title="改"),
        ],
    )
    assert result.ok and result.new_version == 2 and len(result.operations) == 3
    assert count(planned, "plan_versions") == 2
    assert count(planned, "plan_changes", "version=2") >= 3


def test_stale_base_version_is_refused_with_a_reexport_hint(planned):
    assert apply_ops(planned, [add_op("2026-10-12", "20:00", "20:30", "先来")]).ok
    before = db_fingerprint(planned)
    result = apply_ops(planned, [add_op("2026-10-13", "20:00", "20:30", "后到")], base_version=1)
    assert codes(result) == ["stale_plan_version"] and result.base_version == 2
    assert "重新导出" in result.errors[0].hint
    assert result.errors[0].details == {"base_version": 1, "current_version": 2}
    assert db_fingerprint(planned) == before
    assert apply_ops(planned, [add_op("2026-10-13", "20:00", "20:30", "后到")], base_version=2).ok


def test_plan_must_be_initialised(conn):
    result = apply_ops(conn, [add_op("2026-10-12", "20:00", "20:30")])
    assert codes(result) == ["plan_not_initialized"]


def test_dry_run_writes_nothing_and_matches_the_real_apply(planned):
    ops = [
        add_op("2026-10-12", "20:00", "20:30", "预览"),
        update_op(by_slot(planned, "2026-10-13", "tue-E1")["id"], title="改标题"),
        cancel_op(by_slot(planned, "2026-10-14", "wed-53001")["id"]),
    ]
    before = db_fingerprint(planned)
    preview = apply_ops(planned, ops, dry_run=True, allow_protected=True)
    assert preview.ok and preview.dry_run and preview.new_version is None
    assert db_fingerprint(planned) == before
    real = apply_ops(planned, ops, allow_protected=True)
    assert real.ok and real.new_version == 2 and not real.dry_run
    assert [o.summary for o in preview.operations] == [o.summary for o in real.operations]
    assert [d.model_dump() for d in preview.daily_load] == [d.model_dump() for d in real.daily_load]
    assert [w.model_dump() for w in preview.weekly_load] == [w.model_dump() for w in real.weekly_load]
    assert [(c.entity_id, c.op) for o in preview.operations for c in o.changes if c.op != "create"] == [
        (c.entity_id, c.op) for o in real.operations for c in o.changes if c.op != "create"
    ]


def test_proposal_block_ids_are_identical_in_preview_and_apply(planned):
    ops = [add_op("2026-10-12", "20:00", "20:30", "一"), add_op("2026-10-13", "20:00", "20:30", "二")]
    preview = propose_ops(planned, ops, dry_run=True, reason="r")
    real = propose_ops(planned, ops, reason="r")
    ids = lambda r: [c.entity_id for o in r.operations for c in o.changes]  # noqa: E731
    assert ids(preview) == ids(real)
    created = [c.entity_id for o in real.operations for c in o.changes if c.op == "create"]
    assert len(created) == len(set(created)) == 4, "two added blocks + the two flex remainders they split off"


def test_failed_apply_returns_the_full_result_and_persists_nothing(planned):
    result = apply_ops(planned, [add_op("2026-10-12", "09:30", "10:00", "冲突")])
    with pytest.raises(AppError) as exc:
        plan_service.raise_for_result(result)
    assert exc.value.code == "time_conflict" and exc.value.status == 422
    assert exc.value.details["result"]["errors"][0]["code"] == "time_conflict"
    stale = apply_ops(planned, [add_op("2026-10-12", "20:00", "20:30")], base_version=0)
    with pytest.raises(AppError) as exc2:
        plan_service.raise_for_result(stale)
    assert exc2.value.status == 409 and exc2.value.code == "stale_plan_version"
