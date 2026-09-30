"""Proposal decisions over HTTP: confirmed atomic apply, token limits, idempotency, stale/rebase, boundaries."""

from __future__ import annotations

import json

import pytest
from plan_helpers import add_op, cancel_op, insert_record_row, template_op, update_op
from test_ai_support import (
    EFFORT_TABLES,
    NOW,
    PLAN_START,
    PLAN_TABLES,
    RANGE_END,
    TOMORROW,
    bid,
    build_scenario,
    find_block,
    fingerprint,
    make_proposal,
    proposal_count,
    snapshot,
)

from app.services import plan as plan_service
from app.services import planread

BASE = "/api/v1/ai"
URL = f"{BASE}/proposals"


@pytest.fixture
def started(client, freeze, conn):
    freeze(NOW)
    response = client.post("/api/v1/plan/init", json={"start_date": PLAN_START})
    assert response.status_code == 200, response.text
    return client


@pytest.fixture
def lived(client, freeze, conn):
    """Plan initialised through the API, plus a little real history written straight to the database."""
    freeze(NOW)
    response = client.post("/api/v1/plan/init", json={"start_date": PLAN_START})
    assert response.status_code == 200, response.text
    from test_ai_support import build_scenario  # noqa: F401,PLC0415

    plan_service.set_block_status(conn, bid("2026-10-05", "mon-A"), "done")
    insert_record_row(
        conn,
        block=bid("2026-10-05", "mon-A"),
        start_utc="2026-10-05T14:00:00.000000Z",
        end_utc="2026-10-05T15:30:00.000000Z",
    )
    return client


def err(response) -> dict:
    return response.json()["error"]


def submit(client, body):
    response = client.post(URL, json=body)
    assert response.status_code in (200, 201), response.text
    return response.json()


def apply(client, proposal_id, **body):
    return client.post(f"{URL}/{proposal_id}/apply", json={"confirm": True, **body})


def evening(date="2026-10-13", start="20:00", end="20:30", title="AI 加练"):
    return add_op(date, start, end, title, "coding", "补练习")


def version(conn) -> int:
    return planread.current_plan_version(conn)


# =========================================================================== the whole loop


def test_export_submit_review_apply_end_to_end(started, token_client, conn):
    ctx = token_client.get(f"{BASE}/context").json()
    header = ctx["proposal_header"]
    target = find_block(ctx, "2026-10-13", "tue-C")
    assert target["proposal_editable"] and target["id"] == "b_20261013_tue_C"
    body = {
        **header,
        "proposal_id": "5d1e0b7a-3c7e-4f3a-8f57-0d2a6c1b9e42",
        "summary": "把周二数据库作业改成限时模拟，并在晚上加练",
        "operations": [
            {
                "op": "update_block",
                "block_id": target["id"],
                "changes": {
                    "title": "限时编码模拟",
                    "category": "coding",
                    "definition_of_done": "完成一次限时模拟并复盘",
                },
                "reason": "本周收到面试邀请",
            },
            evening(),
            cancel_op(bid("2026-10-16", "fri-E"), "周五晚上留给休息"),
        ],
    }
    created = submit(token_client, body)
    assert created["status"] == "pending" and created["validity"] == "valid"
    assert version(conn) == 1

    detail = token_client.get(f"{URL}/{body['proposal_id']}").json()
    assert detail["proposal"]["status"] == "pending" and detail["proposal"]["operation_count"] == 3
    assert detail["proposal"]["payload"]["summary"] == body["summary"]
    added_id = next(
        c["entity_id"]
        for c in detail["operations"][1]["changes"]
        if c["op"] == "create" and c["after"]["kind"] == "work"
    )

    # the token holder can look but not decide
    assert apply(token_client, body["proposal_id"]).status_code == 403
    assert version(conn) == 1

    response = apply(started, body["proposal_id"])
    assert response.status_code == 200, response.text
    data = response.json()
    assert (data["status"], data["idempotent"], data["applied_version"], data["plan_version"]) == (
        "applied",
        False,
        2,
        2,
    )
    assert (
        data["result"]["ok"] is True and data["result"]["new_version"] == 2 and data["result"]["errors"] == []
    )

    assert version(conn) == 2
    tue_c = planread.get_block(conn, "b_20261013_tue_C")
    assert (tue_c["title"], tue_c["category"], tue_c["definition_of_done"]) == (
        "限时编码模拟",
        "coding",
        "完成一次限时模拟并复盘",
    )
    assert tue_c["customized"] is True
    assert planread.get_block(conn, added_id)["title"] == "AI 加练", (
        "the block id in the preview is the id that was created"
    )
    assert planread.get_block(conn, bid("2026-10-16", "fri-E"))["status"] == "cancelled"

    versions = conn.execute("SELECT * FROM plan_versions ORDER BY version").fetchall()
    assert len(versions) == 2
    last = versions[-1]
    assert (last["source"], last["actor"], last["proposal_id"]) == (
        "proposal",
        "proposal",
        body["proposal_id"],
    )
    assert last["reason"] == body["summary"] and last["summary"].startswith("AI 提案：")
    reasons = {r["reason"] for r in conn.execute("SELECT reason FROM plan_changes WHERE version = 2")}
    assert {"本周收到面试邀请", "补练习", "周五晚上留给休息"} <= reasons

    row = conn.execute("SELECT * FROM proposals").fetchone()
    assert (
        (row["status"], row["applied_version"]) == ("applied", 2)
        and row["applied_at"]
        and row["rejected_at"] is None
    )
    audit = [
        (a["actor"], a["action"])
        for a in conn.execute("SELECT actor, action FROM audit_log WHERE entity='proposal' ORDER BY id")
    ]
    assert audit == [("api", "create"), ("user", "apply")]

    after = token_client.get(f"{URL}/{body['proposal_id']}").json()
    assert after["proposal"]["status"] == "applied" and after["validity"] is None and after["errors"] == []
    assert after["operations"][0]["changes"][0]["entity_id"] == "b_20261013_tue_C"


# =========================================================================== confirmation and scope


def test_apply_needs_an_explicit_confirm(started, conn):
    body = make_proposal(1, [evening()])
    submit(started, body)
    before = fingerprint(conn)
    for payload in (None, {}, {"confirm": False}):
        response = (
            started.post(f"{URL}/{body['proposal_id']}/apply", json=payload)
            if payload is not None
            else started.post(f"{URL}/{body['proposal_id']}/apply")
        )
        assert response.status_code == 422, payload
        assert err(response)["code"] == "confirmation_required"
    assert started.post(f"{URL}/{body['proposal_id']}/apply", json={"confirm": "yes"}).status_code == 422
    assert (
        started.post(
            f"{URL}/{body['proposal_id']}/apply", json={"confirm": True, "override": True}
        ).status_code
        == 422
    )
    assert fingerprint(conn) == before and version(conn) == 1


@pytest.mark.parametrize("action", ["apply", "reject", "rebase"])
def test_a_token_can_never_decide_a_proposal(started, token_client, conn, action):
    body = make_proposal(1, [evening()])
    submit(token_client, body)
    before = fingerprint(conn)
    url = f"{URL}/{body['proposal_id']}/{action}"
    for response in (
        token_client.post(
            url, json={"confirm": True, "acknowledged_warnings": ["class_day_load", "outside_window"]}
        ),
        token_client.post(url),
        token_client.post(f"{URL}/{'0' * 8}-0000-4000-8000-{'0' * 12}/{action}", json={"confirm": True}),
    ):
        assert response.status_code == 403
        assert err(response)["code"] == "token_scope"
    assert fingerprint(conn) == before and version(conn) == 1
    assert conn.execute("SELECT status FROM proposals").fetchone()["status"] == "pending"


def test_anonymous_callers_cannot_decide_either(started, anon_client, conn):
    body = make_proposal(1, [evening()])
    submit(started, body)
    for action in ("apply", "reject", "rebase"):
        assert anon_client.post(
            f"{URL}/{body['proposal_id']}/{action}", json={"confirm": True}
        ).status_code in (401, 403)
    assert version(conn) == 1


def test_a_stolen_bearer_header_cannot_unlock_apply_by_adding_origin_and_csrf(started, token_client, conn):
    body = make_proposal(1, [evening()])
    submit(started, body)
    token_client.headers["Origin"] = "http://127.0.0.1:8765"
    token_client.headers["X-CSRF-Token"] = started.headers["X-CSRF-Token"]
    token_client.cookies.set("lo_csrf", started.headers["X-CSRF-Token"])
    response = apply(token_client, body["proposal_id"])
    assert response.status_code == 403 and err(response)["code"] == "token_scope"
    assert version(conn) == 1


def test_apply_unknown_proposal_is_404(started):
    assert apply(started, "3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14").status_code == 404
    assert err(started.get(f"{URL}/3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14"))["code"] == "proposal_not_found"


# =========================================================================== idempotent apply


def test_applying_twice_creates_nothing_the_second_time(started, conn):
    body = make_proposal(1, [evening(), update_op(bid("2026-10-13", "tue-B"), title="换主题", reason="换")])
    submit(started, body)
    first = apply(started, body["proposal_id"])
    settled = fingerprint(conn, PLAN_TABLES + ("settings",))
    blocks = conn.execute("SELECT COUNT(*) FROM plan_blocks").fetchone()[0]
    second = apply(started, body["proposal_id"])
    third = apply(started, body["proposal_id"], acknowledged_warnings=["outside_window"])
    assert first.status_code == second.status_code == third.status_code == 200
    assert (
        first.json()["idempotent"] is False
        and second.json()["idempotent"] is True
        and third.json()["idempotent"] is True
    )
    assert second.json()["applied_version"] == first.json()["applied_version"] == 2
    assert second.json()["result"] == first.json()["result"]
    assert version(conn) == 2
    assert conn.execute("SELECT COUNT(*) FROM plan_blocks").fetchone()[0] == blocks
    assert fingerprint(conn, PLAN_TABLES + ("settings",)) == settled
    assert (
        conn.execute("SELECT COUNT(*) FROM audit_log WHERE entity='proposal' AND action='apply'").fetchone()[
            0
        ]
        == 1
    )


def test_resubmitting_after_apply_does_not_duplicate_the_task(started, conn):
    body = make_proposal(1, [evening()])
    submit(started, body)
    apply(started, body["proposal_id"])
    for _ in range(3):
        again = started.post(URL, json=body)
        assert again.status_code == 200 and again.json()["status"] == "applied"
        assert apply(started, body["proposal_id"]).json()["idempotent"] is True
    titles = [
        b["title"] for b in planread.list_blocks(conn, "2026-10-13", "2026-10-13") if b["title"] == "AI 加练"
    ]
    assert titles == ["AI 加练"] and version(conn) == 2


# =========================================================================== all or nothing


def test_one_bad_operation_means_nothing_is_applied(started, conn):
    body = make_proposal(
        1,
        [
            evening(),
            update_op(bid("2026-10-13", "tue-B"), title="改", reason="r"),
            cancel_op(bid("2026-10-14", "wed-53001")),
        ],
    )
    created = submit(started, body)
    assert created["validity"] == "invalid"
    before = fingerprint(conn)
    response = apply(started, body["proposal_id"])
    assert response.status_code == 422 and err(response)["code"] == "protected_block"
    assert fingerprint(conn) == before and version(conn) == 1
    assert planread.get_block(conn, bid("2026-10-13", "tue-B"))["title"] == "Intermediate Python 作业"
    assert conn.execute("SELECT status, applied_version FROM proposals").fetchone()[:] == ("pending", None)


def test_state_that_changed_since_the_preview_still_cannot_half_apply(started, conn):
    first, second = bid("2026-10-13", "tue-A"), bid("2026-10-13", "tue-B")
    body = make_proposal(
        1, [update_op(first, title="新A", reason="r"), update_op(second, title="新B", reason="r")]
    )
    assert submit(started, body)["validity"] == "valid"
    plan_service.set_block_status(conn, second, "done")  # not a plan version, so the proposal is not stale
    before = fingerprint(conn)
    response = apply(started, body["proposal_id"])
    assert response.status_code == 422 and err(response)["code"] == "block_has_history"
    assert planread.get_block(conn, first)["title"] == "独立编码 / 算法", (
        "the first operation must not survive"
    )
    assert fingerprint(conn) == before and version(conn) == 1


# =========================================================================== warnings need the browser's acknowledgement


def test_warnings_are_acknowledged_by_the_browser_request_only(started, conn):
    heavy = add_op("2026-10-14", "09:00", "11:00", "周三加课", "coding", "r")
    body = make_proposal(1, [heavy], allowed=None)
    assert submit(started, body)["preview"]["needs_ack"] == ["class_day_load"]
    before = fingerprint(conn)
    refused = apply(started, body["proposal_id"])
    assert refused.status_code == 422 and err(refused)["code"] == "warnings_require_ack"
    assert err(refused)["details"]["result"]["needs_ack"] == ["class_day_load"]
    wrong = apply(started, body["proposal_id"], acknowledged_warnings=["outside_window"])
    assert wrong.status_code == 422 and err(wrong)["code"] == "warnings_require_ack"
    assert fingerprint(conn) == before and version(conn) == 1
    ok = apply(started, body["proposal_id"], acknowledged_warnings=["class_day_load"])
    assert ok.status_code == 200 and ok.json()["result"]["warnings"][0]["code"] == "class_day_load"
    assert version(conn) == 2
    note = conn.execute(
        "SELECT after_json FROM audit_log WHERE entity='proposal' AND action='apply'"
    ).fetchone()[0]
    assert json.loads(note)["acknowledged_warnings"] == ["class_day_load"]


def test_an_acknowledgement_inside_the_proposal_is_not_honoured(started, conn):
    heavy = add_op("2026-10-14", "09:00", "11:00", "周三加课", "coding", "r")
    for key in ("acknowledged_warnings", "acknowledge_warnings", "ack"):
        response = started.post(
            URL, json=make_proposal(1, [heavy], allowed=None, **{key: ["class_day_load"]})
        )
        assert response.status_code == 422 and err(response)["code"] == "forbidden_field"
    assert proposal_count(conn) == 0


# =========================================================================== stale versions and rebase


def test_stale_proposals_are_refused_and_can_be_rebased(started, conn):
    body = make_proposal(1, [evening("2026-10-15")])
    submit(started, body)
    manual = started.post(
        "/api/v1/plan/operations", json={"operations": [evening("2026-10-16", title="手动")]}
    )
    assert manual.status_code == 200 and version(conn) == 2
    before = fingerprint(conn)

    refused = apply(started, body["proposal_id"])
    assert refused.status_code == 409 and err(refused)["code"] == "stale_plan_version"
    assert "重新导出" in err(refused)["hint"] and "重新预览" in err(refused)["hint"]
    assert fingerprint(conn) == before

    listing = started.get(URL).json()
    assert listing["current_plan_version"] == 2 and listing["items"][0]["stale"] is True

    rebased = started.post(f"{URL}/{body['proposal_id']}/rebase")
    assert rebased.status_code == 201, rebased.text
    data = rebased.json()
    assert data["rebased_from"] == body["proposal_id"] and data["proposal_id"] != body["proposal_id"]
    assert data["status"] == "pending" and data["validity"] == "valid" and data["idempotent"] is False
    assert data["preview"]["base_plan_version"] == 2 and data["preview"]["current_plan_version"] == 2
    assert conn.execute(
        "SELECT base_plan_version, rebased_from, source FROM proposals WHERE id = ?", (data["proposal_id"],)
    ).fetchone()[:] == (
        2,
        body["proposal_id"],
        "ui",
    )
    old_detail = started.get(f"{URL}/{body['proposal_id']}").json()
    assert (
        old_detail["proposal"]["superseded_by"] == data["proposal_id"] and old_detail["validity"] == "stale"
    )

    again = started.post(f"{URL}/{body['proposal_id']}/rebase")
    assert (
        again.status_code == 200
        and again.json()["proposal_id"] == data["proposal_id"]
        and again.json()["idempotent"] is True
    )
    assert proposal_count(conn) == 2

    new_payload = started.get(f"{URL}/{data['proposal_id']}").json()["proposal"]["payload"]
    old_payload = old_detail["proposal"]["payload"]
    assert new_payload["operations"] == old_payload["operations"] and new_payload["base_plan_version"] == 2

    assert apply(started, data["proposal_id"]).status_code == 200
    assert version(conn) == 3
    assert [
        b["title"] for b in planread.list_blocks(conn, "2026-10-15", "2026-10-15") if b["title"] == "AI 加练"
    ] == ["AI 加练"]
    again_after = started.post(f"{URL}/{body['proposal_id']}/rebase")
    assert again_after.status_code == 409, "rebasing again would apply the same change twice"
    assert (
        err(again_after)["code"] == "proposal_already_applied"
        and data["proposal_id"] in err(again_after)["message"]
    )
    assert version(conn) == 3 and proposal_count(conn) == 2


def test_a_rebase_of_an_applied_proposal_is_refused(started):
    body = make_proposal(1, [evening()])
    submit(started, body)
    apply(started, body["proposal_id"])
    response = started.post(f"{URL}/{body['proposal_id']}/rebase")
    assert response.status_code == 409 and err(response)["code"] == "proposal_already_applied"


def test_a_rebase_can_revive_a_rejected_proposal(started, conn):
    body = make_proposal(1, [evening()])
    submit(started, body)
    assert started.post(f"{URL}/{body['proposal_id']}/reject").status_code == 200
    revived = started.post(f"{URL}/{body['proposal_id']}/rebase")
    assert revived.status_code == 201 and revived.json()["status"] == "pending"
    assert apply(started, revived.json()["proposal_id"]).status_code == 200


def test_a_rebased_proposal_that_no_longer_fits_shows_why(started, conn, freeze):
    body = make_proposal(1, [evening("2026-10-13")], allowed=None)
    submit(started, body)
    started.post("/api/v1/plan/operations", json={"operations": [evening("2026-10-16", title="手动")]})
    freeze("2026-10-14T15:00:00Z")  # 10-13 is now in the past
    data = started.post(f"{URL}/{body['proposal_id']}/rebase").json()
    assert data["validity"] == "invalid" and "past_date" in [e["code"] for e in data["preview"]["errors"]]


# =========================================================================== reject


def test_reject_is_final_and_idempotent(started, conn):
    body = make_proposal(1, [evening()])
    submit(started, body)
    first = started.post(f"{URL}/{body['proposal_id']}/reject")
    second = started.post(f"{URL}/{body['proposal_id']}/reject")
    assert first.json() == {"proposal_id": body["proposal_id"], "status": "rejected", "idempotent": False}
    assert second.json()["idempotent"] is True
    refused = apply(started, body["proposal_id"])
    assert refused.status_code == 409 and err(refused)["code"] == "proposal_rejected"
    assert version(conn) == 1
    row = conn.execute("SELECT status, rejected_at FROM proposals").fetchone()
    assert row["status"] == "rejected" and row["rejected_at"]
    detail = started.get(f"{URL}/{body['proposal_id']}").json()
    assert detail["validity"] is None and detail["proposal"]["status"] == "rejected"


def test_an_applied_proposal_cannot_be_rejected(started):
    body = make_proposal(1, [evening()])
    submit(started, body)
    apply(started, body["proposal_id"])
    response = started.post(f"{URL}/{body['proposal_id']}/reject")
    assert response.status_code == 409 and err(response)["code"] == "proposal_already_applied"


# =========================================================================== what a proposal can never touch


def seed_everything_a_proposal_must_not_touch(conn):
    plan_service.set_block_status(conn, bid("2026-10-05", "mon-B"), "partial")
    plan_service.set_annotations(
        conn, bid("2026-10-16", "fri-A"), note="我的备注", output_link="https://example.com/x"
    )
    insert_record_row(
        conn,
        block=bid("2026-10-09", "fri-A"),
        start_utc="2026-10-09T14:00:00.000000Z",
        end_utc="2026-10-09T15:00:00.000000Z",
    )
    insert_record_row(
        conn,
        start_utc="2026-10-10T14:00:00.000000Z",
        end_utc="2026-10-10T16:00:00.000000Z",
        category="job_search",
        level="low",
        weight=0.25,
    )
    conn.execute(
        "INSERT INTO day_logs(date, done_text, blocked_text, tomorrow_text, focus_json, day_type_override, created_at, updated_at) "
        "VALUES ('2026-10-13', '写了复盘', '', '', '[\"b_20261013_tue_A\"]', 'recovery', '2026-10-12T20:00:00.000000Z', '2026-10-12T20:00:00.000000Z')"
    )
    conn.execute(
        "INSERT INTO timers(id, status, block_id, category, title, started_utc, last_seen_utc, created_at, updated_at) "
        "VALUES ('t_abc123abc123', 'running', NULL, 'coding', '计时中', '2026-10-12T14:00:00.000000Z', '2026-10-12T14:05:00.000000Z', "
        "'2026-10-12T14:00:00.000000Z', '2026-10-12T14:05:00.000000Z')"
    )
    conn.execute(
        "INSERT INTO timer_segments(timer_id, start_utc, end_utc) VALUES ('t_abc123abc123', '2026-10-12T14:00:00.000000Z', NULL)"
    )


def test_applying_a_big_proposal_leaves_records_reviews_timers_and_settings_alone(started, conn):
    seed_everything_a_proposal_must_not_touch(conn)
    tables = EFFORT_TABLES + ("settings",)
    before = snapshot(conn, tables)
    course_before = [
        tuple(r) for r in conn.execute("SELECT * FROM plan_blocks WHERE kind = 'class' ORDER BY id")
    ]
    ops = [
        evening("2026-10-13"),
        update_op(bid("2026-10-13", "tue-B"), title="换", reason="r"),
        cancel_op(bid("2026-10-16", "fri-E")),
        template_op(
            "2026-10-19",
            [{"slot_key": "mon-D", "set": {"title": "求职批处理", "category": "job_search"}}],
            budget={"job_search": 390, "resume_website": 30},
        ),
    ]
    body = make_proposal(1, ops, allowed=(TOMORROW, RANGE_END))
    assert submit(started, body)["validity"] == "valid"
    assert apply(started, body["proposal_id"]).status_code == 200
    assert version(conn) == 2
    assert snapshot(conn, tables) == before, "records, segments, timers, day logs and settings are untouched"
    assert [
        tuple(r) for r in conn.execute("SELECT * FROM plan_blocks WHERE kind = 'class' ORDER BY id")
    ] == course_before
    note = planread.get_block(conn, bid("2026-10-16", "fri-A"))
    assert note["note"] == "我的备注" and note["output_link"] == "https://example.com/x"
    assert planread.get_block(conn, bid("2026-10-05", "mon-B"))["status"] == "partial"
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE status='applied'").fetchone()[0] == 1


def test_cancelling_a_planned_block_keeps_its_link_to_nothing_else_and_never_touches_records(started, conn):
    seed_everything_a_proposal_must_not_touch(conn)
    target = bid("2026-10-16", "fri-C")
    insert_record_row(
        conn, block=target, start_utc="2026-10-12T16:00:00.000000Z", end_utc="2026-10-12T16:30:00.000000Z"
    )
    records_before = snapshot(conn, ("records", "record_segments"))
    refused = submit(started, make_proposal(1, [cancel_op(target)]))
    assert refused["validity"] == "invalid" and refused["preview"]["errors"][0]["code"] == "block_has_history"
    ok_target = bid("2026-10-16", "fri-D")
    body = make_proposal(1, [cancel_op(ok_target)])
    submit(started, body)
    assert apply(started, body["proposal_id"]).status_code == 200
    assert planread.get_block(conn, ok_target)["status"] == "cancelled"
    assert snapshot(conn, ("records", "record_segments")) == records_before


def test_course_protection_survives_every_kind_of_proposal(started, conn):
    protected_before = [
        tuple(r)
        for r in conn.execute(
            "SELECT id, protected, kind, title, start_time, end_time, status FROM plan_blocks WHERE protected = 1"
        )
    ]
    attempts = [
        [update_op(bid("2026-10-14", "wed-51046"), title="X")],
        [cancel_op(bid("2026-10-15", "thu-50103"))],
        [template_op("2026-10-20", [{"slot_key": "wed-53001", "set": {"start_time": "18:00"}}])],
        [template_op("2026-10-20", [{"remove": "wed-51046"}])],
        [add_op("2026-10-14", "16:00", "17:30", "挤占课程", "coding")],
    ]
    for ops in attempts:
        body = make_proposal(1, ops, allowed=(TOMORROW, "2026-10-30"))
        data = submit(started, body)
        assert data["validity"] == "invalid"
        assert apply(started, body["proposal_id"]).status_code == 422
    assert [
        tuple(r)
        for r in conn.execute(
            "SELECT id, protected, kind, title, start_time, end_time, status FROM plan_blocks WHERE protected = 1"
        )
    ] == protected_before
    assert version(conn) == 1
    for flag in ("protected", "unprotect", "allow_protected", "confirm_protected"):
        op = update_op(bid("2026-10-14", "wed-51046"), title="X")
        op["changes"][flag] = False
        assert started.post(URL, json=make_proposal(1, [op])).status_code == 422


def test_a_proposal_never_gets_to_edit_completed_work(started, conn):
    seed_everything_a_proposal_must_not_touch(conn)
    plan_service.set_block_status(conn, bid("2026-10-16", "fri-A"), "done")
    body = make_proposal(1, [update_op(bid("2026-10-16", "fri-A"), title="改写历史", reason="r")])
    assert submit(started, body)["preview"]["errors"][0]["code"] == "block_has_history"
    assert apply(started, body["proposal_id"]).status_code == 422
    assert planread.get_block(conn, bid("2026-10-16", "fri-A"))["title"] == "独立编码 / 算法"


# =========================================================================== template proposals and undo


def test_stable_phase_as_a_proposal(started, conn):
    ops = plan_service.stable_phase_ops(conn, "2026-10-26")
    body = make_proposal(1, ops, summary="进入稳定阶段", allowed=(TOMORROW, "2026-10-26"))
    data = submit(started, body)
    assert data["validity"] == "valid", data["preview"]["errors"]
    assert apply(started, body["proposal_id"]).status_code == 200
    assert planread.get_block(conn, bid("2026-10-26", "mon-D"))["title"] == "求职批处理"
    assert planread.get_block(conn, bid("2026-11-02", "mon-D"))["category"] == "job_search"
    assert planread.get_block(conn, bid("2026-10-19", "mon-D"))["title"] == "个人网站 / 简历建设", (
        "before the effective date nothing changes"
    )
    assert planread.get_block(conn, bid("2026-10-05", "mon-D"))["title"] == "个人网站 / 简历建设"
    newest = conn.execute("SELECT * FROM template_sets WHERE effective_from = '2026-10-26'").fetchone()
    assert json.loads(newest["budget_json"])["job_search"] == 390


def test_a_proposal_can_be_undone_without_touching_records(lived, conn):
    records_before = snapshot(conn, ("records", "record_segments"))
    body = make_proposal(1, [evening()])
    submit(lived, body)
    apply(lived, body["proposal_id"])
    undo = lived.post("/api/v1/plan/undo")
    assert undo.status_code == 200, undo.text
    assert version(conn) == 3
    newest = conn.execute("SELECT source, undo_of_version FROM plan_versions WHERE version = 3").fetchone()
    assert (newest["source"], newest["undo_of_version"]) == ("undo", 2)
    assert [
        b for b in planread.list_blocks(conn, "2026-10-13", "2026-10-13") if b["title"] == "AI 加练"
    ] == []
    assert snapshot(conn, ("records", "record_segments")) == records_before
    assert conn.execute("SELECT status FROM proposals").fetchone()[0] == "applied", (
        "the proposal record stays as history"
    )


# =========================================================================== listing


def test_list_and_detail_are_readable_by_a_token(started, token_client, conn):
    a, b, c = (make_proposal(1, [evening(title=t)]) for t in ("甲", "乙", "丙"))
    for body in (a, b, c):
        submit(token_client, body)
    apply(started, a["proposal_id"])
    started.post(f"{URL}/{b['proposal_id']}/reject")
    everything = token_client.get(URL).json()
    assert {i["id"]: i["status"] for i in everything["items"]} == {
        a["proposal_id"]: "applied",
        b["proposal_id"]: "rejected",
        c["proposal_id"]: "pending",
    }
    assert everything["current_plan_version"] == 2
    pending = token_client.get(URL, params={"status": "pending"}).json()["items"]
    assert [i["id"] for i in pending] == [c["proposal_id"]] and pending[0]["stale"] is True
    assert all(i["payload"] is None for i in everything["items"])
    assert token_client.get(URL, params={"status": "bogus"}).status_code == 422
    assert len(token_client.get(URL, params={"limit": 1}).json()["items"]) == 1
    assert token_client.get(URL, params={"offset": 5}).json()["items"] == []
    assert token_client.get(f"{URL}/{c['proposal_id']}").json()["validity"] == "stale"


def test_reading_a_proposal_never_writes(started, token_client, conn):
    body = make_proposal(
        1, [evening(), template_op("2026-10-26", [{"slot_key": "mon-D", "set": {"title": "x"}}])]
    )
    submit(token_client, body)
    before = fingerprint(conn, PLAN_TABLES + ("proposals", "audit_log", "settings"))
    for _ in range(3):
        assert token_client.get(f"{URL}/{body['proposal_id']}").status_code == 200
        assert token_client.get(URL).status_code == 200
    assert fingerprint(conn, PLAN_TABLES + ("proposals", "audit_log", "settings")) == before


def test_openapi_documents_the_ai_endpoints(app):
    schema = app.openapi()
    paths = schema["paths"]
    for path in (
        "/api/v1/ai/context",
        "/api/v1/ai/context/export",
        "/api/v1/ai/schema/proposal",
        "/api/v1/ai/schema/context",
        "/api/v1/ai/prompt",
        "/api/v1/ai/proposals",
        "/api/v1/ai/proposals/{proposal_id}",
        "/api/v1/ai/proposals/{proposal_id}/apply",
        "/api/v1/ai/proposals/{proposal_id}/reject",
        "/api/v1/ai/proposals/{proposal_id}/rebase",
    ):
        assert path in paths, path
    assert "post" in paths["/api/v1/ai/proposals"] and "get" in paths["/api/v1/ai/proposals"]
    assert "ProposalCreateOut" in json.dumps(schema["components"]["schemas"])
    assert build_scenario  # imported for the fixture module contract
