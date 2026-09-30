"""Health probe (with the server identity proof) and browser session bootstrap."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .. import security
from ..constants import APP_VERSION
from ..db import get_conn
from ..security import Principal
from ..services import audit, planread
from ..services import settings as settings_service

router = APIRouter(prefix="/api/v1", tags=["system"])


class HealthOut(BaseModel):
    status: str
    version: str
    proof: str | None


class SessionOut(BaseModel):
    """`authenticated: false` reveals nothing but `demo` and `app_version`; every other field is null then."""

    authenticated: bool
    demo: bool
    app_version: str
    csrf_token: str | None
    timezone: str | None
    plan_version: int | None
    initialized: bool | None


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=security.MAX_LOGIN_KEY_LENGTH)


def _logged_out(request: Request) -> SessionOut:
    return SessionOut(
        authenticated=False,
        demo=request.app.state.cfg.demo,
        app_version=APP_VERSION,
        csrf_token=None,
        timezone=None,
        plan_version=None,
        initialized=None,
    )


def _logged_in(request: Request, response: Response, conn: sqlite3.Connection) -> SessionOut:
    return SessionOut(
        authenticated=True,
        demo=request.app.state.cfg.demo,
        app_version=APP_VERSION,
        csrf_token=security.issue_csrf(request, response),
        timezone=settings_service.timezone(conn),
        plan_version=planread.current_plan_version(conn),
        initialized=settings_service.has(conn, "plan"),
    )


@router.get("/health", response_model=HealthOut, summary="存活检查（带 challenge 时同时证明服务器身份）")
def health(
    request: Request,
    challenge: str | None = Query(
        None,
        min_length=16,
        max_length=64,
        pattern=r"^[A-Za-z0-9_-]+$",
        description="可选的随机数（16 到 64 个字符 A-Za-z0-9_-）；给了就在 proof 里返回 HMAC 证明。",
    ),
    _: Principal = Depends(security.require_public),
) -> HealthOut:
    """Liveness and identity, no data. Deliberately reachable without a login so start scripts can poll it.

    `proof` is null without a challenge, otherwise base64url(HMAC-SHA256(server_secret, b"lo_health:v1:" +
    challenge)): only a process that holds this data directory's secret can answer, so `login-url --verify` can tell
    the real server from another program that happens to listen on the port."""
    proof = (
        security.health_proof(request.app.state.server_secret, challenge) if challenge is not None else None
    )
    return HealthOut(status="ok", version=APP_VERSION, proof=proof)


@router.get("/session", response_model=SessionOut, summary="登录状态（已登录时同时刷新 CSRF Cookie）")
def session(
    request: Request,
    response: Response,
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_open),
) -> SessionOut:
    """Never sets a cookie for a visitor without a valid login session and reveals nothing about the plan."""
    if not security.has_session(request):
        return _logged_out(request)
    return _logged_in(request, response, conn)


@router.post(
    "/session/login",
    response_model=SessionOut,
    summary="用本地登录密钥或一次性登录链接的凭据登录（设置 HttpOnly 会话 Cookie）",
)
def login(
    body: LoginIn,
    request: Request,
    response: Response,
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_open),
) -> SessionOut:
    """`key` is the contents of <data>/login_key, or the single-use ticket in the link `make open` prints
    (`python -m app.cli login-url`). The credential is checked first; only wrong ones are throttled."""
    security.authenticate_login(request, body.key)
    security.issue_session(request, response)
    return _logged_in(request, response, conn)


@router.post("/session/logout", response_model=SessionOut, summary="退出登录（所有浏览器的会话一起失效）")
def logout(
    request: Request, response: Response, _: Principal = Depends(security.require_browser)
) -> SessionOut:
    """Moves the session epoch: every session ever issued stops working, in every browser, and this browser's
    cookies are cleared."""
    security.clear_session(request, response)
    return _logged_out(request)


class AuditItem(BaseModel):
    id: int
    ts: str
    entity: str
    entity_id: str
    action: str
    actor: str
    before: Any = None
    after: Any = None
    note: str | None = None


class AuditOut(BaseModel):
    items: list[AuditItem]


@router.get("/audit", response_model=AuditOut, summary="最近的审计记录（新的在前）")
def recent_audit(
    limit: int = Query(50, ge=1, le=500),
    entity: str | None = Query(None, max_length=40),
    entity_id: str | None = Query(None, max_length=80),
    conn: sqlite3.Connection = Depends(get_conn),
    _: Principal = Depends(security.require_browser),
) -> AuditOut:
    return AuditOut(items=[AuditItem(**row) for row in audit.recent(conn, limit, entity, entity_id)])
