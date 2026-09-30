"""Domain constants shared by services, routers and tests. Editable *user* data lives in the database, not here."""

from __future__ import annotations

import copy
from typing import Any

APP_NAME = "Learning OS"
APP_VERSION = "0.1.0"
DEFAULT_TIMEZONE = "America/Chicago"

# (key, zh label). One primary category per record/block; no double counting.
CATEGORIES: tuple[tuple[str, str], ...] = (
    ("coding", "编码与算法"),
    ("coursework", "课程作业"),
    ("engineering", "SWE 工程"),
    ("open_source", "开源贡献"),
    ("personal_project", "个人项目"),
    ("ai_application", "AI 应用"),
    ("resume_website", "简历与网站"),
    ("job_search", "求职与申请"),
    ("interview_soft_skills", "面试与表达"),
    ("review", "复盘"),
)
CATEGORY_KEYS: tuple[str, ...] = tuple(k for k, _ in CATEGORIES)
CATEGORY_LABELS: dict[str, str] = dict(CATEGORIES)

# ai_application time is budgeted under personal_project; everything else budgets under itself.
_BUDGET_GROUP_OVERRIDES = {"ai_application": "personal_project"}


def BUDGET_GROUP_OF(category: str) -> str:  # noqa: N802 - name fixed by ARCHITECTURE.md
    return _BUDGET_GROUP_OVERRIDES.get(category, category)


BUDGET_GROUPS: tuple[str, ...] = tuple(k for k in CATEGORY_KEYS if k not in _BUDGET_GROUP_OVERRIDES)

BLOCK_KINDS: tuple[str, ...] = ("work", "class", "break", "flex")
BLOCK_STATUSES: tuple[str, ...] = ("planned", "done", "partial", "skipped", "cancelled")
BLOCK_DEPTHS: tuple[str, ...] = ("deep", "regular")
DAY_TYPES: tuple[str, ...] = ("focus", "class", "recovery")

EFFORT_LEVEL_KEYS: tuple[str, ...] = ("deep", "normal", "low", "rest")
DEFAULT_EFFORT_LEVELS: dict[str, dict[str, Any]] = {
    "deep": {"label": "深度投入", "weight": 1.0},
    "normal": {"label": "普通投入", "weight": 0.5},
    "low": {"label": "低投入", "weight": 0.25},
    "rest": {"label": "休息/纯等待", "weight": 0.0},
}

# Minutes per week per budget group for the seeded template: 35 h in total.
DEFAULT_BUDGET_MINUTES: dict[str, int] = {
    "coding": 450,
    "coursework": 630,
    "engineering": 90,
    "open_source": 180,
    "personal_project": 180,
    "resume_website": 120,
    "job_search": 300,
    "interview_soft_skills": 90,
    "review": 60,
}

# Lower bounds (weighted or raw minutes) of heat levels 2, 3, 4. Level 0 = no effort, level 1 = (0, 60).
HEAT_THRESHOLDS: tuple[int, int, int] = (60, 120, 240)


def heat_level(minutes: float) -> int:
    if minutes <= 0:
        return 0
    level = 1
    for bound in HEAT_THRESHOLDS:
        if minutes >= bound:
            level += 1
    return level


WEEKDAY_KEYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_LABELS: tuple[str, ...] = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
DAY_TYPE_LABELS: dict[str, str] = {"focus": "主攻日", "class": "上课日", "recovery": "恢复日"}
WEEKDAY_DEFAULT_DAY_TYPE: dict[int, str] = {
    0: "focus",
    1: "focus",
    2: "class",
    3: "class",
    4: "focus",
    5: "focus",
    6: "focus",
}

# Request/data limits (ARCHITECTURE.md section 2).
MAX_JSON_BODY_BYTES = 512 * 1024
MAX_PROPOSAL_BYTES = 256 * 1024
MAX_BACKUP_BYTES = 5 * 1024 * 1024
MAX_RANGE_DAYS = 400
MAX_OPERATIONS = 200
MAX_TEXT_LEN = 2000
MAX_TITLE_LEN = 200

DEFAULT_GOALS: dict[str, Any] = {
    "profile": "University of Chicago MPCS 学生，预计 2027 年 12 月毕业",
    "graduation": "2027-12",
    "targets": [
        "第一阶段：拿到 Summer 2027 SWE internship",
        "第二阶段：2027 年 12 月毕业后的 full-time SWE 岗位",
    ],
    "focus_split": {"swe_percent": 90, "ai_application_percent": 10},
    "focus_notes": "量化公司的 SWE 岗位按 SWE 处理，不单独设置 quant research/trading 学习线。",
    "skill_goals": [
        "提高不借助 AI 编程工具的独立编码能力",
        "同时兼顾课程、算法、工程基础、开源贡献、个人项目、简历/网站、求职和面试练习",
    ],
    "constraints": [
        "周三、周四为上课和恢复日，固定课程受保护，不自动塞入额外学习任务",
        "主攻日为周一、周二、周五、周六、周日",
        "可用时间窗口为每天 09:00–21:00，但这不等于 12 小时有效学习",
        "休息和生活时间不计入工作时长，机动容量不是已安排任务",
    ],
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "timezone": DEFAULT_TIMEZONE,
    "effort_levels": DEFAULT_EFFORT_LEVELS,
    "day_window": {"start": "09:00", "end": "21:00"},
    "timer_stale_minutes": 20,
    "include_class_default": True,
    "course_range": {"valid_from": None, "valid_until": None, "confirmed": False},
    "goals": DEFAULT_GOALS,
}


def default_setting(key: str) -> Any:
    """Deep copy of a default so callers can mutate it freely."""
    return copy.deepcopy(DEFAULT_SETTINGS[key])
