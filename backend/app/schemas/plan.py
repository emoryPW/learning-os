"""Result and API models for the plan domain (the request side of an operation lives in schemas/ops.py)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

BlockStatusName = Literal["planned", "done", "partial", "skipped"]


# --------------------------------------------------------------------------- ApplyResult


class ApplyIssue(BaseModel):
    """A blocking problem. Any issue means nothing was (or would be) saved."""

    code: str
    message: str
    hint: str | None = None
    op_index: int | None = None
    path: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class ApplyWarning(BaseModel):
    """A non-blocking finding that still needs the user's explicit acknowledgement (never auto-fixed)."""

    code: str
    message: str
    hint: str | None = None
    date: str | None = None
    ack_required: bool = True


class ChangeItem(BaseModel):
    entity: Literal["block", "template_set", "setting"]
    entity_id: str
    date: str | None = None
    op: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None


class OperationResult(BaseModel):
    index: int
    op: str
    ok: bool
    summary: str
    changes: list[ChangeItem] = Field(default_factory=list)


class DailyLoad(BaseModel):
    """Scheduled work minutes of one date before/after. Class time, flex and breaks are excluded."""

    date: str
    day_type: str
    before_minutes: int
    after_minutes: int
    delta_minutes: int


class LoadSide(BaseModel):
    total_minutes: int
    by_group: dict[str, int]


class WeeklyLoad(BaseModel):
    week_start: str
    before: LoadSide
    after: LoadSide
    delta_minutes: int


class SkippedItem(BaseModel):
    entity: str = "block"
    entity_id: str
    date: str | None = None
    code: str
    message: str


class ApplyResult(BaseModel):
    """What `apply_operations` did (or, with dry_run, would do). `ok` means no blocking issue in `errors`."""

    ok: bool
    dry_run: bool
    new_version: int | None = Field(default=None, description="仅在真正保存后出现；预览时为 null")
    base_version: int = Field(description="执行前的当前计划版本")
    errors: list[ApplyIssue] = Field(default_factory=list)
    warnings: list[ApplyWarning] = Field(default_factory=list)
    needs_ack: list[str] = Field(
        default_factory=list,
        description="尚未被确认的、需要确认的警告代码（等同于 errors 里的 warnings_require_ack）",
    )
    operations: list[OperationResult] = Field(default_factory=list)
    daily_load: list[DailyLoad] = Field(default_factory=list)
    weekly_load: list[WeeklyLoad] = Field(default_factory=list)
    skipped: list[SkippedItem] = Field(default_factory=list)


# --------------------------------------------------------------------------- read models


class BlockOut(BaseModel):
    id: str
    date: str
    start_time: str
    end_time: str
    kind: str
    title: str
    category: str | None = None
    definition_of_done: str | None = None
    depth: str | None = None
    protected: bool
    course_code: str | None = None
    location: str | None = None
    note: str | None = None
    output_link: str | None = None
    status: str
    origin: str
    slot_key: str | None = None
    customized: bool
    duration_minutes: int
    record_count: int = 0


class DayTotals(BaseModel):
    planned_work_minutes: int
    class_minutes: int
    flex_minutes: int
    break_minutes: int


class DayOut(BaseModel):
    date: str
    weekday: int
    weekday_label: str
    day_type: str
    materialized: bool
    plan_version: int
    course_range_confirmed: bool
    blocks: list[BlockOut]
    totals: DayTotals


class GroupTotals(BaseModel):
    scheduled_minutes: int
    target_minutes: int


class WeekTotals(BaseModel):
    work_minutes: int
    class_minutes: int
    flex_minutes: int
    break_minutes: int
    by_group: dict[str, GroupTotals]
    target_total_minutes: int


class WeekOut(BaseModel):
    week_start: str
    week_end: str
    plan_version: int
    course_range_confirmed: bool
    days: list[DayOut]
    totals: WeekTotals
    template_set_id: str | None = None


class CourseRangeOut(BaseModel):
    valid_from: str | None
    valid_until: str | None
    confirmed: bool


class PlanStatusOut(BaseModel):
    initialized: bool
    plan_version: int
    plan_start_date: str | None = None
    weeks: int | None = None
    horizon_end: str | None = None
    course_range: CourseRangeOut
    course_range_confirmed: bool
    timezone: str
    today: str
    undo_available: bool = False
    undo_version: int | None = None


class InitOut(BaseModel):
    start_date: str
    weeks: int
    horizon_end: str
    plan_version: int
    blocks_created: int
    template_set_id: str
    course_range: CourseRangeOut
    course_range_confirmed: bool


class ExtendOut(BaseModel):
    horizon_end: str
    blocks_created: int


class VersionChange(BaseModel):
    seq: int
    entity: str
    entity_id: str
    op: str
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    reason: str | None = None


class VersionOut(BaseModel):
    version: int
    created_at: str
    source: str
    actor: str
    summary: str
    reason: str | None = None
    proposal_id: str | None = None
    undo_of_version: int | None = None
    undone_by_version: int | None = None
    undone: bool
    is_undo: bool
    change_count: int
    changes: list[VersionChange] | None = None


class VersionListOut(BaseModel):
    items: list[VersionOut]
    current_version: int


# --------------------------------------------------------------------------- request bodies


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InitBody(_Body):
    start_date: str = Field(description="计划起始日期 YYYY-MM-DD（建议选周一）")
    weeks: int = Field(default=6, ge=1, le=52, description="计划范围（周）。只是计划范围，不代表学期长度")
    course_valid_from: str | None = Field(
        default=None, description="课程生效开始日期；两个日期都给才视为已确认"
    )
    course_valid_until: str | None = None


class CourseRangeBody(_Body):
    valid_from: str
    valid_until: str
    confirmed: bool = Field(description="是否已确认这两个日期就是课程实际的开始与结束")


class ExtendBody(_Body):
    through_date: str = Field(description="把计划生成到这一天（含）。上限是计划起始日后 400 天")


class OperationsBody(_Body):
    operations: list[dict[str, Any]] = Field(
        min_length=1,
        max_length=200,
        description="计划操作列表：add_block / update_block / cancel_block / update_template，格式见 docs/AGENT_API.md",
    )
    reason: str | None = Field(default=None, max_length=500, description="整批修改的原因（缺省 '手动修改'）")
    acknowledge_warnings: list[str] = Field(
        default_factory=list, max_length=20, description="用户已确认的警告代码，例如 outside_window"
    )
    confirm_protected: bool = Field(default=False, description="仅浏览器：确认修改受保护的固定课程")
    dry_run: bool = Field(default=False, description="只预览，不保存；即使有错误也返回 200 和完整结果")
    base_version: int | None = Field(default=None, ge=0, description="调用方看到的计划版本；过期会被拒绝")


class StatusBody(_Body):
    status: BlockStatusName
    note: str | None = Field(default=None, max_length=500, description="写入审计记录的说明；不会生成投入记录")


class AnnotationsBody(_Body):
    note: str | None = Field(default=None, max_length=2000)
    output_link: str | None = Field(
        default=None, max_length=8000, description="http(s):// 链接；空字符串表示清除（格式规则见 app.links）"
    )


class StablePhaseBody(_Body):
    effective_from: str = Field(description="生效日期（必须晚于今天）")
    acknowledge_warnings: list[str] = Field(default_factory=list, max_length=20)
