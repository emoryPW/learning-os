"""Route table for the login gate (audit A1): every method+path the app exposes, taken from its own OpenAPI
document, must refuse a forged browser client (own Origin, a validly signed CSRF pair, no login) with 401 or 403,
except the documented public set. Nothing here is a hand-kept list of routes, so a new route is covered on arrival."""

from __future__ import annotations

import re

import pytest
from review_security_util import PATH_SAMPLES, SAFE, db_fingerprint, error_code

API = "/api/v1"
HTTP_METHODS = ("get", "post", "put", "patch", "delete")

# The complete list of things a caller without a login may do. Anything else must answer 401 or 403.
PUBLIC = {
    ("GET", f"{API}/health"): {200},  # liveness probe for the start scripts
    ("GET", f"{API}/session"): {200},  # answers authenticated=false, sets nothing
    ("POST", f"{API}/session/login"): {401, 403, 422},  # wrong key; no Origin at all; missing key
    ("GET", "/api/openapi.json"): {200},
    ("GET", "/api/docs"): {200},
}


def _fill(path: str) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: PATH_SAMPLES[m.group(1)], path)


def _all_operations(app) -> list[tuple[str, str]]:
    ops = []
    for path, item in app.openapi()["paths"].items():
        for method in HTTP_METHODS:
            if method in item:
                ops.append((method.upper(), path))
    return sorted(ops)


def _body(method: str) -> dict:
    return {} if method in SAFE else {"json": {"key": "definitely-not-the-login-key-0123456789"}}


def test_the_openapi_route_table_is_the_real_one_and_has_a_public_set_that_exists(app):
    ops = _all_operations(app)
    assert len(ops) >= 50
    for key in PUBLIC:
        assert key in ops or key[1].startswith("/api/docs") or key[1] == "/api/openapi.json", key


def test_forged_client_gets_401_or_403_on_every_route_except_the_public_set(app, cfg, forged_client):
    before = db_fingerprint(cfg)
    checked = 0
    for method, template in _all_operations(app):
        if (method, template) in PUBLIC:
            continue
        r = forged_client.request(method, _fill(template), **_body(method))
        assert r.status_code in (401, 403), f"{method} {template}: {r.status_code} {r.text[:200]}"
        assert error_code(r) in {"login_required", "origin_rejected", "csrf_failed"}, (method, template)
        assert "set-cookie" not in r.headers
        checked += 1
    assert checked >= 45
    assert db_fingerprint(cfg) == before


def test_forged_client_reads_are_login_required_not_merely_forbidden(app, forged_client):
    for method, template in _all_operations(app):
        if method != "GET" or ("GET", template) in PUBLIC:
            continue
        r = forged_client.get(_fill(template))
        assert r.status_code == 401 and error_code(r) == "login_required", template


def test_forged_client_with_a_made_up_session_cookie_fares_no_better(app, forged_client, cfg):
    forged_client.cookies.set(f"lo_session_{cfg.port}", "v1.4102444800.aaaaaaaaaaaaaaaaaaaaaa." + "c" * 43)
    for method, template in _all_operations(app):
        if (method, template) in PUBLIC:
            continue
        r = forged_client.request(method, _fill(template), **_body(method))
        assert r.status_code in (401, 403), f"{method} {template}: {r.status_code}"


def test_anonymous_and_origin_less_clients_get_401_or_403_on_every_route_except_the_public_set(
    app, anon_client
):
    for method, template in _all_operations(app):
        if (method, template) in PUBLIC:
            continue
        r = anon_client.request(method, _fill(template), **_body(method))
        assert r.status_code in (401, 403), f"{method} {template}: {r.status_code}"


@pytest.mark.parametrize(("method", "template"), sorted(PUBLIC))
def test_the_public_set_answers_without_a_login_and_hands_out_no_session(
    app, anon_client, forged_client, method, template
):
    for c in (anon_client, forged_client):
        r = c.request(method, _fill(template), **_body(method))
        assert r.status_code in PUBLIC[(method, template)], (method, template, r.status_code)
        assert not any(h.startswith("lo_session_") for h in r.headers.get_list("set-cookie"))


def test_token_client_still_reaches_exactly_the_read_and_propose_routes(app, cfg, token_client):
    """The token behaves as before: R and P pass the gate, B is 403 token_scope, and it never gets a cookie."""
    from review_security_util import ROUTE_SCOPES

    for (method, template), scope in sorted(ROUTE_SCOPES.items()):
        if scope == "public":
            continue
        r = token_client.request(method, _fill(template), **({} if method in SAFE else {"json": {}}))
        assert "set-cookie" not in r.headers
        if scope in ("B", "open"):
            assert r.status_code == 403 and error_code(r) == "token_scope", (method, template)
        else:
            assert error_code(r) not in {
                "login_required",
                "token_scope",
                "invalid_token",
                "origin_rejected",
            }, (
                method,
                template,
                r.status_code,
            )
