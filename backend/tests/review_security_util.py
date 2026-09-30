"""Helpers for the adversarial security review tests (test_review_security_*.py).

Nothing here mocks storage or business logic: everything talks to the real app over a real SQLite database.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from typing import Any

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import security
from app.config import Config
from app.services import backup as backup_service

ORIGIN = "http://127.0.0.1:8765"
API = "/api/v1"

# error codes that mean "the security gate stopped this request"
AUTH_CODES = frozenset(
    {"login_required", "origin_rejected", "csrf_failed", "invalid_token", "token_scope", "bad_host"}
)

# Every (METHOD, path) of the app and the scope ARCHITECTURE.md section 3.5/5 gives it.
#   R  read (browser or token)      B  browser only      P  propose (browser or token)
#   public  liveness probe (no login needed, invalid bearer still 401)
#   open    browser origin rules only, no login and no CSRF: GET /session and POST /session/login. A token
#           is refused (403 token_scope): it can neither log in nor be logged out.
# Every R/B/P route additionally needs a login session for a browser principal (401 login_required).
ROUTE_SCOPES: dict[tuple[str, str], str] = {
    ("GET", f"{API}/health"): "public",
    ("GET", f"{API}/session"): "open",
    ("POST", f"{API}/session/login"): "open",
    ("POST", f"{API}/session/logout"): "B",
    ("GET", f"{API}/audit"): "B",
    ("GET", f"{API}/settings"): "B",
    ("PUT", f"{API}/settings"): "B",
    ("POST", f"{API}/settings/api-token/rotate"): "B",
    ("GET", f"{API}/plan/status"): "R",
    ("POST", f"{API}/plan/init"): "B",
    ("PUT", f"{API}/plan/course-range"): "B",
    ("POST", f"{API}/plan/extend"): "B",
    ("GET", f"{API}/plan/template"): "R",
    ("GET", f"{API}/plan/days/{{date}}"): "R",
    ("GET", f"{API}/plan/weeks/{{week_start}}"): "R",
    ("POST", f"{API}/plan/operations"): "B",
    ("POST", f"{API}/plan/blocks/{{block_id}}/status"): "B",
    ("PATCH", f"{API}/plan/blocks/{{block_id}}/annotations"): "B",
    ("POST", f"{API}/plan/undo"): "B",
    ("GET", f"{API}/plan/versions"): "R",
    ("GET", f"{API}/plan/versions/{{version}}"): "R",
    ("POST", f"{API}/plan/stable-phase/preview"): "B",
    ("POST", f"{API}/plan/stable-phase/apply"): "B",
    ("GET", f"{API}/days/{{date}}/log"): "B",
    ("PUT", f"{API}/days/{{date}}/log"): "B",
    ("GET", f"{API}/today"): "B",
    ("GET", f"{API}/records"): "B",
    ("POST", f"{API}/records"): "B",
    ("GET", f"{API}/records/{{record_id}}"): "B",
    ("PATCH", f"{API}/records/{{record_id}}"): "B",
    ("DELETE", f"{API}/records/{{record_id}}"): "B",
    ("GET", f"{API}/records/{{record_id}}/audit"): "B",
    ("GET", f"{API}/timer"): "B",
    ("POST", f"{API}/timer/start"): "B",
    ("POST", f"{API}/timer/pause"): "B",
    ("POST", f"{API}/timer/resume"): "B",
    ("POST", f"{API}/timer/stop"): "B",
    ("POST", f"{API}/timer/heartbeat"): "B",
    ("POST", f"{API}/timer/{{timer_id}}/confirm"): "B",
    ("POST", f"{API}/timer/{{timer_id}}/discard"): "B",
    ("GET", f"{API}/effort/summary"): "R",
    ("GET", f"{API}/effort/day/{{date}}"): "B",
    ("GET", f"{API}/ai/context"): "R",
    ("POST", f"{API}/ai/context/export"): "B",
    ("GET", f"{API}/ai/schema/proposal"): "R",
    ("GET", f"{API}/ai/schema/context"): "R",
    ("GET", f"{API}/ai/prompt"): "R",
    ("POST", f"{API}/ai/proposals"): "P",
    ("GET", f"{API}/ai/proposals"): "R",
    ("GET", f"{API}/ai/proposals/{{proposal_id}}"): "R",
    ("POST", f"{API}/ai/proposals/{{proposal_id}}/apply"): "B",
    ("POST", f"{API}/ai/proposals/{{proposal_id}}/reject"): "B",
    ("POST", f"{API}/ai/proposals/{{proposal_id}}/rebase"): "B",
    ("GET", f"{API}/backup/export"): "B",
    ("POST", f"{API}/backup/inspect"): "B",
    ("POST", f"{API}/backup/restore"): "B",
    ("GET", f"{API}/backup/list"): "B",
}

# routes that FastAPI/Starlette or the SPA add on their own (not part of the /api/v1 contract)
FRAMEWORK_PUBLIC_PATHS = frozenset({"/api/openapi.json", "/api/docs", "/{full_path:path}"})

PATH_SAMPLES = {
    "date": "2026-10-06",
    "week_start": "2026-10-05",
    "block_id": "b_20261006_tue_A",
    "record_id": "r_000000000001",
    "timer_id": "t_000000000001",
    "proposal_id": "0b7c7d63-8f6c-4c85-9d3a-53d0c8f0a111",
    "version": "1",
}

SAFE = frozenset({"GET", "HEAD", "OPTIONS"})


def walk_routes(routes: Any) -> Iterator[Any]:
    """Every route object, recursing into routers that FastAPI keeps as `_IncludedRouter` wrappers."""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from walk_routes(inner.routes)
        else:
            yield route


def api_routes(app) -> list[APIRoute]:
    return [r for r in walk_routes(app.router.routes) if isinstance(r, APIRoute)]


def auth_dependencies(route: APIRoute) -> list[str]:
    """Names of the `security.require_*` callables reachable from the route's dependency tree."""
    found: list[str] = []

    def visit(dependant) -> None:
        for sub in dependant.dependencies:
            name = getattr(sub.call, "__name__", "")
            if getattr(sub.call, "__module__", "") == security.__name__ and name.startswith("require_"):
                found.append(name)
            visit(sub)

    visit(route.dependant)
    return found


def fill(path: str) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: PATH_SAMPLES[m.group(1)], path)


def error_code(response) -> str | None:
    try:
        return response.json()["error"]["code"]
    except Exception:
        return None


def db_fingerprint(cfg: Config) -> str:
    """Canonical dump of every backed-up table (real SQLite read) to prove a rejected request changed nothing."""
    conn = sqlite3.connect(str(cfg.db_path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        payload = backup_service.build_export(conn).payload
    finally:
        conn.close()
    payload = dict(payload)
    payload.pop("exported_at", None)
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


def raw_request(client: TestClient, method: str, path: str, headers: dict[str, str] | None = None, **kw):
    """A request whose headers are exactly `headers` (cookies of the client jar are dropped first)."""
    client.cookies.clear()
    return client.request(method, path, headers=headers or {}, **kw)


def fresh_secret_scan_targets(cfg: Config) -> list[str]:
    values = [security.read_token(cfg) or "", security.read_login_key(cfg) or ""]
    values.append(cfg.secret_path.read_text().strip())
    return [v for v in values if len(v) >= 20]
