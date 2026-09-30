"""Isolated demo data for scripts/demo.sh: a real plan plus ~10 weeks of plausible, clearly labelled PAST records.

Hard guard: runs only when cfg.demo is set AND the data directory is named 'demo' (LEARNING_OS_DEMO=1 puts the data
in <data>/demo), so the real database can never receive demo rows. Everything goes through the real services (plan
init, manual records, block status, day logs): validation, overlap checks, weight snapshots and audit rows are exactly
what real use produces. Every record carries the note DEMO_NOTE and the tag DEMO_TAG; nothing is dated today or later.

Idempotent: the settings key MARKER_KEY is written in the same transaction as the data, and a database that already
holds a plan or records is never touched (seed() then reports seeded=False).
"""

from __future__ import annotations

import random
import sqlite3
from typing import Any

from . import db, timeutil
from .config import Config
from .errors import AppError
from .services import daylog, planread, records
from .services import plan as plan_service
from .services import settings as settings_service

DEMO_DIR_NAME = "demo"
DEMO_NOTE = "演示数据"
DEMO_TAG = "演示"
DEMO_ACTOR = "demo"
MARKER_KEY = "demo_seed"
DEFAULT_WEEKS = 10
MAX_WEEKS = 26

# Chance that a planned work block was actually worked on = week intensity (cycled) x a per-day factor, so the
# heatmap shows ordinary variation: lighter weeks, half days, a few full days.
_WEEK_INTENSITY = (0.85, 0.7, 0.95, 0.55, 0.8, 0.9, 0.65, 1.0, 0.75, 0.9)
_DAY_FACTOR = (0.3, 0.55, 0.75, 0.9, 1.0)
_BLOCKED = (
    "限时题超时，边界条件没想清楚。",
    "数据库作业的 JOIN 写法不熟，查了很久文档。",
    "开源项目本地环境搭了半天。",
    "下午注意力不集中，休息后好一些。",
    "简历 bullet 量化不够，还没改完。",
)
_TOMORROW = (
    "先做一道中等难度题，不看提示。",
    "把 Python 作业的测试补齐。",
    "给开源 PR 回复 review 意见。",
    "投递 3 个筛选过的岗位。",
    "完成一次英文项目讲解录音。",
)


def ensure_demo_config(cfg: Config) -> None:
    """Refuse unless this is unmistakably the isolated demo data directory."""
    if not cfg.demo or cfg.data_dir.name != DEMO_DIR_NAME:
        raise AppError(
            "demo_only",
            "演示数据只能写入演示数据目录，已拒绝。",
            "请用 scripts/demo.sh（或设置 LEARNING_OS_DEMO=1）启动演示模式；真实数据库永远不会被写入演示数据。",
            status=409,
            details={"data_dir": str(cfg.data_dir), "demo": cfg.demo},
        )


def _is_empty(conn: sqlite3.Connection) -> bool:
    has_records = conn.execute("SELECT 1 FROM records LIMIT 1").fetchone() is not None
    return not settings_service.has(conn, "plan") and not has_records


def _minutes(hhmm: str) -> int:
    return timeutil.minutes_of_day(hhmm)


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _add(conn: sqlite3.Connection, date: str, start: int, end: int, level: str, **content: Any) -> float:
    record = records.create_manual(
        conn,
        {
            "date": date,
            "start_time": _hhmm(start),
            "end_time": _hhmm(end),
            "level": level,
            "note": DEMO_NOTE,
            "tags": [DEMO_TAG],
            **content,
        },
        actor=DEMO_ACTOR,
    )
    return float(record["duration_seconds"])


def _work_level(rng: random.Random, depth: str | None) -> str:
    roll = rng.random()
    if depth == "deep":
        return "deep" if roll < 0.75 else "normal"
    return "normal" if roll < 0.7 else ("low" if roll < 0.9 else "deep")


def _seed_focus_day(conn: sqlite3.Connection, date: str, rng: random.Random, intensity: float) -> list[dict]:
    """Work blocks of a focus day: most are worked (shorter than planned), some skipped or left open."""
    worked: list[dict] = []
    for block in planread.list_blocks(conn, date, date):
        if block["kind"] != "work":
            continue
        if rng.random() > intensity:
            if rng.random() < 0.5:
                plan_service.set_block_status(conn, block["id"], "skipped", actor=DEMO_ACTOR)
            continue
        start, end = _minutes(block["start_time"]), _minutes(block["end_time"])
        begin = start + rng.choice((0, 0, 5, 10))
        finish = max(begin + 15, end - rng.choice((0, 5, 10, 20, 30)))
        _add(
            conn,
            date,
            begin,
            finish,
            _work_level(rng, block["depth"]),
            block_id=block["id"],
            category=block["category"],
            title=block["title"],
        )
        full = (finish - begin) >= 0.8 * (end - start)
        status = "done" if full and rng.random() < 0.85 else "partial"
        plan_service.set_block_status(conn, block["id"], status, actor=DEMO_ACTOR)
        worked.append(block)
    if worked and rng.random() < 0.15:
        # Unplanned work in the evening flex capacity (no block): e.g. an interview that came up.
        _add(
            conn,
            date,
            _minutes("19:15"),
            _minutes("20:00"),
            "normal",
            category="coding",
            title="临时：准备突然收到的面试",
        )
    return worked


def _seed_class_day(conn: sqlite3.Connection, date: str, rng: random.Random) -> list[dict]:
    """Class / recovery days stay light: attended classes (confirmed class time) and sometimes a short review."""
    attended: list[dict] = []
    classes = [b for b in planread.list_blocks(conn, date, date) if b["kind"] == "class"]
    for block in classes:
        if rng.random() < 0.92:
            _add(
                conn,
                date,
                _minutes(block["start_time"]),
                _minutes(block["end_time"]),
                "normal",
                block_id=block["id"],
                category=block["category"],
                title=block["title"],
            )
            plan_service.set_block_status(conn, block["id"], "done", actor=DEMO_ACTOR)
            attended.append(block)
    if rng.random() < 0.3:
        busy = [(_minutes(b["start_time"]), _minutes(b["end_time"])) for b in classes]
        start = _minutes("09:30")
        if any(s < start + 40 and start < e for s, e in busy):
            start = _minutes("20:00")
        _add(conn, date, start, start + 40, "low", category="coursework", title="复习课堂笔记")
    return attended


def _seed_review(conn: sqlite3.Connection, date: str, rng: random.Random, blocks: list[dict]) -> bool:
    if not blocks or rng.random() > 0.4:
        return False
    names = "、".join(b["title"] for b in blocks[:2])
    daylog.put_log(
        conn,
        date,
        {
            "done_text": f"{DEMO_NOTE}：完成了{names}。",
            "blocked_text": f"{DEMO_NOTE}：{rng.choice(_BLOCKED)}",
            "tomorrow_text": f"{DEMO_NOTE}：{rng.choice(_TOMORROW)}",
            "focus_block_ids": [b["id"] for b in blocks[:2]],
        },
        actor=DEMO_ACTOR,
    )
    return True


def seed(cfg: Config, conn: sqlite3.Connection, weeks: int = DEFAULT_WEEKS) -> dict[str, Any]:
    """Seed the demo database once. Returns {"seeded": bool, ...counts}; a second call changes nothing."""
    ensure_demo_config(cfg)
    if isinstance(weeks, bool) or not isinstance(weeks, int) or not 1 <= weeks <= MAX_WEEKS:
        raise AppError(
            "invalid_weeks",
            f"演示数据的周数必须是 1 到 {MAX_WEEKS} 之间的整数。",
            "默认是 10 周。",
            status=422,
        )
    if settings_service.has(conn, MARKER_KEY):
        return {"seeded": False, "reason": "already_seeded", **settings_service.get(conn, MARKER_KEY)}
    if not _is_empty(conn):
        return {"seeded": False, "reason": "not_empty"}

    tzname = settings_service.timezone(conn)
    today = timeutil.local_today(tzname)
    start = timeutil.add_days(timeutil.week_start(today), -7 * weeks)
    counts = {"records": 0, "day_logs": 0}
    with db.tx(conn):
        plan_service.init_plan(conn, start, weeks=weeks + 2)
        plan_service.ensure_materialized(conn, today, timeutil.add_days(today, 14))
        for index, date in enumerate(timeutil.daterange(start, timeutil.add_days(today, -1))):
            rng = random.Random(f"learning-os-demo:{date}")
            before = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
            if planread.day_type(conn, date) == "focus":
                if rng.random() < 0.08:  # a full rest day now and then: nothing recorded, nothing fabricated
                    continue
                week = _WEEK_INTENSITY[(index // 7) % len(_WEEK_INTENSITY)]
                blocks = _seed_focus_day(conn, date, rng, week * rng.choice(_DAY_FACTOR))
            else:
                blocks = _seed_class_day(conn, date, rng)
            counts["records"] += conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] - before
            counts["day_logs"] += int(_seed_review(conn, date, rng, blocks))
        marker = {"start_date": start, "through": timeutil.add_days(today, -1), **counts}
        settings_service.set(conn, MARKER_KEY, marker, actor=DEMO_ACTOR)
    return {"seeded": True, **marker}
