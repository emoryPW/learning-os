"""Demo seed (app/demo.py): isolated, idempotent, and built only from the real services (real SQLite, no mocks)."""

from __future__ import annotations

import math
from collections.abc import Iterator
from pathlib import Path

import pytest

from app import cli, demo, timeutil
from app.config import Config
from app.db import connect, migrate
from app.errors import AppError
from app.services import effort, planread, records
from app.services import plan as plan_service

NOW = "2026-09-29T17:00:00Z"  # a Tuesday, 12:00 in Chicago


def _demo_cfg(tmp_path: Path, name: str = "demo", flag: bool = True) -> Config:
    return Config(data_dir=tmp_path / name, port=8765, demo=flag, static_dir=tmp_path / "no-static-dir")


@pytest.fixture
def demo_cfg(tmp_path: Path) -> Config:
    return _demo_cfg(tmp_path)


@pytest.fixture
def demo_conn(demo_cfg: Config) -> Iterator:
    demo_cfg.data_dir.mkdir(parents=True)
    connection = connect(demo_cfg.db_path)
    migrate(connection)
    yield connection
    connection.close()


def _counts(conn) -> tuple[int, ...]:
    return tuple(
        conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("records", "record_segments", "plan_blocks", "plan_versions", "day_logs", "audit_log")
    )


def test_seed_creates_a_plan_and_past_records_once(demo_cfg, demo_conn, freeze):
    freeze(NOW)
    first = demo.seed(demo_cfg, demo_conn)
    assert first["seeded"] is True
    assert first["records"] > 100 and first["day_logs"] > 0
    assert first["start_date"] == "2026-07-20" and first["through"] == "2026-09-28"
    status = plan_service.get_status(demo_conn)
    assert status["initialized"] and status["plan_start_date"] == "2026-07-20"
    assert planread.list_blocks(demo_conn, "2026-10-12", "2026-10-12"), "the next weeks are planned too"

    before = _counts(demo_conn)
    second = demo.seed(demo_cfg, demo_conn)
    assert second["seeded"] is False and second["reason"] == "already_seeded"
    assert second["records"] == first["records"]
    assert _counts(demo_conn) == before


def test_seed_never_touches_a_demo_database_that_already_has_data(demo_cfg, demo_conn, freeze):
    freeze(NOW)
    plan_service.init_plan(demo_conn, "2026-09-28")
    before = _counts(demo_conn)
    result = demo.seed(demo_cfg, demo_conn)
    assert result == {"seeded": False, "reason": "not_empty"}
    assert _counts(demo_conn) == before


@pytest.mark.parametrize(
    ("name", "flag"),
    [("data", False), ("data", True), ("demo", False)],
    ids=["real-config", "demo-flag-but-other-dir", "demo-dir-but-no-flag"],
)
def test_seed_refuses_anything_but_the_demo_data_dir(tmp_path, name, flag, freeze):
    freeze(NOW)
    cfg = _demo_cfg(tmp_path, name, flag)
    cfg.data_dir.mkdir(parents=True)
    conn = connect(cfg.db_path)
    migrate(conn)
    try:
        with pytest.raises(AppError) as err:
            demo.seed(cfg, conn)
        assert err.value.code == "demo_only"
        assert _counts(conn) == (0, 0, 0, 0, 0, 0)
    finally:
        conn.close()


def test_seed_refuses_on_the_default_test_config(cfg, conn):
    with pytest.raises(AppError) as err:
        demo.seed(cfg, conn)
    assert err.value.code == "demo_only"
    assert not planread.list_blocks(conn, "2000-01-01", "2200-01-01")


def test_seeded_totals_agree_with_the_effort_service(demo_cfg, demo_conn, freeze):
    freeze(NOW)
    result = demo.seed(demo_cfg, demo_conn)
    rows = demo_conn.execute(
        "SELECT duration_seconds, weight_snapshot, level, note, tags_json, end_utc FROM records"
    ).fetchall()
    assert len(rows) == result["records"]
    raw = math.fsum(r["duration_seconds"] for r in rows)
    weighted = math.fsum(r["duration_seconds"] * r["weight_snapshot"] for r in rows)

    summary = effort.summary(demo_conn, result["start_date"], "2026-10-04", include_class=True)
    assert summary["totals"]["record_count"] == result["records"]
    assert summary["totals"]["raw_seconds"] == pytest.approx(raw)
    assert summary["totals"]["effort_seconds"] == pytest.approx(weighted)
    assert math.fsum(d["raw_seconds"] for d in summary["days"]) == pytest.approx(raw)

    weights = {"deep": 1.0, "normal": 0.5, "low": 0.25}
    now = timeutil.parse_utc(NOW)
    for row in rows:
        assert row["weight_snapshot"] == weights[row["level"]]
        assert row["note"] == demo.DEMO_NOTE and demo.DEMO_TAG in row["tags_json"]
        assert timeutil.parse_utc(row["end_utc"]) <= now
    assert all(d["raw_seconds"] == 0 for d in summary["days"] if d["date"] >= "2026-09-29"), (
        "no future records"
    )


def test_class_days_are_lighter_and_class_time_is_marked(demo_cfg, demo_conn, freeze):
    freeze(NOW)
    result = demo.seed(demo_cfg, demo_conn)
    summary = effort.summary(demo_conn, result["start_date"], result["through"], include_class=True)
    without_class = effort.summary(demo_conn, result["start_date"], result["through"], include_class=False)
    by_type: dict[str, list[float]] = {"focus": [], "class": []}
    for day in without_class["days"]:
        by_type[planread.day_type(demo_conn, day["date"])].append(day["raw_seconds"])
    # Outside class time, Wednesday/Thursday get at most a short review: no study tasks are piled onto them.
    assert max(by_type["class"]) <= 40 * 60 < sum(by_type["focus"]) / len(by_type["focus"])
    assert 0 in by_type["focus"], "some rest days stay empty instead of being filled with fake effort"

    classes = demo_conn.execute(
        "SELECT r.is_class, b.kind FROM records r JOIN plan_blocks b ON b.id = r.block_id WHERE b.kind = 'class'"
    ).fetchall()
    assert classes and all(r["is_class"] == 1 for r in classes)
    assert without_class["totals"]["raw_seconds"] < summary["totals"]["raw_seconds"]


def test_marking_blocks_done_in_the_seed_does_not_invent_time(demo_cfg, demo_conn, freeze):
    freeze(NOW)
    demo.seed(demo_cfg, demo_conn)
    done_without_record = demo_conn.execute(
        "SELECT COUNT(*) FROM plan_blocks b WHERE b.status IN ('done', 'partial') "
        "AND NOT EXISTS (SELECT 1 FROM records r WHERE r.block_id = b.id)"
    ).fetchone()[0]
    assert done_without_record == 0
    linked = demo_conn.execute(
        "SELECT r.start_utc, b.date FROM records r JOIN plan_blocks b ON b.id = r.block_id"
    ).fetchall()
    for row in linked:
        local = timeutil.utc_to_local(timeutil.parse_utc(row["start_utc"]), "America/Chicago")
        assert local.date().isoformat() == row["date"]


def test_seed_across_the_dst_change_goes_through_normal_validation(demo_cfg, demo_conn, freeze):
    freeze("2026-11-20T18:00:00Z")  # the 10 weeks include 2026-11-01, when Chicago leaves daylight time
    result = demo.seed(demo_cfg, demo_conn)
    assert result["seeded"] and result["start_date"] <= "2026-11-01" <= result["through"]
    summary = effort.summary(demo_conn, result["start_date"], result["through"], include_class=True)
    assert summary["totals"]["record_count"] == result["records"]
    # A record is still rejected when it overlaps a seeded one: the seed used the real rules, not raw inserts.
    first = demo_conn.execute("SELECT start_utc, end_utc FROM records ORDER BY start_utc LIMIT 1").fetchone()
    with pytest.raises(AppError) as err:
        records.create_manual(
            demo_conn,
            {
                "segments": [{"start_utc": first["start_utc"], "end_utc": first["end_utc"]}],
                "level": "deep",
                "category": "coding",
            },
        )
    assert err.value.code == "record_overlap"


def test_bad_week_count_is_refused(demo_cfg, demo_conn):
    for weeks in (0, 27, True):
        with pytest.raises(AppError) as err:
            demo.seed(demo_cfg, demo_conn, weeks=weeks)
        assert err.value.code == "invalid_weeks"
    assert _counts(demo_conn) == (0, 0, 0, 0, 0, 0)


def test_cli_demo_seed_only_writes_under_the_demo_dir(tmp_path, monkeypatch, capsys, freeze):
    freeze(NOW)
    monkeypatch.delenv("LEARNING_OS_DEMO", raising=False)
    root = tmp_path / "data"
    assert cli.main(["--data-dir", str(root), "demo-seed"]) == cli.EXIT_REFUSED
    assert "demo_only" in capsys.readouterr().err
    assert not root.exists(), "a refused seed creates nothing"

    monkeypatch.setenv("LEARNING_OS_DEMO", "1")
    assert cli.main(["--data-dir", str(root), "demo-seed", "--weeks", "2"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "已生成演示数据" in out and "演示数据" in out
    assert (root / "demo" / "learning_os.sqlite3").is_file()
    assert not (root / "learning_os.sqlite3").exists(), "the real database path stays untouched"
    assert (root / "demo").stat().st_mode & 0o777 == 0o700
    assert (root / "demo" / "learning_os.sqlite3").stat().st_mode & 0o777 == 0o600

    assert cli.main(["--data-dir", str(root), "demo-seed"]) == cli.EXIT_OK
    assert "没有重复生成" in capsys.readouterr().out
