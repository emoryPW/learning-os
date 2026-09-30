"""Day log (review / focus / day-type override) and the composite /today read model."""

from __future__ import annotations

import pytest
from rhelpers import add_record, err_code, insert_block, mark_initialized, set_block_status, table_counts

from app import timeutil
from app.errors import AppError
from app.services import audit, daylog, records, timer
from app.services import settings as settings_service

MON = "2027-01-04"  # Monday, Chicago is UTC-6
WED = "2027-01-06"


def at(hhmm: str, date: str = MON) -> str:
    """UTC instant for a Chicago (CST) wall-clock time in January 2027."""
    return timeutil.local_to_utc(date, hhmm, "America/Chicago").strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def clock(freeze):
    return freeze(at("10:00"))


@pytest.fixture
def monday(conn):
    """An initialized plan with a focus-day skeleton on Monday 2027-01-04."""
    mark_initialized(conn, plan_version=3)
    ids = {
        "A": insert_block(conn, MON, "09:00", "10:30", title="独立编码", category="coding", block_id="b_a"),
        "brk1": insert_block(
            conn, MON, "10:30", "10:45", kind="break", title="休息", category=None, block_id="b_brk1"
        ),
        "B": insert_block(
            conn, MON, "10:45", "12:15", title="Python 作业", category="coursework", block_id="b_b"
        ),
        "C": insert_block(
            conn, MON, "13:00", "14:30", title="Python 测试", category="coursework", block_id="b_c"
        ),
        "D": insert_block(
            conn, MON, "14:45", "16:15", title="个人网站", category="resume_website", block_id="b_d"
        ),
        "flex": insert_block(
            conn, MON, "19:00", "21:00", kind="flex", title="机动容量", category=None, block_id="b_flex"
        ),
    }
    return ids


def code_of(exc_info) -> str:
    return exc_info.value.code


# --------------------------------------------------------------------------- day log


def test_empty_log_is_not_invented(conn):
    log = daylog.get_log(conn, MON)
    assert log == {
        "date": MON,
        "done_text": "",
        "blocked_text": "",
        "tomorrow_text": "",
        "focus_block_ids": [],
        "day_type_override": None,
        "exists": False,
        "updated_at": None,
    }
    assert conn.execute("SELECT COUNT(*) FROM day_logs").fetchone()[0] == 0
    daylog.put_log(conn, MON, {})
    assert (
        conn.execute("SELECT COUNT(*) FROM day_logs").fetchone()[0] == 0
    )  # nothing to save, nothing created


def test_three_sentence_review_round_trip_and_audit(conn, clock):
    saved = daylog.put_log(
        conn,
        MON,
        {"done_text": "  刷了两道题  ", "blocked_text": "<b>DP</b> 卡住", "tomorrow_text": "复习 DP"},
    )
    assert (
        saved["done_text"] == "刷了两道题" and saved["blocked_text"] == "<b>DP</b> 卡住"
    )  # plain text, unchanged
    assert saved["exists"] is True and saved["updated_at"]
    assert daylog.get_log(conn, MON) == saved
    rows = audit.recent(conn, entity="day_log", entity_id=MON)
    assert [r["action"] for r in rows] == ["create"] and rows[0]["after"]["done_text"] == "刷了两道题"

    changed = daylog.put_log(conn, MON, {"blocked_text": "没有了"})
    assert (
        changed["done_text"] == "刷了两道题" and changed["blocked_text"] == "没有了"
    )  # PUT is a partial update
    rows = audit.recent(conn, entity="day_log", entity_id=MON)
    assert [r["action"] for r in rows] == ["update", "create"]
    assert (
        rows[0]["before"]["blocked_text"] == "<b>DP</b> 卡住" and rows[0]["after"]["blocked_text"] == "没有了"
    )


def test_unchanged_put_writes_and_audits_nothing(conn):
    daylog.put_log(conn, MON, {"done_text": "x"})
    before = (table_counts(conn), conn.execute("SELECT updated_at FROM day_logs").fetchone()[0])
    again = daylog.put_log(conn, MON, {"done_text": "x", "focus_block_ids": [], "day_type_override": None})
    assert again["done_text"] == "x"
    assert (table_counts(conn), conn.execute("SELECT updated_at FROM day_logs").fetchone()[0]) == before


def test_texts_can_be_cleared_and_are_limited(conn):
    daylog.put_log(conn, MON, {"done_text": "x", "tomorrow_text": "y"})
    cleared = daylog.put_log(conn, MON, {"done_text": None, "tomorrow_text": "   "})
    assert cleared["done_text"] == "" and cleared["tomorrow_text"] == ""
    for body in ({"done_text": "字" * 2001}, {"bogus": 1}, {"day_type_override": "holiday"}):
        with pytest.raises(AppError) as exc:
            daylog.put_log(conn, MON, body)
        assert code_of(exc) == "validation_error", body
    assert daylog.put_log(conn, MON, {"done_text": "字" * 2000})["done_text"] == "字" * 2000
    with pytest.raises(AppError) as exc:
        daylog.get_log(conn, "2027-02-30")
    assert code_of(exc) == "invalid_date"
    with pytest.raises(AppError) as exc:
        daylog.put_log(conn, "soon", {"done_text": "x"})
    assert code_of(exc) == "invalid_date"


def test_focus_blocks_must_be_live_blocks_of_that_date(conn, monday):
    other_day = insert_block(conn, "2027-01-05", "09:00", "10:30", block_id="b_tue")
    cancelled = insert_block(conn, MON, "16:30", "17:00", status="cancelled", block_id="b_cancelled")
    for bad in ([other_day], [cancelled], ["b_missing"], [monday["A"], "b_missing"]):
        with pytest.raises(AppError) as exc:
            daylog.put_log(conn, MON, {"focus_block_ids": bad})
        assert code_of(exc) == "invalid_focus_block" and exc.value.status == 422
        assert exc.value.details["block_ids"]
    assert conn.execute("SELECT COUNT(*) FROM day_logs").fetchone()[0] == 0
    ok = daylog.put_log(conn, MON, {"focus_block_ids": [monday["B"], monday["A"], monday["B"]]})
    assert ok["focus_block_ids"] == [monday["B"], monday["A"]]  # order kept, duplicates dropped


def test_at_most_three_focus_blocks(conn, monday):
    four = [monday["A"], monday["B"], monday["C"], monday["D"]]
    with pytest.raises(AppError) as exc:
        daylog.put_log(conn, MON, {"focus_block_ids": four})
    assert code_of(exc) == "validation_error"
    assert daylog.put_log(conn, MON, {"focus_block_ids": four[:3]})["focus_block_ids"] == four[:3]
    assert daylog.put_log(conn, MON, {"focus_block_ids": None})["focus_block_ids"] == []


def test_cancelled_focus_blocks_are_hidden_but_not_rewritten(conn, monday):
    daylog.put_log(conn, MON, {"focus_block_ids": [monday["A"], monday["B"]]})
    set_block_status(conn, monday["A"], "cancelled")
    assert daylog.get_log(conn, MON)["focus_block_ids"] == [monday["B"]]
    assert (
        conn.execute("SELECT focus_json FROM day_logs WHERE date = ?", (MON,)).fetchone()[0]
        == '["b_a", "b_b"]'
    )


def test_day_type_override_is_saved_and_changes_nothing_else(conn, monday):
    before = table_counts(conn)
    daylog.put_log(conn, MON, {"day_type_override": "recovery"})
    assert daylog.get_log(conn, MON)["day_type_override"] == "recovery"
    after = table_counts(conn)
    assert {t: n for t, n in after.items() if n != before[t]} == {
        "day_logs": 1,
        "audit_log": before["audit_log"] + 1,
    }
    assert (
        conn.execute("SELECT COUNT(*) FROM plan_versions WHERE version > 3").fetchone()[0] == 0
    )  # not a plan change
    assert daylog.put_log(conn, MON, {"day_type_override": None})["day_type_override"] is None


# --------------------------------------------------------------------------- today: not initialized


def test_today_before_the_plan_exists_is_empty_not_an_error(conn, clock):
    view = daylog.today_view(conn)
    assert view["initialized"] is False and view["plan_version"] == 0
    assert view["date"] == MON and view["weekday"] == 0 and view["weekday_label"] == "周一"
    assert view["day_type"] == "focus" and view["day_type_label"] == "主攻日"
    assert view["blocks"] == [] and view["focus_block_ids"] == [] and view["unfinished_block_ids"] == []
    assert view["current_block_id"] is None and view["next_block_id"] is None
    assert view["totals"] == {
        "planned_work_minutes": 0,
        "planned_class_minutes": 0,
        "flex_minutes": 0,
        "actual_raw_seconds": 0,
        "actual_effort_seconds": 0,
    }
    assert view["active_timer"] is None and view["pending_timers"] == []
    assert view["log"]["exists"] is False and view["course_range_confirmed"] is False
    assert view["timezone"] == "America/Chicago" and view["local_time"] == "10:00"


def test_api_today_before_the_plan_exists(client, clock):
    response = client.get("/api/v1/today")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["initialized"] is False and body["blocks"] == []


# --------------------------------------------------------------------------- today: current and next


def test_current_and_next_block_follow_the_local_clock(conn, monday, clock):
    view = daylog.today_view(conn)
    assert view["initialized"] is True and view["plan_version"] == 3
    assert [b["id"] for b in view["blocks"]] == ["b_a", "b_brk1", "b_b", "b_c", "b_d", "b_flex"]
    assert (view["current_block_id"], view["next_block_id"]) == (monday["A"], monday["B"])
    expectations = [
        ("08:30", None, monday["A"]),
        ("09:00", monday["A"], monday["B"]),  # start is inclusive
        ("10:30", None, monday["B"]),  # end is exclusive, the break is neither current nor next
        ("10:35", None, monday["B"]),
        ("10:45", monday["B"], monday["C"]),
        ("12:30", None, monday["C"]),
        ("16:15", None, None),  # flex capacity is never "next"
        ("20:00", None, None),
    ]
    for hhmm, current, following in expectations:
        clock.set(at(hhmm))
        view = daylog.today_view(conn)
        assert (view["current_block_id"], view["next_block_id"]) == (current, following), hhmm


def test_next_block_skips_blocks_already_marked_done_or_skipped(conn, monday, clock):
    set_block_status(conn, monday["B"], "done")
    assert daylog.today_view(conn)["next_block_id"] == monday["C"]


def test_class_blocks_are_current_and_next_too_on_a_class_day(conn, freeze):
    mark_initialized(conn)
    py = insert_block(
        conn,
        WED,
        "14:00",
        "17:00",
        kind="class",
        title="Python",
        category="coursework",
        protected=1,
        block_id="b_py",
    )
    db = insert_block(
        conn,
        WED,
        "17:00",
        "19:30",
        kind="class",
        title="Databases",
        category="coursework",
        protected=1,
        block_id="b_db",
    )
    clock = freeze(at("13:00", WED))
    view = daylog.today_view(conn)
    assert view["date"] == WED and view["weekday_label"] == "周三" and view["day_type"] == "class"
    assert (view["current_block_id"], view["next_block_id"]) == (None, py)
    assert view["totals"]["planned_class_minutes"] == 330 and view["totals"]["planned_work_minutes"] == 0
    clock.set(at("17:00", WED))  # adjacent blocks: the second one starts exactly when the first ends
    assert daylog.today_view(conn)["current_block_id"] == db


def test_local_date_changes_at_local_midnight_not_utc_midnight(conn, monday, freeze):
    freeze("2027-01-05T05:59:00Z")  # 23:59 on the 4th in Chicago
    assert daylog.today_view(conn)["date"] == MON
    freeze("2027-01-05T06:00:00Z")
    view = daylog.today_view(conn)
    assert view["date"] == "2027-01-05" and view["weekday_label"] == "周二" and view["blocks"] == []


# --------------------------------------------------------------------------- today: unfinished, totals, actuals


def test_unfinished_blocks_are_reported_never_moved(conn, monday, clock):
    clock.set(at("13:00"))
    view = daylog.today_view(conn)
    assert view["unfinished_block_ids"] == [monday["A"], monday["B"]]  # ended, still 'planned'
    set_block_status(conn, monday["A"], "done")
    set_block_status(conn, monday["B"], "partial")
    assert daylog.today_view(conn)["unfinished_block_ids"] == [monday["B"]]  # partial still needs a decision
    set_block_status(conn, monday["B"], "skipped")
    assert daylog.today_view(conn)["unfinished_block_ids"] == []
    clock.set(at("20:00"))
    assert daylog.today_view(conn)["unfinished_block_ids"] == [monday["C"], monday["D"]]
    rows = conn.execute(
        "SELECT id, date, start_time, end_time, status FROM plan_blocks WHERE date != ?", (MON,)
    ).fetchall()
    assert rows == []  # nothing was pushed to another day
    assert conn.execute("SELECT COUNT(*) FROM plan_blocks WHERE date = ?", (MON,)).fetchone()[0] == 6


def test_planned_actual_and_effort_are_three_separate_numbers(conn, monday, clock):
    clock.set(at("15:00"))
    records.create_manual(
        conn,
        {"date": MON, "start_time": "09:00", "end_time": "10:00", "level": "deep", "block_id": monday["A"]},
    )
    records.create_manual(
        conn,
        {"date": MON, "start_time": "10:45", "end_time": "12:45", "level": "normal", "block_id": monday["B"]},
    )
    add_record(
        conn, MON, "13:00", "14:00", level="low", category="interview_soft_skills"
    )  # unplanned, unlinked
    view = daylog.today_view(conn)
    assert (
        view["totals"]
        == {
            "planned_work_minutes": 360,  # four 90-minute work blocks; the break and the flex capacity are not work
            "planned_class_minutes": 0,
            "flex_minutes": 120,
            "actual_raw_seconds": 3600 + 7200 + 3600,
            "actual_effort_seconds": 3600 + 3600 + 900,
        }
    )
    blocks = {b["id"]: b for b in view["blocks"]}
    assert (
        blocks["b_a"]["actual_seconds"],
        blocks["b_a"]["effort_seconds"],
        blocks["b_a"]["record_count"],
    ) == (3600, 3600, 1)
    assert (
        blocks["b_b"]["actual_seconds"],
        blocks["b_b"]["effort_seconds"],
        blocks["b_b"]["record_count"],
    ) == (7200, 3600, 1)
    assert blocks["b_c"]["actual_seconds"] == 0 and blocks["b_c"]["record_count"] == 0
    assert (
        blocks["b_b"]["actual_seconds"] > blocks["b_b"]["duration_minutes"] * 0
        and blocks["b_b"]["duration_minutes"] == 90
    )


def test_done_creates_no_effort_and_time_completes_nothing(conn, monday, clock):
    clock.set(at("15:00"))
    set_block_status(conn, monday["A"], "done")
    view = daylog.today_view(conn)
    assert view["totals"]["actual_raw_seconds"] == 0 and view["totals"]["actual_effort_seconds"] == 0
    assert {b["id"]: b["record_count"] for b in view["blocks"]}["b_a"] == 0
    records.create_manual(
        conn,
        {"date": MON, "start_time": "13:00", "end_time": "14:30", "level": "deep", "block_id": monday["C"]},
    )
    view = daylog.today_view(conn)
    assert {b["id"]: b["status"] for b in view["blocks"]}["b_c"] == "planned"
    assert view["totals"]["actual_effort_seconds"] == 5400


def test_deleted_records_and_rest_records_do_not_count_in_block_numbers(conn, monday, clock):
    clock.set(at("15:00"))
    keep = records.create_manual(
        conn,
        {"date": MON, "start_time": "09:00", "end_time": "10:00", "level": "deep", "block_id": monday["A"]},
    )
    gone = records.create_manual(
        conn,
        {"date": MON, "start_time": "10:00", "end_time": "10:30", "level": "deep", "block_id": monday["A"]},
    )
    records.create_manual(
        conn,
        {"date": MON, "start_time": "10:45", "end_time": "11:45", "level": "rest", "block_id": monday["A"]},
    )
    records.delete(conn, gone["id"], confirm=True)
    a = next(b for b in daylog.today_view(conn)["blocks"] if b["id"] == "b_a")
    assert a["actual_seconds"] == 3600 and a["effort_seconds"] == 3600 and a["record_count"] == 2
    assert keep["id"] != gone["id"]


def test_class_time_follows_the_include_class_setting_in_the_totals_only(conn, freeze):
    mark_initialized(conn)
    py = insert_block(
        conn, WED, "14:00", "17:00", kind="class", title="Python", category="coursework", block_id="b_py"
    )
    freeze(at("18:00", WED))
    records.create_manual(
        conn, {"date": WED, "start_time": "14:00", "end_time": "16:00", "level": "normal", "block_id": py}
    )
    view = daylog.today_view(conn)
    assert view["include_class"] is True and view["totals"]["actual_raw_seconds"] == 7200
    settings_service.set(conn, "include_class_default", False)
    view = daylog.today_view(conn)
    assert view["include_class"] is False and view["totals"]["actual_raw_seconds"] == 0
    assert view["blocks"][0]["actual_seconds"] == 7200  # the block still shows what was recorded against it


def test_recovery_override_and_focus_show_up_in_today(conn, monday, clock):
    daylog.put_log(
        conn, MON, {"day_type_override": "recovery", "focus_block_ids": [monday["B"]], "done_text": "休息"}
    )
    view = daylog.today_view(conn)
    assert view["day_type"] == "recovery" and view["day_type_label"] == "恢复日"
    assert view["focus_block_ids"] == [monday["B"]] and view["log"]["done_text"] == "休息"
    assert view["log"]["day_type_override"] == "recovery"


def test_course_range_confirmation_is_reported(conn, monday, clock):
    assert daylog.today_view(conn)["course_range_confirmed"] is False
    settings_service.set(
        conn, "course_range", {"valid_from": "2027-01-04", "valid_until": "2027-03-19", "confirmed": True}
    )
    assert daylog.today_view(conn)["course_range_confirmed"] is True


def test_today_shows_the_running_timer_and_pending_drafts(conn, monday, clock):
    started = timer.start(conn, {"block_id": monday["A"]})
    clock.advance(minutes=5)
    view = daylog.today_view(conn)
    assert view["active_timer"]["id"] == started["id"] and view["active_timer"]["elapsed_seconds"] == 300
    assert view["active_timer"]["block_title"] == "独立编码" and view["pending_timers"] == []
    assert view["totals"]["actual_raw_seconds"] == 0  # a running timer is not yet effort
    clock.advance(minutes=5)
    timer.heartbeat(conn)
    timer.stop(conn)
    view = daylog.today_view(conn)
    assert view["active_timer"] is None and [t["id"] for t in view["pending_timers"]] == [started["id"]]
    assert view["totals"]["actual_raw_seconds"] == 0  # a pending draft is not effort either


def test_today_view_never_writes(conn, monday, clock):
    daylog.put_log(conn, MON, {"focus_block_ids": [monday["A"]]})
    counts, changes = table_counts(conn), conn.total_changes
    for _ in range(3):
        daylog.today_view(conn)
    assert table_counts(conn) == counts and conn.total_changes == changes


# --------------------------------------------------------------------------- HTTP API


def test_api_today_shape(client, conn, monday, clock):
    response = client.get("/api/v1/today")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) >= {
        "date", "weekday", "weekday_label", "day_type", "initialized", "plan_version", "course_range_confirmed",
        "blocks", "current_block_id", "next_block_id", "focus_block_ids", "totals", "unfinished_block_ids",
        "active_timer", "pending_timers", "log",
    }  # fmt: skip
    assert body["current_block_id"] == "b_a" and body["next_block_id"] == "b_b" and body["plan_version"] == 3
    assert body["blocks"][0]["definition_of_done"] is None and body["blocks"][0]["actual_seconds"] == 0
    assert set(body["totals"]) == {
        "planned_work_minutes", "planned_class_minutes", "flex_minutes", "actual_raw_seconds", "actual_effort_seconds",
    }  # fmt: skip


def test_api_today_get_does_not_touch_the_database(client, conn, monday, clock):
    before = (conn.execute("PRAGMA data_version").fetchone()[0], table_counts(conn))
    for _ in range(2):
        assert client.get("/api/v1/today").status_code == 200
    assert (
        conn.execute("PRAGMA data_version").fetchone()[0] == before[0]
    )  # no other connection committed anything
    assert table_counts(conn) == before[1]


def test_api_today_is_browser_only(client, token_client, anon_client, monday, clock):
    denied = token_client.get("/api/v1/today")
    assert denied.status_code == 403 and err_code(denied) == "token_scope"
    assert anon_client.get("/api/v1/today").status_code in (401, 403)
    assert client.get("/api/v1/today").status_code == 200


def test_api_day_log_get_put_and_errors(client, monday, clock):
    empty = client.get(f"/api/v1/days/{MON}/log").json()
    assert empty["exists"] is False and empty["focus_block_ids"] == []
    saved = client.put(
        f"/api/v1/days/{MON}/log",
        json={"done_text": "完成了", "focus_block_ids": ["b_a", "b_b"], "day_type_override": "focus"},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert (
        body["done_text"] == "完成了" and body["focus_block_ids"] == ["b_a", "b_b"] and body["exists"] is True
    )
    assert client.get(f"/api/v1/days/{MON}/log").json() == body
    assert client.get("/api/v1/today").json()["focus_block_ids"] == ["b_a", "b_b"]

    partial = client.put(f"/api/v1/days/{MON}/log", json={"tomorrow_text": "复习"}).json()
    assert partial["done_text"] == "完成了" and partial["tomorrow_text"] == "复习"

    bad_focus = client.put(f"/api/v1/days/{MON}/log", json={"focus_block_ids": ["b_nope"]})
    assert bad_focus.status_code == 422 and err_code(bad_focus) == "invalid_focus_block"
    assert (
        err_code(client.put(f"/api/v1/days/{MON}/log", json={"focus_block_ids": ["1", "2", "3", "4"]}))
        == "validation_error"
    )
    assert (
        err_code(client.put(f"/api/v1/days/{MON}/log", json={"day_type_override": "holiday"}))
        == "validation_error"
    )
    assert err_code(client.put(f"/api/v1/days/{MON}/log", json={"surprise": True})) == "validation_error"
    assert err_code(client.get("/api/v1/days/2027-13-40/log")) == "invalid_date"
    assert client.get(f"/api/v1/days/{MON}/log").json()["focus_block_ids"] == [
        "b_a",
        "b_b",
    ]  # rejected writes changed nothing


def test_api_day_log_is_browser_only_and_audited(client, token_client, anon_client, monday, clock):
    client.put(f"/api/v1/days/{MON}/log", json={"done_text": "x"})
    assert token_client.get(f"/api/v1/days/{MON}/log").status_code == 403
    assert token_client.put(f"/api/v1/days/{MON}/log", json={"done_text": "hacked"}).status_code == 403
    assert anon_client.put(f"/api/v1/days/{MON}/log", json={"done_text": "hacked"}).status_code in (401, 403)
    assert client.get(f"/api/v1/days/{MON}/log").json()["done_text"] == "x"
    rows = client.get("/api/v1/audit", params={"entity": "day_log", "entity_id": MON}).json()["items"]
    assert [r["action"] for r in rows] == ["create"] and rows[0]["actor"] == "user"


def test_api_audit_endpoint_filters_and_limits(client, conn, clock):
    for hour in range(6, 9):
        response = client.post(
            "/api/v1/records",
            json={
                "date": MON,
                "start_time": f"{hour:02d}:00",
                "end_time": f"{hour:02d}:30",
                "level": "deep",
                "category": "coding",
            },
        )
        assert response.status_code == 201, response.text
    client.put(f"/api/v1/days/{MON}/log", json={"done_text": "x"})
    everything = client.get("/api/v1/audit").json()["items"]
    assert {r["entity"] for r in everything} == {"record", "day_log"}
    records_only = client.get("/api/v1/audit", params={"entity": "record"}).json()["items"]
    assert len(records_only) == 3 and all(r["entity"] == "record" for r in records_only)
    assert records_only[0]["id"] > records_only[1]["id"]  # newest first
    assert len(client.get("/api/v1/audit", params={"entity": "record", "limit": 2}).json()["items"]) == 2
    only_one = client.get(
        "/api/v1/audit", params={"entity": "record", "entity_id": records_only[0]["entity_id"]}
    ).json()["items"]
    assert len(only_one) == 1
    assert client.get("/api/v1/audit", params={"limit": 0}).status_code == 422
