"""Response models for /api/v1/effort."""

from __future__ import annotations

from pydantic import BaseModel

from .records import LocalPointOut


class CategoryEffortOut(BaseModel):
    raw_seconds: float
    effort_seconds: float


class EffortDayOut(BaseModel):
    date: str
    raw_seconds: float
    effort_seconds: float
    by_category: dict[str, CategoryEffortOut]
    record_count: int
    planned_work_minutes: int
    planned_class_minutes: int
    blocks_done: int
    blocks_partial: int
    blocks_skipped: int
    day_type: str
    is_rest_day: bool
    is_future: bool
    has_review: bool


class EffortTotalsOut(BaseModel):
    raw_seconds: float
    effort_seconds: float
    by_category: dict[str, CategoryEffortOut]
    record_count: int
    active_days: int
    planned_work_minutes: int
    planned_class_minutes: int
    blocks_done: int
    blocks_partial: int
    blocks_skipped: int


class EffortSummaryOut(BaseModel):
    start: str
    end: str
    timezone: str
    include_class: bool
    category: str | None
    days: list[EffortDayOut]
    totals: EffortTotalsOut


class DetailBlockOut(BaseModel):
    id: str
    date: str
    start_time: str
    end_time: str
    kind: str
    title: str
    category: str | None
    definition_of_done: str | None
    status: str
    protected: bool
    duration_minutes: int
    actual_seconds: float
    effort_seconds: float
    record_count: int


class DetailRecordOut(BaseModel):
    id: str
    block_id: str | None
    block_title: str | None
    title: str | None
    category: str
    level: str
    weight_snapshot: float
    source: str
    is_class: bool
    tags: list[str]
    note: str | None
    output_link: str | None
    start_utc: str
    end_utc: str
    local_start: LocalPointOut
    local_end: LocalPointOut
    seconds: float
    raw_seconds: float
    effort_seconds: float
    counted: bool


class DetailReviewOut(BaseModel):
    done_text: str
    blocked_text: str
    tomorrow_text: str
    focus_block_ids: list[str]
    has_review: bool


class DetailTotalsOut(BaseModel):
    raw_seconds: float
    effort_seconds: float
    record_count: int
    planned_work_minutes: int
    planned_class_minutes: int
    flex_minutes: int
    blocks_done: int
    blocks_partial: int
    blocks_skipped: int


class EffortDayDetailOut(BaseModel):
    date: str
    weekday: int
    weekday_label: str
    timezone: str
    day_type: str
    day_type_label: str
    is_rest_day: bool
    is_future: bool
    include_class: bool
    plan_blocks: list[DetailBlockOut]
    records: list[DetailRecordOut]
    by_category: dict[str, CategoryEffortOut]
    completed_blocks: list[DetailBlockOut]
    partial_blocks: list[DetailBlockOut]
    review: DetailReviewOut
    totals: DetailTotalsOut
