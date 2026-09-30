"""Persistent timer: state machine, single-active guarantee, staleness, confirm/discard and the HTTP API.

Real SQLite in tmp dirs, a frozen clock that the tests move forward explicitly, no mocks.
2027-01-04T15:00:00Z is Monday 09:00 in Chicago (CST, UTC-6).
"""

from __future__ import annotations

import sqlite3

import pytest
from conftest import make_client
from rhelpers import add_record, err_code, fresh_connection, insert_block, run_threads

from app import db, timeutil
from app.errors import AppError
from app.main import create_app
from app.services import audit, effort, timer
from app.services import settings as settings_service

T0 = "2027-01-04T15:00:00Z"


@pytest.fixture
def clock(freeze):
    return freeze(T0)


def code_of(exc_info) -> str:
    return exc_info.value.code


def stop_at(conn, clock, minutes):
    """Let the timer run `minutes` with a heartbeat at least every 10 minutes, then stop it."""
    remaining = minutes
    while remaining > 0:
        step = min(10, remaining)
        clock.advance(minutes=step)
        remaining -= step
        timer.heartbeat(conn)
    return timer.stop(conn)


def ticking(clock, conn, minutes, step=10):
    """Advance in heartbeat-sized steps, the way an open page keeps a running timer alive."""
    for _ in range(0, minutes, step):
        clock.advance(minutes=step)
        timer.heartbeat(conn)


# --------------------------------------------------------------------------- state machine


def test_no_timer_by_default(conn, clock):
    state = timer.get_state(conn)
    assert state["active"] is None and state["pending"] == []
    assert state["server_now"] == "2027-01-04T15:00:00.000000Z" and state["stale_minutes"] == 20


def test_start_pause_resume_stop_counts_exactly_the_running_seconds(conn, clock):
    started = timer.start(conn, {"category": "coding", "title": "刷题"})
    assert started["status"] == "running" and started["elapsed_seconds"] == 0
    assert started["open_since_utc"] == "2027-01-04T15:00:00.000000Z" and started["stale"] is False

    clock.advance(minutes=10)
    assert timer.get_state(conn)["active"]["elapsed_seconds"] == 600  # computed from timestamps, not counted
    paused = timer.pause(conn)
    assert (
        paused["status"] == "paused" and paused["elapsed_seconds"] == 600 and paused["open_since_utc"] is None
    )

    clock.advance(minutes=5)  # paused time is not counted
    assert timer.get_state(conn)["active"]["elapsed_seconds"] == 600
    resumed = timer.resume(conn)
    assert resumed["status"] == "running"
    clock.advance(seconds=450)
    assert timer.get_state(conn)["active"]["elapsed_seconds"] == 1050

    clock.advance(seconds=450)
    draft = timer.stop(conn)
    assert draft["status"] == "pending" and draft["elapsed_seconds"] == 1500
    assert [(s["start_utc"][11:19], s["end_utc"][11:19], s["seconds"]) for s in draft["segments"]] == [
        ("15:00:00", "15:10:00", 600),
        ("15:15:00", "15:30:00", 900),
    ]
    assert draft["uncertain"] is None and draft["stale"] is False
    state = timer.get_state(conn)
    assert state["active"] is None and [t["id"] for t in state["pending"]] == [draft["id"]]


def test_stopping_a_paused_timer_does_not_count_the_time_after_the_pause(conn, clock):
    timer.start(conn, {"category": "coding"})
    clock.advance(minutes=10)
    timer.pause(conn)
    draft = stop_at(conn, clock, 60)
    assert draft["elapsed_seconds"] == 600 and draft["uncertain"] is None
    assert draft["stopped_utc"] == "2027-01-04T15:10:00.000000Z"  # the pause instant


def test_invalid_transitions_are_explained(conn, clock):
    for action in (timer.pause, timer.resume, timer.stop):
        with pytest.raises(AppError) as exc:
            action(conn)
        assert code_of(exc) == "no_active_timer" and exc.value.status == 409
    timer.start(conn, {"category": "coding"})
    with pytest.raises(AppError) as exc:
        timer.resume(conn)
    assert code_of(exc) == "timer_not_paused"
    timer.pause(conn)
    with pytest.raises(AppError) as exc:
        timer.pause(conn)
    assert code_of(exc) == "timer_not_running"
    assert timer.get_state(conn)["active"]["status"] == "paused"


def test_start_validates_block_and_category(conn, clock):
    with pytest.raises(AppError) as exc:
        timer.start(conn, {"block_id": "b_missing"})
    assert code_of(exc) == "block_not_found"
    with pytest.raises(AppError) as exc:
        timer.start(conn, {"category": "gaming"})
    assert code_of(exc) == "invalid_category"
    assert conn.execute("SELECT COUNT(*) FROM timers").fetchone()[0] == 0


def test_start_from_a_block_takes_its_category_and_reports_its_title(conn, clock):
    block = insert_block(conn, "2027-01-04", "09:00", "10:30", title="独立编码", category="coding")
    started = timer.start(conn, {"block_id": block})
    assert (
        started["block_id"] == block
        and started["block_title"] == "独立编码"
        and started["category"] == "coding"
    )


def test_get_state_never_writes(conn, clock):
    timer.start(conn, {"category": "coding"})
    clock.advance(minutes=45)  # stale by now
    before = (conn.total_changes, [tuple(r) for r in conn.execute("SELECT * FROM timers")])
    state = timer.get_state(conn)
    assert state["active"]["stale"] is True
    assert (conn.total_changes, [tuple(r) for r in conn.execute("SELECT * FROM timers")]) == before


def test_timer_transitions_are_audited(conn, clock):
    started = timer.start(conn, {"category": "coding"})
    clock.advance(minutes=5)
    timer.stop(conn)
    timer.confirm(conn, started["id"], {"level": "deep"})
    actions = [r["action"] for r in audit.recent(conn, entity="timer", entity_id=started["id"])]
    assert actions == ["confirm", "stop", "start"]


# --------------------------------------------------------------------------- one active timer


def test_second_start_is_refused_with_the_active_timer(conn, clock, cfg):
    first = timer.start(conn, {"category": "coding"})
    other_tab = fresh_connection(cfg)
    try:
        for state_change in (lambda: None, lambda: timer.pause(conn)):  # running, then paused
            state_change()
            with pytest.raises(AppError) as exc:
                timer.start(other_tab, {"category": "review"})
            assert code_of(exc) == "timer_already_active" and exc.value.status == 409
            assert exc.value.details["active"]["id"] == first["id"]
    finally:
        other_tab.close()
    assert conn.execute("SELECT COUNT(*) FROM timers").fetchone()[0] == 1


def test_after_stopping_a_new_timer_can_start_and_drafts_accumulate(conn, clock):
    first = timer.start(conn, {"category": "coding"})
    stop_at(conn, clock, 5)
    second = timer.start(conn, {"category": "review"})
    stop_at(conn, clock, 5)
    state = timer.get_state(conn)
    assert state["active"] is None and [t["id"] for t in state["pending"]] == [first["id"], second["id"]]


def test_concurrent_starts_create_exactly_one_timer(cfg, clock):
    setup = fresh_connection(cfg)
    db.migrate(setup)
    setup.close()

    def attempt(i: int):
        connection = fresh_connection(cfg)
        try:
            return timer.start(connection, {"category": "coding", "title": f"tab {i}"})
        finally:
            connection.close()

    results = run_threads(8, attempt)
    winners = [r for r in results if isinstance(r, dict)]
    losers = [r for r in results if isinstance(r, AppError)]
    assert len(winners) == 1 and len(losers) == 7, results
    assert {e.code for e in losers} == {"timer_already_active"}
    check = fresh_connection(cfg)
    try:
        assert (
            check.execute("SELECT COUNT(*) FROM timers WHERE status IN ('running','paused')").fetchone()[0]
            == 1
        )
        assert check.execute("SELECT COUNT(*) FROM timer_segments").fetchone()[0] == 1
    finally:
        check.close()


def test_the_database_itself_refuses_a_second_active_timer(conn, clock):
    now = timeutil.now_utc_str()

    def raw_insert(timer_id, status):
        conn.execute(
            "INSERT INTO timers(id, status, started_utc, last_seen_utc, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (timer_id, status, now, now, now, now),
        )

    raw_insert("t_first", "running")
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert("t_second", "running")
    conn.execute("UPDATE timers SET status = 'paused' WHERE id = 't_first'")
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert("t_third", "paused")
    conn.execute("UPDATE timers SET status = 'pending' WHERE id = 't_first'")
    raw_insert("t_fourth", "running")  # a pending draft does not occupy the slot


def test_second_tab_cannot_start_another_timer_through_the_api(app, cfg, clock):
    tab_a, tab_b = make_client(app, cfg, "browser"), make_client(app, cfg, "browser")
    with tab_a, tab_b:
        first = tab_a.post("/api/v1/timer/start", json={"category": "coding"})
        assert first.status_code == 201, first.text
        second = tab_b.post("/api/v1/timer/start", json={"category": "review"})
        assert second.status_code == 409 and err_code(second) == "timer_already_active"
        assert second.json()["error"]["details"]["active"]["id"] == first.json()["timer"]["id"]
        assert (
            tab_b.get("/api/v1/timer").json()["active"]["id"] == first.json()["timer"]["id"]
        )  # refresh shows it


# --------------------------------------------------------------------------- persistence


def test_state_survives_a_fresh_connection_and_a_restarted_app(cfg, clock):
    first_app = create_app(cfg)
    with make_client(first_app, cfg, "browser") as before:
        started = before.post("/api/v1/timer/start", json={"category": "coding", "title": "跨重启"}).json()[
            "timer"
        ]
        clock.advance(minutes=3)
        before.post("/api/v1/timer/pause")
        clock.advance(minutes=2)
        before.post("/api/v1/timer/resume")
        clock.advance(minutes=4)
    restarted = create_app(cfg)  # new app object and connections over the same database file
    with make_client(restarted, cfg, "browser") as after:
        active = after.get("/api/v1/timer").json()["active"]
        assert active["id"] == started["id"] and active["status"] == "running" and active["title"] == "跨重启"
        assert active["elapsed_seconds"] == 7 * 60  # 3 min + 4 min, the 2 min pause excluded
        assert after.post("/api/v1/timer/start", json={"category": "review"}).status_code == 409
        stopped = after.post("/api/v1/timer/stop").json()
        assert stopped["active"] is None and stopped["pending"][0]["elapsed_seconds"] == 420


def test_pending_draft_survives_restart_and_can_be_confirmed_later(cfg, clock):
    with make_client(create_app(cfg), cfg, "browser") as tab:
        timer_id = tab.post("/api/v1/timer/start", json={"category": "coding"}).json()["timer"]["id"]
        clock.advance(minutes=15)
        tab.post("/api/v1/timer/heartbeat")
        clock.advance(minutes=15)
        tab.post("/api/v1/timer/stop")
    clock.advance(hours=3)
    with make_client(create_app(cfg), cfg, "browser") as tab:
        pending = tab.get("/api/v1/timer").json()["pending"]
        assert [t["id"] for t in pending] == [timer_id] and pending[0]["elapsed_seconds"] == 1800
        assert pending[0]["stale"] is False and pending[0]["uncertain"] is None
        confirmed = tab.post(f"/api/v1/timer/{timer_id}/confirm", json={"level": "deep"})
        assert confirmed.status_code == 200 and confirmed.json()["record"]["duration_seconds"] == 1800


# --------------------------------------------------------------------------- stale timers


def test_a_timer_is_stale_only_strictly_after_the_threshold(conn, clock):
    timer.start(conn, {"category": "coding"})
    clock.advance(minutes=20)
    assert timer.get_state(conn)["active"]["stale"] is False
    clock.advance(seconds=1)
    assert timer.get_state(conn)["active"]["stale"] is True


def test_heartbeats_keep_a_timer_alive(conn, clock):
    timer.start(conn, {"category": "coding"})
    ticking(clock, conn, 60)
    active = timer.get_state(conn)["active"]
    assert active["stale"] is False and active["elapsed_seconds"] == 3600 and active["uncertain"] is None


def test_stale_running_timer_reports_the_uncertain_gap_and_cannot_be_refreshed_or_paused(conn, clock):
    timer.start(conn, {"category": "coding"})
    clock.advance(minutes=5)
    timer.heartbeat(conn)  # last seen 15:05:00
    clock.advance(minutes=40)  # laptop asleep until 15:45
    active = timer.get_state(conn)["active"]
    assert active["stale"] is True
    assert active["elapsed_seconds"] == 390  # 5 min + 90 s grace
    assert active["uncertain"] == {
        "start_utc": "2027-01-04T15:06:30.000000Z",
        "end_utc": "2027-01-04T15:45:00.000000Z",
        "seconds": 2310,
    }
    woken = timer.heartbeat(conn)  # the page waking up must not launder the gap
    assert woken["stale"] is True and woken["last_seen_utc"] == "2027-01-04T15:05:00.000000Z"
    with pytest.raises(AppError) as exc:
        timer.pause(conn)
    assert code_of(exc) == "timer_stale" and exc.value.status == 409


def test_stopping_a_stale_timer_truncates_it_and_keeps_the_rest_uncertain(conn, clock):
    started = timer.start(conn, {"category": "coding"})
    clock.advance(minutes=5)
    timer.heartbeat(conn)
    clock.advance(minutes=40)
    draft = timer.stop(conn)
    assert draft["elapsed_seconds"] == 390
    assert [(s["start_utc"][11:19], s["end_utc"][11:19]) for s in draft["segments"]] == [
        ("15:00:00", "15:06:30")
    ]
    assert draft["uncertain"]["seconds"] == 2310 and draft["stopped_utc"] == "2027-01-04T15:45:00.000000Z"
    assert timer.get_state(conn)["pending"][0]["uncertain"] == draft["uncertain"]  # persists with the draft
    default = timer.confirm(conn, started["id"], {"level": "deep"})["record"]
    assert default["duration_seconds"] == 390  # the uncertain gap is NOT counted unless asked for
    assert default["end_utc"] == "2027-01-04T15:06:30.000000Z"


def test_uncertain_time_counts_only_when_the_confirm_form_includes_it(conn, clock):
    started = timer.start(conn, {"category": "coding"})
    clock.advance(minutes=5)
    timer.heartbeat(conn)
    clock.advance(minutes=40)
    draft = timer.stop(conn)
    unc = draft["uncertain"]
    result = timer.confirm(
        conn,
        started["id"],
        {
            "level": "low",
            "segments": [{"start_utc": draft["segments"][0]["start_utc"], "end_utc": unc["end_utc"]}],
        },
    )
    assert result["record"]["duration_seconds"] == 2700 and result["record"]["effort_seconds"] == 675
    assert timer.get_state(conn)["pending"] == []


def test_including_uncertain_time_is_still_subject_to_future_and_overlap_checks(conn, clock):
    started = timer.start(conn, {"category": "coding"})
    clock.advance(minutes=45)
    draft = timer.stop(conn)
    assert (
        draft["uncertain"] is not None and draft["elapsed_seconds"] == 90
    )  # never heartbeated: only the grace
    with pytest.raises(AppError) as exc:
        timer.confirm(
            conn,
            started["id"],
            {
                "level": "deep",
                "segments": [{"start_utc": "2027-01-04T15:00:00Z", "end_utc": "2027-01-04T15:50:00Z"}],
            },
        )
    assert code_of(exc) == "future_record"
    add_record(conn, "2027-01-04", "09:20", "09:40")
    with pytest.raises(AppError) as exc:
        timer.confirm(
            conn,
            started["id"],
            {
                "level": "deep",
                "segments": [{"start_utc": "2027-01-04T15:00:00Z", "end_utc": "2027-01-04T15:45:00Z"}],
            },
        )
    assert code_of(exc) == "record_overlap"
    assert timer.get_timer(conn, started["id"])["status"] == "pending"
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1


def test_stale_threshold_follows_the_setting(conn, clock):
    settings_service.set(conn, "timer_stale_minutes", 5)
    timer.start(conn, {"category": "coding"})
    clock.advance(minutes=6)
    assert timer.get_state(conn)["active"]["stale"] is True
    assert timer.get_state(conn)["stale_minutes"] == 5


def test_a_paused_timer_is_never_stale(conn, clock):
    timer.start(conn, {"category": "coding"})
    clock.advance(minutes=10)
    timer.pause(conn)
    clock.advance(hours=12)
    active = timer.get_state(conn)["active"]
    assert active["stale"] is False and active["elapsed_seconds"] == 600 and active["uncertain"] is None
    assert timer.resume(conn)["status"] == "running"


# --------------------------------------------------------------------------- confirm / discard


def test_pending_and_discarded_timers_never_reach_the_statistics(conn, clock):
    first = timer.start(conn, {"category": "coding"})
    stop_at(conn, clock, 30)
    timer.discard(conn, first["id"])
    second = timer.start(conn, {"category": "coding"})
    stop_at(conn, clock, 30)
    running = timer.start(conn, {"category": "review"})
    clock.advance(minutes=10)
    assert timer.get_timer(conn, second["id"])["status"] == "pending" and running["status"] == "running"
    day = effort.summary(conn, "2027-01-04", "2027-01-04")["days"][0]
    assert day["raw_seconds"] == 0 and day["effort_seconds"] == 0 and day["record_count"] == 0
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0


def test_confirm_creates_the_record_through_the_shared_validation(conn, clock):
    block = insert_block(conn, "2027-01-04", "09:00", "10:30", title="独立编码", category="coding")
    started = timer.start(conn, {"block_id": block, "title": "LeetCode"})
    clock.advance(minutes=10)
    timer.pause(conn)
    clock.advance(minutes=5)
    timer.resume(conn)
    clock.advance(minutes=15)
    draft = timer.stop(conn)
    clock.advance(minutes=1)
    result = timer.confirm(
        conn,
        started["id"],
        {"level": "normal", "note": "  写完了  ", "tags": ["dp"], "output_link": "https://example.com/x"},
    )
    record, done = result["record"], result["timer"]
    assert record["source"] == "timer" and record["timer_id"] == started["id"]
    assert record["duration_seconds"] == 1500 == draft["elapsed_seconds"]
    assert [s["seconds"] for s in record["segments"]] == [600, 900]  # the pause stays out
    assert record["block_id"] == block and record["category"] == "coding" and record["title"] == "LeetCode"
    assert record["weight_snapshot"] == 0.5 and record["effort_seconds"] == 750
    assert (
        record["note"] == "写完了"
        and record["tags"] == ["dp"]
        and record["output_link"] == "https://example.com/x"
    )
    assert done["status"] == "confirmed" and done["record_id"] == record["id"]
    day = effort.summary(conn, "2027-01-04", "2027-01-04")["days"][0]
    assert day["raw_seconds"] == 1500 and day["effort_seconds"] == 750
    assert conn.execute("SELECT status FROM plan_blocks WHERE id = ?", (block,)).fetchone()[0] == "planned"


def test_confirm_form_can_override_the_timer_defaults(conn, clock):
    block = insert_block(conn, "2027-01-04", "09:00", "10:30", category="coding")
    started = timer.start(conn, {"block_id": block, "category": "coding"})
    stop_at(conn, clock, 20)
    record = timer.confirm(
        conn, started["id"], {"level": "deep", "category": "review", "block_id": None, "title": "复盘"}
    )["record"]
    assert record["category"] == "review" and record["block_id"] is None and record["title"] == "复盘"


def test_confirm_takes_the_weight_in_force_at_confirmation(conn, clock):
    started = timer.start(conn, {"category": "coding"})
    stop_at(conn, clock, 60)
    levels = settings_service.effort_levels(conn)
    settings_service.set(conn, "effort_levels", {**levels, "deep": {"label": "深度", "weight": 0.8}})
    record = timer.confirm(conn, started["id"], {"level": "deep"})["record"]
    assert record["weight_snapshot"] == 0.8 and record["effort_seconds"] == pytest.approx(2880)


def test_confirm_can_replace_the_draft_time_with_local_time(conn, clock):
    started = timer.start(conn, {"category": "coding"})
    stop_at(conn, clock, 30)
    record = timer.confirm(
        conn,
        started["id"],
        {"level": "deep", "date": "2027-01-04", "start_time": "08:50", "end_time": "09:25"},
    )["record"]
    assert record["start_utc"] == "2027-01-04T14:50:00.000000Z" and record["duration_seconds"] == 2100


def test_confirm_needs_a_level_and_a_category(conn, clock):
    started = timer.start(conn, {})
    stop_at(conn, clock, 30)
    with pytest.raises(AppError) as exc:
        timer.confirm(conn, started["id"], {})
    assert code_of(exc) == "validation_error"
    with pytest.raises(AppError) as exc:
        timer.confirm(conn, started["id"], {"level": "deep"})
    assert code_of(exc) == "category_required"
    assert timer.get_timer(conn, started["id"])["status"] == "pending"
    assert (
        timer.confirm(conn, started["id"], {"level": "deep", "category": "coding"})["record"]["category"]
        == "coding"
    )


def test_confirming_twice_is_refused_with_the_record_id(conn, clock):
    started = timer.start(conn, {"category": "coding"})
    stop_at(conn, clock, 30)
    record = timer.confirm(conn, started["id"], {"level": "deep"})["record"]
    with pytest.raises(AppError) as exc:
        timer.confirm(conn, started["id"], {"level": "deep"})
    assert code_of(exc) == "timer_not_pending" and exc.value.status == 409
    assert exc.value.details["record_id"] == record["id"]
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1


def test_confirming_a_running_or_discarded_timer_is_refused(conn, clock):
    started = timer.start(conn, {"category": "coding"})
    with pytest.raises(AppError) as exc:
        timer.confirm(conn, started["id"], {"level": "deep"})
    assert code_of(exc) == "timer_not_pending"
    timer.discard(conn, started["id"])
    with pytest.raises(AppError) as exc:
        timer.confirm(conn, started["id"], {"level": "deep"})
    assert code_of(exc) == "timer_not_pending" and exc.value.details["record_id"] is None
    with pytest.raises(AppError) as exc:
        timer.confirm(conn, "t_missing", {"level": "deep"})
    assert code_of(exc) == "timer_not_found" and exc.value.status == 404


def test_a_failed_confirmation_leaves_the_timer_pending_and_creates_nothing(conn, clock):
    started = timer.start(conn, {"category": "coding"})
    stop_at(conn, clock, 30)  # draft 09:00-09:30
    clock.advance(minutes=15)
    blocker = add_record(conn, "2027-01-04", "09:20", "09:40")
    with pytest.raises(AppError) as exc:
        timer.confirm(conn, started["id"], {"level": "deep"})
    assert code_of(exc) == "record_overlap" and exc.value.details["conflicts"][0]["id"] == blocker["id"]
    assert timer.get_timer(conn, started["id"])["status"] == "pending"
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1
    fixed = timer.confirm(
        conn,
        started["id"],
        {
            "level": "deep",
            "segments": [{"start_utc": "2027-01-04T15:00:00Z", "end_utc": "2027-01-04T15:20:00Z"}],
        },
    )
    assert fixed["record"]["duration_seconds"] == 1200 and fixed["timer"]["status"] == "confirmed"


def test_zero_length_draft_cannot_be_confirmed_but_can_be_discarded(conn, clock):
    started = timer.start(conn, {"category": "coding"})
    draft = timer.stop(conn)  # same instant
    assert draft["elapsed_seconds"] == 0 and draft["uncertain"] is None
    with pytest.raises(AppError) as exc:
        timer.confirm(conn, started["id"], {"level": "deep"})
    assert code_of(exc) == "record_invalid_range"
    assert timer.discard(conn, started["id"])["status"] == "discarded"
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0


def test_discard_creates_nothing_and_is_final(conn, clock):
    started = timer.start(conn, {"category": "coding"})
    clock.advance(minutes=20)
    gone = timer.discard(conn, started["id"])  # discarding a running timer frees the slot
    assert gone["status"] == "discarded" and timer.get_state(conn)["active"] is None
    with pytest.raises(AppError) as exc:
        timer.discard(conn, started["id"])
    assert code_of(exc) == "timer_not_open"
    with pytest.raises(AppError) as exc:
        timer.discard(conn, "t_missing")
    assert code_of(exc) == "timer_not_found"
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
    assert timer.start(conn, {"category": "coding"})["status"] == "running"


# --------------------------------------------------------------------------- midnight and DST through the timer


def test_timer_across_local_midnight_is_split_by_date(conn, freeze):
    clock = freeze("2027-01-05T05:30:00Z")  # 23:30 CST on the 4th
    started = timer.start(conn, {"category": "coding"})
    ticking(clock, conn, 60, step=10)
    timer.stop(conn)
    record = timer.confirm(conn, started["id"], {"level": "deep"})["record"]
    assert [(p["date"], p["seconds"]) for p in record["day_parts"]] == [
        ("2027-01-04", 1800),
        ("2027-01-05", 1800),
    ]
    summary = effort.summary(conn, "2027-01-04", "2027-01-05")["days"]
    assert [d["raw_seconds"] for d in summary] == [1800, 1800]


def test_timer_over_the_fall_back_hour_counts_real_time(conn, freeze):
    clock = freeze("2026-11-01T05:30:00Z")  # 00:30 CDT
    started = timer.start(conn, {"category": "coding"})
    ticking(clock, conn, 180)  # ends 08:30Z = 02:30 CST: the wall clock shows two hours, real time is three
    timer.stop(conn)
    record = timer.confirm(conn, started["id"], {"level": "deep"})["record"]
    assert record["duration_seconds"] == 3 * 3600
    assert record["local_start"] == {"date": "2026-11-01", "time": "00:30", "fold": None}
    assert record["local_end"] == {"date": "2026-11-01", "time": "02:30", "fold": None}
    assert [(p["date"], p["seconds"]) for p in record["day_parts"]] == [("2026-11-01", 3 * 3600)]


def test_timer_over_the_spring_forward_gap_counts_real_time(conn, freeze):
    clock = freeze("2027-03-14T07:30:00Z")  # 01:30 CST
    started = timer.start(conn, {"category": "coding"})
    ticking(clock, conn, 60)  # 08:30Z = 03:30 CDT: the wall clock jumped two hours, real time is one
    timer.stop(conn)
    record = timer.confirm(conn, started["id"], {"level": "deep"})["record"]
    assert record["duration_seconds"] == 3600
    assert record["local_start"]["time"] == "01:30" and record["local_end"]["time"] == "03:30"


def test_timer_in_the_repeated_hour_reports_the_fold_of_its_local_times(conn, freeze):
    clock = freeze("2026-11-01T06:40:00Z")  # 01:40 CDT (first occurrence)
    started = timer.start(conn, {"category": "coding"})
    ticking(clock, conn, 30)  # 07:10Z = 01:10 CST (second occurrence)
    timer.stop(conn)
    record = timer.confirm(conn, started["id"], {"level": "deep"})["record"]
    assert record["duration_seconds"] == 1800
    assert record["local_start"] == {"date": "2026-11-01", "time": "01:40", "fold": 0}
    assert record["local_end"] == {"date": "2026-11-01", "time": "01:10", "fold": 1}


# --------------------------------------------------------------------------- HTTP API


def test_api_full_cycle(client, clock):
    empty = client.get("/api/v1/timer").json()
    assert empty == {
        "active": None,
        "pending": [],
        "server_now": "2027-01-04T15:00:00.000000Z",
        "stale_minutes": 20,
    }

    started = client.post("/api/v1/timer/start", json={"category": "coding", "title": "API"})
    assert started.status_code == 201
    body = started.json()
    assert body["timer"]["status"] == "running" and body["active"]["id"] == body["timer"]["id"]
    timer_id = body["timer"]["id"]

    clock.advance(minutes=10)
    assert client.post("/api/v1/timer/heartbeat").json()["active"]["elapsed_seconds"] == 600
    paused = client.post("/api/v1/timer/pause").json()
    assert paused["timer"]["status"] == "paused" and paused["active"]["status"] == "paused"
    clock.advance(minutes=5)
    assert client.post("/api/v1/timer/resume").json()["timer"]["status"] == "running"
    clock.advance(minutes=5)
    stopped = client.post("/api/v1/timer/stop").json()
    assert stopped["active"] is None and stopped["timer"]["elapsed_seconds"] == 900
    assert [t["id"] for t in stopped["pending"]] == [timer_id]

    confirmed = client.post(f"/api/v1/timer/{timer_id}/confirm", json={"level": "normal", "note": "ok"})
    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()
    assert result["record"]["duration_seconds"] == 900 and result["record"]["effort_seconds"] == 450
    assert result["timer"]["status"] == "confirmed" and result["pending"] == []
    again = client.post(f"/api/v1/timer/{timer_id}/confirm", json={"level": "normal"})
    assert again.status_code == 409 and err_code(again) == "timer_not_pending"
    assert again.json()["error"]["details"]["record_id"] == result["record"]["id"]


def test_api_heartbeat_without_a_timer_is_a_harmless_read(client, clock):
    response = client.post("/api/v1/timer/heartbeat")
    assert response.status_code == 200
    assert response.json()["active"] is None and response.json()["timer"] is None


def test_start_accepts_keyword_arguments(conn, clock):
    block = insert_block(conn, "2027-01-04", "09:00", "10:30", category="coding")
    started = timer.start(conn, block_id=block, title="  写代码 ")
    assert started["block_id"] == block and started["title"] == "写代码" and started["category"] == "coding"


def test_api_start_without_a_body_and_discard(client, clock):
    started = client.post("/api/v1/timer/start")
    assert started.status_code == 201 and started.json()["timer"]["category"] is None
    timer_id = started.json()["timer"]["id"]
    discarded = client.post(f"/api/v1/timer/{timer_id}/discard")
    assert discarded.status_code == 200 and discarded.json()["timer"]["status"] == "discarded"
    assert discarded.json()["active"] is None
    assert client.post(f"/api/v1/timer/{timer_id}/discard").status_code == 409
    assert client.post("/api/v1/timer/t_missing/discard").status_code == 404


def test_api_errors(client, clock):
    assert err_code(client.post("/api/v1/timer/pause")) == "no_active_timer"
    assert err_code(client.post("/api/v1/timer/start", json={"block_id": "b_missing"})) == "block_not_found"
    assert err_code(client.post("/api/v1/timer/start", json={"bogus": 1})) == "validation_error"
    client.post("/api/v1/timer/start", json={"category": "coding"})
    clock.advance(minutes=45)
    stale = client.post("/api/v1/timer/pause")
    assert stale.status_code == 409 and err_code(stale) == "timer_stale"
    assert stale.json()["error"]["hint"]
    state = client.post("/api/v1/timer/heartbeat").json()
    assert state["active"]["stale"] is True and state["timer"]["stale"] is True
    draft = client.post("/api/v1/timer/stop").json()["timer"]
    assert draft["uncertain"]["seconds"] > 2400 and draft["elapsed_seconds"] == 90


def test_api_timer_is_browser_only(client, token_client, anon_client, clock):
    client.post("/api/v1/timer/start", json={"category": "coding"})
    calls = [
        ("GET", "/api/v1/timer", None),
        ("POST", "/api/v1/timer/start", {"category": "review"}),
        ("POST", "/api/v1/timer/pause", None),
        ("POST", "/api/v1/timer/resume", None),
        ("POST", "/api/v1/timer/stop", None),
        ("POST", "/api/v1/timer/heartbeat", None),
        ("POST", "/api/v1/timer/t_x/confirm", {"level": "deep"}),
        ("POST", "/api/v1/timer/t_x/discard", None),
    ]
    for method, url, body in calls:
        response = token_client.request(method, url, json=body)
        assert response.status_code == 403 and err_code(response) == "token_scope", (method, url)
        assert anon_client.request(method, url, json=body).status_code in (401, 403), (method, url)
    assert client.get("/api/v1/timer").json()["active"]["status"] == "running"


def test_confirmed_timer_record_is_a_normal_record(client, clock):
    timer_id = client.post("/api/v1/timer/start", json={"category": "coding"}).json()["timer"]["id"]
    clock.advance(minutes=15)
    client.post("/api/v1/timer/heartbeat")
    clock.advance(minutes=15)
    client.post("/api/v1/timer/stop")
    record = client.post(f"/api/v1/timer/{timer_id}/confirm", json={"level": "deep"}).json()["record"]
    listed = client.get("/api/v1/records", params={"start": "2027-01-04", "end": "2027-01-04"}).json()[
        "items"
    ]
    assert [r["id"] for r in listed] == [record["id"]] and listed[0]["source"] == "timer"
    overlapping = client.post(
        "/api/v1/records",
        json={
            "date": "2027-01-04",
            "start_time": "09:10",
            "end_time": "09:20",
            "level": "low",
            "category": "coding",
        },
    )
    assert overlapping.status_code == 409 and err_code(overlapping) == "record_overlap"
    patched = client.patch(f"/api/v1/records/{record['id']}", json={"title": "改名"})
    assert patched.status_code == 200 and patched.json()["source"] == "timer"
