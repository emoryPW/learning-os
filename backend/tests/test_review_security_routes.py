"""Review (security lens): every route, every caller.

Table driven from the app's REAL route list, so a new route without an explicit auth dependency, or one whose
behaviour differs from the scope table (ARCHITECTURE.md sections 3.5 and 5), fails here.

Callers: a logged-in browser (session + Origin + CSRF), browser look-alikes that lack the login session (Origin
only, CSRF pair only, a validly signed CSRF pair, ...), a logged-in browser that lacks one of the other proofs, and
API-token clients.
"""

from __future__ import annotations

import pytest
from conftest import make_client, mint_session
from fastapi.testclient import TestClient
from review_security_util import (
    API,
    AUTH_CODES,
    FRAMEWORK_PUBLIC_PATHS,
    ORIGIN,
    ROUTE_SCOPES,
    SAFE,
    api_routes,
    auth_dependencies,
    db_fingerprint,
    error_code,
    fill,
    walk_routes,
)

from app import security

SCOPE_DEP = {
    "R": "require_read",
    "B": "require_browser",
    "P": "require_propose",
    "public": "require_public",
    "open": "require_open",
}


def _route_keys(app) -> set[tuple[str, str]]:
    keys = set()
    for route in api_routes(app):
        for method in route.methods - {"HEAD"}:
            keys.add((method, route.path))
    return keys


def test_every_api_route_is_classified_and_nothing_is_unclassified(app):
    """A new route must be added to the scope table on purpose (with its scope) or this test fails."""
    actual = _route_keys(app)
    assert actual == set(ROUTE_SCOPES), {
        "unclassified_new_routes": sorted(actual - set(ROUTE_SCOPES)),
        "table_entries_without_route": sorted(set(ROUTE_SCOPES) - actual),
    }


def test_every_api_route_has_exactly_one_explicit_auth_dependency_matching_its_scope(app):
    for route in api_routes(app):
        deps = auth_dependencies(route)
        assert len(deps) == 1, f"{sorted(route.methods)} {route.path} has auth dependencies {deps}"
        for method in route.methods - {"HEAD"}:
            expected = SCOPE_DEP[ROUTE_SCOPES[(method, route.path)]]
            assert deps == [expected], f"{method} {route.path}: {deps} != {expected}"


def test_only_documented_framework_routes_exist_outside_the_api_router(app):
    """Anything else (a stray Route/Mount without auth) fails: only OpenAPI/docs and the SPA catch-all."""
    others = []
    for route in walk_routes(app.router.routes):
        if route.__class__.__name__ == "APIRoute":
            continue
        others.append(getattr(route, "path", repr(route)))
    assert set(others) == FRAMEWORK_PUBLIC_PATHS, others
    # the SPA catch-all must be last so it can never shadow an API route
    last = [r for r in walk_routes(app.router.routes)][-1]
    assert getattr(last, "path", "") == "/{full_path:path}"


def test_openapi_documents_every_route_with_matching_security_scheme_only_on_token_scopes(app):
    spec = app.openapi()
    documented = {
        (method.upper(), path)
        for path, item in spec["paths"].items()
        for method in item
        if method in {"get", "post", "put", "patch", "delete"}
    }
    assert documented == set(ROUTE_SCOPES)
    assert set(spec.get("components", {}).get("securitySchemes", {})) <= {"HTTPBearer"}
    for (method, path), scope in ROUTE_SCOPES.items():
        operation = spec["paths"][path][method.lower()]
        has_bearer = bool(operation.get("security"))
        assert has_bearer == (scope in {"R", "P", "public"}), (method, path, scope)


# --------------------------------------------------------------------------- the caller matrix

CASES = sorted(ROUTE_SCOPES.items())


def _ids(items):
    return [f"{m} {p.removeprefix(API)}" for (m, p), _ in items]


def _body_kwargs(method: str) -> dict:
    return {} if method in SAFE else {"json": {}}


def _callers(app, cfg):
    """Fresh clients, each with a different set of proofs."""
    base = f"http://127.0.0.1:{cfg.port}"
    old_token = security.read_token(cfg)
    browser = make_client(app, cfg, "browser")
    csrf = browser.headers["X-CSRF-Token"]
    session_name, session_value = mint_session(app)

    def hand(headers: dict[str, str], *, session: bool = False, csrf_cookie: str | None = None) -> TestClient:
        client = TestClient(app, base_url=base, headers=headers)
        if session:
            client.cookies.set(session_name, session_value)
        if csrf_cookie is not None:
            client.cookies.set("lo_csrf", csrf_cookie)
        return client

    token = TestClient(app, base_url=base, headers={"Authorization": f"Bearer {old_token}"})
    invalid = TestClient(
        app, base_url=base, headers={"Authorization": "Bearer definitely-not-the-token-0123456789"}
    )
    invalid_with_browser = make_client(app, cfg, "browser")
    invalid_with_browser.headers["Authorization"] = "Bearer definitely-not-the-token-0123456789"
    return {
        "browser": browser,
        "anon": TestClient(app, base_url=base),
        # no login session: every one of these is something a script can set itself
        "origin_only": hand({"Origin": ORIGIN}),
        "header_only": hand({"Origin": ORIGIN, "X-CSRF-Token": csrf}),
        "cookie_only": hand({"Origin": ORIGIN}, csrf_cookie=csrf),
        "mismatched": hand({"Origin": ORIGIN, "X-CSRF-Token": csrf + "x"}, csrf_cookie=csrf),
        "forged": hand({"Origin": ORIGIN, "X-CSRF-Token": csrf}, csrf_cookie=csrf),  # even a valid pair
        # logged in, but missing one of the other browser proofs
        "session_only": hand({}, session=True),
        "session_origin_only": hand({"Origin": ORIGIN}, session=True),
        "session_no_origin": hand({"X-CSRF-Token": csrf}, session=True, csrf_cookie=csrf),
        "session_mismatched": hand(
            {"Origin": ORIGIN, "X-CSRF-Token": csrf + "x"}, session=True, csrf_cookie=csrf
        ),
        "token": token,
        "invalid": invalid,
        "invalid_with_browser": invalid_with_browser,
        "old_token": old_token,
    }


def _expect_rejection(response, code: str, status: int, who: str, label: str) -> None:
    assert response.status_code == status and error_code(response) == code, (
        f"{label} as {who}: expected {status} {code}, got {response.status_code} {response.text[:200]}"
    )


@pytest.mark.parametrize(("key", "scope"), CASES, ids=_ids(CASES))
def test_caller_matrix(app, cfg, key, scope):
    method, path_template = key
    label = f"{method} {path_template}"
    path = fill(path_template)
    unsafe = method not in SAFE
    callers = _callers(app, cfg)
    kwargs = _body_kwargs(method)
    before = db_fingerprint(cfg)

    def call(who: str):
        return callers[who].request(method, path, **kwargs)

    # invalid bearer: 401 invalid_token on EVERY scope, even with perfect browser proofs next to it
    for who in ("invalid", "invalid_with_browser"):
        _expect_rejection(call(who), "invalid_token", 401, who, label)

    if scope == "public":
        for who in ("anon", "token", "browser", "forged"):
            assert call(who).status_code == 200, who
        return
    if scope == "open":
        _expect_rejection(call("token"), "token_scope", 403, "token", label)
        if unsafe:  # POST /session/login: the origin rules of a browser write, but no CSRF and no session
            _expect_rejection(call("anon"), "origin_rejected", 403, "anon", label)
            assert error_code(call("forged")) not in AUTH_CODES, label  # reaches the handler (422: no body)
            assert call("forged").status_code == 422
        else:  # GET /session: everybody may ask; a visitor without a login just learns that
            for who in ("anon", "forged", "origin_only"):
                assert call(who).status_code == 200 and call(who).json()["authenticated"] is False, who
        assert db_fingerprint(cfg) == before
        return

    # ---- callers without a login session: 401 login_required (a write with no Origin at all: 403 origin_rejected)
    if unsafe:
        _expect_rejection(call("anon"), "origin_rejected", 403, "anon", label)
        _expect_rejection(call("session_no_origin"), "origin_rejected", 403, "session_no_origin", label)
        for who in ("origin_only", "header_only", "cookie_only", "mismatched", "forged"):
            _expect_rejection(call(who), "login_required", 401, who, label)
        for who in ("session_origin_only", "session_mismatched"):
            _expect_rejection(call(who), "csrf_failed", 403, who, label)
    else:
        for who in ("anon", "origin_only", "header_only", "cookie_only", "mismatched", "forged"):
            _expect_rejection(call(who), "login_required", 401, who, label)
        # a GET with just the login cookie is enough (an address-bar navigation or a download link)
        for who in ("session_only", "session_origin_only"):
            assert error_code(call(who)) not in AUTH_CODES, f"{label} as {who}"

    # ---- bearer token
    if scope == "B":
        _expect_rejection(call("token"), "token_scope", 403, "token", label)
    else:
        assert error_code(call("token")) not in AUTH_CODES, f"{label}: a valid token must pass scope {scope}"

    # nothing above may have changed any data
    assert db_fingerprint(cfg) == before, f"{label}: a rejected request changed the database"

    # ---- browser with login + Origin + CSRF passes the gate (the handler may still say 404/409/422)
    if path_template.endswith("/settings/api-token/rotate"):
        return  # would rotate the token; covered in test_review_security_token.py
    if path_template.endswith("/session/logout"):
        return  # ends the very session this loop is testing; covered in test_login_session.py
    response = call("browser")
    assert error_code(response) not in AUTH_CODES, f"{label}: {response.status_code} {response.text[:200]}"
    assert response.status_code < 500, f"{label}: server error {response.text[:300]}"


def test_revoked_token_is_rejected_on_every_route_right_after_rotation(app, cfg):
    callers = _callers(app, cfg)
    old = callers["old_token"]
    rotated = callers["browser"].post(f"{API}/settings/api-token/rotate")
    assert rotated.status_code == 200
    new = rotated.json()["token"]
    assert new != old
    stale = TestClient(
        app, base_url=f"http://127.0.0.1:{cfg.port}", headers={"Authorization": f"Bearer {old}"}
    )
    fresh = TestClient(
        app, base_url=f"http://127.0.0.1:{cfg.port}", headers={"Authorization": f"Bearer {new}"}
    )
    for (method, template), scope in ROUTE_SCOPES.items():
        path = fill(template)
        kwargs = _body_kwargs(method)
        response = stale.request(method, path, **kwargs)
        _expect_rejection(response, "invalid_token", 401, "revoked", f"{method} {template}")
        if scope in {"R", "P", "public"}:
            assert error_code(fresh.request(method, path, **kwargs)) not in AUTH_CODES


def test_head_and_options_never_reach_a_handler_or_reveal_cors(app, cfg):
    callers = _callers(app, cfg)
    for who in ("anon", "browser", "token"):
        client = callers[who]
        for (_, template), _scope in ROUTE_SCOPES.items():
            path = fill(template)
            for method in ("HEAD", "OPTIONS"):
                response = client.request(method, path)
                assert response.status_code in (401, 403, 404, 405), (who, method, path, response.status_code)
                assert not any(h.lower().startswith("access-control-") for h in response.headers)
                if method == "HEAD":
                    assert response.content == b""


@pytest.mark.parametrize("override", ["X-HTTP-Method-Override", "X-Method-Override", "X-HTTP-Method"])
def test_method_override_headers_are_ignored(app, cfg, override):
    """A GET carrying an override header must not become a write; a POST must not become a GET-like read."""
    callers = _callers(app, cfg)
    before = db_fingerprint(cfg)
    response = callers["browser"].get(f"{API}/settings", headers={override: "PUT"})
    assert response.status_code == 200
    anon = callers["anon"].request("POST", f"{API}/plan/undo", headers={override: "GET"})
    assert anon.status_code == 403 and error_code(anon) == "origin_rejected"
    tok = callers["token"].request("GET", f"{API}/plan/status", headers={override: "POST"})
    assert tok.status_code == 200
    assert db_fingerprint(cfg) == before
