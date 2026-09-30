"""User-editable settings and API token rotation (browser only)."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .. import security
from ..db import get_conn, tx
from ..security import Principal
from ..services import audit
from ..services import settings as settings_service

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])


def _reject_explicit_nulls(model: BaseModel) -> None:
    for name in model.model_fields_set:
        if getattr(model, name) is None:
            raise ValueError(f"{name} 不能为 null；不想修改请省略该字段。")


class EffortLevelOut(BaseModel):
    label: str
    weight: float


class DayWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: str
    end: str

    @model_validator(mode="after")
    def _ordered(self) -> DayWindow:
        settings_service.check_day_window(self.start, self.end)
        return self


class CourseRangeOut(BaseModel):
    valid_from: str | None
    valid_until: str | None
    confirmed: bool


class SettingsOut(BaseModel):
    timezone: str
    effort_levels: dict[str, EffortLevelOut]
    day_window: DayWindow
    timer_stale_minutes: int
    include_class_default: bool
    course_range: CourseRangeOut
    goals: dict[str, Any]


class EffortLevelPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str | None = Field(default=None, strict=True)
    weight: float | None = Field(default=None, strict=True, allow_inf_nan=False)

    @field_validator("label")
    @classmethod
    def _label(cls, value: str | None) -> str | None:
        return None if value is None else settings_service.check_label(value)

    @field_validator("weight")
    @classmethod
    def _weight(cls, value: float | None) -> float | None:
        return None if value is None else settings_service.check_weight(value)

    @model_validator(mode="after")
    def _no_nulls(self) -> EffortLevelPatch:
        _reject_explicit_nulls(self)
        return self


class SettingsPatch(BaseModel):
    """Partial update: omitted keys keep their value. `course_range` is deliberately not accepted here."""

    model_config = ConfigDict(extra="forbid")

    timezone: str | None = Field(default=None, strict=True)
    effort_levels: dict[str, EffortLevelPatch] | None = None
    day_window: DayWindow | None = None
    timer_stale_minutes: int | None = Field(default=None, strict=True)
    include_class_default: bool | None = Field(default=None, strict=True)
    goals: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def _course_range_not_here(cls, data: Any) -> Any:
        if isinstance(data, dict) and "course_range" in data:
            raise ValueError(
                "课程生效日期不能在这里修改：请在周计划页使用「课程日期范围」，它会生成计划版本。"
            )
        return data

    @model_validator(mode="after")
    def _no_nulls(self) -> SettingsPatch:
        _reject_explicit_nulls(self)
        return self

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str | None) -> str | None:
        return None if value is None else settings_service.check_timezone(value)

    @field_validator("timer_stale_minutes")
    @classmethod
    def _stale_minutes(cls, value: int | None) -> int | None:
        return None if value is None else settings_service.check_stale_minutes(value)

    @field_validator("effort_levels")
    @classmethod
    def _levels(cls, value: dict[str, EffortLevelPatch] | None) -> dict[str, EffortLevelPatch] | None:
        if value is None:
            return value
        settings_service.check_level_names(value)
        rest = value.get("rest")
        if rest is not None and rest.weight is not None:
            settings_service.check_rest_weight(rest.weight)
        return value

    @field_validator("goals")
    @classmethod
    def _goals(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if value is None else settings_service.check_goals(value)


class TokenRotateOut(BaseModel):
    token: str
    note: str


def _settings_view(conn: sqlite3.Connection) -> SettingsOut:
    return SettingsOut(
        timezone=settings_service.timezone(conn),
        effort_levels={k: EffortLevelOut(**v) for k, v in settings_service.effort_levels(conn).items()},
        day_window=DayWindow(**settings_service.day_window(conn)),
        timer_stale_minutes=settings_service.timer_stale_minutes(conn),
        include_class_default=settings_service.include_class_default(conn),
        course_range=CourseRangeOut(**settings_service.course_range(conn)),
        goals=settings_service.goals(conn),
    )


@router.get("", response_model=SettingsOut, summary="读取设置")
def get_settings(
    conn: sqlite3.Connection = Depends(get_conn), _: Principal = Depends(security.require_browser)
) -> SettingsOut:
    return _settings_view(conn)


@router.put("", response_model=SettingsOut, summary="修改设置（只更新提供的字段）")
def put_settings(
    patch: SettingsPatch,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> SettingsOut:
    with tx(conn):
        if patch.timezone is not None:
            settings_service.set(conn, "timezone", patch.timezone, actor=principal.actor)
        if patch.effort_levels is not None:
            merged = settings_service.effort_levels(conn)
            for key, change in patch.effort_levels.items():
                if change.label is not None:
                    merged[key]["label"] = change.label
                if change.weight is not None:
                    merged[key]["weight"] = float(change.weight)
            merged["rest"]["weight"] = 0.0
            settings_service.set(conn, "effort_levels", merged, actor=principal.actor)
        if patch.day_window is not None:
            settings_service.set(conn, "day_window", patch.day_window.model_dump(), actor=principal.actor)
        if patch.timer_stale_minutes is not None:
            settings_service.set(
                conn, "timer_stale_minutes", patch.timer_stale_minutes, actor=principal.actor
            )
        if patch.include_class_default is not None:
            settings_service.set(
                conn, "include_class_default", patch.include_class_default, actor=principal.actor
            )
        if patch.goals is not None:
            settings_service.set(conn, "goals", patch.goals, actor=principal.actor)
    return _settings_view(conn)


@router.post(
    "/api-token/rotate",
    response_model=TokenRotateOut,
    summary="轮换 API token（新 token 只在本次响应中出现一次）",
)
def rotate_api_token(
    request: Request,
    response: Response,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> TokenRotateOut:
    with tx(conn):
        audit.log(
            conn, "token", "api_token", "rotate", principal.actor, note="API token 已轮换（内容不记录）"
        )
        token = security.rotate_token(request.app.state.cfg)
    response.headers["Cache-Control"] = "no-store"
    return TokenRotateOut(token=token, note="旧 token 已立即失效。请现在保存新 token，它不会再次显示。")
