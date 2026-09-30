"""Plan versions, undo, and execution state (status / annotations): audited, never rewriting records."""

from __future__ import annotations

import json

import pytest
from plan_helpers import (
    DEFAULT_NOW,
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
    template_op,
    update_op,
)

from app.errors import AppError
from app.services import audit, planread
from app.services import plan as plan_service


@pytest.fixture
def planned(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    return conn


def refused_undo(conn):
    """undo_last must return a failed result with undo_conflict, and map to HTTP 409; nothing changes."""
    before = db_fingerprint(conn)
    result = plan_service.undo_last(conn)
    assert not result.ok and result.new_version is None
    assert set(codes(result)) == {"undo_conflict"} and all(e.hint for e in result.errors)
    with pytest.raises(AppError) as exc:
        plan_service.raise_for_result(result)
    assert exc.value.code == "undo_conflict" and exc.value.status == 409
    assert db_fingerprint(conn) == before, "a refused undo changes nothing"
    return result


def plan_rows(conn):
    """The ACTIVE plan in a comparable form. Undo soft-cancels what an edit created, so cancelled rows are excluded."""
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT id, date, start_time, end_time, kind, title, category, definition_of_done, depth, protected, "
            "status, origin, slot_key, customized FROM plan_blocks WHERE status != 'cancelled' ORDER BY id"
        )
    ]


# =========================================================================== versions


def test_seed_is_version_one_and_versions_list_newest_first(planned):
    assert apply_ops(planned, [add_op("2026-10-12", "20:00", "20:30", "一", reason="原因一")]).ok
    assert propose_ops(
        planned, [add_op("2026-10-13", "20:00", "20:30", "二", reason="原因二")], reason="提案"
    ).ok
    versions = plan_service.list_versions(planned)
    assert [v["version"] for v in versions] == [3, 2, 1]
    assert [v["source"] for v in versions] == ["proposal", "manual", "seed"]
    assert [v["actor"] for v in versions] == ["proposal", "user", "user"]
    assert versions[0]["proposal_id"] == "00000000-0000-4000-8000-000000000001"
    assert versions[1]["reason"] == "原因一" and versions[0]["reason"] == "提案"
    assert all(v["created_at"].endswith("Z") for v in versions)
    assert versions[0]["change_count"] >= 1 and versions[0]["undone"] is False


def test_get_version_includes_before_and_after_and_reasons(planned):
    block = by_slot(planned, "2026-10-12", "mon-B")
    assert apply_ops(planned, [update_op(block["id"], "换成面试准备", title="面试准备")]).ok
    detail = plan_service.get_version(planned, 2)
    (change,) = detail["changes"]
    assert (change["entity"], change["entity_id"], change["op"]) == ("block", block["id"], "update")
    assert change["before"]["title"] == "Intermediate Python 作业" and change["after"]["title"] == "面试准备"
    assert change["reason"] == "换成面试准备"
    assert plan_service.list_versions(planned, include_changes=True)[0]["changes"] == detail["changes"]
    with pytest.raises(AppError) as exc:
        plan_service.get_version(planned, 99)
    assert exc.value.code == "version_not_found" and exc.value.status == 404


def test_versions_hold_plan_fields_only_never_private_annotations(planned):
    block = by_slot(planned, "2026-10-12", "mon-B")
    plan_service.set_annotations(
        planned, block["id"], note="私人：这周很累", output_link="https://example.com/a"
    )
    assert apply_ops(planned, [update_op(block["id"], title="改")]).ok
    dump = json.dumps(plan_service.get_version(planned, 2), ensure_ascii=False)
    assert "私人" not in dump and "example.com" not in dump


def test_list_versions_limit_and_status_flags(planned):
    for day in ("12", "13", "14"):
        assert apply_ops(planned, [add_op(f"2026-10-{day}", "20:00", "20:30", "x")]).ok
    assert len(plan_service.list_versions(planned, limit=2)) == 2
    status = plan_service.get_status(planned)
    assert (status["plan_version"], status["undo_available"], status["undo_version"]) == (4, True, 4)


# =========================================================================== undo


def test_undo_creates_a_new_version_and_restores_the_plan(planned):
    original = plan_rows(planned)
    block = by_slot(planned, "2026-10-12", "mon-B")
    assert apply_ops(planned, [update_op(block["id"], title="临时改动")]).ok
    undone = plan_service.undo_last(planned)
    assert undone.ok and undone.new_version == 3 and undone.base_version == 2
    versions = {v["version"]: v for v in plan_service.list_versions(planned)}
    assert versions[3]["source"] == "undo" and versions[3]["undo_of_version"] == 2
    assert versions[2]["undone_by_version"] == 3 and versions[2]["undone"] is True
    assert versions[3]["is_undo"] is True and "撤销" in versions[3]["summary"]
    assert len(versions) == 3, "history is append-only: undo never deletes version 2"
    assert get_block(planned, block["id"])["title"] == "Intermediate Python 作业"
    assert plan_rows(planned) == original


def test_undo_walks_back_through_versions_and_skips_undo_versions(planned):
    original = plan_rows(planned)
    assert apply_ops(planned, [add_op("2026-10-12", "20:00", "20:30", "一")]).ok  # v2
    after_first = plan_rows(planned)
    assert apply_ops(planned, [add_op("2026-10-13", "20:00", "20:30", "二")]).ok  # v3
    assert plan_service.undo_last(planned).ok  # v4 undoes v3
    assert plan_rows(planned) == after_first
    assert plan_service.undo_last(planned).ok  # v5 undoes v2 (v4 is an undo, v3 already undone)
    assert plan_rows(planned) == original
    status = plan_service.get_status(planned)
    assert status["undo_available"] is False, "the seed version can never be undone"
    nothing = plan_service.undo_last(planned)
    assert codes(nothing) == ["nothing_to_undo"] and not nothing.ok
    with pytest.raises(AppError) as exc:
        plan_service.raise_for_result(nothing)
    assert exc.value.code == "nothing_to_undo" and exc.value.status == 409
    assert planread.current_plan_version(planned) == 5


def test_nothing_to_undo_on_a_fresh_plan(planned):
    assert codes(plan_service.undo_last(planned)) == ["nothing_to_undo"]
    assert planread.current_plan_version(planned) == 1


def test_undo_of_add_is_a_soft_cancel_not_a_delete(planned):
    added = apply_ops(planned, [add_op("2026-10-12", "20:00", "20:30", "会被撤销")])
    bid = added.operations[0].changes[0].entity_id
    assert plan_service.undo_last(planned).ok
    assert get_block(planned, bid)["status"] == "cancelled"
    assert count(planned, "plan_blocks", "id=?", (bid,)) == 1


def test_undo_of_cancel_restores_the_block_with_its_state(planned):
    block = by_slot(planned, "2026-10-12", "mon-D")
    assert apply_ops(planned, [cancel_op(block["id"])]).ok
    assert plan_service.undo_last(planned).ok
    restored = get_block(planned, block["id"])
    assert (restored["status"], restored["customized"]) == ("planned", False)


def test_undo_of_a_move_restores_date_time_and_slot(planned):
    block = by_slot(planned, "2026-10-12", "mon-A")
    original = plan_rows(planned)
    assert apply_ops(
        planned, [update_op(block["id"], date="2026-10-16", start_time="19:00", end_time="20:30")]
    ).ok
    assert plan_service.undo_last(planned).ok
    assert plan_rows(planned) == original
    assert get_block(planned, block["id"])["slot_key"] == "mon-A"


def test_undo_never_touches_records_or_execution_state(planned):
    block = by_slot(planned, "2026-10-12", "mon-B")
    insert_record_row(planned, block=block["id"])
    snapshot = record_snapshot(planned)
    assert apply_ops(planned, [update_op(block["id"], title="改标题")]).ok
    plan_service.set_block_status(planned, block["id"], "partial")
    plan_service.set_annotations(planned, block["id"], note="做了一半", output_link="https://example.com/x")
    assert plan_service.undo_last(planned).ok
    after = get_block(planned, block["id"])
    assert after["title"] == "Intermediate Python 作业"
    assert (after["status"], after["note"], after["output_link"]) == (
        "partial",
        "做了一半",
        "https://example.com/x",
    )
    assert record_snapshot(planned) == snapshot


def test_undo_is_refused_when_the_block_changed_since(planned):
    block = by_slot(planned, "2026-10-12", "mon-B")
    assert apply_ops(planned, [update_op(block["id"], title="A")]).ok
    planned.execute("UPDATE plan_blocks SET title='被别处改过' WHERE id=?", (block["id"],))
    result = refused_undo(planned)
    assert result.errors[0].details == {"block_id": block["id"], "field": "title"}


def test_undo_of_a_created_block_that_was_since_completed_is_refused(planned):
    added = apply_ops(planned, [add_op("2026-10-12", "20:00", "20:30", "做完了")])
    bid = added.operations[0].changes[0].entity_id
    plan_service.set_block_status(planned, bid, "done")
    refused_undo(planned)
    assert get_block(planned, bid)["status"] == "done"


def test_undo_cannot_rewrite_dates_that_are_now_in_the_past(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    freeze("2026-10-13T15:00:00Z")
    assert apply_ops(conn, [add_op("2026-10-13", "20:00", "20:30", "今天的")]).ok
    freeze("2026-10-14T15:00:00Z")
    result = refused_undo(conn)
    assert "2026-10-13" in result.errors[0].message


def test_undo_that_would_create_a_time_conflict_is_refused(planned):
    block = by_slot(planned, "2026-10-12", "mon-E")
    assert apply_ops(planned, [cancel_op(block["id"])]).ok
    stamp = "2026-09-29T15:00:00.000000Z"
    planned.execute(
        "INSERT INTO plan_blocks(id, date, start_time, end_time, kind, title, category, status, origin, created_at, "
        "updated_at) VALUES ('b_outofband001','2026-10-12','17:00','18:00','work','占了原位置','coding','planned',"
        "'custom',?,?)",
        (stamp, stamp),
    )
    result = refused_undo(planned)
    ids = {b["id"] for b in result.errors[0].details["blocks"]}
    assert ids == {block["id"], "b_outofband001"}
    assert get_block(planned, block["id"])["status"] == "cancelled"


def test_undo_atomicity_nothing_changes_when_one_step_conflicts(planned):
    a, b = by_slot(planned, "2026-10-12", "mon-B"), by_slot(planned, "2026-10-12", "mon-C")
    assert apply_ops(planned, [update_op(a["id"], title="A2"), update_op(b["id"], title="B2")]).ok
    planned.execute("UPDATE plan_blocks SET title='外部修改' WHERE id=?", (a["id"],))
    result = refused_undo(planned)
    assert get_block(planned, b["id"])["title"] == "B2", (
        "the other, still-undoable change was not applied alone"
    )
    assert len(result.errors) == 1


def test_undo_of_a_proposal_version_works_like_any_other(planned):
    original = plan_rows(planned)
    assert propose_ops(planned, [add_op("2026-10-12", "20:00", "20:30", "提案", reason="r")], reason="r").ok
    assert plan_service.undo_last(planned).ok
    assert plan_rows(planned) == original


def test_template_change_undo_restores_blocks_and_active_set(planned):
    original = plan_rows(planned)
    assert apply_ops(planned, [template_op("2026-10-19", [{"slot_key": "mon-A", "set": {"title": "新"}}])]).ok
    assert plan_service.undo_last(planned).ok
    assert plan_rows(planned) == original
    from app.services import template

    assert template.active_set_for(planned, "2026-10-26")["id"] == "ts_default"
    assert [s["active"] for s in template.list_sets(planned)] == [True, False]


def test_undo_restores_flex_exactly_after_several_edits_on_one_day(planned):
    original = plan_rows(planned)
    assert apply_ops(
        planned, [add_op("2026-10-12", "19:00", "19:30", "甲"), add_op("2026-10-12", "20:00", "20:30", "乙")]
    ).ok
    assert plan_service.get_day(planned, "2026-10-12")["totals"]["flex_minutes"] == 60
    assert plan_service.undo_last(planned).ok
    assert plan_rows(planned) == original


def test_plan_history_has_a_change_row_per_block_change(planned):
    result = apply_ops(planned, [add_op("2026-10-12", "19:00", "20:00", "晚")])
    rows = planned.execute("SELECT entity, op FROM plan_changes WHERE version=2 ORDER BY seq").fetchall()
    assert [(r["entity"], r["op"]) for r in rows] == [("block", "create"), ("block", "update")]
    assert len(rows) == sum(len(o.changes) for o in result.operations)


# =========================================================================== execution state


def audit_rows(conn, entity):
    return conn.execute("SELECT * FROM audit_log WHERE entity=? ORDER BY id", (entity,)).fetchall()


def test_status_change_is_audited_and_is_not_a_plan_version(planned):
    block = by_slot(planned, "2026-10-12", "mon-A")
    updated = plan_service.set_block_status(planned, block["id"], "done", note="按时做完")
    assert updated["status"] == "done" and updated["record_count"] == 0
    rows = audit_rows(planned, "block_status")
    assert len(rows) == 1
    (row,) = rows
    assert (row["entity_id"], row["action"], row["actor"], row["note"]) == (
        block["id"],
        "update",
        "user",
        "按时做完",
    )
    assert json.loads(row["before_json"]) == {"status": "planned"} and json.loads(row["after_json"]) == {
        "status": "done"
    }
    assert planread.current_plan_version(planned) == 1
    assert count(planned, "plan_versions") == 1
    assert get_block(planned, block["id"])["status"] == "done"


@pytest.mark.parametrize("status", ["done", "partial", "skipped", "planned"])
def test_status_never_creates_records_or_effort(planned, status):
    block = by_slot(planned, "2026-10-12", "mon-A")
    plan_service.set_block_status(planned, block["id"], "done")
    plan_service.set_block_status(planned, block["id"], status)
    assert (
        count(planned, "records") == 0
        and count(planned, "record_segments") == 0
        and count(planned, "timers") == 0
    )


def test_recording_time_does_not_complete_a_block(planned):
    block = by_slot(planned, "2026-10-12", "mon-A")
    insert_record_row(planned, block=block["id"])
    assert get_block(planned, block["id"])["status"] == "planned"
    assert plan_service.get_day(planned, "2026-10-12")["blocks"][0]["record_count"] == 1


def test_same_status_twice_writes_one_audit_row(planned):
    block = by_slot(planned, "2026-10-12", "mon-A")
    plan_service.set_block_status(planned, block["id"], "partial")
    plan_service.set_block_status(planned, block["id"], "partial")
    assert len(audit_rows(planned, "block_status")) == 1


def test_status_can_move_between_all_states_and_back(planned):
    block = by_slot(planned, "2026-10-12", "mon-A")
    for status in ("done", "partial", "skipped", "planned", "done"):
        assert plan_service.set_block_status(planned, block["id"], status)["status"] == status
    assert len(audit_rows(planned, "block_status")) == 5


def test_cancelled_blocks_cannot_change_status(planned):
    block = by_slot(planned, "2026-10-12", "mon-D")
    assert apply_ops(planned, [cancel_op(block["id"])]).ok
    with pytest.raises(AppError) as exc:
        plan_service.set_block_status(planned, block["id"], "done")
    assert exc.value.code == "block_cancelled" and exc.value.status == 409
    assert get_block(planned, block["id"])["status"] == "cancelled"


@pytest.mark.parametrize("bad", ["cancelled", "finished", "", "DONE"])
def test_invalid_status_values_are_rejected(planned, bad):
    block = by_slot(planned, "2026-10-12", "mon-A")
    with pytest.raises(AppError) as exc:
        plan_service.set_block_status(planned, block["id"], bad)
    assert exc.value.code == "validation_error"


def test_status_only_applies_to_work_and_class_blocks(planned):
    with pytest.raises(AppError) as exc:
        plan_service.set_block_status(planned, by_slot(planned, "2026-10-12", "mon-brk1")["id"], "done")
    assert exc.value.code == "invalid_block_kind"
    with pytest.raises(AppError) as exc:
        plan_service.set_block_status(planned, "b_nope", "done")
    assert exc.value.code == "block_not_found" and exc.value.status == 404
    assert plan_service.set_block_status(planned, "b_20261014_wed_51046", "done")["status"] == "done"


def test_status_of_the_future_is_allowed_and_past_blocks_remain_editable(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    freeze(MID_PLAN_NOW)
    past = by_slot(conn, "2026-10-12", "mon-A")
    assert plan_service.set_block_status(conn, past["id"], "partial")["status"] == "partial"


def test_annotations_are_audited_validated_and_not_versions(planned):
    block = by_slot(planned, "2026-10-12", "mon-A")
    result = plan_service.set_annotations(
        planned, block["id"], note="  读了三篇  ", output_link="https://github.com/u/r/pull/1"
    )
    assert (result["note"], result["output_link"]) == ("读了三篇", "https://github.com/u/r/pull/1")
    (row,) = audit_rows(planned, "block_annotation")
    assert json.loads(row["after_json"]) == {
        "note": "读了三篇",
        "output_link": "https://github.com/u/r/pull/1",
    }
    assert count(planned, "plan_versions") == 1
    only_note = plan_service.set_annotations(planned, block["id"], note="改一下")
    assert only_note["output_link"] == "https://github.com/u/r/pull/1", "an omitted field is kept"
    cleared = plan_service.set_annotations(planned, block["id"], output_link="")
    assert cleared["output_link"] is None and cleared["note"] == "改一下"
    again = plan_service.set_annotations(planned, block["id"], note="改一下")
    assert again["note"] == "改一下"
    assert len(audit_rows(planned, "block_annotation")) == 3, "an unchanged value writes no audit row"


@pytest.mark.parametrize(
    "link",
    [
        "javascript:alert(1)",
        "data:text/html,<script>1</script>",
        "ftp://example.com/x",
        "example.com",
        "https://",
        "https://a b.com",
        "file:///etc/passwd",
    ],
)
def test_output_links_must_be_http_or_https(planned, link):
    with pytest.raises(AppError) as exc:
        plan_service.set_annotations(planned, by_slot(planned, "2026-10-12", "mon-A")["id"], output_link=link)
    assert exc.value.code == "validation_error" and exc.value.details == {"field": "output_link"}
    assert not audit_rows(planned, "block_annotation")


def test_note_length_is_limited_and_plain_text_is_stored_verbatim(planned):
    block = by_slot(planned, "2026-10-12", "mon-A")
    with pytest.raises(AppError):
        plan_service.set_annotations(planned, block["id"], note="x" * 2001)
    html = "<img src=x onerror=alert(1)>"
    assert plan_service.set_annotations(planned, block["id"], note=html)["note"] == html, (
        "stored as text, never rendered"
    )
    assert plan_service.set_annotations(planned, block["id"], note="x" * 2000)["note"] == "x" * 2000
    with pytest.raises(AppError):
        plan_service.set_annotations(planned, "b_nope", note="x")


def test_annotations_do_not_appear_in_the_plan_version_log_or_change_the_plan(planned):
    block = by_slot(planned, "2026-10-12", "mon-A")
    before = planread.current_plan_version(planned)
    plan_service.set_annotations(planned, block["id"], note="private")
    assert planread.current_plan_version(planned) == before
    assert [r["entity"] for r in audit.recent(planned, entity="block_annotation")] == ["block_annotation"]


def test_a_block_can_have_a_note_edited_even_if_the_plan_edit_is_refused(planned):
    """Annotations are not plan operations, so they are also not subject to plan restrictions such as protection."""
    class_block = "b_20261014_wed_51046"
    assert plan_service.set_annotations(planned, class_block, note="提前到学校")["note"] == "提前到学校"
    assert codes(apply_ops(planned, [update_op(class_block, title="x")])) == ["protected_block"]
    assert blocks_on(planned, "2026-10-14")[0]["note"] == "提前到学校"
