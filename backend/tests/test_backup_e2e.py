"""Backups of data produced by the REAL app endpoints (records, timer, day logs, settings, token rotation) restore
into a second app and give identical statistics. Guards against a backup the app itself wrote being unrestorable."""

from __future__ import annotations

import json
from typing import Any

import pytest
from conftest import make_client
from test_backup_data import NOW, make_db, raw_tables

from app import timeutil
from app.main import create_app
from app.services import backup as svc

BASE = "/api/v1/backup"
BLOCK_SQL = (
    "INSERT INTO plan_blocks(id, date, start_time, end_time, kind, title, category, status, origin, slot_key,"
    " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
)


def ok(response, status: int = 200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def busy_app(app, cfg, conn, freeze):
    """A browser client on an app with plan blocks (SQL), manual records, confirmed/pending/running timers."""
    clock = freeze("2027-01-05T15:00:00Z")  # Tuesday 09:00 CST
    conn.execute(BLOCK_SQL, ("b_20270105_tue_A", "2027-01-05", "09:00", "10:30", "work", "独立编码", "coding", "planned", "template", "tue-A", NOW, NOW))  # fmt: skip
    conn.execute(BLOCK_SQL, ("b_20270106_wed_db", "2027-01-06", "17:00", "19:30", "class", "Databases", "coursework", "planned", "template", "wed-53001", NOW, NOW))  # fmt: skip
    conn.execute("INSERT INTO settings(key, value_json, updated_at) VALUES ('plan', '{\"start_date\": \"2027-01-04\"}', ?)", (NOW,))  # fmt: skip
    client = make_client(app, cfg, "browser")

    ok(client.put("/api/v1/settings", json={"effort_levels": {"normal": {"weight": 0.6}}}))
    ok(client.post("/api/v1/records", json={"date": "2027-01-04", "start_time": "09:00", "end_time": "10:30", "level": "deep", "category": "coding", "note": "私人备注 alpha", "tags": ["algo"]}), 201)  # fmt: skip
    ok(client.post("/api/v1/records", json={"date": "2027-01-04", "start_time": "23:30", "end_time": "00:30", "level": "low", "category": "personal_project"}), 201)  # fmt: skip
    gone = ok(client.post("/api/v1/records", json={"date": "2027-01-04", "start_time": "13:00", "end_time": "13:30", "level": "normal", "category": "review"}), 201)  # fmt: skip
    ok(client.delete(f"/api/v1/records/{gone['id']}", params={"confirm": "true"}))
    ok(client.put("/api/v1/days/2027-01-05/log", json={"done_text": "完成算法", "focus_block_ids": ["b_20270105_tue_A"]}))  # fmt: skip

    def tick(minutes: int) -> None:
        """Move the clock in 5-minute steps with a browser heartbeat each time, so the timer never looks stale."""
        for _ in range(minutes // 5):
            clock.advance(minutes=5)
            ok(client.post("/api/v1/timer/heartbeat"))

    first = ok(client.post("/api/v1/timer/start", json={"category": "coding", "title": "计时一", "block_id": "b_20270105_tue_A"}), 201)  # fmt: skip
    tick(30)
    ok(client.post("/api/v1/timer/pause"))
    tick(10)
    ok(client.post("/api/v1/timer/resume"))
    tick(20)
    ok(client.post("/api/v1/timer/stop"))
    confirmed = ok(client.post(f"/api/v1/timer/{first['timer']['id']}/confirm", json={"level": "deep", "category": "coding", "note": "定时完成"}))  # fmt: skip
    assert confirmed["record"]["source"] == "timer"

    clock.advance(minutes=5)
    ok(client.post("/api/v1/timer/start", json={"category": "job_search"}), 201)
    tick(15)
    ok(client.post("/api/v1/timer/stop"))  # left as a pending draft, not counted anywhere
    clock.advance(minutes=1)
    ok(client.post("/api/v1/timer/start", json={"category": "engineering", "title": "仍在进行"}), 201)
    tick(5)
    ok(client.post("/api/v1/settings/api-token/rotate"))
    yield client
    client.close()


def summary(client, **params) -> Any:
    return ok(
        client.get("/api/v1/effort/summary", params={"start": "2027-01-03", "end": "2027-01-09", **params})
    )


def test_backup_of_real_app_data_restores_into_a_second_app_with_identical_statistics(busy_app, tmp_path):
    exported = ok(busy_app.get(f"{BASE}/export"))
    counts = exported["counts"]
    assert counts["records"] == 4 and counts["record_segments"] == 5 and counts["timers"] == 3
    assert counts["timer_segments"] == 4 and counts["day_logs"] == 1
    statuses = sorted(t["status"] for t in exported["tables"]["timers"])
    assert statuses == ["confirmed", "pending", "running"]
    assert sum(1 for r in exported["tables"]["records"] if r["deleted_at"]) == 1

    inspected = ok(busy_app.post(f"{BASE}/inspect", json=exported))
    assert inspected["records_count"] == 3 and inspected["records_deleted_count"] == 1
    assert inspected["record_date_range"]["start"] == "2027-01-04"
    assert any("未结束的计时器" in w for w in inspected["warnings"])
    assert not any("重叠" in w or "不一致" in w for w in inspected["warnings"])

    cfg2, blank = make_db(tmp_path, "second")
    blank.close()
    app2 = create_app(cfg2)
    with make_client(app2, cfg2, "browser") as second:
        restored = ok(second.post(f"{BASE}/restore", json={"backup": exported, "confirm": True}))
        assert restored["counts"] == counts and restored["plan_version"] == 1

        with timeutil.freeze("2027-01-05T16:30:00Z"):
            assert summary(second) == summary(busy_app)
            assert summary(second, include_class=False) == summary(busy_app, include_class=False)
            assert summary(second)["totals"]["raw_seconds"] > 0
        for record in exported["tables"]["records"]:
            if not record["deleted_at"]:
                assert ok(second.get(f"/api/v1/records/{record['id']}"))["id"] == record["id"]
        assert ok(second.get("/api/v1/days/2027-01-05/log"))["done_text"] == "完成算法"

        state = ok(second.get("/api/v1/timer"))
        assert state["active"]["title"] == "仍在进行" and len(state["pending"]) == 1
        assert ok(second.get("/api/v1/settings"))["effort_levels"]["normal"]["weight"] == 0.6

        again = ok(second.get(f"{BASE}/export"))
    for table, rows in exported["tables"].items():
        extra = 1 if table in ("plan_versions", "audit_log") else 0
        assert again["tables"][table][: len(rows)] == rows, table
        assert len(again["tables"][table]) == len(rows) + extra, table


def test_recorded_history_is_not_rewritten_by_a_restore_of_older_data(busy_app, conn):
    """Restoring is a deliberate replace, but records in the backup keep their weight snapshots and ids exactly."""
    exported = ok(busy_app.get(f"{BASE}/export"))
    weights = {r["id"]: (r["weight_snapshot"], r["duration_seconds"]) for r in exported["tables"]["records"]}
    ok(busy_app.put("/api/v1/settings", json={"effort_levels": {"deep": {"weight": 0.9}}}))
    ok(busy_app.post(f"{BASE}/restore", json={"backup": exported, "confirm": True}))
    live = {r["id"]: (r["weight_snapshot"], r["duration_seconds"]) for r in raw_tables(conn)["records"]}
    assert live == weights
    assert ok(busy_app.get("/api/v1/settings"))["effort_levels"]["deep"]["weight"] == 1.0
    snapshot_names = [i["name"] for i in ok(busy_app.get(f"{BASE}/list"))["items"]]
    assert len(snapshot_names) == 1
    snapshot = json.loads(
        (busy_app.app.state.cfg.backups_dir / snapshot_names[0]).read_text(encoding="utf-8")
    )
    assert svc.inspect_backup(snapshot)["checksum"] == snapshot["checksum"]
