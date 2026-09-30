"""Settings service + /api/v1/settings: defaults, strict validation, partial updates, audit, no rewriting of history."""

from __future__ import annotations

import json

import pytest

from app import constants, db
from app.services import audit, planread
from app.services import settings as svc

URL = "/api/v1/settings"


def audit_rows(conn, entity="setting"):
    return conn.execute("SELECT * FROM audit_log WHERE entity=? ORDER BY id", (entity,)).fetchall()


def err(response) -> dict:
    return response.json()["error"]


# --------------------------------------------------------------------------- constants


def test_budget_defaults_add_up_to_35_hours():
    assert sum(constants.DEFAULT_BUDGET_MINUTES.values()) == 2100 == 35 * 60
    assert set(constants.DEFAULT_BUDGET_MINUTES) == set(constants.BUDGET_GROUPS)


def test_ai_application_counts_in_personal_project_only():
    assert constants.BUDGET_GROUP_OF("ai_application") == "personal_project"
    for key, _label in constants.CATEGORIES:
        if key != "ai_application":
            assert constants.BUDGET_GROUP_OF(key) == key
    assert "ai_application" not in constants.BUDGET_GROUPS
    assert [k for k, _ in constants.CATEGORIES] == [
        "coding",
        "coursework",
        "engineering",
        "open_source",
        "personal_project",
        "ai_application",
        "resume_website",
        "job_search",
        "interview_soft_skills",
        "review",
    ]
    assert all(label for _k, label in constants.CATEGORIES)


def test_default_effort_levels_match_the_spec():
    levels = constants.DEFAULT_EFFORT_LEVELS
    assert {k: v["weight"] for k, v in levels.items()} == {
        "deep": 1.0,
        "normal": 0.5,
        "low": 0.25,
        "rest": 0.0,
    }
    assert [levels[k]["label"] for k in ("deep", "normal", "low", "rest")] == [
        "深度投入",
        "普通投入",
        "低投入",
        "休息/纯等待",
    ]


def test_heat_thresholds_are_fixed_and_not_rescaled():
    assert constants.HEAT_THRESHOLDS == (60, 120, 240)
    cases = {0: 0, -5: 0, 0.01: 1, 59.99: 1, 60: 2, 119.99: 2, 120: 3, 239.99: 3, 240: 4, 10000: 4}
    for minutes, level in cases.items():
        assert constants.heat_level(minutes) == level, minutes


def test_weekday_day_types_and_labels():
    assert [constants.WEEKDAY_DEFAULT_DAY_TYPE[i] for i in range(7)] == [
        "focus",
        "focus",
        "class",
        "class",
        "focus",
        "focus",
        "focus",
    ]
    assert constants.DAY_LABELS == ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
    assert set(constants.DAY_TYPE_LABELS) == set(constants.DAY_TYPES)


def test_default_settings_describe_the_users_goals_and_constraints():
    s = constants.DEFAULT_SETTINGS
    assert s["timezone"] == "America/Chicago"
    assert s["day_window"] == {"start": "09:00", "end": "21:00"}
    assert s["timer_stale_minutes"] == 20 and s["include_class_default"] is True
    assert s["course_range"] == {"valid_from": None, "valid_until": None, "confirmed": False}
    text = json.dumps(s["goals"], ensure_ascii=False)
    for needle in (
        "Summer 2027 SWE internship",
        "full-time",
        "2027",
        "MPCS",
        "AI",
        "独立编码",
        "周三、周四",
        "09:00",
        "休息",
    ):
        assert needle in text, needle
    assert s["goals"]["focus_split"] == {"swe_percent": 90, "ai_application_percent": 10}


def test_default_setting_returns_independent_copies():
    a = constants.default_setting("effort_levels")
    a["deep"]["weight"] = 99
    assert constants.default_setting("effort_levels")["deep"]["weight"] == 1.0
    assert constants.DEFAULT_SETTINGS["effort_levels"]["deep"]["weight"] == 1.0


# --------------------------------------------------------------------------- service


def test_service_falls_back_to_defaults_on_a_fresh_database(conn):
    assert svc.timezone(conn) == "America/Chicago"
    assert svc.effort_levels(conn)["normal"] == {"label": "普通投入", "weight": 0.5}
    assert svc.day_window(conn) == {"start": "09:00", "end": "21:00"}
    assert svc.timer_stale_minutes(conn) == 20
    assert svc.include_class_default(conn) is True
    assert svc.course_range(conn) == {"valid_from": None, "valid_until": None, "confirmed": False}
    assert "targets" in svc.goals(conn)
    assert svc.get(conn, "plan") is None and not svc.has(conn, "plan")
    assert svc.get(conn, "unknown", "fallback") == "fallback"
    assert conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0  # reading never writes


def test_service_set_get_roundtrip_audit_and_noop_detection(conn):
    with db.tx(conn):
        assert svc.set(conn, "timer_stale_minutes", 45, actor="user") is True
        assert svc.set(conn, "timer_stale_minutes", 45, actor="user") is False
        assert svc.set(conn, "timer_stale_minutes", 60, actor="api") is True
    assert svc.timer_stale_minutes(conn) == 60
    rows = audit_rows(conn)
    assert [(r["entity_id"], r["action"], r["actor"]) for r in rows] == [
        ("timer_stale_minutes", "create", "user"),
        ("timer_stale_minutes", "update", "api"),
    ]
    assert json.loads(rows[1]["before_json"]) == 45 and json.loads(rows[1]["after_json"]) == 60
    assert rows[0]["before_json"] is None


def test_service_set_rolls_back_with_the_transaction_including_audit(conn):
    with pytest.raises(RuntimeError):
        with db.tx(conn):
            svc.set(conn, "timer_stale_minutes", 99)
            raise RuntimeError("boom")
    assert not svc.has(conn, "timer_stale_minutes")
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0


def test_service_rejects_values_that_are_not_json(conn):
    with pytest.raises(ValueError):
        svc.set(conn, "x", float("nan"))
    with pytest.raises(TypeError):
        svc.set(conn, "x", object())
    assert not svc.has(conn, "x")


def test_service_all_merges_defaults_with_stored_and_internal_keys(conn):
    with db.tx(conn):
        svc.set(conn, "plan", {"start_date": "2027-01-04"})
        svc.set(conn, "timezone", "America/New_York")
    merged = svc.all(conn)
    assert merged["timezone"] == "America/New_York" and merged["plan"] == {"start_date": "2027-01-04"}
    assert merged["day_window"] == {"start": "09:00", "end": "21:00"}
    assert svc.has(conn, "plan")


def test_typed_getters_are_robust_to_partial_or_odd_stored_values(conn):
    with db.tx(conn):
        svc.set(
            conn, "effort_levels", {"deep": {"weight": 0.9}, "rest": {"weight": 5, "label": "x"}, "bogus": {}}
        )
        svc.set(conn, "course_range", {"valid_from": "2027-01-04"})
        svc.set(conn, "timezone", "Not/AZone")
        svc.set(conn, "timer_stale_minutes", True)
    levels = svc.effort_levels(conn)
    assert levels["deep"] == {"label": "深度投入", "weight": 0.9}
    assert levels["rest"]["weight"] == 0.0 and set(levels) == {"deep", "normal", "low", "rest"}
    assert svc.course_range(conn) == {"valid_from": "2027-01-04", "valid_until": None, "confirmed": False}
    assert svc.timezone(conn) == "America/Chicago"
    assert svc.timer_stale_minutes(conn) == 20


# --------------------------------------------------------------------------- audit service


def test_audit_log_records_json_and_lists_newest_first(conn):
    with db.tx(conn):
        audit.log(conn, "record", "r_1", "create", "user", after={"minutes": 90, "note": "中文"})
        audit.log(
            conn, "record", "r_1", "update", "user", before={"minutes": 90}, after={"minutes": 60}, note="fix"
        )
        audit.log(conn, "block_status", "b_1", "update", "user")
    items = audit.recent(conn, limit=10)
    assert [i["entity"] for i in items] == ["block_status", "record", "record"]
    assert (
        items[1]["before"] == {"minutes": 90}
        and items[1]["after"] == {"minutes": 60}
        and items[1]["note"] == "fix"
    )
    assert audit.recent(conn, entity="record", entity_id="r_1")[-1]["after"] == {
        "minutes": 90,
        "note": "中文",
    }
    assert len(audit.recent(conn, limit=1)) == 1
    assert audit.recent(conn, entity="nothing") == []
    assert items[0]["ts"].endswith("Z") and len(items[0]["ts"]) == 27


def test_audit_timestamps_follow_the_frozen_clock(conn, freeze):
    freeze("2026-09-29T12:00:00Z")
    with db.tx(conn):
        audit.log(conn, "x", "1", "a", "user")
    assert audit.recent(conn)[0]["ts"] == "2026-09-29T12:00:00.000000Z"


# --------------------------------------------------------------------------- GET / PUT


def test_get_settings_returns_defaults_and_hides_internals(client):
    r = client.get(URL)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {
        "timezone",
        "effort_levels",
        "day_window",
        "timer_stale_minutes",
        "include_class_default",
        "course_range",
        "goals",
    }
    assert body["timezone"] == "America/Chicago"
    assert body["effort_levels"]["deep"] == {"label": "深度投入", "weight": 1.0}
    assert body["course_range"]["confirmed"] is False
    assert "api_token" not in json.dumps(body) and "plan" not in body


def test_put_updates_only_the_provided_fields_and_returns_the_full_view(client, conn):
    r = client.put(URL, json={"timer_stale_minutes": 30})
    assert r.status_code == 200 and r.json()["timer_stale_minutes"] == 30
    assert r.json()["day_window"] == {"start": "09:00", "end": "21:00"}
    assert client.get(URL).json() == r.json()
    stored = {row["key"] for row in conn.execute("SELECT key FROM settings")}
    assert stored == {"timer_stale_minutes"}


def test_put_full_update_of_every_editable_field(client):
    payload = {
        "timezone": "America/New_York",
        "effort_levels": {"deep": {"weight": 1.2, "label": "极深"}, "low": {"weight": 0.1}},
        "day_window": {"start": "08:30", "end": "22:00"},
        "timer_stale_minutes": 60,
        "include_class_default": False,
        "goals": {
            "primary": "拿到 offer",
            "list": ["a", "b"],
            "nested": {"k": 1.5, "flag": True, "none": None},
        },
    }
    r = client.put(URL, json=payload)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["timezone"] == "America/New_York"
    assert body["effort_levels"]["deep"] == {"label": "极深", "weight": 1.2}
    assert body["effort_levels"]["normal"] == {"label": "普通投入", "weight": 0.5}
    assert body["effort_levels"]["low"] == {"label": "低投入", "weight": 0.1}
    assert body["effort_levels"]["rest"]["weight"] == 0.0
    assert body["day_window"] == {"start": "08:30", "end": "22:00"}
    assert body["timer_stale_minutes"] == 60 and body["include_class_default"] is False
    assert body["goals"] == payload["goals"]


def test_empty_put_is_a_noop_without_audit(client, conn):
    assert client.put(URL, json={}).status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0


def test_unchanged_values_are_not_audited_again(client, conn):
    client.put(URL, json={"timer_stale_minutes": 30})
    client.put(URL, json={"timer_stale_minutes": 30})
    assert len(audit_rows(conn)) == 1
    client.put(URL, json={"timer_stale_minutes": 31})
    assert len(audit_rows(conn)) == 2


def test_put_is_audited_per_changed_key_with_before_and_after(client, conn):
    client.put(URL, json={"timezone": "America/Denver", "include_class_default": False})
    rows = {r["entity_id"]: r for r in audit_rows(conn)}
    assert set(rows) == {"timezone", "include_class_default"}
    assert all(r["actor"] == "user" and r["action"] == "create" for r in rows.values())
    assert json.loads(rows["timezone"]["after_json"]) == "America/Denver"
    client.put(URL, json={"timezone": "America/Chicago"})
    last = audit_rows(conn)[-1]
    assert (
        json.loads(last["before_json"]) == "America/Denver"
        and json.loads(last["after_json"]) == "America/Chicago"
    )
    assert last["action"] == "update"
    trail = client.get("/api/v1/audit", params={"entity": "setting"}).json()["items"]
    assert [i["entity_id"] for i in trail][0] == "timezone" and len(trail) == 3


def test_a_rejected_put_changes_nothing_at_all(client, conn):
    r = client.put(URL, json={"timer_stale_minutes": 30, "timezone": "Mars/Base"})
    assert r.status_code == 422
    assert conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0


# --------------------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "tzname", ["Mars/Base", "", "america/chicago", "UTC+5", "../etc", "America/Chicago ", 5, None]
)
def test_timezone_must_be_a_valid_iana_name(client, tzname):
    r = client.put(URL, json={"timezone": tzname})
    assert r.status_code == 422 and err(r)["code"] == "validation_error"


@pytest.mark.parametrize("name", ["UTC", "Europe/Berlin", "Asia/Shanghai", "America/Chicago"])
def test_valid_timezones_are_accepted(client, name):
    assert client.put(URL, json={"timezone": name}).json()["timezone"] == name


@pytest.mark.parametrize("weight", [-0.1, 2.01, 100, "0.5", True, None, [1]])
def test_weights_must_be_numbers_between_0_and_2(client, weight):
    r = client.put(URL, json={"effort_levels": {"deep": {"weight": weight}}})
    assert r.status_code == 422, weight


@pytest.mark.parametrize("weight", [0, 0.0, 0.25, 1, 1.0, 2, 2.0])
def test_boundary_weights_are_accepted(client, weight):
    r = client.put(URL, json={"effort_levels": {"normal": {"weight": weight}}})
    assert r.status_code == 200 and r.json()["effort_levels"]["normal"]["weight"] == float(weight)


def test_nan_and_infinity_weights_are_rejected(client):
    for raw in (
        '{"effort_levels":{"deep":{"weight":NaN}}}',
        '{"effort_levels":{"deep":{"weight":Infinity}}}',
    ):
        r = client.put(URL, content=raw, headers={"content-type": "application/json"})
        assert r.status_code == 422, raw


def test_rest_level_weight_is_fixed_at_zero(client):
    r = client.put(URL, json={"effort_levels": {"rest": {"weight": 0.5}}})
    assert r.status_code == 422 and "固定为 0" in json.dumps(r.json(), ensure_ascii=False)
    ok = client.put(URL, json={"effort_levels": {"rest": {"weight": 0, "label": "纯休息"}}})
    assert ok.status_code == 200
    assert ok.json()["effort_levels"]["rest"] == {"label": "纯休息", "weight": 0.0}


def test_effort_level_keys_are_fixed(client):
    for key in ("extreme", "DEEP", "", "ultra"):
        r = client.put(URL, json={"effort_levels": {key: {"weight": 1}}})
        assert r.status_code == 422, key
    r = client.put(URL, json={"effort_levels": {"deep": {"colour": "red"}}})
    assert r.status_code == 422


@pytest.mark.parametrize("label", ["", "   ", "x" * 21, 5, None, ["a"]])
def test_level_labels_must_be_non_empty_and_at_most_20_chars(client, label):
    assert client.put(URL, json={"effort_levels": {"deep": {"label": label}}}).status_code == 422


def test_level_label_boundaries_and_trimming(client):
    r = client.put(URL, json={"effort_levels": {"deep": {"label": "  " + "深" * 20 + "  "}}})
    assert r.status_code == 200 and r.json()["effort_levels"]["deep"]["label"] == "深" * 20
    assert client.put(URL, json={"effort_levels": {"deep": {"label": "深" * 21}}}).status_code == 422


@pytest.mark.parametrize(
    "window",
    [
        {"start": "21:00", "end": "09:00"},
        {"start": "09:00", "end": "09:00"},
        {"start": "9:00", "end": "21:00"},
        {"start": "09:00", "end": "24:00"},
        {"start": "09:00"},
        {"end": "21:00"},
        {"start": "09:00", "end": "21:00", "x": 1},
        {"start": "aa:bb", "end": "21:00"},
        "09:00-21:00",
        [],
        None,
    ],
)
def test_day_window_needs_valid_ordered_hhmm(client, window):
    assert client.put(URL, json={"day_window": window}).status_code == 422


def test_day_window_accepts_valid_windows(client):
    r = client.put(URL, json={"day_window": {"start": "00:00", "end": "23:59"}})
    assert r.status_code == 200 and r.json()["day_window"] == {"start": "00:00", "end": "23:59"}


@pytest.mark.parametrize("minutes", [0, 4, 241, 1000, -20, 20.5, "20", True, None])
def test_timer_stale_minutes_must_be_5_to_240(client, minutes):
    assert client.put(URL, json={"timer_stale_minutes": minutes}).status_code == 422


@pytest.mark.parametrize("minutes", [5, 20, 240])
def test_timer_stale_minutes_boundaries(client, minutes):
    assert client.put(URL, json={"timer_stale_minutes": minutes}).json()["timer_stale_minutes"] == minutes


@pytest.mark.parametrize("value", ["yes", 1, 0, "true", None, []])
def test_include_class_default_must_be_boolean(client, value):
    assert client.put(URL, json={"include_class_default": value}).status_code == 422


def test_course_range_is_not_editable_through_settings(client, conn):
    r = client.put(
        URL,
        json={"course_range": {"valid_from": "2027-01-04", "valid_until": "2027-03-19", "confirmed": True}},
    )
    assert r.status_code == 422
    assert "课程" in err(r)["message"] and "计划版本" in err(r)["message"]
    assert svc.course_range(conn)["confirmed"] is False
    r = client.put(URL, json={"timer_stale_minutes": 30, "course_range": None})
    assert r.status_code == 422


@pytest.mark.parametrize(
    "field", ["plan", "api_token", "override", "confirmed", "server_secret", "schema_version"]
)
def test_unknown_or_internal_fields_are_rejected(client, field):
    r = client.put(URL, json={field: "x"})
    assert r.status_code == 422 and err(r)["code"] == "validation_error"


def test_explicit_nulls_are_rejected_instead_of_silently_ignored(client):
    for key in (
        "timezone",
        "effort_levels",
        "day_window",
        "timer_stale_minutes",
        "include_class_default",
        "goals",
    ):
        assert client.put(URL, json={key: None}).status_code == 422, key


@pytest.mark.parametrize(
    "goals",
    [
        {"a": "x" * 2001},
        {"k" * 61: "v"},
        {"": "v"},
        {f"k{i}": i for i in range(31)},
        {"list": list(range(51))},
        {"a": {"b": {"c": {"d": {"e": {"f": 1}}}}}},
        {"a": [{"b": [{"c": [{"d": [1]}]}]}]},
        {f"g{i}": "y" * 1500 for i in range(12)},
        "just a string",
        [],
    ],
)
def test_goals_size_and_shape_limits(client, goals):
    assert client.put(URL, json={"goals": goals}).status_code == 422


def test_goals_replace_wholesale_and_accept_reasonable_content(client):
    goals = {
        "primary": "拿到 Summer 2027 SWE internship",
        "weekly": ["a" * 500] * 20,
        "split": {"swe": 90, "ai": 10},
    }
    r = client.put(URL, json={"goals": goals})
    assert r.status_code == 200 and r.json()["goals"] == goals
    assert client.put(URL, json={"goals": {}}).json()["goals"] == {}


def test_validation_messages_are_in_chinese_and_explain_the_fix(client):
    r = client.put(URL, json={"timer_stale_minutes": 2})
    body = err(r)
    assert "timer_stale_minutes" in body["message"] and body["hint"]
    r = client.put(URL, json={"day_window": {"start": "21:00", "end": "09:00"}})
    assert "早于" in json.dumps(r.json(), ensure_ascii=False)


def test_changing_weights_never_rewrites_past_record_snapshots(client, conn):
    now = "2026-09-29T12:00:00.000000Z"
    conn.execute(
        "INSERT INTO records(id,category,level,weight_snapshot,start_utc,end_utc,duration_seconds,source,created_at,updated_at)"
        " VALUES ('r_old','coding','deep',1.0,?,?,5400,'manual',?,?)",
        (now, now, now, now),
    )
    assert client.put(URL, json={"effort_levels": {"deep": {"weight": 0.3}}}).status_code == 200
    row = conn.execute(
        "SELECT weight_snapshot, level, duration_seconds FROM records WHERE id='r_old'"
    ).fetchone()
    assert (row["weight_snapshot"], row["level"], row["duration_seconds"]) == (1.0, "deep", 5400)
    assert svc.effort_levels(conn)["deep"]["weight"] == 0.3


def test_settings_changes_do_not_create_plan_versions(client, conn):
    client.put(URL, json={"timezone": "America/Denver", "day_window": {"start": "08:00", "end": "20:00"}})
    assert planread.current_plan_version(conn) == 0


# --------------------------------------------------------------------------- audit endpoint & auth


def test_audit_endpoint_lists_newest_first_and_filters(client):
    client.put(URL, json={"timer_stale_minutes": 30})
    client.put(URL, json={"timer_stale_minutes": 40})
    client.post("/api/v1/settings/api-token/rotate")
    items = client.get("/api/v1/audit").json()["items"]
    assert [i["entity"] for i in items] == ["token", "setting", "setting"]
    assert items[1]["before"] == 30 and items[1]["after"] == 40
    assert len(client.get("/api/v1/audit", params={"limit": 1}).json()["items"]) == 1
    assert [i["entity"] for i in client.get("/api/v1/audit", params={"entity": "token"}).json()["items"]] == [
        "token"
    ]
    assert client.get("/api/v1/audit", params={"limit": 0}).status_code == 422
    assert client.get("/api/v1/audit", params={"limit": 501}).status_code == 422


def test_settings_endpoints_reject_cross_origin_and_missing_csrf(client, anon_client, token_client):
    assert anon_client.put(URL, json={"timer_stale_minutes": 30}).status_code == 403
    r = client.put(URL, json={"timer_stale_minutes": 30}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403 and err(r)["code"] == "origin_rejected"
    r = client.put(URL, json={"timer_stale_minutes": 30}, headers={"X-CSRF-Token": "wrong"})
    assert r.status_code == 403 and err(r)["code"] == "csrf_failed"
    assert token_client.put(URL, json={"timer_stale_minutes": 30}).status_code == 403
    assert token_client.get(URL).status_code == 403
    assert client.get(URL).json()["timer_stale_minutes"] == 20


# --------------------------------------------------------------------------- planread


def _block(
    conn, block_id, date, start, end, kind="work", status="planned", slot=None, protected=0, customized=0
):
    now = "2026-09-29T12:00:00.000000Z"
    conn.execute(
        "INSERT INTO plan_blocks(id,date,start_time,end_time,kind,title,category,protected,status,origin,slot_key,"
        "customized,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            block_id,
            date,
            start,
            end,
            kind,
            f"title {block_id}",
            "coding",
            protected,
            status,
            "template" if slot else "custom",
            slot,
            customized,
            now,
            now,
        ),
    )


def test_planread_blocks_have_the_documented_keys_and_types(conn):
    _block(conn, "b_20270104_mon_A", "2027-01-04", "09:00", "10:30", slot="mon_A", protected=1, customized=1)
    block = planread.get_block(conn, "b_20270104_mon_A")
    assert set(block) == {
        "id",
        "date",
        "start_time",
        "end_time",
        "kind",
        "title",
        "category",
        "definition_of_done",
        "depth",
        "protected",
        "course_code",
        "location",
        "note",
        "output_link",
        "status",
        "origin",
        "slot_key",
        "customized",
        "duration_minutes",
    }
    assert block["protected"] is True and block["customized"] is True and block["duration_minutes"] == 90
    assert planread.get_block(conn, "missing") is None


def test_planread_list_blocks_orders_filters_and_is_inclusive(conn):
    _block(conn, "b3", "2027-01-05", "09:00", "10:00")
    _block(conn, "b2", "2027-01-04", "10:45", "12:15")
    _block(conn, "b1", "2027-01-04", "09:00", "10:30")
    _block(conn, "bx", "2027-01-04", "13:00", "14:00", status="cancelled")
    _block(conn, "b4", "2027-01-06", "09:00", "10:00")
    ids = [b["id"] for b in planread.list_blocks(conn, "2027-01-04", "2027-01-05")]
    assert ids == ["b1", "b2", "b3"]
    with_cancelled = [
        b["id"] for b in planread.list_blocks(conn, "2027-01-04", "2027-01-05", include_cancelled=True)
    ]
    assert with_cancelled == ["b1", "b2", "bx", "b3"]
    assert planread.list_blocks(conn, "2027-02-01", "2027-02-02") == []


def test_planread_duration_and_adjacent_blocks(conn):
    _block(conn, "c1", "2027-01-06", "14:00", "17:00", kind="class")
    _block(conn, "c2", "2027-01-06", "17:00", "19:30", kind="class")
    assert [b["duration_minutes"] for b in planread.list_blocks(conn, "2027-01-06", "2027-01-06")] == [
        180,
        150,
    ]


def test_planread_plan_version_tracks_the_latest_version(conn):
    assert planread.current_plan_version(conn) == 0
    for _ in range(3):
        conn.execute(
            "INSERT INTO plan_versions(created_at,source,summary) VALUES ('2026-01-01T00:00:00.000000Z','seed','s')"
        )
    assert planread.current_plan_version(conn) == 3


@pytest.mark.parametrize(
    ("date", "expected"),
    [
        ("2027-01-04", "focus"),
        ("2027-01-05", "focus"),
        ("2027-01-06", "class"),
        ("2027-01-07", "class"),
        ("2027-01-08", "focus"),
        ("2027-01-09", "focus"),
        ("2027-01-10", "focus"),
    ],
)
def test_day_type_defaults_by_weekday(conn, date, expected):
    assert planread.day_type(conn, date) == expected


def test_day_log_override_wins_over_the_weekday_default(conn):
    now = "2026-09-29T12:00:00.000000Z"
    conn.execute(
        "INSERT INTO day_logs(date,day_type_override,created_at,updated_at) VALUES ('2027-01-04','recovery',?,?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO day_logs(date,day_type_override,created_at,updated_at) VALUES ('2027-01-06','focus',?,?)",
        (now, now),
    )
    conn.execute("INSERT INTO day_logs(date,created_at,updated_at) VALUES ('2027-01-07',?,?)", (now, now))
    assert planread.day_type(conn, "2027-01-04") == "recovery"
    assert planread.day_type(conn, "2027-01-06") == "focus"
    assert planread.day_type(conn, "2027-01-07") == "class"
