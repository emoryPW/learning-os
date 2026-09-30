"""Request/response models for /api/v1/timer."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..constants import MAX_TITLE_LEN
from .records import RecordContent, RecordOut, TimeInput


class TimerStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    block_id: str | None = Field(default=None, max_length=80)
    category: str | None = Field(default=None, max_length=40)
    title: str | None = Field(default=None, max_length=MAX_TITLE_LEN)


class TimerConfirm(RecordContent, TimeInput):
    """Editable confirmation form of a stopped timer. Without explicit time input the draft segments are used."""

    level: str = Field(min_length=1, max_length=20)


class TimerSegmentOut(BaseModel):
    start_utc: str
    end_utc: str | None
    seconds: float


class UncertainOut(BaseModel):
    start_utc: str
    end_utc: str
    seconds: float


class TimerOut(BaseModel):
    id: str
    status: Literal["running", "paused", "pending", "confirmed", "discarded"]
    block_id: str | None
    block_title: str | None
    category: str | None
    title: str | None
    started_utc: str
    stopped_utc: str | None
    last_seen_utc: str
    segments: list[TimerSegmentOut]
    elapsed_seconds: float
    open_since_utc: str | None
    stale: bool
    uncertain: UncertainOut | None
    record_id: str | None


class TimerStateOut(BaseModel):
    active: TimerOut | None
    pending: list[TimerOut]
    server_now: str
    stale_minutes: int


class TimerActionOut(TimerStateOut):
    timer: TimerOut | None


class TimerConfirmOut(TimerActionOut):
    record: RecordOut
