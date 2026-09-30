"""/api/v1/ai: the AI collaboration channel.

Scopes (security.py): R = read (browser or API token), P = propose (browser or API token), B = browser only.
An API token can read the default-privacy context and SUBMIT proposals; it can never apply, reject or rebase one,
and it can never export private text. Handlers stay thin: parse -> auth dependency -> service.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from .. import security
from ..db import get_conn
from ..errors import AppError
from ..schemas.proposal import (
    AI_PROMPT,
    MAX_CONTEXT_DAYS,
    ApplyBody,
    ApplyOut,
    ContextDoc,
    ContextExportBody,
    ContextExportOut,
    ProposalCreateOut,
    ProposalDetailOut,
    ProposalListOut,
    RebaseOut,
    RejectOut,
    context_json_schema,
    proposal_json_schema,
)
from ..security import Principal
from ..services import context_export, proposals

router = APIRouter(prefix="/api/v1/ai", tags=["ai"])

ProposalIdPath = Path(min_length=1, max_length=64, description="提案的 proposal_id（UUID）")


# =========================================================================== context, schemas, prompt


@router.get(
    "/context",
    response_model=None,
    responses={200: {"model": ContextDoc, "description": "context.json 的内容"}},
    summary="导出给 AI 的上下文（默认隐私级别；API token 可用）",
)
def get_context(
    days_back: int = Query(14, ge=0, le=MAX_CONTEXT_DAYS, description="最近执行摘要的天数（含今天）"),
    days_forward: int = Query(14, ge=0, le=MAX_CONTEXT_DAYS, description="未来计划与允许修改范围的天数"),
    include_notes: bool = Query(False, description="仅本人（浏览器）；API token 请求会得到 403 token_scope"),
    include_links: bool = Query(False, description="仅本人（浏览器）；API token 请求会得到 403 token_scope"),
    include_reviews: bool = Query(
        False, description="仅本人（浏览器）；API token 请求会得到 403 token_scope"
    ),
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_read),
) -> dict[str, Any]:
    options = {
        "days_back": days_back,
        "days_forward": days_forward,
        "include_notes": include_notes,
        "include_links": include_links,
        "include_reviews": include_reviews,
    }
    return context_export.build_context(conn, options, principal.kind)


@router.post(
    "/context/export",
    response_model=None,
    responses={200: {"model": ContextExportOut, "description": "context.json、context.md 和共享字段清单"}},
    summary="导出给 AI：context.json + context.md，并列出将共享哪些字段（仅浏览器）",
)
def export_context(
    body: ContextExportBody,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict[str, Any]:
    return context_export.export_bundle(conn, body, principal.kind)


@router.get("/schema/proposal", response_model=None, summary="提案的 JSON Schema")
def proposal_schema(_: Principal = Depends(security.require_read)) -> dict[str, Any]:
    return proposal_json_schema()


@router.get("/schema/context", response_model=None, summary="上下文导出的 JSON Schema")
def context_schema(_: Principal = Depends(security.require_read)) -> dict[str, Any]:
    return context_json_schema()


@router.get("/prompt", summary="复制给外部 AI 的调整计划提示词")
def get_prompt(_: Principal = Depends(security.require_read)) -> dict[str, str]:
    return {
        "prompt": AI_PROMPT,
        "context_url": "/api/v1/ai/context",
        "proposal_schema_url": "/api/v1/ai/schema/proposal",
    }


# =========================================================================== proposals


@router.post(
    "/proposals",
    response_model=ProposalCreateOut,
    status_code=201,
    responses={
        200: {
            "model": ProposalCreateOut,
            "description": "同一个 proposal_id 且内容相同的提案已存在（idempotent: true）",
        }
    },
    summary="提交计划调整提案（只存为待确认并返回预览，不会修改计划）",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "description": "提案 JSON，格式见 GET /api/v1/ai/schema/proposal 和 docs/AGENT_API.md",
                    }
                }
            },
        }
    },
)
async def submit_proposal(
    request: Request,
    response: Response,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_propose),
) -> dict[str, Any]:
    """201 = newly stored; 200 = the identical proposal_id/payload already existed (`idempotent: true`).

    HTTP success means "stored", not "applicable": read `validity` (valid | invalid | stale) and `preview.errors`.
    """
    raw = await request.body()
    source = "ui" if principal.is_browser else "api"
    result = await run_in_threadpool(proposals.create, conn, raw, source, principal)
    if result["idempotent"]:
        response.status_code = 200
    return result


@router.get("/proposals", response_model=ProposalListOut, summary="提案列表（新的在前）")
def list_proposals(
    status: str | None = Query(None, description="pending | applied | rejected"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_read),
) -> dict[str, Any]:
    return proposals.list_proposals(conn, status, limit, offset)


@router.get(
    "/proposals/{proposal_id}",
    response_model=ProposalDetailOut,
    summary="提案详情，并按当前计划重新计算预览（差异、每日/每周负荷变化）",
)
def get_proposal(
    proposal_id: str = ProposalIdPath,
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_read),
) -> dict[str, Any]:
    return proposals.get_with_preview(conn, proposal_id)


@router.post(
    "/proposals/{proposal_id}/apply",
    response_model=ApplyOut,
    summary="本人确认后应用提案（仅浏览器；一次事务，全部生效或全部不生效）",
)
def apply_proposal(
    body: ApplyBody | None = None,
    proposal_id: str = ProposalIdPath,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict[str, Any]:
    body = body or ApplyBody()
    if body.confirm is not True:
        raise AppError(
            "confirmation_required",
            "应用提案需要你明确确认：请求里必须带 confirm: true。",
            "先查看预览（差异与负荷变化），确认无误后在界面里点击「确认应用」。",
            status=422,
        )
    return proposals.apply(conn, proposal_id, body.acknowledged_warnings, principal)


@router.post(
    "/proposals/{proposal_id}/reject",
    response_model=RejectOut,
    summary="拒绝提案（仅浏览器）；已拒绝的提案不会再被应用",
)
def reject_proposal(
    proposal_id: str = ProposalIdPath,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict[str, Any]:
    return proposals.reject(conn, proposal_id, principal)


@router.post(
    "/proposals/{proposal_id}/rebase",
    response_model=RebaseOut,
    status_code=201,
    summary="基于最新计划版本重新预览：把操作复制成一份新的待确认提案（仅浏览器）",
)
def rebase_proposal(
    response: Response,
    proposal_id: str = ProposalIdPath,
    conn: sqlite3.Connection = Depends(get_conn),
    principal: Principal = Depends(security.require_browser),
) -> dict[str, Any]:
    result = proposals.rebase(conn, proposal_id, principal)
    response.status_code = 200 if result["idempotent"] else 201
    return result
