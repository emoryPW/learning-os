"""/api/v1/plan: plan status, template, days/weeks, operations, versions, undo, stable phase.

Handlers are thin: parse -> auth dependency -> db.tx -> service -> response. Reads (R) may use an API token and
never write; every write (B) is browser-only. `confirm_protected` exists only here, as an argument of the browser
endpoint: it is never read from operation JSON.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.encoders import jsonable_encoder

from .. import security, timeutil
from ..constants import MAX_RANGE_DAYS
from ..db import get_conn, tx
from ..errors import AppError
from ..schemas.plan import (
    AnnotationsBody,
    ApplyResult,
    BlockOut,
    CourseRangeBody,
    DayOut,
    ExtendBody,
    ExtendOut,
    InitBody,
    InitOut,
    OperationsBody,
    PlanStatusOut,
    StablePhaseBody,
    StatusBody,
    VersionListOut,
    VersionOut,
    WeekOut,
)
from ..security import Principal
from ..services import plan as plan_service
from ..services import planread, template

router = APIRouter(prefix="/api/v1/plan", tags=["plan"])

PRIVATE_BLOCK_FIELDS = ("note", "output_link")


def _redact_day(day: dict[str, Any], principal: Principal) -> dict[str, Any]:
    """API tokens never see private annotations (notes, output links)."""
    if principal.is_browser:
        return day
    for block in day["blocks"]:
        for field in PRIVATE_BLOCK_FIELDS:
            block[field] = None
    return day


@router.get("/status", response_model=PlanStatusOut, summary="计划状态（是否已初始化、版本、范围、能否撤销）")
def plan_status(
    conn: sqlite3.Connection = Depends(get_conn), _: Principal = Depends(security.require_read)
) -> dict[str, Any]:
    return plan_service.get_status(conn)


@router.post("/init", response_model=InitOut, summary="首次使用：选择起始日期并生成计划")
def init_plan(
    body: InitBody,
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_browser),
) -> dict[str, Any]:
    course_range = None
    if body.course_valid_from or body.course_valid_until:
        course_range = {
            "valid_from": body.course_valid_from,
            "valid_until": body.course_valid_until,
            "confirmed": True,
        }
    with tx(conn):
        return plan_service.init_plan(conn, body.start_date, body.weeks, course_range)


@router.put("/course-range", response_model=ApplyResult, summary="设置课程生效日期范围（生成一个计划版本）")
def put_course_range(
    body: CourseRangeBody,
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_browser),
) -> ApplyResult:
    with tx(conn):
        result = plan_service.set_course_range(conn, body.valid_from, body.valid_until, body.confirmed)
    plan_service.raise_for_result(result)
    return result


@router.post("/extend", response_model=ExtendOut, summary="把计划延长生成到指定日期（幂等）")
def extend_plan(
    body: ExtendBody,
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_browser),
) -> dict[str, Any]:
    through = timeutil.parse_date(body.through_date).isoformat()
    with tx(conn):
        plan = plan_service.require_plan(conn)
        limit = timeutil.add_days(plan["start_date"], MAX_RANGE_DAYS)
        if through > limit:
            raise AppError(
                "out_of_range",
                f"最多只能生成到计划起始日之后 {MAX_RANGE_DAYS} 天（{limit}）。",
                "请选择更早的日期。",
                status=422,
                details={"through_date": through, "limit": limit},
            )
        created = plan_service.ensure_materialized(conn, plan["start_date"], through)
        horizon = plan_service.require_plan(conn)["horizon_end"]
    return {"horizon_end": horizon, "blocks_created": created}


@router.get("/template", summary="每周模板：所有版本、时段、预算，以及当前生效的那一套")
def get_template(
    date: str | None = Query(None, description="解析「生效模板」所用的日期，缺省为今天"),
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_read),
) -> dict[str, Any]:
    resolved = timeutil.parse_date(date).isoformat() if date else None
    return jsonable_encoder(template.template_view(conn, resolved))


@router.get("/days/{date}", response_model=DayOut, summary="某一天的计划")
def get_day(
    date: str,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_read),
) -> dict[str, Any]:
    return _redact_day(plan_service.get_day(conn, date), principal)


@router.get("/weeks/{week_start}", response_model=WeekOut, summary="某一周的计划、总量与预算对照")
def get_week(
    week_start: str,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_read),
) -> dict[str, Any]:
    week = plan_service.get_week(conn, week_start)
    for day in week["days"]:
        _redact_day(day, principal)
    return week


@router.post(
    "/operations",
    response_model=ApplyResult,
    summary="修改计划（新增/修改/取消计划块，修改模板）；dry_run 只预览",
)
def post_operations(
    body: OperationsBody,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> ApplyResult:
    with tx(conn):
        result = plan_service.apply_operations(
            conn,
            body.operations,
            actor=principal.actor,
            source="manual",
            reason=body.reason,
            base_version=body.base_version,
            acknowledged_warnings=body.acknowledge_warnings,
            allow_protected=body.confirm_protected,
            dry_run=body.dry_run,
        )
    if not body.dry_run:
        plan_service.raise_for_result(result)
    return result


@router.post(
    "/blocks/{block_id}/status", response_model=BlockOut, summary="标记完成 / 部分完成 / 跳过 / 未完成"
)
def post_block_status(
    block_id: str,
    body: StatusBody,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict[str, Any]:
    with tx(conn):
        return plan_service.set_block_status(conn, block_id, body.status, body.note, actor=principal.actor)


@router.patch("/blocks/{block_id}/annotations", response_model=BlockOut, summary="修改备注和产出链接")
def patch_annotations(
    block_id: str,
    body: AnnotationsBody,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict[str, Any]:
    fields = {name: getattr(body, name) for name in ("note", "output_link") if name in body.model_fields_set}
    with tx(conn):
        return plan_service.set_annotations(conn, block_id, actor=principal.actor, **fields)


@router.post("/undo", response_model=ApplyResult, summary="撤销最近一次计划修改（生成新的计划版本）")
def post_undo(
    conn: sqlite3.Connection = Depends(get_conn), _: Principal = Depends(security.require_browser)
) -> ApplyResult:
    with tx(conn):
        result = plan_service.undo_last(conn)
    plan_service.raise_for_result(result)
    return result


@router.get("/versions", response_model=VersionListOut, summary="计划变更记录（新的在前）")
def list_versions(
    limit: int = Query(20, ge=1, le=200),
    include_changes: bool = Query(False, description="是否附带每次修改的逐项前后对比"),
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_read),
) -> dict[str, Any]:
    return {
        "items": plan_service.list_versions(conn, limit, include_changes),
        "current_version": planread.current_plan_version(conn),
    }


@router.get("/versions/{version}", response_model=VersionOut, summary="某个计划版本及其逐项变更")
def get_version(
    version: int,
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_read),
) -> dict[str, Any]:
    return plan_service.get_version(conn, version)


@router.post(
    "/stable-phase/preview",
    response_model=ApplyResult,
    summary="预览「进入稳定阶段」：未来周一 D 块改为求职批处理",
)
def stable_phase_preview(
    body: StablePhaseBody,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> ApplyResult:
    with tx(conn):
        ops = plan_service.stable_phase_ops(conn, body.effective_from)
        return plan_service.apply_operations(
            conn,
            ops,
            actor=principal.actor,
            source="stable_phase",
            acknowledged_warnings=body.acknowledge_warnings,
            dry_run=True,
            summary=f"进入稳定阶段（{body.effective_from} 起）",
        )


@router.post(
    "/stable-phase/apply",
    response_model=ApplyResult,
    summary="确认并应用「进入稳定阶段」（生成一个计划版本，过去的计划不变）",
)
def stable_phase_apply(
    body: StablePhaseBody,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> ApplyResult:
    with tx(conn):
        ops = plan_service.stable_phase_ops(conn, body.effective_from)
        result = plan_service.apply_operations(
            conn,
            ops,
            actor=principal.actor,
            source="stable_phase",
            acknowledged_warnings=body.acknowledge_warnings,
            summary=f"进入稳定阶段（{body.effective_from} 起）：周一 D 块改为求职批处理",
        )
    plan_service.raise_for_result(result)
    return result
