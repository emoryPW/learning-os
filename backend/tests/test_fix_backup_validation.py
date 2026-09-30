"""A backup is validated exactly as strictly as the normal write paths (audit finding #8).

A hand-edited backup whose checksum was recomputed used to restore fine and then break the app: a text weight made
GET /settings and POST /records answer 500, out-of-range weights were kept, a record dated 2030 was counted, and a
duplicated record was counted twice. inspect and restore must now answer 422 invalid_backup, name the offending
key/record, and leave the live database and settings untouched. Everything runs over the real routes and SQLite.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from test_backup_data import j, raw_tables, retag, seed_all

from app import db, timeutil
from app.constants import DEFAULT_EFFORT_LEVELS
from app.services import backup as svc
from app.services import settings as settings_service

BASE = "/api/v1/backup"
SETTINGS = "/api/v1/settings"
AFTER_SEED = "2027-01-07T09:00:00.000000Z"  # seed_all() history is January 4-6, 2027


@pytest.fixture(autouse=True)
def _clock_after_the_seeded_history():
    with timeutil.freeze(AFTER_SEED):
        yield


@pytest.fixture
def seeded_conn(conn):
    seed_all(conn)
    return conn


@pytest.fixture
def good(client, seeded_conn) -> dict[str, Any]:
    response = client.get(f"{BASE}/export")
    assert response.status_code == 200, response.text
    return response.json()


def forge(good: dict[str, Any], change) -> dict[str, Any]:
    """A hand-edited copy that passes the checksum and counts checks, so only the content rules can refuse it."""
    clone = copy.deepcopy(good)
    change(clone["tables"])
    return retag(clone)


def put_setting(tables: dict[str, Any], key: str, value: Any) -> None:
    """Store `value`, JSON-encoded, under `key`: replaces the row or appends one."""
    text = j(value)
    for row in tables["settings"]:
        if row["key"] == key:
            row["value_json"] = text
            return
    tables["settings"].append({"key": key, "value_json": text, "updated_at": AFTER_SEED})


def levels(**changes: dict[str, Any]) -> dict[str, Any]:
    """A complete effort_levels value (what PUT /settings stores) with some level entries overridden."""
    base = {k: dict(v) for k, v in DEFAULT_EFFORT_LEVELS.items()}
    for name, entry in changes.items():
        base[name] = entry if name not in base else {**base[name], **entry}
    return base


def record(tables: dict[str, Any], rid: str) -> dict[str, Any]:
    return next(r for r in tables["records"] if r["id"] == rid)


def move_record(tables: dict[str, Any], rid: str, start: str, end: str, seconds: float) -> None:
    record(tables, rid).update(start_utc=start, end_utc=end, duration_seconds=seconds)
    for seg in tables["record_segments"]:
        if seg["record_id"] == rid:
            seg.update(start_utc=start, end_utc=end)


def problems_of(response) -> str:
    error = response.json()["error"]
    return error["message"] + " " + " ".join(error["details"].get("problems", []))


def assert_refused_and_untouched(client, seeded_conn, cfg, bad: dict[str, Any], *needles: str) -> None:
    """inspect and restore both answer 422 invalid_backup naming `needles`; live data, settings and files stay as-is."""
    tables_before = raw_tables(seeded_conn, only_allowed_settings=False)
    settings_before = client.get(SETTINGS)
    assert settings_before.status_code == 200
    for route, body in (("inspect", bad), ("restore", {"backup": bad, "confirm": True})):
        response = client.post(f"{BASE}/{route}", json=body)
        assert response.status_code == 422, (route, response.text)
        error = response.json()["error"]
        assert error["code"] == "invalid_backup" and error["hint"]
        for needle in needles:
            assert needle in problems_of(response), (route, needle, problems_of(response))
    assert raw_tables(seeded_conn, only_allowed_settings=False) == tables_before
    assert client.get(SETTINGS).json() == settings_before.json()
    assert not cfg.backups_dir.exists()  # no pre-restore snapshot: the restore never started


# --------------------------------------------------------------------------- settings values

BAD_SETTINGS = [
    pytest.param("effort_levels", levels(deep={"weight": "abc"}), ["deep", "之间的数字"], id="weight_text"),
    pytest.param("effort_levels", levels(deep={"weight": True}), ["deep", "之间的数字"], id="weight_bool"),
    pytest.param("effort_levels", levels(deep={"weight": -5}), ["deep", "0 到 2 之间", "-5"], id="weight_negative"),
    pytest.param("effort_levels", levels(deep={"weight": 1e9}), ["deep", "0 到 2 之间"], id="weight_huge"),
    pytest.param("effort_levels", levels(low={"weight": 2.01}), ["low", "0 到 2 之间"], id="weight_just_above_max"),
    pytest.param("effort_levels", levels(rest={"weight": 0.5}), ["rest", "固定为 0"], id="rest_weight_not_zero"),
    pytest.param("effort_levels", levels(deep={"label": ""}), ["deep", "名称不能为空"], id="label_empty"),
    pytest.param("effort_levels", levels(deep={"label": "   "}), ["deep", "名称不能为空"], id="label_blank"),
    pytest.param("effort_levels", levels(deep={"label": "深" * 21}), ["deep", "不能超过 20"], id="label_too_long"),
    pytest.param("effort_levels", levels(deep={"label": 5}), ["deep", "名称必须是文本"], id="label_not_text"),
    pytest.param("effort_levels", levels(ultra={"label": "x", "weight": 1}), ["ultra", "不能新增或改名"], id="level_added"),
    pytest.param("effort_levels", levels(deep={"colour": "red"}), ["deep", "colour"], id="level_extra_field"),
    pytest.param("effort_levels", {**levels(), "deep": 1}, ["deep", "对象"], id="level_not_object"),
    pytest.param("effort_levels", [], ["应为对象"], id="levels_not_object"),
    pytest.param("day_window", {"start": "25:99", "end": "21:00"}, ["day_window", "HH:MM", "25:99"], id="window_bad_clock"),
    pytest.param("day_window", {"start": "21:00", "end": "09:00"}, ["day_window", "早于"], id="window_inverted"),
    pytest.param("day_window", {"start": "09:00", "end": "09:00"}, ["day_window", "早于"], id="window_empty"),
    pytest.param("day_window", {"start": "09:00", "end": "24:00"}, ["day_window", "HH:MM"], id="window_24h"),
    pytest.param("day_window", {"start": "09:00"}, ["day_window", "两项都要有"], id="window_missing_end"),
    pytest.param("day_window", {"start": "09:00", "end": "21:00", "x": 1}, ["day_window", "两项都要有"], id="window_extra_key"),
    pytest.param("day_window", {"start": 9, "end": 21}, ["day_window", "HH:MM 文本"], id="window_numbers"),
    pytest.param("day_window", "09:00-21:00", ["day_window", "两项都要有"], id="window_text"),
    pytest.param("timer_stale_minutes", 4, ["timer_stale_minutes", "5 到 240"], id="stale_below_min"),
    pytest.param("timer_stale_minutes", 241, ["timer_stale_minutes", "5 到 240"], id="stale_above_max"),
    pytest.param("timer_stale_minutes", "20", ["timer_stale_minutes", "整数"], id="stale_text"),
    pytest.param("timer_stale_minutes", True, ["timer_stale_minutes", "整数"], id="stale_bool"),
    pytest.param("timer_stale_minutes", 20.5, ["timer_stale_minutes", "整数"], id="stale_fraction"),
    pytest.param("include_class_default", "yes", ["include_class_default", "true 或 false"], id="class_default_text"),
    pytest.param("include_class_default", 1, ["include_class_default", "true 或 false"], id="class_default_int"),
    pytest.param("timezone", "Mars/Base", ["timezone", "IANA"], id="timezone_unknown"),
    pytest.param("timezone", 5, ["timezone", "必须是文本"], id="timezone_number"),
    pytest.param("goals", ["a"], ["goals", "应为对象"], id="goals_list"),
    pytest.param("goals", {"note": "x" * 2001}, ["goals", "2000"], id="goals_long_text"),
    pytest.param("goals", {"a": {"b": {"c": {"d": {"e": {"f": 1}}}}}}, ["goals", "嵌套"], id="goals_too_deep"),
    pytest.param("goals", {"items": list(range(51))}, ["goals", "50"], id="goals_long_list"),
    pytest.param("course_range", {"valid_from": "2027-13-40", "valid_until": None, "confirmed": False}, ["course_range", "valid_from"], id="course_bad_date"),
    pytest.param("course_range", {"valid_from": "2027-03-12", "valid_until": "2027-01-04", "confirmed": True}, ["course_range", "早于"], id="course_reversed"),
    pytest.param("course_range", {"valid_from": None, "valid_until": None, "confirmed": "yes"}, ["course_range", "true 或 false"], id="course_confirmed_text"),
    pytest.param("course_range", [], ["course_range", "对象"], id="course_not_object"),
    pytest.param("plan", {"start_date": "abc", "weeks": "x", "horizon_end": 5}, ["plan", "start_date"], id="plan_forged"),
    pytest.param("plan", {"weeks": 6, "horizon_end": "2026-11-15"}, ["plan", "start_date"], id="plan_missing_start"),
    pytest.param("plan", {"start_date": "2026-10-05", "weeks": 6, "horizon_end": "soon"}, ["plan", "horizon_end"], id="plan_bad_horizon"),
    pytest.param("plan", {"start_date": "2026-10-05", "weeks": 0, "horizon_end": "2026-11-15"}, ["plan", "1 到 52"], id="plan_zero_weeks"),
    pytest.param("plan", {"start_date": "2026-10-05", "weeks": True, "horizon_end": "2026-11-15"}, ["plan", "weeks"], id="plan_bool_weeks"),
    pytest.param("plan", {"start_date": "2026-11-15", "weeks": 6, "horizon_end": "2026-10-05"}, ["plan", "早于"], id="plan_reversed"),
    pytest.param("plan", [], ["plan", "对象"], id="plan_not_object"),
]  # fmt: skip


@pytest.mark.parametrize(("key", "value", "needles"), BAD_SETTINGS)
def test_a_backup_with_an_invalid_setting_is_refused_and_touches_nothing(
    client, seeded_conn, cfg, good, key, value, needles
):
    bad = forge(good, lambda tables: put_setting(tables, key, value))
    assert_refused_and_untouched(client, seeded_conn, cfg, bad, f"设置项 {key}", *needles)


def test_the_refusal_says_which_row_and_how_to_fix_it(client, seeded_conn, cfg, good):
    bad = forge(good, lambda tables: put_setting(tables, "effort_levels", levels(deep={"weight": "abc"})))
    response = client.post(f"{BASE}/inspect", json=bad)
    error = response.json()["error"]
    assert "effort_levels" in error["message"] and "settings 表第" in error["message"]
    assert "deep" in error["message"] and "abc" in error["message"]
    assert "未被手动修改过" in error["hint"] and "更早的备份" in error["hint"]


def test_every_problem_is_listed_not_just_the_first(client, seeded_conn, good):
    def wreck(tables):
        put_setting(tables, "effort_levels", levels(deep={"weight": -5}))
        put_setting(tables, "day_window", {"start": "25:99", "end": "21:00"})
        put_setting(tables, "timer_stale_minutes", 1)

    response = client.post(f"{BASE}/inspect", json=forge(good, wreck))
    assert response.status_code == 422
    assert response.json()["error"]["details"]["problem_count"] == 3


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("effort_levels", levels(deep={"weight": 2}, low={"weight": 0, "label": "深" * 20}, rest={"label": "休"})),
        ("effort_levels", {"deep": {"weight": 0.5}}),  # partial values are completed by the getters
        ("day_window", {"start": "00:00", "end": "23:59"}),
        ("timer_stale_minutes", 5),
        ("timer_stale_minutes", 240),
        ("include_class_default", False),
        ("timezone", "UTC"),
        ("goals", {}),
        ("course_range", {"valid_from": "2027-01-04", "valid_until": "2027-01-04", "confirmed": True}),
        ("course_range", {"valid_from": "2027-01-04"}),
        ("plan", {"start_date": "2026-10-05", "weeks": 6}),  # what older data and the test fixtures hold
        ("plan", {"start_date": "2026-10-05", "weeks": 6, "horizon_end": "2026-11-15"}),
        ("plan", {"start_date": "2026-10-05", "weeks": 6, "horizon_end": "2027-03-07"}),  # extended past the first 6 weeks
    ],
)  # fmt: skip
def test_boundary_and_partial_values_the_app_itself_accepts_are_not_refused(
    client, seeded_conn, good, key, value
):
    ok = forge(good, lambda tables: put_setting(tables, key, value))
    assert client.post(f"{BASE}/inspect", json=ok).status_code == 200


def test_settings_outside_the_allowlist_are_still_only_ignored_with_a_warning(client, seeded_conn, good):
    ok = forge(good, lambda tables: put_setting(tables, "mystery", {"weight": "abc"}))
    response = client.post(f"{BASE}/inspect", json=ok)
    assert response.status_code == 200
    assert any("mystery" in w for w in response.json()["warnings"])


# One rule set for both paths: whatever PUT /settings accepts the backup check accepts and the other way round.
PARITY = [
    ("timezone", "UTC"), ("timezone", "Mars/Base"), ("timezone", ""), ("timezone", 5),
    ("effort_levels", levels()),
    ("effort_levels", levels(deep={"weight": 0})), ("effort_levels", levels(deep={"weight": 2})),
    ("effort_levels", levels(deep={"weight": 1})), ("effort_levels", levels(deep={"weight": -0.1})),
    ("effort_levels", levels(deep={"weight": 2.01})), ("effort_levels", levels(deep={"weight": "0.5"})),
    ("effort_levels", levels(deep={"weight": True})), ("effort_levels", levels(deep={"weight": 1e9})),
    ("effort_levels", levels(rest={"weight": 0})), ("effort_levels", levels(rest={"weight": 0.5})),
    ("effort_levels", levels(deep={"label": "  深度  "})), ("effort_levels", levels(deep={"label": "   "})),
    ("effort_levels", levels(deep={"label": "深" * 20})), ("effort_levels", levels(deep={"label": "深" * 21})),
    ("effort_levels", levels(deep={"label": 5})), ("effort_levels", levels(ultra={"weight": 1})),
    ("effort_levels", levels(deep={"colour": "red"})),
    ("day_window", {"start": "00:00", "end": "23:59"}), ("day_window", {"start": "09:00", "end": "21:00"}),
    ("day_window", {"start": "21:00", "end": "09:00"}), ("day_window", {"start": "09:00", "end": "09:00"}),
    ("day_window", {"start": "9:00", "end": "21:00"}), ("day_window", {"start": "09:00", "end": "24:00"}),
    ("day_window", {"start": "25:99", "end": "21:00"}), ("day_window", {"start": "09:00"}),
    ("day_window", {"start": "09:00", "end": "21:00", "x": 1}), ("day_window", "09:00-21:00"),
    ("timer_stale_minutes", 5), ("timer_stale_minutes", 240), ("timer_stale_minutes", 4),
    ("timer_stale_minutes", 241), ("timer_stale_minutes", 20.5), ("timer_stale_minutes", "20"),
    ("timer_stale_minutes", True),
    ("include_class_default", True), ("include_class_default", False), ("include_class_default", "yes"),
    ("include_class_default", 1),
    ("goals", {}), ("goals", {"targets": ["a", 1, 2.5, None, True]}), ("goals", ["a"]),
    ("goals", {"note": "x" * 2000}), ("goals", {"note": "x" * 2001}), ("goals", {"items": list(range(50))}),
    ("goals", {"items": list(range(51))}), ("goals", {"a": {"b": {"c": {"d": {"e": 1}}}}}),
    ("goals", {"a": {"b": {"c": {"d": {"e": {"f": 1}}}}}}), ("goals", {"": 1}),
    ("goals", {"k": ["x" * 1900] * 10}),
]  # fmt: skip


@pytest.mark.parametrize(("key", "value"), PARITY)
def test_put_settings_and_the_backup_check_agree_on_every_value(client, key, value):
    put = client.put(SETTINGS, json={key: value})
    verdict = settings_service.validate_value(key, value)
    assert (put.status_code == 200) == (verdict is None), (key, value, put.status_code, verdict)


def test_values_without_a_rule_are_not_judged():
    assert settings_service.validate_value("no_such_setting", "abc") is None


# --------------------------------------------------------------------------- record invariants


def test_a_record_that_ends_in_the_future_is_refused_like_post_records_does(client, seeded_conn, cfg, good):
    forged = forge(
        good,
        lambda t: move_record(
            t, "r_000000000001", "2030-01-01T15:00:00.000000Z", "2030-01-01T16:00:00.000000Z", 3600.0
        ),
    )
    assert_refused_and_untouched(
        client, seeded_conn, cfg, forged, "r_000000000001", "晚于现在", "2030-01-01 10:00"
    )

    write = client.post(
        "/api/v1/records",
        json={
            "date": "2030-01-01",
            "start_time": "09:00",
            "end_time": "10:00",
            "level": "deep",
            "category": "coding",
        },
    )
    assert write.status_code == 422 and write.json()["error"]["code"] == "future_record"


def test_the_future_limit_is_the_same_one_minute_grace_as_the_record_api(client, seeded_conn, good):
    def end_at(end: str):
        return forge(
            good,
            lambda t: move_record(t, "r_000000000003", "2027-01-07T08:00:00.000000Z", end, 3600.0),
        )

    assert client.post(f"{BASE}/inspect", json=end_at("2027-01-07T09:00:59.000000Z")).status_code == 200
    assert client.post(f"{BASE}/inspect", json=end_at("2027-01-07T09:01:01.000000Z")).status_code == 422


def test_only_the_segment_can_be_in_the_future_and_still_be_caught(client, seeded_conn, good):
    def stretch_segment(tables):
        for seg in tables["record_segments"]:
            if seg["record_id"] == "r_000000000001":
                seg["end_utc"] = "2030-01-01T00:00:00.000000Z"

    response = client.post(f"{BASE}/inspect", json=forge(good, stretch_segment))
    assert response.status_code == 422 and "晚于现在" in problems_of(response)


def test_a_deleted_record_is_not_judged_because_no_statistic_counts_it(client, seeded_conn, good):
    forged = forge(
        good,
        lambda t: move_record(
            t, "r_000000000004", "2030-01-01T15:00:00.000000Z", "2030-01-01T16:00:00.000000Z", 3600.0
        ),
    )
    assert record(forged["tables"], "r_000000000004")["deleted_at"] is not None
    assert client.post(f"{BASE}/inspect", json=forged).status_code == 200


def test_a_duplicated_record_is_refused_instead_of_being_counted_twice(client, seeded_conn, cfg, good):
    def duplicate(tables):
        clone = dict(record(tables, "r_000000000001"), id="r_000000000099", timer_id=None, block_id=None)
        tables["records"].append(clone)
        tables["record_segments"].append(
            {"record_id": "r_000000000099", "start_utc": clone["start_utc"], "end_utc": clone["end_utc"]}
        )
        for index, seg in enumerate(tables["record_segments"], start=1):
            seg["id"] = index

    forged = forge(good, duplicate)
    assert_refused_and_untouched(
        client, seeded_conn, cfg, forged, "r_000000000001", "r_000000000099", "时间重叠"
    )

    write = client.post(
        "/api/v1/records",
        json={
            "date": "2027-01-04",
            "start_time": "09:00",
            "end_time": "10:30",
            "level": "deep",
            "category": "coding",
        },
    )
    assert write.status_code == 409 and write.json()["error"]["code"] == "record_overlap"


def test_segments_of_one_record_may_not_overlap_each_other(client, seeded_conn, cfg, good):
    def overlap_itself(tables):
        tables["record_segments"].append(
            {
                "id": 999,
                "record_id": "r_000000000001",
                "start_utc": "2027-01-04T15:30:00.000000Z",
                "end_utc": "2027-01-04T16:00:00.000000Z",
            }
        )

    assert_refused_and_untouched(
        client, seeded_conn, cfg, forge(good, overlap_itself), "r_000000000001", "内部", "重叠"
    )


def test_overlap_with_a_deleted_record_or_a_touching_record_is_fine(client, seeded_conn, good):
    def touching(tables):
        # r3 moves to start exactly when r1 ends; deleted r4 moves on top of r1
        move_record(
            tables, "r_000000000003", "2027-01-04T16:30:00.000000Z", "2027-01-04T17:30:00.000000Z", 3600.0
        )
        move_record(
            tables, "r_000000000004", "2027-01-04T15:00:00.000000Z", "2027-01-04T16:00:00.000000Z", 3600.0
        )

    assert client.post(f"{BASE}/inspect", json=forge(good, touching)).status_code == 200


def test_a_record_must_end_after_it_starts(client, seeded_conn, cfg, good):
    def flat(tables):
        rec = record(tables, "r_000000000001")
        rec["end_utc"] = rec["start_utc"]

    assert_refused_and_untouched(
        client, seeded_conn, cfg, forge(good, flat), "r_000000000001", "结束时间必须晚于开始时间"
    )


def test_a_weight_snapshot_above_the_settings_limit_is_refused(client, seeded_conn, cfg, good):
    def heavy(tables):
        record(tables, "r_000000000001")["weight_snapshot"] = 1e9

    assert_refused_and_untouched(
        client, seeded_conn, cfg, forge(good, heavy), "r_000000000001", "weight_snapshot", "上限"
    )

    def at_limit(tables):
        record(tables, "r_000000000001")["weight_snapshot"] = 2.0

    assert client.post(f"{BASE}/inspect", json=forge(good, at_limit)).status_code == 200


# --------------------------------------------------------------------------- a valid backup still works


def test_a_valid_backup_restores_and_settings_and_records_keep_working(client, seeded_conn, cfg):
    edited = client.put(
        SETTINGS,
        json={
            "effort_levels": {"deep": {"weight": 2}, "low": {"weight": 0, "label": "纯挂着"}},
            "day_window": {"start": "08:00", "end": "22:30"},
            "timer_stale_minutes": 240,
            "include_class_default": False,
        },
    )
    assert edited.status_code == 200
    settings_before = client.get(SETTINGS).json()
    backup = client.get(f"{BASE}/export").json()
    assert svc.inspect_backup(backup)["records_count"] == 4

    client.put(SETTINGS, json={"timer_stale_minutes": 5, "effort_levels": {"deep": {"weight": 0.3}}})
    assert client.get(SETTINGS).json() != settings_before

    restored = client.post(f"{BASE}/restore", json={"backup": backup, "confirm": True})
    assert restored.status_code == 200, restored.text
    assert (cfg.backups_dir / restored.json()["pre_restore_backup"]).is_file()

    assert client.get(SETTINGS).json() == settings_before
    created = client.post(
        "/api/v1/records",
        json={
            "date": "2027-01-05",
            "start_time": "09:00",
            "end_time": "10:00",
            "level": "deep",
            "category": "coding",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["weight_snapshot"] == 2.0  # the restored weight is the one in use
    summary = client.get("/api/v1/effort/summary", params={"start": "2027-01-05", "end": "2027-01-05"})
    assert summary.status_code == 200


def test_a_fresh_install_backup_round_trips(client):
    backup = client.get(f"{BASE}/export").json()
    assert client.post(f"{BASE}/inspect", json=backup).status_code == 200
    assert client.post(f"{BASE}/restore", json={"backup": backup, "confirm": True}).status_code == 200
    assert client.get(SETTINGS).status_code == 200


# --------------------------------------------------------------------------- an already-damaged database


def test_stored_settings_that_put_would_refuse_can_no_longer_take_the_app_down(client, conn):
    """A database restored from a forged backup before this fix holds such rows; the app must stay usable."""
    with db.tx(conn):
        settings_service.set(
            conn, "effort_levels", levels(deep={"weight": "abc"}, normal={"weight": -5}, low={"weight": 1e9})
        )
        settings_service.set(conn, "day_window", {"start": "25:99", "end": "21:00"})

    shown = client.get(SETTINGS)
    assert shown.status_code == 200, shown.text
    body = shown.json()
    assert [body["effort_levels"][k]["weight"] for k in ("deep", "normal", "low")] == [1.0, 0.5, 0.25]
    assert body["day_window"] == {"start": "09:00", "end": "21:00"}

    created = client.post(
        "/api/v1/records",
        json={
            "date": "2026-09-01",
            "start_time": "09:00",
            "end_time": "10:00",
            "level": "deep",
            "category": "coding",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["weight_snapshot"] == 1.0

    repaired = client.put(SETTINGS, json={"effort_levels": {"deep": {"weight": 1.5}}})
    assert repaired.status_code == 200 and repaired.json()["effort_levels"]["deep"]["weight"] == 1.5
