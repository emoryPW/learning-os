"""Request/response models for /api/v1/records (also reused by the timer confirm form)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from ..constants import MAX_TEXT_LEN, MAX_TITLE_LEN

MAX_SEGMENTS = 50
MAX_TAGS = 10
MAX_TAG_LEN = 30

Tag = Annotated[str, Field(min_length=1, max_length=MAX_TAG_LEN)]


class SegmentIn(BaseModel):
    """One active interval in UTC (ISO-8601 with 'Z' or an offset)."""

    model_config = ConfigDict(extra="forbid")

    start_utc: str = Field(max_length=40)
    end_utc: str = Field(max_length=40)


class TimeInput(BaseModel):
    """Either local wall-clock input (date + start_time + end_time [+ end_date, fold]) or explicit UTC segments."""

    model_config = ConfigDict(extra="forbid")

    date: str | None = Field(default=None, max_length=10)
    start_time: str | None = Field(default=None, max_length=5)
    end_time: str | None = Field(default=None, max_length=5)
    end_date: str | None = Field(default=None, max_length=10)
    fold: Literal[0, 1] | None = None
    end_fold: Literal[0, 1] | None = None
    segments: list[SegmentIn] | None = Field(default=None, max_length=MAX_SEGMENTS)

    @model_validator(mode="after")
    def _time_mode(self) -> TimeInput:
        local = (self.date, self.start_time, self.end_time)
        given = [v is not None for v in local]
        if any(given) and not all(given):
            raise ValueError("按本地时间输入时，date、start_time、end_time 需要同时提供。")
        if (self.end_date is not None or self.fold is not None or self.end_fold is not None) and not all(
            given
        ):
            raise ValueError("end_date、fold、end_fold 只能与 date、start_time、end_time 一起使用。")
        if self.segments is not None:
            if any(given):
                raise ValueError("不能同时提供本地时间（date/start_time/end_time）和 segments。")
            if not self.segments:
                raise ValueError("segments 不能为空。")
        return self

    @property
    def has_time_input(self) -> bool:
        return self.segments is not None or self.date is not None


class RecordContent(BaseModel):
    """Descriptive fields shared by create / patch / timer-confirm. Omitted fields are 'not provided'."""

    model_config = ConfigDict(extra="forbid")

    category: str | None = Field(default=None, max_length=40)
    block_id: str | None = Field(default=None, max_length=80)
    title: str | None = Field(default=None, max_length=MAX_TITLE_LEN)
    tags: list[Tag] | None = Field(default=None, max_length=MAX_TAGS)
    note: str | None = Field(default=None, max_length=MAX_TEXT_LEN)
    # Generous transport cap; the real length/format rule lives in app.links so every path reports the same error.
    output_link: str | None = Field(default=None, max_length=4 * MAX_TEXT_LEN)
    is_class: StrictBool | None = None


class RecordCreate(RecordContent, TimeInput):
    level: str = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def _needs_time(self) -> RecordCreate:
        if not self.has_time_input:
            raise ValueError("需要提供 date、start_time、end_time（本地时间），或 segments（UTC 时间段）。")
        return self


_PATCH_NOT_NULL = (
    "category",
    "level",
    "tags",
    "is_class",
    "date",
    "start_time",
    "end_time",
    "end_date",
    "fold",
    "end_fold",
    "segments",
)


class RecordPatch(RecordContent, TimeInput):
    """PATCH semantics: only provided fields change. block_id/title/note/output_link accept an explicit null."""

    level: str | None = Field(default=None, min_length=1, max_length=20)

    @model_validator(mode="after")
    def _no_bad_nulls(self) -> RecordPatch:
        for name in self.model_fields_set:
            if name in _PATCH_NOT_NULL and getattr(self, name) is None:
                raise ValueError(f"{name} 不能为 null；不想修改请省略该字段。")
        return self


class RecordDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: bool = False


class SegmentOut(BaseModel):
    start_utc: str
    end_utc: str
    seconds: float


class DayPartOut(BaseModel):
    date: str
    seconds: float
    raw_seconds: float
    effort_seconds: float


class LocalPointOut(BaseModel):
    """A stored instant shown as local wall-clock time; `fold` is set only when that local time is ambiguous."""

    date: str
    time: str
    fold: int | None = None


class RecordOut(BaseModel):
    id: str
    block_id: str | None
    block_title: str | None
    timer_id: str | None
    category: str
    title: str | None
    tags: list[str]
    level: str
    weight_snapshot: float
    start_utc: str
    end_utc: str
    duration_seconds: float
    raw_seconds: float
    effort_seconds: float
    source: Literal["timer", "manual"]
    is_class: bool
    note: str | None
    output_link: str | None
    created_at: str
    updated_at: str
    deleted_at: str | None
    segments: list[SegmentOut]
    day_parts: list[DayPartOut]
    local_start: LocalPointOut
    local_end: LocalPointOut


class RecordListOut(BaseModel):
    items: list[RecordOut]


class AuditRowOut(BaseModel):
    id: int
    ts: str
    entity: str
    entity_id: str
    action: str
    actor: str
    before: Any = None
    after: Any = None
    note: str | None = None


class AuditTrailOut(BaseModel):
    items: list[AuditRowOut]
