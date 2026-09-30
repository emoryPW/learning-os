"""Proposal intake over HTTP: strict parsing, forbidden fields, idempotency, stored-but-invalid, stale, limits."""

from __future__ import annotations

import json
import uuid

import pytest
from plan_helpers import add_op, cancel_op, insert_record_row, template_op, update_op
from test_ai_support import (
    NOW,
    PLAN_START,
    PLAN_TABLES,
    RANGE_END,
    TOMORROW,
    bid,
    codes,
    fingerprint,
    make_proposal,
    proposal_count,
)

from app.constants import MAX_PROPOSAL_BYTES
from app.services import plan as plan_service
from app.services import planread, proposals

URL = "/api/v1/ai/proposals"


@pytest.fixture
def started(client, freeze, conn):
    freeze(NOW)
    response = client.post("/api/v1/plan/init", json={"start_date": PLAN_START})
    assert response.status_code == 200, response.text
    return client


def error(response) -> dict:
    return response.json()["error"]


def extra_evening(date="2026-10-13", start="20:00", end="20:30", title="AI 加练"):
    return add_op(date, start, end, title, "coding", "补练习")


def submit(client, body):
    return client.post(URL, json=body)


def raw(client, text: str | bytes, **kw):
    return client.post(URL, content=text, headers={"Content-Type": "application/json"}, **kw)


# =========================================================================== a good proposal


def test_valid_proposal_is_stored_pending_and_previewed_but_changes_nothing(started, conn):
    before = fingerprint(conn)
    body = make_proposal(
        1, [extra_evening(), update_op(bid("2026-10-13", "tue-B"), title="数据结构复习", reason="换主题")]
    )
    response = submit(started, body)
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["proposal_id"] == body["proposal_id"]
    assert data["status"] == "pending" and data["idempotent"] is False and data["validity"] == "valid"
    assert data["preview_url"] == f"/ai?proposal={body['proposal_id']}"
    preview = data["preview"]
    assert preview["validity"] == "valid" and preview["errors"] == [] and preview["needs_ack"] == []
    assert preview["current_plan_version"] == preview["base_plan_version"] == 1
    assert preview["allowed_range"] == {"declared": True, "start_date": TOMORROW, "end_date": RANGE_END}
    assert [op["op"] for op in preview["operations"]] == ["add_block", "update_block"]
    assert [op["reason"] for op in preview["operations"]] == ["补练习", "换主题"]
    update = preview["operations"][1]["changes"][0]
    assert update["entity_id"] == "b_20261013_tue_B"
    assert (
        update["before"]["title"] == "Intermediate Python 作业" and update["after"]["title"] == "数据结构复习"
    )
    assert preview["daily_load"] == [
        {
            "date": "2026-10-13",
            "day_type": "focus",
            "before_minutes": 420,
            "after_minutes": 450,
            "delta_minutes": 30,
        }
    ]
    week = preview["weekly_load"][0]
    assert week["week_start"] == "2026-10-12" and week["delta_minutes"] == 30
    assert week["after"]["total_minutes"] == week["before"]["total_minutes"] + 30
    assert preview["totals"] == {
        "operations": 2,
        "blocks_added": 1,
        "blocks_updated": 1,
        "blocks_cancelled": 0,
        "template_sets_created": 0,
        "net_work_minutes_delta": 30,
    }
    assert fingerprint(conn) == before, "submitting must not change the plan"
    assert planread.current_plan_version(conn) == 1
    row = conn.execute("SELECT * FROM proposals").fetchone()
    assert (row["id"], row["status"], row["source"], row["base_plan_version"]) == (
        body["proposal_id"],
        "pending",
        "ui",
        1,
    )
    assert row["applied_version"] is None and json.loads(row["payload_json"])["summary"] == body["summary"]


def test_a_token_may_submit_and_it_is_recorded_as_api(started, token_client, conn):
    response = submit(token_client, make_proposal(1, [extra_evening()]))
    assert response.status_code == 201, response.text
    assert conn.execute("SELECT source FROM proposals").fetchone()["source"] == "api"
    audit = conn.execute("SELECT actor, action, entity FROM audit_log WHERE entity = 'proposal'").fetchall()
    assert [(a["actor"], a["action"]) for a in audit] == [("api", "create")]


def test_anonymous_callers_cannot_submit(started, anon_client, conn):
    response = submit(anon_client, make_proposal(1, [extra_evening()]))
    assert response.status_code in (401, 403)
    assert proposal_count(conn) == 0


def test_a_wrong_token_is_401(started, app, cfg, conn):
    from fastapi.testclient import TestClient

    bad = TestClient(app, base_url=f"http://127.0.0.1:{cfg.port}", headers={"Authorization": "Bearer nope"})
    response = submit(bad, make_proposal(1, [extra_evening()]))
    assert response.status_code == 401 and error(response)["code"] == "invalid_token"
    assert proposal_count(conn) == 0


def test_uninitialised_plan_refuses_proposals(client, freeze, conn):
    freeze(NOW)
    response = submit(client, make_proposal(1, [extra_evening()]))
    assert response.status_code == 409 and error(response)["code"] == "plan_not_initialized"
    assert proposal_count(conn) == 0


# =========================================================================== forbidden fields


@pytest.mark.parametrize(
    "mutate, path",
    [
        (lambda b: b.update(override=True), "override"),
        (lambda b: b.update(force=True), "force"),
        (lambda b: b.update(confirm=True), "confirm"),
        (lambda b: b.update(allow_protected=True), "allow_protected"),
        (lambda b: b.update(acknowledged_warnings=["outside_window"]), "acknowledged_warnings"),
        (lambda b: b["operations"][0].update(override=True), "operations[0].override"),
        (lambda b: b["operations"][0].update(allowProtected=True), "operations[0].allowProtected"),
        (lambda b: b["operations"][1]["changes"].update(protected=False), "operations[1].changes.protected"),
        (lambda b: b["operations"][1].update(confirmed=True), "operations[1].confirmed"),
        (lambda b: b["allowed_range"].update(force=1), "allowed_range.force"),
    ],
)
def test_privilege_flags_are_rejected_wherever_they_appear(started, conn, mutate, path):
    body = make_proposal(1, [extra_evening(), update_op(bid("2026-10-13", "tue-B"), title="X")])
    mutate(body)
    response = submit(started, body)
    assert response.status_code == 422
    err = error(response)
    assert err["code"] == "forbidden_field"
    assert path in err["message"]
    assert path in [e["path"] for e in err["details"]["errors"]]
    assert proposal_count(conn) == 0


def test_override_on_a_protected_course_op_is_still_just_rejected(started, conn):
    op = update_op(bid("2026-10-14", "wed-51046"), title="翘课")
    op["override"] = True
    response = submit(started, make_proposal(1, [op]))
    assert response.status_code == 422 and error(response)["code"] == "forbidden_field"
    assert proposal_count(conn) == 0
    assert (
        planread.get_block(conn, bid("2026-10-14", "wed-51046"))["title"] == "Intermediate Python Programming"
    )


def test_unknown_but_harmless_fields_are_rejected_too(started, conn):
    body = make_proposal(1, [extra_evening()], author="gpt", notes="hi")
    response = submit(started, body)
    err = error(response)
    assert response.status_code == 422 and err["code"] == "invalid_proposal"
    assert {e["path"] for e in err["details"]["errors"]} == {"author", "notes"}
    assert proposal_count(conn) == 0


def test_every_problem_is_reported_at_once(started):
    body = make_proposal(
        0,
        [
            {
                "op": "add_block",
                "date": "2026-13-45",
                "start_time": "9:00",
                "end_time": "10:00",
                "title": "",
                "category": "yoga",
            },
            {"op": "cancel_block", "block_id": "not-an-id"},
            {"op": "teleport"},
        ],
        summary="",
        proposal_id="nope",
    )
    body["timezone"] = "Europe/Paris"
    err = error(submit(started, body))
    assert err["code"] == "invalid_proposal"
    paths = {e["path"] for e in err["details"]["errors"]}
    assert {"proposal_id", "base_plan_version", "summary", "timezone"} <= paths
    assert any(p.startswith("operations[0]") for p in paths)
    assert (
        "operations[1].block_id" in paths and "operations[1].reason" in paths and "operations[2].op" in paths
    )
    assert len(err["details"]["errors"]) >= 8
    assert "处错误" in err["message"] and "整份提案" in err["hint"]


# =========================================================================== parsing


def test_invalid_json_names_the_position(started, conn):
    response = raw(started, '{"schema_version": "1.0",\n "proposal_id": }')
    err = error(response)
    assert response.status_code == 422 and err["code"] == "invalid_json"
    assert "第 2 行" in err["message"] and err["details"]["line"] == 2
    assert proposal_count(conn) == 0


def test_duplicate_keys_nan_and_non_objects_are_rejected(started):
    good = make_proposal(1, [extra_evening()])
    text = json.dumps(good, ensure_ascii=False)
    duplicated = text[:-1] + ', "summary": "另一个摘要"}'
    assert (
        error(raw(started, duplicated))["code"] == "invalid_json"
        and "重复" in error(raw(started, duplicated))["message"]
    )
    assert (
        error(raw(started, text.replace('"base_plan_version": 1', '"base_plan_version": NaN')))["code"]
        == "invalid_json"
    )
    for body in ("[]", "42", '"string"', "null"):
        response = raw(started, body)
        assert response.status_code == 422 and error(response)["code"] == "invalid_proposal", body
    assert raw(started, b"").status_code == 422
    assert error(raw(started, b"\xff\xfe\x00"))["code"] == "invalid_json"


def test_hostile_nesting_and_numbers_are_a_clean_422_not_a_500(started, conn):
    for body in ("[" * 100_000, '{"a":' * 50_000, "1" + "0" * 5000, '{"base_plan_version": 1e999}'):
        response = raw(started, body)
        assert response.status_code == 422, (body[:20], response.status_code)
    nested = make_proposal(1, [extra_evening()])
    deep: dict = {}
    cursor = deep
    for _ in range(40):
        cursor["x"] = {}
        cursor = cursor["x"]
    nested["extra"] = deep
    response = submit(started, nested)
    assert response.status_code == 422 and error(response)["code"] in ("invalid_proposal", "invalid_json")
    assert proposal_count(conn) == 0


def test_a_utf8_bom_is_tolerated(started):
    text = json.dumps(make_proposal(1, [extra_evening()]), ensure_ascii=False)
    assert raw(started, b"\xef\xbb\xbf" + text.encode("utf-8")).status_code == 201


def test_oversized_proposals_are_413_and_not_stored(started, conn):
    ops = [
        add_op("2026-10-13", "20:00", "20:30", f"T{i}", "coding", "r", definition_of_done="x" * 2000)
        for i in range(140)
    ]
    body = make_proposal(1, ops)
    text = json.dumps(body, ensure_ascii=False)
    assert MAX_PROPOSAL_BYTES < len(text.encode()) < 512 * 1024
    response = raw(started, text)
    assert response.status_code == 413 and error(response)["code"] == "payload_too_large"
    assert error(response)["details"]["limit_bytes"] == MAX_PROPOSAL_BYTES
    assert proposal_count(conn) == 0


def test_operation_count_bounds(started):
    assert error(submit(started, make_proposal(1, [])))["code"] == "invalid_proposal"
    many = [extra_evening(title=f"T{i}") for i in range(201)]
    err = error(submit(started, make_proposal(1, many)))
    assert err["code"] == "invalid_proposal" and "200" in err["message"]


@pytest.mark.parametrize(
    "field, value, needle",
    [
        ("schema_version", "2.0", "1.0"),
        ("proposal_id", "not-a-uuid", "UUID"),
        ("base_plan_version", 0, "至少为 1"),
        ("base_plan_version", "1", "整数"),
        ("base_plan_version", True, "整数"),
        ("base_plan_version", 1.5, "整数"),
        ("timezone", "Europe/Paris", "不一致"),
        ("summary", "", "不能为空"),
        ("summary", "x" * 501, "太长"),
        ("allowed_range", {"start_date": "2026-10-20", "end_date": "2026-10-13"}, "不能早于"),
        ("allowed_range", {"start_date": "2026-10-13"}, "缺少"),
        ("allowed_range", {"start_date": "10/13/2026", "end_date": "10/20/2026"}, "YYYY-MM-DD"),
    ],
)
def test_envelope_fields_are_validated_with_a_clear_message(started, conn, field, value, needle):
    body = make_proposal(1, [extra_evening()])
    body[field] = value
    response = submit(started, body)
    assert response.status_code == 422, response.text
    err = error(response)
    assert err["code"] == "invalid_proposal"
    assert needle in json.dumps(err["details"]["errors"], ensure_ascii=False)
    assert proposal_count(conn) == 0


def test_missing_required_fields_are_named(started):
    err = error(submit(started, {"operations": [extra_evening()]}))
    assert {e["path"] for e in err["details"]["errors"]} == {
        "schema_version",
        "proposal_id",
        "base_plan_version",
        "timezone",
        "summary",
    }


def test_operations_without_a_reason_are_rejected_for_proposals(started):
    op = extra_evening()
    del op["reason"]
    err = error(submit(started, make_proposal(1, [op])))
    assert "operations[0].reason" in [e["path"] for e in err["details"]["errors"]]


# =========================================================================== idempotency


def test_same_proposal_id_and_payload_is_idempotent(started, conn):
    body = make_proposal(1, [extra_evening()])
    first = submit(started, body)
    second = submit(started, body)
    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["idempotent"] is False and second.json()["idempotent"] is True
    assert second.json()["proposal_id"] == first.json()["proposal_id"]
    assert second.json()["preview"] == first.json()["preview"]
    assert proposal_count(conn) == 1
    audit_rows = conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity='proposal'").fetchone()[0]
    assert audit_rows == 1


def test_cosmetic_differences_do_not_matter(started, conn):
    body = make_proposal(1, [extra_evening()], proposal_id=str(uuid.uuid4()))
    assert submit(started, body).status_code == 201
    reordered = json.dumps(dict(reversed(list(body.items()))), indent=4, ensure_ascii=False)
    again = raw(started, reordered)
    assert again.status_code == 200 and again.json()["idempotent"] is True
    upper = dict(body, proposal_id=body["proposal_id"].upper())
    assert submit(started, upper).json()["idempotent"] is True
    padded = json.loads(json.dumps(body))
    padded["summary"] = "  " + body["summary"] + "  "
    assert submit(started, padded).json()["idempotent"] is True
    assert proposal_count(conn) == 1


def test_same_id_with_different_content_is_a_409_conflict(started, conn):
    body = make_proposal(1, [extra_evening()])
    assert submit(started, body).status_code == 201
    changed = json.loads(json.dumps(body))
    changed["operations"][0]["end_time"] = "20:45"
    response = submit(started, changed)
    assert response.status_code == 409 and error(response)["code"] == "proposal_id_conflict"
    assert "新的 UUID" in error(response)["hint"]
    stored = json.loads(conn.execute("SELECT payload_json FROM proposals").fetchone()[0])
    assert stored["operations"][0]["end_time"] == "20:30"
    assert proposal_count(conn) == 1


@pytest.mark.parametrize("decision", ["applied", "rejected"])
def test_a_decided_id_is_never_recreated(started, conn, decision):
    body = make_proposal(1, [extra_evening()])
    assert submit(started, body).status_code == 201
    url = f"{URL}/{body['proposal_id']}"
    if decision == "applied":
        assert started.post(f"{url}/apply", json={"confirm": True}).status_code == 200
    else:
        assert started.post(f"{url}/reject").status_code == 200
    version = planread.current_plan_version(conn)
    blocks = fingerprint(conn)
    again = submit(started, body)
    assert again.status_code == 200 and again.json()["idempotent"] is True
    assert again.json()["status"] == decision and again.json()["validity"] is None
    changed = dict(body, summary="换了个说法")
    conflict = submit(started, changed)
    assert conflict.status_code == 409 and error(conflict)["code"] == "proposal_id_conflict"
    assert proposal_count(conn) == 1
    assert planread.current_plan_version(conn) == version and fingerprint(conn) == blocks


# =========================================================================== stored but not applicable


def protected_update():
    return [update_op(bid("2026-10-14", "wed-51046"), title="改名")]


@pytest.mark.parametrize(
    "ops, code",
    [
        (protected_update(), "protected_block"),
        ([cancel_op(bid("2026-10-14", "wed-53001"))], "protected_block"),
        ([update_op(bid("2026-10-14", "wed-51046"), start_time="15:00")], "protected_block"),
        ([update_op(bid("2026-10-13", "tue-brk2"), title="不休息")], "protected_block"),
        ([cancel_op(bid("2026-10-13", "tue-flex"))], "protected_block"),
        ([update_op(bid("2026-10-13", "tue-flex"), start_time="20:00")], "protected_block"),
        ([add_op("2026-10-14", "15:00", "16:00", "抢课时间", "coding")], "time_conflict"),
        ([add_op("2026-10-13", "10:00", "11:00", "冲突", "coding")], "time_conflict"),
        ([update_op(bid("2026-10-13", "tue-B"), start_time="09:30")], "time_conflict"),
        ([add_op("2026-10-11", "20:00", "20:30", "过去", "coding")], "past_date"),
        ([add_op("2026-10-12", "20:00", "20:30", "今天不在范围", "coding")], "out_of_range"),
        ([add_op("2026-10-27", "20:00", "20:30", "超出范围", "coding")], "out_of_range"),
        ([add_op("2026-12-01", "20:00", "20:30", "超出计划", "coding")], "out_of_range"),
        ([update_op("b_deadbeef0000", title="X")], "block_not_found"),
        (
            [template_op("2026-10-12", [{"slot_key": "tue-A", "set": {"title": "X"}}])],
            "template_effective_date",
        ),
        (
            [template_op("2026-10-01", [{"slot_key": "tue-A", "set": {"title": "X"}}])],
            "template_effective_date",
        ),
        ([template_op("2026-10-20", [{"slot_key": "wed-51046", "set": {"title": "X"}}])], "protected_block"),
        ([template_op("2026-10-20", [{"remove": "thu-50103"}])], "protected_block"),
        ([template_op("2026-10-20", [{"slot_key": "tue-brk1", "set": {"title": "X"}}])], "protected_block"),
        ([template_op("2026-10-20", [{"slot_key": "nope-A", "set": {"title": "X"}}])], "slot_not_found"),
        ([template_op("2026-10-30", [{"slot_key": "tue-A", "set": {"title": "X"}}])], "out_of_range"),
        ([update_op(bid("2026-10-13", "tue-A"), title="同样")], "no_changes"),
    ],
)
def test_well_formed_but_inapplicable_proposals_are_stored_as_invalid(started, conn, ops, code):
    if code == "no_changes":
        ops = [
            update_op(
                bid("2026-10-13", "tue-A"),
                title=planread.get_block(conn, bid("2026-10-13", "tue-A"))["title"],
            )
        ]
    before = fingerprint(conn)
    body = make_proposal(1, ops, allowed=(TOMORROW, RANGE_END))
    response = submit(started, body)
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["validity"] == "invalid" and data["status"] == "pending"
    assert code in codes(data["preview"]["errors"]), data["preview"]["errors"]
    assert fingerprint(conn) == before
    applied = started.post(f"{URL}/{body['proposal_id']}/apply", json={"confirm": True})
    assert applied.status_code in (409, 422)
    assert code in [e["code"] for e in error(applied)["details"]["result"]["errors"]]
    assert fingerprint(conn) == before and planread.current_plan_version(conn) == 1


def test_history_protects_blocks_from_proposals(started, conn):
    done = bid("2026-10-16", "fri-A")
    skipped = bid("2026-10-16", "fri-C")
    partial = bid("2026-10-16", "fri-D")
    recorded = bid("2026-10-16", "fri-B")
    plan_service.set_block_status(conn, done, "done")
    plan_service.set_block_status(conn, skipped, "skipped")
    plan_service.set_block_status(conn, partial, "partial")
    insert_record_row(
        conn, block=recorded, start_utc="2026-10-12T15:00:00.000000Z", end_utc="2026-10-12T16:00:00.000000Z"
    )
    ops = [
        update_op(done, title="改"),
        cancel_op(skipped),
        update_op(partial, title="改"),
        cancel_op(recorded),
    ]
    data = submit(started, make_proposal(1, ops)).json()
    assert data["validity"] == "invalid"
    history = [e for e in data["preview"]["errors"] if e["code"] == "block_has_history"]
    assert sorted(e["op_index"] for e in history) == [0, 1, 2, 3]
    assert all(
        planread.get_block(conn, b)["status"] != "cancelled" for b in (done, skipped, partial, recorded)
    )


def test_a_bad_operation_makes_the_whole_proposal_invalid(started, conn):
    before = fingerprint(conn)
    good = extra_evening()
    bad = cancel_op(bid("2026-10-14", "wed-51046"))
    data = submit(started, make_proposal(1, [good, bad])).json()
    assert data["validity"] == "invalid"
    assert [op["ok"] for op in data["preview"]["operations"]] == [True, False]
    assert fingerprint(conn) == before


def test_declared_allowed_range_is_enforced_and_optional(started, conn):
    outside = add_op("2026-10-20", "20:00", "20:30", "范围外", "coding", "r")
    declared = submit(started, make_proposal(1, [outside], allowed=(TOMORROW, "2026-10-16"))).json()
    assert declared["validity"] == "invalid"
    err = declared["preview"]["errors"][0]
    assert err["code"] == "out_of_range" and "2026-10-16" in err["message"]
    undeclared = submit(started, make_proposal(1, [outside], allowed=None)).json()
    assert undeclared["validity"] == "valid"
    assert undeclared["preview"]["allowed_range"] == {"declared": False, "start_date": None, "end_date": None}


# =========================================================================== versions


def test_a_proposal_on_an_old_version_is_stale_with_a_hint(started, conn):
    body = make_proposal(1, [extra_evening()])
    assert submit(started, body).json()["validity"] == "valid"
    changed = started.post(
        "/api/v1/plan/operations",
        json={"operations": [add_op("2026-10-15", "20:00", "20:30", "手动加练", "coding")]},
    )
    assert changed.status_code == 200 and planread.current_plan_version(conn) == 2
    detail = started.get(f"{URL}/{body['proposal_id']}").json()
    assert (
        detail["validity"] == "stale"
        and detail["current_plan_version"] == 2
        and detail["base_plan_version"] == 1
    )
    err = detail["errors"][0]
    assert err["code"] == "stale_plan_version" and "重新导出" in err["hint"] and "重新预览" in err["hint"]
    late = submit(started, make_proposal(1, [extra_evening()]))
    assert late.status_code == 201 and late.json()["validity"] == "stale"


def test_a_proposal_from_the_future_is_invalid(started):
    data = submit(started, make_proposal(9, [extra_evening()])).json()
    assert data["validity"] == "invalid"
    assert codes(data["preview"]["errors"]) == ["future_plan_version"]


def test_warnings_need_acknowledgement_but_do_not_make_it_invalid(started):
    heavy = add_op("2026-10-14", "09:00", "11:00", "周三加课", "coding", "r")
    late = add_op("2026-10-13", "21:00", "22:00", "晚上加练", "coding", "r")
    data = submit(started, make_proposal(1, [heavy, late], allowed=None)).json()
    preview = data["preview"]
    assert data["validity"] == "valid" and preview["errors"] == []
    assert sorted(preview["needs_ack"]) == ["class_day_load", "outside_window"]
    assert {w["code"] for w in preview["warnings"]} == {"class_day_load", "outside_window"}
    assert all(w["ack_required"] for w in preview["warnings"])


def test_template_proposal_preview_lists_synced_blocks_and_skips(started, conn):
    plan_service.set_block_status(conn, bid("2026-10-26", "mon-D"), "done")
    op = template_op(
        "2026-10-26", [{"slot_key": "mon-D", "set": {"title": "求职批处理", "category": "job_search"}}]
    )
    data = submit(started, make_proposal(1, [op])).json()
    preview = data["preview"]
    assert data["validity"] == "valid", preview["errors"]
    assert preview["totals"]["template_sets_created"] == 1
    changed_dates = {c["date"] for c in preview["operations"][0]["changes"] if c["entity"] == "block"}
    assert "2026-11-02" in changed_dates and "2026-10-26" not in changed_dates
    assert [s["entity_id"] for s in preview["skipped"]] == [bid("2026-10-26", "mon-D")]
    assert preview["skipped"][0]["code"] == "not_planned"


def test_too_many_pending_proposals_are_refused(started, monkeypatch):
    monkeypatch.setattr(proposals, "MAX_PENDING", 2)
    for _ in range(2):
        assert submit(started, make_proposal(1, [extra_evening()])).status_code == 201
    response = submit(started, make_proposal(1, [extra_evening()]))
    assert response.status_code == 409 and error(response)["code"] == "too_many_pending"


def test_plan_tables_are_never_written_by_intake(started, conn):
    before = fingerprint(conn, PLAN_TABLES + ("settings",))
    for ops in (
        [extra_evening()],
        protected_update(),
        [template_op("2026-10-26", [{"slot_key": "mon-D", "set": {"title": "x"}}])],
    ):
        assert submit(started, make_proposal(1, ops)).status_code == 201
    assert fingerprint(conn, PLAN_TABLES + ("settings",)) == before
    assert proposal_count(conn) == 3
