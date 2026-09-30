"""AI collaboration channel models: the proposal document, the exported context document and the API bodies.

`Proposal` is the ONLY document an external AI may hand back. It carries the same operation models as the web UI
(schemas/ops.py, `extra="forbid"`), so a privilege flag such as `override` can never be accepted. The JSON Schemas
in schemas/proposal.schema.json and schemas/context.schema.json are generated from these classes
(`python -m app.cli schemas --out schemas`) and a test fails when the committed files drift.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from ..constants import MAX_OPERATIONS, MAX_RANGE_DAYS
from ..timeutil import parse_date
from .ops import LocalDate, Operation
from .plan import (
    ApplyIssue,
    ApplyResult,
    ApplyWarning,
    ChangeItem,
    DailyLoad,
    SkippedItem,
    WeeklyLoad,
)

SCHEMA_VERSION = "1.0"
JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
UUID_PATTERN = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
MAX_SUMMARY_LEN = 500
MAX_CONTEXT_DAYS = 90

# The exact prompt the "复制调整计划提示词" button and GET /api/v1/ai/prompt hand out.
AI_PROMPT = (
    "以下是我的最新学习计划、最近执行摘要和允许修改的范围。"
    "请根据我的新要求生成符合附带 schema 的计划调整提案。"
    "保持固定课程、休息约束和历史记录不变。"
    "只能使用上下文里的真实 ID。"
    "不要虚构 effort，不要直接覆盖整个计划。"
    "返回简短调整说明，以及可导入的 proposal JSON。"
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# =========================================================================== proposal document


def _lower(value: str) -> str:
    return value.lower()


def _plain_summary(value: str) -> str:
    if any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise ValueError("摘要里不能包含控制字符。")
    return value


ProposalId = Annotated[
    str,
    Field(
        pattern=UUID_PATTERN,
        description="这份提案的唯一 UUID（每份新提案新生成一个；重复提交同一份提案用同一个）",
        json_schema_extra={"format": "uuid"},
    ),
    AfterValidator(_lower),
]
Summary = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_SUMMARY_LEN),
    AfterValidator(_plain_summary),
]


class AllowedRange(_Strict):
    """Dates this proposal is allowed to touch. Operations outside it are rejected, never silently clipped."""

    start_date: LocalDate = Field(description="含。本地日期 YYYY-MM-DD")
    end_date: LocalDate = Field(description="含。本地日期 YYYY-MM-DD")

    @model_validator(mode="after")
    def _ordered(self) -> AllowedRange:
        first, last = parse_date(self.start_date), parse_date(self.end_date)
        if last < first:
            raise ValueError("end_date 不能早于 start_date。")
        if (last - first).days + 1 > MAX_RANGE_DAYS:
            raise ValueError(f"允许范围最长 {MAX_RANGE_DAYS} 天。")
        return self


class ProposalEnvelope(_Strict):
    """Everything except the operations' inner structure (those are checked with schemas/ops.parse_operations)."""

    schema_version: Literal["1.0"] = Field(description="提案格式版本，目前固定为 1.0")
    proposal_id: ProposalId
    base_plan_version: int = Field(
        strict=True,
        ge=1,
        description="提案所基于的计划版本，取自导出上下文里的 plan_version。计划已更新则应用会被拒绝",
    )
    timezone: str = Field(
        min_length=1, max_length=64, description="必须等于导出上下文里的 timezone（IANA 时区名）"
    )
    summary: Summary = Field(description="一两句话说明这次调整的目的（1 到 500 字）")
    allowed_range: AllowedRange | None = Field(
        default=None,
        description="建议原样复制导出上下文里的 allowed_range；声明后，范围之外的操作会被拒绝",
    )
    operations: list[dict[str, Any]] = Field(min_length=1, max_length=MAX_OPERATIONS)


class Proposal(ProposalEnvelope):
    """A plan adjustment proposal (schema_version 1.0)."""

    operations: list[Operation] = Field(  # type: ignore[assignment]
        min_length=1,
        max_length=MAX_OPERATIONS,
        description="计划操作列表：add_block / update_block / cancel_block / update_template。原子应用，要么全部生效要么全部不生效",
    )


def _finish_schema(model: type[BaseModel], title: str, description: str) -> dict[str, Any]:
    schema = model.model_json_schema(mode="validation")
    for key in ("title", "description"):
        schema.pop(key, None)
    return {"$schema": JSON_SCHEMA_DIALECT, "title": title, "description": description, **schema}


def proposal_json_schema() -> dict[str, Any]:
    return _finish_schema(
        Proposal,
        "Learning OS plan proposal",
        "外部 AI 返回给 Learning OS 的计划调整提案。提案只会被预览并存为待确认，只有本人在应用界面确认后才会生效。"
        "未知字段（包括 override、force、confirm、allow_protected 这类）一律被拒绝。",
    )


# =========================================================================== API models for proposals


ProposalStatus = Literal["pending", "applied", "rejected"]
Validity = Literal["valid", "invalid", "stale"]


class ProposalInfo(BaseModel):
    id: str
    status: ProposalStatus
    source: str = Field(description="api | cli | ui")
    summary: str | None = None
    base_plan_version: int
    operation_count: int
    created_at: str
    updated_at: str
    applied_version: int | None = None
    applied_at: str | None = None
    rejected_at: str | None = None
    rebased_from: str | None = None
    superseded_by: str | None = Field(
        default=None, description="被「基于最新版本重新预览」派生出的新提案 ID（若有）"
    )
    payload_sha256: str
    payload: dict[str, Any] | None = Field(default=None, description="规范化后的提案 JSON（仅详情接口返回）")


class ProposalListItem(ProposalInfo):
    stale: bool = Field(description="待确认且基于的版本已落后于当前计划版本")


class ProposalListOut(BaseModel):
    items: list[ProposalListItem]
    current_plan_version: int


class PreviewOperation(BaseModel):
    index: int
    op: str
    ok: bool
    summary: str
    reason: str | None = None
    changes: list[ChangeItem] = Field(default_factory=list)


class EffectiveRange(BaseModel):
    declared: bool = Field(description="提案是否自己声明了 allowed_range")
    start_date: str | None = None
    end_date: str | None = None


class PreviewTotals(BaseModel):
    operations: int
    blocks_added: int
    blocks_updated: int
    blocks_cancelled: int
    template_sets_created: int
    net_work_minutes_delta: int = Field(
        description="所有受影响日期的已安排工作分钟数变化之和（不含课程/休息/机动）"
    )


class Preview(BaseModel):
    """Recomputed against the CURRENT plan every time it is requested; nothing here is stored as authoritative."""

    validity: Validity | None = Field(
        description="valid 可以确认；invalid 有阻断错误；stale 基于旧版本。已应用/已拒绝的提案为 null"
    )
    current_plan_version: int
    base_plan_version: int
    allowed_range: EffectiveRange
    errors: list[ApplyIssue] = Field(default_factory=list)
    warnings: list[ApplyWarning] = Field(default_factory=list)
    needs_ack: list[str] = Field(
        default_factory=list, description="确认时必须在 acknowledged_warnings 里列出的警告代码"
    )
    operations: list[PreviewOperation] = Field(default_factory=list)
    daily_load: list[DailyLoad] = Field(default_factory=list)
    weekly_load: list[WeeklyLoad] = Field(default_factory=list)
    skipped: list[SkippedItem] = Field(default_factory=list)
    totals: PreviewTotals


class ProposalDetailOut(Preview):
    proposal: ProposalInfo


class ProposalCreateOut(BaseModel):
    proposal_id: str
    status: ProposalStatus
    idempotent: bool = Field(
        description="true 表示同一个 proposal_id 且内容完全相同的提案已经存在，没有新建任何东西"
    )
    validity: Validity | None
    preview: Preview
    preview_url: str = Field(description="在应用里预览并确认的地址（相对路径）")


class ApplyBody(_Strict):
    confirm: bool = Field(
        default=False, strict=True, description="必须是布尔值 true：表示本人已看过预览并确认"
    )
    acknowledged_warnings: list[Annotated[str, Field(max_length=60, strict=True)]] = Field(
        default_factory=list,
        max_length=20,
        description="本人明确确认的警告代码，来自预览的 needs_ack；只从这个浏览器请求读取，从不读取提案 JSON",
    )


class ApplyOut(BaseModel):
    proposal_id: str
    status: ProposalStatus
    idempotent: bool = Field(description="true 表示这份提案早已应用过，本次没有创建任何新内容")
    applied_version: int
    plan_version: int
    result: ApplyResult


class RejectOut(BaseModel):
    proposal_id: str
    status: ProposalStatus
    idempotent: bool


class RebaseOut(ProposalCreateOut):
    rebased_from: str


# =========================================================================== context document


class ContextExportBody(_Strict):
    days_back: int = Field(
        default=14, strict=True, ge=0, le=MAX_CONTEXT_DAYS, description="最近执行摘要覆盖的天数（含今天）"
    )
    days_forward: int = Field(
        default=14, strict=True, ge=0, le=MAX_CONTEXT_DAYS, description="未来计划与允许修改范围的天数"
    )
    include_notes: bool = Field(
        default=False, strict=True, description="包含任务备注、投入备注和每日复盘文字"
    )
    include_links: bool = Field(default=False, strict=True, description="包含任务和投入的产出链接")
    include_reviews: bool = Field(default=False, strict=True, description="包含每日三句复盘文字")


class ContextOptions(_Strict):
    days_back: int
    days_forward: int
    include_notes: bool
    include_links: bool
    include_reviews: bool


class DateSpan(_Strict):
    start_date: str
    end_date: str


class CourseRange(_Strict):
    valid_from: str | None
    valid_until: str | None
    confirmed: bool


class PlanInfoDoc(_Strict):
    initialized: bool
    start_date: str | None
    horizon_end: str | None
    weeks: int | None
    course_range: CourseRange
    course_range_confirmed: bool
    course_note: str | None = Field(description="课表日期尚未确认时的提示，否则为 null")


class ProposalHeader(_Strict):
    """Copy these four fields into your proposal unchanged."""

    schema_version: Literal["1.0"]
    base_plan_version: int
    timezone: str
    allowed_range: DateSpan | None


class DayWindowDoc(_Strict):
    start: str
    end: str


class WeekdayType(_Strict):
    weekday: int = Field(description="0=周一 … 6=周日")
    label: str
    day_type: Literal["focus", "class", "recovery"]
    day_type_label: str


class Constraints(_Strict):
    protected_rule: str
    day_window: DayWindowDoc
    weekday_types: list[WeekdayType]
    weekly_budget_minutes: dict[str, int]
    rules: list[str]


class EffortLevelDoc(_Strict):
    label: str
    weight: float


class EffortDefinition(_Strict):
    unit: Literal["minutes"]
    raw_minutes: str
    effort_minutes: str
    levels: dict[str, EffortLevelDoc]
    include_class: bool
    caveats: list[str]


class TemplateSlotDoc(_Strict):
    slot_key: str
    weekday: int
    weekday_label: str
    start_time: str
    end_time: str
    kind: Literal["work", "class", "break", "flex"]
    title: str
    category: str | None
    definition_of_done: str | None
    depth: Literal["deep", "regular"] | None
    protected: bool
    course_code: str | None
    location: str | None
    proposal_editable: bool
    note: str | None = None


class UpcomingTemplateSet(_Strict):
    set_id: str
    effective_from: str


class TemplateDoc(_Strict):
    resolved_for: str
    active_set_id: str | None
    effective_from: str | None
    budget_minutes: dict[str, int]
    slots: list[TemplateSlotDoc]
    upcoming_sets: list[UpcomingTemplateSet]
    note: str


class DayTotalsDoc(_Strict):
    planned_work_minutes: int
    class_minutes: int
    flex_minutes: int
    break_minutes: int


class UpcomingBlock(_Strict):
    id: str = Field(description="稳定的计划块 ID，提案里的 block_id 只能用这里出现过的")
    start_time: str
    end_time: str
    kind: Literal["work", "class", "break", "flex"]
    title: str
    category: str | None
    definition_of_done: str | None
    depth: Literal["deep", "regular"] | None
    protected: bool
    course_code: str | None
    location: str | None
    status: Literal["planned", "done", "partial", "skipped"]
    origin: Literal["template", "custom"]
    slot_key: str | None
    customized: bool
    duration_minutes: int
    proposal_editable: bool
    locked_reason: str | None = Field(
        description="不可由提案修改的原因：protected_course | rest_time | flex_capacity | has_history；可修改则为 null"
    )
    note: str | None = None
    output_link: str | None = None


class UpcomingDay(_Strict):
    date: str
    weekday: int
    weekday_label: str
    day_type: Literal["focus", "class", "recovery"]
    day_type_label: str
    materialized: bool
    totals: DayTotalsDoc
    blocks: list[UpcomingBlock]


class UpcomingPlan(_Strict):
    start_date: str | None
    end_date: str | None
    days: list[UpcomingDay]


class CategoryMinutes(_Strict):
    raw_minutes: float
    effort_minutes: float


class ReviewDoc(_Strict):
    done_text: str
    blocked_text: str
    tomorrow_text: str


class BlockNoteDoc(_Strict):
    block_id: str
    title: str
    note: str


class RecordNoteDoc(_Strict):
    category: str
    note: str


class NotesDoc(_Strict):
    block_notes: list[BlockNoteDoc]
    record_notes: list[RecordNoteDoc]


class LinkDoc(_Strict):
    kind: Literal["block", "record"]
    title: str
    url: str


class RecentDay(_Strict):
    date: str
    weekday_label: str
    day_type: Literal["focus", "class", "recovery"]
    is_rest_day: bool
    raw_minutes: float
    effort_minutes: float
    by_category: dict[str, CategoryMinutes]
    record_count: int
    planned_work_minutes: int
    planned_class_minutes: int
    blocks_total: int
    blocks_done: int
    blocks_partial: int
    blocks_skipped: int
    blocks_planned: int
    has_review: bool
    review: ReviewDoc | None = None
    notes: NotesDoc | None = None
    links: list[LinkDoc] | None = None


class RecentTotals(_Strict):
    raw_minutes: float
    effort_minutes: float
    active_days: int
    record_count: int
    planned_work_minutes: int
    blocks_total: int
    blocks_done: int
    blocks_partial: int
    blocks_skipped: int
    blocks_planned: int
    by_category: dict[str, CategoryMinutes]


class RecentExecution(_Strict):
    start_date: str | None
    end_date: str | None
    include_class: bool
    note: str
    days: list[RecentDay]
    totals: RecentTotals


class FieldEntry(_Strict):
    path: str
    description: str


class ExcludedEntry(_Strict):
    path: str
    reason: str
    include_with: str | None = None


class SharedFields(_Strict):
    """Exactly what this export contains and what it deliberately leaves out."""

    options: ContextOptions
    included: list[FieldEntry]
    excluded: list[ExcludedEntry]
    never_exported: list[str]


class ContextDoc(_Strict):
    """Learning OS context export (schema_version 1.0): what an external AI needs to draft a plan proposal."""

    schema_version: Literal["1.0"]
    kind: Literal["learning_os_context"]
    generated_at: str
    app_version: str
    timezone: str
    today: str
    plan_version: int
    options: ContextOptions
    plan: PlanInfoDoc
    allowed_range: DateSpan | None
    proposal_header: ProposalHeader
    goals: dict[str, Any]
    constraints: Constraints
    effort_definition: EffortDefinition
    template: TemplateDoc
    upcoming_plan: UpcomingPlan
    recent_execution: RecentExecution
    instructions: list[str]
    proposal_schema: dict[str, Any]
    shared_fields: SharedFields


class ContextExportOut(_Strict):
    context: ContextDoc
    markdown: str
    shared_fields: SharedFields
    filename_suggestions: dict[str, str]


def context_json_schema() -> dict[str, Any]:
    return _finish_schema(
        ContextDoc,
        "Learning OS context export",
        "导出给外部 AI 的上下文（context.json）：计划、模板、未来计划、最近执行摘要、提案格式和共享字段清单。",
    )
