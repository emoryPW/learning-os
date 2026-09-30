"""The default weekly plan is DATA: seed/default_template.json, loaded into SQLite once, idempotently."""

from __future__ import annotations

import json

import pytest
from plan_helpers import DEFAULT_NOW, DEFAULT_START, count, init_default_plan

from app import constants, timeutil
from app.errors import AppError
from app.services import plan as plan_service
from app.services import template

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

# The spec (CLAUDE.md section 3) written out independently of the JSON file.
FOCUS_WORK = {
    "mon": [
        ("A", "09:00", "10:30", "独立编码 / 算法", "coding", "deep"),
        ("B", "10:45", "12:15", "Intermediate Python 作业", "coursework", "deep"),
        ("C", "13:00", "14:30", "Python 作业与测试", "coursework", "regular"),
        ("D", "14:45", "16:15", "个人网站 / 简历建设", "resume_website", "regular"),
        ("E", "17:00", "18:00", "申请与记录", "job_search", "regular"),
    ],
    "tue": [
        ("A", "09:00", "10:30", "独立编码 / 算法", "coding", "deep"),
        ("B", "10:45", "12:15", "Intermediate Python 作业", "coursework", "deep"),
        ("C", "13:00", "14:30", "数据库作业", "coursework", "regular"),
        ("D", "14:45", "16:15", "SWE 工程专题", "engineering", "regular"),
        ("E1", "17:00", "17:30", "简历 / 网站资料维护", "resume_website", "regular"),
        ("E2", "17:30", "18:00", "申请与记录", "job_search", "regular"),
    ],
    "fri": [
        ("A", "09:00", "10:30", "独立编码 / 算法", "coding", "deep"),
        ("B", "10:45", "12:15", "开源贡献：读代码、复现、核心修改", "open_source", "deep"),
        ("C", "13:00", "14:30", "岗位筛选与精投", "job_search", "regular"),
        ("D", "14:45", "16:15", "开源贡献：测试、PR、处理反馈", "open_source", "regular"),
        ("E", "17:00", "18:00", "申请与定向联系", "job_search", "regular"),
    ],
    "sat": [
        ("A", "09:00", "10:30", "限时编码模拟与复盘", "coding", "deep"),
        ("B", "10:45", "12:15", "个人主项目实现", "personal_project", "deep"),
        ("C", "13:00", "14:30", "主项目测试、发布或 AI 应用评估", "personal_project", "regular"),
        ("D", "14:45", "16:15", "英文项目讲解 / 行为面试模拟", "interview_soft_skills", "regular"),
        ("E", "17:00", "18:00", "申请与跟进", "job_search", "regular"),
    ],
    "sun": [
        ("A", "09:00", "10:30", "Intermediate Python 作业", "coursework", "deep"),
        ("B", "10:45", "12:15", "离散数学作业", "coursework", "deep"),
        ("C", "13:00", "14:30", "数据库 / 数学作业补齐", "coursework", "regular"),
        ("D", "14:45", "16:15", "编码变体与旧题复做", "coding", "regular"),
        ("E", "17:00", "18:00", "周复盘", "review", "regular"),
    ],
}
BREAKS = [
    ("brk1", "10:30", "10:45", "休息"),
    ("brk2", "12:15", "13:00", "午饭 / 休息"),
    ("brk3", "14:30", "14:45", "休息"),
    ("brk4", "16:15", "17:00", "运动 / 生活事务"),
    ("brk5", "18:00", "19:00", "晚饭 / 休息"),
]
CLASSES = {
    "wed-51046": ("wed", "14:00", "17:00", "Intermediate Python Programming", "MPCS 51046", "线上"),
    "wed-53001": ("wed", "17:00", "19:30", "Databases", "MPCS 53001", "线下"),
    "thu-50103": ("thu", "11:00", "13:50", "Discrete Mathematics", "MPCS 50103", "线下"),
}


@pytest.fixture
def seed():
    return template.load_seed()


def slot_map(seed) -> dict[str, dict]:
    return {s["slot_key"]: s for s in seed["slots"]}


def test_seed_file_is_plain_json_data_with_expected_size(seed):
    raw = json.loads(template.SEED_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw["blocks"], list) and len(raw["blocks"]) == 59
    assert len(seed["slots"]) == 59
    assert seed["budget"] == constants.DEFAULT_BUDGET_MINUTES


def test_seed_reproduces_every_focus_work_slot(seed):
    slots = slot_map(seed)
    for day, rows in FOCUS_WORK.items():
        for slot, start, end, title, category, depth in rows:
            got = slots[f"{day}-{slot}"]
            assert (got["weekday"], got["kind"]) == (WEEKDAYS.index(day), "work")
            assert (got["start_time"], got["end_time"]) == (start, end), f"{day}-{slot}"
            assert (got["title"], got["category"], got["depth"]) == (title, category, depth), f"{day}-{slot}"
            assert got["definition_of_done"], f"{day}-{slot} needs a definition of done"
            assert got["protected"] is False


def test_seed_breaks_and_flex_on_every_focus_day(seed):
    slots = slot_map(seed)
    for day in FOCUS_WORK:
        for slot, start, end, title in BREAKS:
            got = slots[f"{day}-{slot}"]
            assert (got["kind"], got["start_time"], got["end_time"], got["title"]) == (
                "break",
                start,
                end,
                title,
            )
            assert got["category"] is None
        flex = slots[f"{day}-flex"]
        assert (flex["kind"], flex["start_time"], flex["end_time"], flex["title"]) == (
            "flex",
            "19:00",
            "21:00",
            "机动容量",
        )
        assert flex["category"] is None


def test_seed_class_blocks_are_protected_with_course_details(seed):
    slots = slot_map(seed)
    for key, (day, start, end, title, code, location) in CLASSES.items():
        got = slots[key]
        assert got["kind"] == "class" and got["protected"] is True
        assert (got["weekday"], got["start_time"], got["end_time"]) == (WEEKDAYS.index(day), start, end)
        assert (got["title"], got["course_code"], got["location"]) == (title, code, location)
        assert got["category"] == "coursework"
    assert "连续" in slots["wed-53001"]["note"] and "Python" in slots["wed-53001"]["note"]


def test_seed_wed_thu_contain_only_class_blocks(seed):
    for weekday in (2, 3):
        kinds = {s["kind"] for s in seed["slots"] if s["weekday"] == weekday}
        assert kinds == {"class"}


def test_seed_weekly_arithmetic_matches_the_spec(seed):
    report = template.budget.template_weekly_report(seed["slots"], seed["budget"])
    assert report["work_minutes"] == 2100
    assert report["class_minutes"] == 500
    assert report["flex_minutes"] == 600
    assert report["break_minutes"] == 5 * 180
    assert report["matches_budget"] is True
    assert all(g["scheduled_minutes"] == g["target_minutes"] for g in report["by_group"].values())


def test_editing_the_seed_file_changes_what_is_loaded(tmp_path):
    """Data-driven: a modified copy of the JSON yields a modified template, no code involved."""
    raw = json.loads(template.SEED_PATH.read_text(encoding="utf-8"))
    for block in raw["blocks"]:
        if block["slot_key"] == "mon-A":
            block["title"] = "我改过的标题"
            block["start_time"] = "08:00"
    copy = tmp_path / "custom.json"
    copy.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    loaded = template.load_seed(copy)
    got = slot_map(loaded)["mon-A"]
    assert (got["title"], got["start_time"]) == ("我改过的标题", "08:00")


@pytest.mark.parametrize(
    "mutate, fragment",
    [
        (lambda b: b[0].update(category="nonsense"), "类别"),
        (lambda b: b[0].update(start_time="9am"), "HH:MM"),
        (lambda b: b[0].update(end_time="08:00"), "晚于"),
        (lambda b: b[1].update(slot_key=b[0]["slot_key"]), "重复"),
        (lambda b: b[0].update(weekday="funday"), "weekday"),
        (lambda b: b[1].update(start_time="09:30"), "重叠"),
    ],
)
def test_malformed_seed_is_reported_not_silently_loaded(tmp_path, mutate, fragment):
    raw = json.loads(template.SEED_PATH.read_text(encoding="utf-8"))
    mutate(raw["blocks"])
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(AppError) as exc:
        template.load_seed(bad)
    assert exc.value.code == "template_seed_invalid"
    assert fragment in exc.value.message


def test_ensure_default_template_is_idempotent(conn):
    first = template.ensure_default_template(conn, DEFAULT_START)
    sets, blocks = count(conn, "template_sets"), count(conn, "template_blocks")
    assert (sets, blocks) == (1, 59)
    for _ in range(3):
        assert template.ensure_default_template(conn, DEFAULT_START) == first
        assert template.ensure_default_template(conn, "2027-01-04") == first
    assert (count(conn, "template_sets"), count(conn, "template_blocks")) == (1, 59)


def test_init_plan_creates_everything_once(conn, freeze):
    freeze(DEFAULT_NOW)
    result = init_default_plan(conn)
    assert result["start_date"] == DEFAULT_START and result["weeks"] == 6
    assert result["horizon_end"] == "2026-11-15"  # the Sunday on/after start + 41 days
    assert result["plan_version"] == 1
    assert result["course_range_confirmed"] is False
    assert count(conn, "template_sets") == 1 and count(conn, "template_blocks") == 59
    # 6 weeks x (5 focus days x 11 blocks + tue extra 1 + 3 class blocks)
    assert count(conn, "plan_blocks") == result["blocks_created"] == 6 * (5 * 11 + 1 + 3)
    version = conn.execute("SELECT * FROM plan_versions").fetchall()
    assert len(version) == 1 and version[0]["source"] == "seed"
    plan = json.loads(conn.execute("SELECT value_json FROM settings WHERE key='plan'").fetchone()[0])
    assert plan == {"start_date": DEFAULT_START, "weeks": 6, "horizon_end": "2026-11-15"}


def test_second_init_is_a_409_and_changes_nothing(conn, freeze):
    freeze(DEFAULT_NOW)
    init_default_plan(conn)
    before = (count(conn, "plan_blocks"), count(conn, "template_blocks"), count(conn, "plan_versions"))
    with pytest.raises(AppError) as exc:
        plan_service.init_plan(conn, "2027-01-04", 8)
    assert exc.value.code == "already_initialized" and exc.value.status == 409
    assert before == (
        count(conn, "plan_blocks"),
        count(conn, "template_blocks"),
        count(conn, "plan_versions"),
    )


def test_restart_does_not_duplicate_the_template(cfg, freeze):
    from app.db import connect
    from app.main import create_app

    freeze(DEFAULT_NOW)
    create_app(cfg)
    with_conn = connect(cfg.db_path)
    try:
        init_default_plan(with_conn)
        counts = (
            count(with_conn, "template_sets"),
            count(with_conn, "template_blocks"),
            count(with_conn, "plan_blocks"),
        )
    finally:
        with_conn.close()
    create_app(cfg)  # a restart runs migrations again and must not seed anything
    again = connect(cfg.db_path)
    try:
        template.ensure_default_template(again, DEFAULT_START)
        assert counts == (
            count(again, "template_sets"),
            count(again, "template_blocks"),
            count(again, "plan_blocks"),
        )
    finally:
        again.close()


def test_horizon_is_the_sunday_on_or_after_start_plus_weeks(conn, freeze):
    freeze(DEFAULT_NOW)
    # Wednesday start, 2 weeks: 2026-10-07 + 13 days = Tue 2026-10-20 -> Sunday 2026-10-25
    result = init_default_plan(conn, start="2026-10-07", weeks=2)
    assert result["horizon_end"] == "2026-10-25"
    assert timeutil.weekday_of(result["horizon_end"]) == 6
    first = conn.execute("SELECT MIN(date) FROM plan_blocks").fetchone()[0]
    assert first == "2026-10-07", "never generates blocks before the plan start"


def test_init_with_confirmed_course_range_limits_class_blocks(conn, freeze):
    freeze(DEFAULT_NOW)
    result = init_default_plan(
        conn, course_range={"valid_from": "2026-10-05", "valid_until": "2026-10-16", "confirmed": True}
    )
    assert result["course_range_confirmed"] is True
    dates = [
        r[0] for r in conn.execute("SELECT DISTINCT date FROM plan_blocks WHERE kind='class' ORDER BY date")
    ]
    assert dates == ["2026-10-07", "2026-10-08", "2026-10-14", "2026-10-15"]


def test_init_with_half_a_course_range_is_rejected(conn, freeze):
    freeze(DEFAULT_NOW)
    with pytest.raises(AppError) as exc:
        init_default_plan(conn, course_range={"valid_from": "2026-10-05"})
    assert exc.value.code == "invalid_range"
    assert count(conn, "plan_blocks") == 0 and count(conn, "plan_versions") == 0, "failed init leaves nothing"


@pytest.mark.parametrize("weeks", [0, 53, True, "6"])
def test_init_rejects_bad_week_counts(conn, weeks):
    with pytest.raises(AppError) as exc:
        plan_service.init_plan(conn, DEFAULT_START, weeks)
    assert exc.value.code == "invalid_weeks"
