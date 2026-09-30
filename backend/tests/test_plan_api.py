"""/api/v1/plan over the real app: scopes, error contract, GET-never-writes, apply/preview/undo semantics."""

from __future__ import annotations

import pytest
from plan_helpers import (
    DEFAULT_NOW,
    add_op,
    by_slot,
    cancel_op,
    count,
    db_fingerprint,
    insert_record_row,
    record_snapshot,
    update_op,
)

from app.services import plan as plan_service

BASE = "/api/v1/plan"
CLASS_ID = "b_20261007_wed_51046"


def err(response) -> dict:
    return response.json()["error"]


@pytest.fixture
def started(client, freeze):
    """A browser client with the default plan initialised through the real endpoint."""
    freeze(DEFAULT_NOW)
    response = client.post(f"{BASE}/init", json={"start_date": "2026-10-05"})
    assert response.status_code == 200, response.text
    return client


def post_ops(client, ops, **body):
    return client.post(f"{BASE}/operations", json={"operations": ops, **body})


# =========================================================================== init and status


def test_status_before_and_after_init(client, freeze):
    freeze(DEFAULT_NOW)
    before = client.get(f"{BASE}/status")
    assert before.status_code == 200
    assert before.json() == {
        "initialized": False,
        "plan_version": 0,
        "plan_start_date": None,
        "weeks": None,
        "horizon_end": None,
        "course_range": {"valid_from": None, "valid_until": None, "confirmed": False},
        "course_range_confirmed": False,
        "timezone": "America/Chicago",
        "today": "2026-09-29",
        "undo_available": False,
        "undo_version": None,
    }
    created = client.post(f"{BASE}/init", json={"start_date": "2026-10-05"})
    assert created.status_code == 200
    body = created.json()
    assert body["horizon_end"] == "2026-11-15" and body["blocks_created"] == 354 and body["plan_version"] == 1
    assert body["course_range_confirmed"] is False
    after = client.get(f"{BASE}/status").json()
    assert (after["initialized"], after["plan_version"], after["plan_start_date"], after["weeks"]) == (
        True,
        1,
        "2026-10-05",
        6,
    )


def test_init_twice_is_a_409_that_changes_nothing(started, conn):
    before = db_fingerprint(conn)
    again = started.post(f"{BASE}/init", json={"start_date": "2027-01-04", "weeks": 8})
    assert again.status_code == 409 and err(again)["code"] == "already_initialized"
    assert err(again)["message"] and err(again)["hint"]
    assert db_fingerprint(conn) == before


@pytest.mark.parametrize(
    "body, status, code",
    [
        ({"start_date": "2026-10-05", "weeks": 0}, 422, "validation_error"),
        ({"start_date": "2026-10-05", "weeks": 99}, 422, "validation_error"),
        ({"start_date": "next monday"}, 422, "invalid_date"),
        ({"start_date": "2026-02-30"}, 422, "invalid_date"),
        ({"start_date": "2026-10-05", "course_valid_from": "2026-10-05"}, 422, "invalid_range"),
        ({"start_date": "2026-10-05", "surprise": 1}, 422, "validation_error"),
    ],
)
def test_init_validation(client, freeze, conn, body, status, code):
    freeze(DEFAULT_NOW)
    response = client.post(f"{BASE}/init", json=body)
    assert response.status_code == status and err(response)["code"] == code
    assert count(conn, "plan_blocks") == 0 and count(conn, "plan_versions") == 0


def test_init_with_course_dates_is_confirmed(client, freeze):
    freeze(DEFAULT_NOW)
    response = client.post(
        f"{BASE}/init",
        json={
            "start_date": "2026-10-05",
            "course_valid_from": "2026-10-05",
            "course_valid_until": "2026-10-16",
        },
    )
    assert response.status_code == 200 and response.json()["course_range_confirmed"] is True
    assert client.get(f"{BASE}/days/2026-10-14").json()["blocks"], "inside the confirmed range"
    assert client.get(f"{BASE}/days/2026-10-28").json()["blocks"] == [], (
        "Wednesday holds only classes, none outside"
    )


# =========================================================================== reads


def test_get_day_shape_and_flags(started):
    day = started.get(f"{BASE}/days/2026-10-07").json()
    assert (day["date"], day["weekday"], day["weekday_label"], day["day_type"]) == (
        "2026-10-07",
        2,
        "周三",
        "class",
    )
    assert day["materialized"] is True and day["plan_version"] == 1 and day["course_range_confirmed"] is False
    assert [b["id"] for b in day["blocks"]] == [CLASS_ID, "b_20261007_wed_53001"]
    assert day["totals"] == {
        "planned_work_minutes": 0,
        "class_minutes": 330,
        "flex_minutes": 0,
        "break_minutes": 0,
    }
    first = day["blocks"][0]
    assert first["protected"] is True and first["course_code"] == "MPCS 51046" and first["location"] == "线上"
    assert first["duration_minutes"] == 180 and first["record_count"] == 0


def test_get_day_beyond_the_horizon_is_not_generated(started, conn):
    before = count(conn, "plan_blocks")
    far = started.get(f"{BASE}/days/2027-03-01").json()
    assert far["materialized"] is False and far["blocks"] == []
    assert far["totals"]["planned_work_minutes"] == 0
    early = started.get(f"{BASE}/days/2026-10-01").json()
    assert early["materialized"] is False and early["blocks"] == [], "before the plan start"
    assert count(conn, "plan_blocks") == before


def test_get_week_shape(started):
    week = started.get(f"{BASE}/weeks/2026-10-05").json()
    assert (week["week_start"], week["week_end"], len(week["days"])) == ("2026-10-05", "2026-10-11", 7)
    assert week["totals"]["work_minutes"] == 2100 and week["totals"]["class_minutes"] == 500
    assert week["totals"]["flex_minutes"] == 600 and week["totals"]["break_minutes"] == 900
    assert week["totals"]["target_total_minutes"] == 2100
    assert week["totals"]["by_group"]["coding"] == {"scheduled_minutes": 450, "target_minutes": 450}
    assert week["template_set_id"] == "ts_default"


def test_get_week_requires_a_monday(started):
    response = started.get(f"{BASE}/weeks/2026-10-07")
    assert response.status_code == 422 and err(response)["code"] == "invalid_week_start"
    assert "2026-10-05" in err(response)["hint"]
    assert started.get(f"{BASE}/weeks/whenever").status_code == 422


def test_get_template(started):
    template = started.get(f"{BASE}/template").json()
    assert template["active_set_id"] == "ts_default"
    (tset,) = template["sets"]
    assert tset["active"] is True and len(tset["blocks"]) == 59
    assert tset["totals"]["work_minutes"] == 2100 and tset["totals"]["matches_budget"] is True
    assert tset["budget"]["coding"] == 450
    mon_a = next(b for b in tset["blocks"] if b["slot_key"] == "mon-A")
    assert mon_a["weekday_label"] == "周一" and mon_a["start_time"] == "09:00"
    resolved = started.get(f"{BASE}/template", params={"date": "2026-10-19"}).json()
    assert resolved["resolved_for"] == "2026-10-19"


def test_template_before_init_is_empty_not_an_error(client, freeze):
    freeze(DEFAULT_NOW)
    body = client.get(f"{BASE}/template").json()
    assert body["sets"] == [] and body["active_set_id"] is None


def test_get_endpoints_never_write(started, conn):
    before = db_fingerprint(conn)
    for path in (
        "/status",
        "/template",
        "/days/2026-10-07",
        "/days/2027-06-01",
        "/days/2026-11-16",
        "/weeks/2026-10-05",
        "/weeks/2028-01-03",
        "/versions",
        "/versions/1",
    ):
        assert started.get(f"{BASE}{path}").status_code == 200, path
    assert db_fingerprint(conn) == before
    assert count(conn, "plan_blocks") == 354


def test_get_endpoints_never_write_even_before_init(client, freeze, conn):
    freeze(DEFAULT_NOW)
    before = db_fingerprint(conn)
    for path in ("/status", "/template", "/days/2026-10-07", "/weeks/2026-10-05", "/versions"):
        assert client.get(f"{BASE}{path}").status_code == 200, path
    assert db_fingerprint(conn) == before


def test_extend_materialises_explicitly_and_idempotently(started, conn):
    assert started.get(f"{BASE}/days/2026-12-01").json()["materialized"] is False
    first = started.post(f"{BASE}/extend", json={"through_date": "2026-12-06"})
    assert first.status_code == 200
    assert first.json() == {"horizon_end": "2026-12-06", "blocks_created": 3 * 59}, (
        "three new weeks of 59 blocks"
    )
    assert started.get(f"{BASE}/days/2026-12-01").json()["materialized"] is True
    total = count(conn, "plan_blocks")
    second = started.post(f"{BASE}/extend", json={"through_date": "2026-12-06"})
    assert second.json()["blocks_created"] == 0 and count(conn, "plan_blocks") == total
    too_far = started.post(f"{BASE}/extend", json={"through_date": "2029-01-01"})
    assert too_far.status_code == 422 and err(too_far)["code"] == "out_of_range"


def test_extend_before_init_is_a_409(client, freeze):
    freeze(DEFAULT_NOW)
    response = client.post(f"{BASE}/extend", json={"through_date": "2026-12-06"})
    assert response.status_code == 409 and err(response)["code"] == "plan_not_initialized"


# =========================================================================== operations


def test_apply_add_block_over_http(started):
    response = post_ops(started, [add_op("2026-10-12", "20:00", "20:30", "面试准备")], reason="收到面试")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["new_version"] == 2 and body["dry_run"] is False
    block_id = body["operations"][0]["changes"][0]["entity_id"]
    day = started.get(f"{BASE}/days/2026-10-12").json()
    assert any(b["id"] == block_id and b["title"] == "面试准备" for b in day["blocks"])
    version = started.get(f"{BASE}/versions/2").json()
    assert (version["source"], version["actor"]) == ("manual", "user")


def test_operations_default_reason_comes_from_the_request(started):
    body = post_ops(
        started, [{"op": "cancel_block", "block_id": "b_20261012_mon_D"}], reason="本周不做网站"
    ).json()
    assert body["ok"]
    assert started.get(f"{BASE}/versions/2").json()["reason"] == "本周不做网站"


def test_dry_run_returns_200_even_when_not_ok_and_writes_nothing(started, conn):
    before = db_fingerprint(conn)
    conflict = post_ops(started, [add_op("2026-10-12", "09:30", "10:00", "冲突")], dry_run=True)
    assert conflict.status_code == 200
    body = conflict.json()
    assert body["ok"] is False and body["dry_run"] is True and body["errors"][0]["code"] == "time_conflict"
    fine = post_ops(started, [add_op("2026-10-12", "20:00", "20:30", "没问题")], dry_run=True).json()
    assert fine["ok"] is True and fine["new_version"] is None and fine["daily_load"][0]["delta_minutes"] == 30
    assert db_fingerprint(conn) == before


def test_real_apply_conflict_is_422_with_the_full_result_and_nothing_saved(started, conn):
    before = db_fingerprint(conn)
    response = post_ops(started, [add_op("2026-10-12", "09:30", "10:00", "冲突")])
    assert response.status_code == 422
    error = err(response)
    assert error["code"] == "time_conflict" and error["message"] and error["hint"]
    result = error["details"]["result"]
    assert result["ok"] is False and result["errors"][0]["details"]["date"] == "2026-10-12"
    assert db_fingerprint(conn) == before


def test_stale_version_is_a_409(started, conn):
    assert post_ops(started, [add_op("2026-10-12", "20:00", "20:30", "先")]).status_code == 200
    before = db_fingerprint(conn)
    stale = post_ops(started, [add_op("2026-10-13", "20:00", "20:30", "后")], base_version=1)
    assert stale.status_code == 409 and err(stale)["code"] == "stale_plan_version"
    assert "重新导出" in err(stale)["hint"]
    assert err(stale)["details"]["result"]["base_version"] == 2
    assert db_fingerprint(conn) == before
    assert (
        post_ops(started, [add_op("2026-10-13", "20:00", "20:30", "后")], base_version=2).status_code == 200
    )


def test_warnings_need_acknowledgement_over_http(started):
    op = add_op("2026-10-12", "21:00", "22:00", "深夜")
    refused = post_ops(started, [op])
    assert refused.status_code == 422 and err(refused)["code"] == "warnings_require_ack"
    assert err(refused)["details"]["result"]["warnings"][0]["code"] == "outside_window"
    assert post_ops(started, [op], acknowledge_warnings=["class_day_load"]).status_code == 422
    assert post_ops(started, [op], acknowledge_warnings=["outside_window"]).status_code == 200
    preview = post_ops(started, [add_op("2026-10-08", "09:00", "11:00", "周四加班")], dry_run=True).json()
    assert preview["needs_ack"] == ["class_day_load"] and preview["ok"] is False


@pytest.mark.parametrize(
    "op",
    [
        {**add_op("2026-10-12", "20:00", "20:30"), "override": True},
        {**cancel_op(CLASS_ID), "allow_protected": True},
        {**cancel_op(CLASS_ID), "confirm_protected": True},
        update_op("b_20261012_mon_A", title="x", override=True),
    ],
)
def test_privilege_flags_inside_operations_are_rejected(started, conn, op):
    before = db_fingerprint(conn)
    response = post_ops(started, [op], confirm_protected=True)
    assert response.status_code == 422 and err(response)["code"] == "validation_error"
    paths = [e["path"] for e in err(response)["details"]["result"]["errors"]]
    assert any(p.startswith("operations[0].") for p in paths)
    assert db_fingerprint(conn) == before


def test_unknown_body_fields_are_rejected(started):
    response = started.post(f"{BASE}/operations", json={"operations": [], "allow_protected": True})
    assert response.status_code == 422
    response = started.post(f"{BASE}/operations", json={"operations": [cancel_op("b_1")], "override": True})
    assert response.status_code == 422 and err(response)["code"] == "validation_error"


def test_empty_and_oversized_operation_lists(started):
    assert started.post(f"{BASE}/operations", json={"operations": []}).status_code == 422
    too_many = [cancel_op("b_20261012_mon_A")] * 201
    assert started.post(f"{BASE}/operations", json={"operations": too_many}).status_code == 422


def test_class_blocks_need_confirm_protected_from_the_browser(started):
    op = update_op(CLASS_ID, title="Python（改到新教室）")
    denied = post_ops(started, [op])
    assert denied.status_code == 422 and err(denied)["code"] == "protected_block"
    allowed = post_ops(started, [op], confirm_protected=True)
    assert allowed.status_code == 200
    block = next(b for b in started.get(f"{BASE}/days/2026-10-07").json()["blocks"] if b["id"] == CLASS_ID)
    assert block["title"] == "Python（改到新教室）" and block["protected"] is True


def test_past_dates_are_refused_over_http(started, freeze, conn):
    freeze("2026-10-14T15:00:00Z")
    before = db_fingerprint(conn)
    response = post_ops(started, [add_op("2026-10-13", "20:00", "20:30")])
    assert response.status_code == 422 and err(response)["code"] == "past_date"
    assert db_fingerprint(conn) == before


def test_template_change_and_undo_over_http(started):
    op = {
        "op": "update_template",
        "effective_from": "2026-10-19",
        "changes": [{"slot_key": "mon-A", "set": {"title": "新的周一 A"}}],
        "reason": "试试",
    }
    body = post_ops(started, [op]).json()
    assert body["ok"] and body["new_version"] == 2
    assert by_slot_title(started, "2026-10-19") == "新的周一 A"
    assert by_slot_title(started, "2026-10-12") == "独立编码 / 算法"
    undone = started.post(f"{BASE}/undo")
    assert undone.status_code == 200 and undone.json()["new_version"] == 3
    assert by_slot_title(started, "2026-10-19") == "独立编码 / 算法"


def by_slot_title(client, date):
    blocks = client.get(f"{BASE}/days/{date}").json()["blocks"]
    return next(b["title"] for b in blocks if b["slot_key"] == "mon-A")


# =========================================================================== status, annotations, undo


def test_block_status_endpoint_never_creates_effort(started, conn):
    bid = "b_20261012_mon_A"
    response = started.post(f"{BASE}/blocks/{bid}/status", json={"status": "done", "note": "做完了"})
    assert response.status_code == 200 and response.json()["status"] == "done"
    assert count(conn, "records") == 0 and count(conn, "record_segments") == 0
    assert count(conn, "plan_versions") == 1
    bad = started.post(f"{BASE}/blocks/{bid}/status", json={"status": "cancelled"})
    assert bad.status_code == 422
    missing = started.post(f"{BASE}/blocks/b_nope/status", json={"status": "done"})
    assert missing.status_code == 404 and err(missing)["code"] == "block_not_found"
    assert started.post(f"{BASE}/blocks/{bid}/status", json={"status": "done", "x": 1}).status_code == 422


def test_cancelled_block_status_is_a_409(started):
    assert post_ops(started, [cancel_op("b_20261012_mon_D")]).status_code == 200
    response = started.post(f"{BASE}/blocks/b_20261012_mon_D/status", json={"status": "done"})
    assert response.status_code == 409 and err(response)["code"] == "block_cancelled"


def test_annotations_endpoint(started, conn):
    bid = "b_20261012_mon_A"
    ok = started.patch(
        f"{BASE}/blocks/{bid}/annotations",
        json={"note": "读了三篇", "output_link": "https://example.com/pr/1"},
    )
    assert ok.status_code == 200 and ok.json()["note"] == "读了三篇"
    partial = started.patch(f"{BASE}/blocks/{bid}/annotations", json={"note": "改"}).json()
    assert partial["note"] == "改" and partial["output_link"] == "https://example.com/pr/1"
    cleared = started.patch(f"{BASE}/blocks/{bid}/annotations", json={"note": None}).json()
    assert cleared["note"] is None and cleared["output_link"] == "https://example.com/pr/1"
    for link in ("javascript:alert(1)", "example.com", "ftp://x.y/z"):
        bad = started.patch(f"{BASE}/blocks/{bid}/annotations", json={"output_link": link})
        assert bad.status_code == 422 and err(bad)["code"] == "validation_error", link
    assert started.patch(f"{BASE}/blocks/{bid}/annotations", json={"note": "x" * 2001}).status_code == 422
    assert count(conn, "plan_versions") == 1


def test_undo_endpoint_and_nothing_to_undo(started, conn):
    nothing = started.post(f"{BASE}/undo")
    assert nothing.status_code == 409 and err(nothing)["code"] == "nothing_to_undo"
    assert post_ops(started, [add_op("2026-10-12", "20:00", "20:30", "会被撤销")]).status_code == 200
    assert started.get(f"{BASE}/status").json()["undo_available"] is True
    undone = started.post(f"{BASE}/undo")
    assert undone.status_code == 200 and undone.json()["ok"] is True
    assert started.get(f"{BASE}/status").json()["undo_available"] is False


def test_undo_conflict_is_a_409_and_changes_nothing(started, conn):
    bid = "b_20261012_mon_B"
    assert post_ops(started, [update_op(bid, title="第一次")]).status_code == 200
    conn.execute("UPDATE plan_blocks SET title='别处改的' WHERE id=?", (bid,))
    before = db_fingerprint(conn)
    response = started.post(f"{BASE}/undo")
    assert response.status_code == 409 and err(response)["code"] == "undo_conflict"
    assert err(response)["details"]["result"]["ok"] is False
    assert db_fingerprint(conn) == before


def test_records_are_untouched_by_plan_edits_over_http(started, conn):
    bid = "b_20261012_mon_B"
    insert_record_row(conn, block=bid)
    snapshot = record_snapshot(conn)
    assert post_ops(started, [update_op(bid, title="改")]).status_code == 200
    assert post_ops(started, [cancel_op(bid)]).status_code == 200
    assert started.post(f"{BASE}/undo").status_code == 200
    assert record_snapshot(conn) == snapshot


# =========================================================================== versions


def test_versions_list_and_detail(started):
    post_ops(started, [add_op("2026-10-12", "20:00", "20:30", "一")], reason="原因")
    listing = started.get(f"{BASE}/versions").json()
    assert listing["current_version"] == 2
    assert [v["version"] for v in listing["items"]] == [2, 1]
    assert listing["items"][0]["reason"] == "原因" and listing["items"][0]["changes"] is None
    with_changes = started.get(f"{BASE}/versions", params={"include_changes": "true", "limit": 1}).json()
    assert len(with_changes["items"]) == 1 and with_changes["items"][0]["changes"]
    detail = started.get(f"{BASE}/versions/2").json()
    assert detail["changes"][0]["entity"] == "block"
    missing = started.get(f"{BASE}/versions/42")
    assert missing.status_code == 404 and err(missing)["code"] == "version_not_found"
    assert started.get(f"{BASE}/versions", params={"limit": 0}).status_code == 422


# =========================================================================== course range and stable phase


def test_course_range_endpoint(started, conn):
    response = started.put(
        f"{BASE}/course-range",
        json={"valid_from": "2026-10-05", "valid_until": "2026-10-30", "confirmed": True},
    )
    assert response.status_code == 200 and response.json()["new_version"] == 2
    status = started.get(f"{BASE}/status").json()
    assert status["course_range_confirmed"] is True and status["course_range"]["valid_until"] == "2026-10-30"
    week = started.get(f"{BASE}/weeks/2026-11-02").json()
    assert week["course_range_confirmed"] is True and week["totals"]["class_minutes"] == 0
    bad = started.put(
        f"{BASE}/course-range",
        json={"valid_from": "2026-10-30", "valid_until": "2026-10-05", "confirmed": True},
    )
    assert bad.status_code == 422 and err(bad)["code"] == "invalid_range"
    same = started.put(
        f"{BASE}/course-range",
        json={"valid_from": "2026-10-05", "valid_until": "2026-10-30", "confirmed": True},
    )
    assert same.status_code == 422 and err(same)["code"] == "no_changes"
    assert started.put(f"{BASE}/course-range", json={"valid_from": "2026-10-05"}).status_code == 422


def test_stable_phase_preview_then_apply(started, conn):
    before = db_fingerprint(conn)
    preview = started.post(f"{BASE}/stable-phase/preview", json={"effective_from": "2026-10-19"})
    assert preview.status_code == 200
    body = preview.json()
    assert body["ok"] is True and body["dry_run"] is True and body["new_version"] is None
    assert [d["date"] for d in body["daily_load"]] == ["2026-10-19", "2026-10-26", "2026-11-02", "2026-11-09"]
    assert db_fingerprint(conn) == before
    applied = started.post(f"{BASE}/stable-phase/apply", json={"effective_from": "2026-10-19"})
    assert applied.status_code == 200 and applied.json()["new_version"] == 2
    version = started.get(f"{BASE}/versions/2").json()
    assert version["source"] == "stable_phase"
    day = started.get(f"{BASE}/days/2026-10-19").json()
    mon_d = next(b for b in day["blocks"] if b["slot_key"] == "mon-D")
    assert (mon_d["title"], mon_d["category"]) == ("求职批处理", "job_search")
    past = next(
        b for b in started.get(f"{BASE}/days/2026-10-12").json()["blocks"] if b["slot_key"] == "mon-D"
    )
    assert past["title"] == "个人网站 / 简历建设"


def test_stable_phase_rejects_today_and_the_past(started, conn):
    before = db_fingerprint(conn)
    preview = started.post(f"{BASE}/stable-phase/preview", json={"effective_from": "2026-09-29"})
    assert preview.status_code == 200 and preview.json()["errors"][0]["code"] == "template_effective_date"
    applied = started.post(f"{BASE}/stable-phase/apply", json={"effective_from": "2026-09-29"})
    assert applied.status_code == 422 and err(applied)["code"] == "template_effective_date"
    assert db_fingerprint(conn) == before
    assert started.post(f"{BASE}/stable-phase/apply", json={"effective_from": "someday"}).status_code == 422


# =========================================================================== authorisation


READ_PATHS = ["/status", "/template", "/days/2026-10-07", "/weeks/2026-10-05", "/versions", "/versions/1"]
WRITES = [
    ("post", "/init", {"start_date": "2027-01-04"}),
    ("put", "/course-range", {"valid_from": "2026-10-05", "valid_until": "2026-10-30", "confirmed": True}),
    ("post", "/extend", {"through_date": "2026-12-06"}),
    ("post", "/operations", {"operations": [{"op": "cancel_block", "block_id": "b_20261012_mon_A"}]}),
    ("post", "/blocks/b_20261012_mon_A/status", {"status": "done"}),
    ("patch", "/blocks/b_20261012_mon_A/annotations", {"note": "x"}),
    ("post", "/undo", None),
    ("post", "/stable-phase/preview", {"effective_from": "2026-10-19"}),
    ("post", "/stable-phase/apply", {"effective_from": "2026-10-19"}),
]


@pytest.mark.parametrize("path", READ_PATHS)
def test_token_can_read_plan_data(started, token_client, path):
    assert token_client.get(f"{BASE}{path}").status_code == 200


def test_token_never_sees_private_annotations(started, token_client):
    started.patch(
        f"{BASE}/blocks/b_20261012_mon_A/annotations",
        json={"note": "私人笔记", "output_link": "https://example.com/x"},
    )
    mine = next(
        b for b in started.get(f"{BASE}/days/2026-10-12").json()["blocks"] if b["slot_key"] == "mon-A"
    )
    assert mine["note"] == "私人笔记"
    for path in ("/days/2026-10-12", "/weeks/2026-10-12"):
        text = token_client.get(f"{BASE}{path}").text
        assert "私人笔记" not in text and "example.com/x" not in text, path
    assert "私人笔记" not in token_client.get(f"{BASE}/versions", params={"include_changes": "true"}).text


@pytest.mark.parametrize("method, path, body", WRITES)
def test_token_cannot_write_anything(started, token_client, conn, method, path, body):
    before = db_fingerprint(conn)
    response = getattr(token_client, method)(f"{BASE}{path}", **({"json": body} if body is not None else {}))
    assert response.status_code == 403 and err(response)["code"] == "token_scope"
    assert db_fingerprint(conn) == before


@pytest.mark.parametrize("method, path, body", WRITES)
def test_requests_without_any_proof_cannot_write(started, anon_client, conn, method, path, body):
    before = db_fingerprint(conn)
    response = getattr(anon_client, method)(f"{BASE}{path}", **({"json": body} if body is not None else {}))
    assert response.status_code in (401, 403)
    assert db_fingerprint(conn) == before


def test_cross_site_browser_write_is_rejected(started, conn):
    before = db_fingerprint(conn)
    response = started.post(
        f"{BASE}/operations",
        json={"operations": [cancel_op("b_20261012_mon_A")]},
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert response.status_code == 403
    assert db_fingerprint(conn) == before


def test_service_and_http_agree_on_a_conflict(started, conn):
    """One code path: the same operation gives the same verdict through the service and through HTTP."""
    op = add_op("2026-10-12", "09:30", "10:00", "冲突")
    via_service = plan_service.apply_operations(conn, [op], actor="user", source="manual", dry_run=True)
    via_http = post_ops(started, [op], dry_run=True).json()
    assert (
        [e.code for e in via_service.errors] == [e["code"] for e in via_http["errors"]] == ["time_conflict"]
    )
    assert by_slot(conn, "2026-10-12", "mon-A")["id"] in {
        b["id"] for b in via_http["errors"][0]["details"]["blocks"]
    }
