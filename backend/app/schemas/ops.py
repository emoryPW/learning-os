"""Plan operation models (ARCHITECTURE.md 3.1): the ONLY way to change the plan.

The same JSON is used by the web UI, by the local API and by AI proposals. Every model forbids unknown keys, so
`override`, `allow_protected` or anything else that looks like a privilege flag is rejected, never ignored.
`parse_operations` validates a whole list and reports every bad path in one AppError.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date as _date
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    StringConstraints,
    Tag,
    ValidationError,
    model_validator,
)

from ..constants import (
    BLOCK_DEPTHS,
    BUDGET_GROUPS,
    CATEGORY_KEYS,
    MAX_OPERATIONS,
    MAX_TEXT_LEN,
    MAX_TITLE_LEN,
)
from ..errors import _VALIDATION_ZH, AppError

DEFAULT_USER_REASON = "手动修改"
MAX_REASON_LEN = 500
MAX_TEMPLATE_CHANGES = 100

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# [0-9], never \d: pydantic's regex engine treats \d as any Unicode digit, so "1٤:00" would pass and be stored.
_DATE_RE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
_HHMM_RE = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"
_SLOT_RE = r"^[A-Za-z0-9]+(-[A-Za-z0-9]+)*$"
_BLOCK_ID_RE = r"^b_[A-Za-z0-9_]{1,80}$"


def _valid_date(value: str) -> str:
    try:
        _date.fromisoformat(value)
    except ValueError:
        raise ValueError("日期不存在，请检查年月日。") from None
    return value


def _single_line(value: str) -> str:
    if _CTRL.search(value) or "\n" in value or "\r" in value:
        raise ValueError("标题必须是单行纯文本。")
    return value


def _plain_text(value: str) -> str:
    if _CTRL.search(value):
        raise ValueError("文本里不能包含控制字符。")
    return value


LocalDate = Annotated[
    str, Field(pattern=_DATE_RE, description="本地日期 YYYY-MM-DD"), AfterValidator(_valid_date)
]
HHMM = Annotated[str, Field(pattern=_HHMM_RE, description="24 小时制本地时间 HH:MM")]
Title = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TITLE_LEN),
    AfterValidator(_single_line),
]
DefinitionOfDone = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=MAX_TEXT_LEN), AfterValidator(_plain_text)
]
Reason = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_REASON_LEN),
    AfterValidator(_plain_text),
]
Category = Literal[*CATEGORY_KEYS]  # type: ignore[valid-type]
Depth = Literal[*BLOCK_DEPTHS]  # type: ignore[valid-type]
BudgetGroup = Literal[*BUDGET_GROUPS]  # type: ignore[valid-type]
BlockId = Annotated[str, Field(pattern=_BLOCK_ID_RE, description="来自导出上下文或计划接口的真实计划块 ID")]
SlotKey = Annotated[str, Field(pattern=_SLOT_RE, max_length=40, description="模板时段的稳定编号，例如 mon-A")]
BudgetMinutes = Annotated[int, Field(ge=0, le=7 * 24 * 60)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _reject_explicit_nulls(model: BaseModel) -> None:
    for name in model.model_fields_set:
        if getattr(model, name) is None:
            raise ValueError(f"{name} 不能为 null；不想修改请省略该字段（清空完成条件请用空字符串）。")


# --------------------------------------------------------------------------- block operations


class AddBlockOp(_Strict):
    """Add one work block on a date inside the materialized plan (today or later)."""

    op: Literal["add_block"]
    date: LocalDate
    start_time: HHMM
    end_time: HHMM
    title: Title
    category: Category
    definition_of_done: DefinitionOfDone | None = None
    depth: Depth | None = None
    reason: Reason


class BlockChanges(_Strict):
    """Fields of ONE dated block to change (this occurrence only). Omitted fields are kept."""

    title: Title | None = None
    category: Category | None = None
    definition_of_done: DefinitionOfDone | None = None
    depth: Depth | None = None
    date: LocalDate | None = None
    start_time: HHMM | None = None
    end_time: HHMM | None = None

    @model_validator(mode="after")
    def _at_least_one(self) -> BlockChanges:
        _reject_explicit_nulls(self)
        if not self.model_fields_set:
            raise ValueError("changes 不能为空：至少修改一个字段。")
        return self


class UpdateBlockOp(_Strict):
    op: Literal["update_block"]
    block_id: BlockId
    changes: BlockChanges
    reason: Reason


class CancelBlockOp(_Strict):
    """Soft-cancel a block. The block row stays (status cancelled) and records that reference it are untouched."""

    op: Literal["cancel_block"]
    block_id: BlockId
    reason: Reason


# --------------------------------------------------------------------------- template operation


class SlotSetFields(_Strict):
    title: Title | None = None
    category: Category | None = None
    definition_of_done: DefinitionOfDone | None = None
    depth: Depth | None = None
    start_time: HHMM | None = None
    end_time: HHMM | None = None

    @model_validator(mode="after")
    def _at_least_one(self) -> SlotSetFields:
        _reject_explicit_nulls(self)
        if not self.model_fields_set:
            raise ValueError("set 不能为空：至少修改一个字段。")
        return self


class TemplateSetChange(_Strict):
    """Edit an existing slot: {slot_key, set:{...}}."""

    slot_key: SlotKey
    set: SlotSetFields


class SlotAddFields(_Strict):
    slot_key: SlotKey
    weekday: Annotated[int, Field(ge=0, le=6, description="0=周一 … 6=周日")]
    start_time: HHMM
    end_time: HHMM
    kind: Literal["work"]
    title: Title
    category: Category
    definition_of_done: DefinitionOfDone | None = None
    depth: Depth | None = None


class TemplateAddChange(_Strict):
    """Add a new work slot: {add:{slot_key, weekday, start_time, end_time, kind:'work', title, category}}."""

    add: SlotAddFields


class TemplateRemoveChange(_Strict):
    """Remove a slot from the new template set: {remove: slot_key}."""

    remove: SlotKey


def _template_change_tag(value: Any) -> str | None:
    if isinstance(value, TemplateSetChange):
        return "tpl_set"
    if isinstance(value, TemplateAddChange):
        return "tpl_add"
    if isinstance(value, TemplateRemoveChange):
        return "tpl_remove"
    if isinstance(value, dict):
        for name in ("set", "add", "remove"):
            if name in value:
                return f"tpl_{name}"
    return None


TemplateChange = Annotated[
    Annotated[TemplateSetChange, Tag("tpl_set")]
    | Annotated[TemplateAddChange, Tag("tpl_add")]
    | Annotated[TemplateRemoveChange, Tag("tpl_remove")],
    Discriminator(_template_change_tag),
]
_TEMPLATE_TAGS = {"tpl_set", "tpl_add", "tpl_remove"}


class UpdateTemplateOp(_Strict):
    """Change the weekly template from a FUTURE local date on (strictly after today). Past weeks never change."""

    op: Literal["update_template"]
    effective_from: LocalDate
    changes: Annotated[list[TemplateChange], Field(max_length=MAX_TEMPLATE_CHANGES)] = Field(
        default_factory=list
    )
    budget: dict[BudgetGroup, BudgetMinutes] | None = Field(
        default=None,
        description="每周预算覆盖（分钟），只写要修改的类别；ai_application 计入 personal_project。",
    )
    reason: Reason

    @model_validator(mode="after")
    def _has_content(self) -> UpdateTemplateOp:
        if not self.changes and not self.budget:
            raise ValueError("update_template 至少要包含一项 changes 或 budget。")
        return self


Operation = Annotated[
    AddBlockOp | UpdateBlockOp | CancelBlockOp | UpdateTemplateOp, Field(discriminator="op")
]

OP_MODELS: dict[str, type[BaseModel]] = {
    "add_block": AddBlockOp,
    "update_block": UpdateBlockOp,
    "cancel_block": CancelBlockOp,
    "update_template": UpdateTemplateOp,
}
OP_NAMES = tuple(OP_MODELS)


# --------------------------------------------------------------------------- parsing


def _path(op_index: int, loc: Sequence[Any]) -> str:
    text = f"operations[{op_index}]"
    for part in loc:
        if part in _TEMPLATE_TAGS:
            continue
        text += f"[{part}]" if isinstance(part, int) else f".{part}"
    return text


def _message(err: dict[str, Any]) -> str:
    etype = err.get("type", "")
    loc = [p for p in err.get("loc", ()) if p not in _TEMPLATE_TAGS]
    last = str(loc[-1]) if loc else ""
    ctx = err.get("ctx") or {}
    if etype in ("value_error", "assertion_error"):
        return str(err.get("msg", "")).removeprefix("Value error, ").removeprefix("Assertion failed, ")
    if etype == "string_pattern_mismatch":
        if last.endswith("_time"):
            return "时间格式应为 24 小时制 HH:MM，例如 09:30。"
        if last in ("date", "effective_from"):
            return "日期格式应为 YYYY-MM-DD，例如 2026-10-05。"
        if last in ("slot_key", "remove"):
            return "时段编号只能包含字母、数字和连字符，例如 mon-A。"
        if last == "block_id":
            return "block_id 必须是导出上下文里的真实计划块 ID（以 b_ 开头）。"
        return "格式不正确。"
    if etype == "literal_error":
        return f"取值不在允许的范围内（可选：{ctx.get('expected', '')}）。"
    if etype == "string_too_long":
        return f"文本太长（最多 {ctx.get('max_length', '?')} 个字符）。"
    if etype == "string_too_short":
        return "不能为空。"
    if etype == "union_tag_not_found":
        return "修改项需要包含 set（配合 slot_key）、add 或 remove 之一。"
    if etype == "extra_forbidden":
        return "包含不被允许的字段（未知字段会被拒绝，包括 override、allow_protected 这类权限开关）。"
    if etype == "too_long":
        return f"数量太多（最多 {ctx.get('max_length', '?')} 项）。"
    return _VALIDATION_ZH.get(etype) or str(err.get("msg", "值不合法"))


def parse_operations(
    raw_list: Any,
    actor: str = "user",
    default_reason: str | None = None,
) -> list[BaseModel]:
    """Validate a list of raw operation dicts. Returns model instances, or raises ONE AppError listing every bad path.

    A user (actor 'user'/'system') may omit `reason`: it defaults to `default_reason` or '手动修改'. Proposals
    (any other actor) must give every operation its own reason of 1..500 characters.
    """
    problems: list[dict[str, Any]] = []

    def problem(op_index: int | None, path: str, message: str) -> None:
        problems.append({"op_index": op_index, "path": path, "message": message})

    if not isinstance(raw_list, list):
        problem(None, "operations", "operations 必须是数组。")
        raw_items: list[Any] = []
    else:
        raw_items = raw_list
        if not raw_items:
            problem(None, "operations", "operations 不能为空。")
        if len(raw_items) > MAX_OPERATIONS:
            problem(None, "operations", f"一次最多 {MAX_OPERATIONS} 个操作，当前 {len(raw_items)} 个。")
            raw_items = raw_items[:MAX_OPERATIONS]

    lenient = actor in ("user", "system")
    parsed: list[BaseModel] = []
    for index, raw in enumerate(raw_items):
        if isinstance(raw, BaseModel):
            parsed.append(raw)
            continue
        if not isinstance(raw, dict):
            problem(index, f"operations[{index}]", "每个操作必须是对象。")
            continue
        name = raw.get("op")
        model = OP_MODELS.get(name) if isinstance(name, str) else None
        if model is None:
            message = (
                "缺少必填字段 op。"
                if "op" not in raw
                else f"未知的操作类型 {name!r}；可用：{', '.join(OP_NAMES)}。"
            )
            problem(index, f"operations[{index}].op", message)
            continue
        payload = dict(raw)
        if lenient and "reason" not in payload:
            payload["reason"] = default_reason or DEFAULT_USER_REASON
        try:
            parsed.append(model.model_validate(payload))
        except ValidationError as exc:
            for err in exc.errors():
                problem(index, _path(index, err.get("loc", ())), _message(err))

    if problems:
        lines = [f"{p['path']}：{p['message']}" for p in problems]
        first = lines[0]
        message = (
            f"计划修改内容有误：{first}"
            if len(lines) == 1
            else f"计划修改内容有 {len(lines)} 处错误，首个：{first}"
        )
        raise AppError(
            "validation_error",
            message,
            "请按提示逐项修改；字段名和取值见 docs/AGENT_API.md 或 /api/docs。整批修改不会部分生效。",
            status=422,
            details={"errors": problems, "summary": lines[:50]},
        )
    return parsed
