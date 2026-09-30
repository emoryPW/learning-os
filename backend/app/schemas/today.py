"""Models for the day log (/days/{date}/log) and the composite /today view."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..constants import MAX_TEXT_LEN
from .timer import TimerOut

MAX_FOCUS_BLOCKS = 3


class DayLogIn(BaseModel):
    """Partial update: omitted fields keep their value; an explicit null (or empty text) clears a field."""

    model_config = ConfigDict(extra="forbid")

    done_text: str | None = Field(default=None, max_length=MAX_TEXT_LEN)
    blocked_text: str | None = Field(default=None, max_length=MAX_TEXT_LEN)
    tomorrow_text: str | None = Field(default=None, max_length=MAX_TEXT_LEN)
    focus_block_ids: list[str] | None = Field(default=None, max_length=MAX_FOCUS_BLOCKS)
    day_type_override: Literal["focus", "class", "recovery"] | None = None


class DayLogOut(BaseModel):
    date: str
    done_text: str
    blocked_text: str
    tomorrow_text: str
    focus_block_ids: list[str]
    day_type_override: str | None
    exists: bool
    updated_at: str | None


class TodayBlockOut(BaseModel):
    id: str
    date: str
    start_time: str
    end_time: str
    kind: str
    title: str
    category: str | None
    definition_of_done: str | None
    depth: str | None
    protected: bool
    course_code: str | None
    location: str | None
    note: str | None
    output_link: str | None
    status: str
    origin: str
    slot_key: str | None
    customized: bool
    duration_minutes: int
    actual_seconds: float
    effort_seconds: float
    record_count: int


class TodayTotalsOut(BaseModel):
    planned_work_minutes: int
    planned_class_minutes: int
    flex_minutes: int
    actual_raw_seconds: float
    actual_effort_seconds: float


class TodayOut(BaseModel):
    date: str
    weekday: int
    weekday_label: str
    day_type: str
    day_type_label: str
    timezone: str
    local_time: str
    server_now: str
    initialized: bool
    plan_version: int
    course_range_confirmed: bool
    include_class: bool
    blocks: list[TodayBlockOut]
    current_block_id: str | None
    next_block_id: str | None
    focus_block_ids: list[str]
    totals: TodayTotalsOut
    unfinished_block_ids: list[str]
    active_timer: TimerOut | None
    pending_timers: list[TimerOut]
    log: DayLogOut
