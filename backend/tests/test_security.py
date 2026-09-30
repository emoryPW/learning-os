"""Security matrix: Host guard, principals and scopes, Origin/CSRF, API token lifecycle, SPA serving, headers."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from conftest import make_client
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient

from app import security
from app.config import Config
from app.main import create_app
from app.security import Principal

ORIGIN = "http://127.0.0.1:8765"
PROBE = "/api/v1/_probe"
BACKUP_PROBE = "/api/v1/backup/_probe"


@pytest.fixture
def probes(app, mount_router):
    router = APIRouter()

    @router.get(f"{PROBE}/read")
    def read(p: Principal = Depends(security.require_read)):
        return {"kind": p.kind, "actor": p.actor}

    @router.get(f"{PROBE}/browser")
    def browser_get(p: Principal = Depends(security.require_browser)):
        return {"kind": p.kind}

    @router.api_route(f"{PROBE}/browser", methods=["POST", "PUT", "PATCH", "DELETE"])
    def browser_write(p: Principal = Depends(security.require_browser)):
        return {"kind": p.kind}

    @router.post(f"{PROBE}/propose")
    def propose(p: Principal = Depends(security.require_propose)):
        return {"kind": p.kind, "actor": p.actor}

    @router.post(f"{BACKUP_PROBE}")
    def backup_probe(payload: dict, p: Principal = Depends(security.require_browser)):
        return {"keys": len(payload)}

    @router.post(f"{PROBE}/echo")
    def echo(payload: dict, p: Principal = Depends(security.require_propose)):
        return {"keys": len(payload)}

    mount_router(app, router)
    return app


def csrf_token_of(client: TestClient) -> str:
    return client.cookies["lo_csrf"]


def session_of(client: TestClient) -> str:
    """The client's login-session cookie as "name=value" (for hand-built requests)."""
    (name,) = [c.name for c in client.cookies.jar if c.name.startswith("lo_session_")]
    return f"{name}={client.cookies[name]}"


def raw_write(
    anon: TestClient,
    method="POST",
    path=f"{PROBE}/browser",
    *,
    origin=ORIGIN,
    site=None,
    token=None,
    cookie=None,
    header=None,
    extra=None,
    session=None,
):
    """A request with fully hand-crafted browser proofs (the anon client has no cookie jar content).

    `session` is a "name=value" login-session cookie: without it the request is not logged in, and every
    protected route answers 401 login_required before CSRF is even looked at."""
    headers = dict(extra or {})
    if origin is not None:
        headers["Origin"] = origin
    if site is not None:
        headers["Sec-Fetch-Site"] = site
    if token is not None:
        cookie = token if cookie is None else cookie
        header = token if header is None else header
    cookies = ([f"lo_csrf={cookie}"] if cookie is not None else []) + ([session] if session else [])
    if cookies:
        headers["Cookie"] = "; ".join(cookies)
    if header is not None:
        headers["X-CSRF-Token"] = header
    return anon.request(method, path, headers=headers)


def code(response) -> str:
    return response.json()["error"]["code"]


# --------------------------------------------------------------------------- Config


def test_config_defaults_and_derived_allowlists(tmp_path):
    cfg = Config(data_dir=tmp_path / "d", port=9000)
    assert cfg.host == "127.0.0.1"
    assert cfg.db_path == cfg.data_dir / "learning_os.sqlite3"
    assert cfg.allowed_hosts == {"127.0.0.1:9000", "localhost:9000", "[::1]:9000"}
    assert cfg.allowed_origins == {"http://127.0.0.1:9000", "http://localhost:9000", "http://[::1]:9000"}
    dev = Config(data_dir=tmp_path / "d", port=9000, dev=True)
    assert "localhost:5173" in dev.allowed_hosts and "http://localhost:5173" in dev.allowed_origins
    assert "127.0.0.1:9000" in dev.allowed_hosts


def test_config_refuses_non_loopback_host_and_bad_port(tmp_path):
    for host in ("0.0.0.0", "::", "192.168.1.5", "localhost", ""):
        with pytest.raises(ValueError):
            Config(data_dir=tmp_path, host=host)
    for port in (0, -1, 70000):
        with pytest.raises(ValueError):
            Config(data_dir=tmp_path, port=port)


def test_config_from_env(tmp_path):
    cfg = Config.from_env({"LEARNING_OS_DATA_DIR": str(tmp_path / "data"), "LEARNING_OS_PORT": "9123"})
    assert cfg.data_dir == (tmp_path / "data").resolve() and cfg.port == 9123
    assert not cfg.dev and not cfg.demo and cfg.host == "127.0.0.1"
    assert cfg.static_dir.name == "dist" and cfg.static_dir.parent.name == "frontend"

    demo = Config.from_env(
        {"LEARNING_OS_DATA_DIR": str(tmp_path / "data"), "LEARNING_OS_DEMO": "1", "LEARNING_OS_DEV": "true"}
    )
    assert demo.demo and demo.dev
    assert demo.data_dir == (tmp_path / "data" / "demo").resolve()
    assert demo.db_path != cfg.db_path

    default = Config.from_env({})
    assert (
        default.port == 8765
        and default.data_dir.name == "data"
        and default.data_dir.parent.name == "learning-os"
    )
    custom = Config.from_env({"LEARNING_OS_STATIC_DIR": str(tmp_path / "web")})
    assert custom.static_dir == (tmp_path / "web").resolve()
    for falsy in ("", "0", "no", "false"):
        assert not Config.from_env({"LEARNING_OS_DEV": falsy}).dev
    with pytest.raises(ValueError):
        Config.from_env({"LEARNING_OS_PORT": "abc"})


# --------------------------------------------------------------------------- Host guard


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "evil.example:8765",
        "127.0.0.1",
        "127.0.0.1:9999",
        "localhost",
        "0.0.0.0:8765",
        "127.0.0.1.evil.example:8765",
        "localhost:5173",
        "[::1]",
        "",
    ],
)
def test_wrong_host_is_rejected_with_400_bad_host(app, host):
    with TestClient(app, base_url=ORIGIN) as c:
        r = c.get("/api/v1/health", headers={"Host": host})
    assert r.status_code == 400 and code(r) == "bad_host"
    assert "Host" in r.json()["error"]["message"] and r.json()["error"]["hint"]


@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:8765", "LOCALHOST:8765", "[::1]:8765"])
def test_loopback_hosts_with_the_configured_port_are_accepted(app, host):
    with TestClient(app, base_url=ORIGIN) as c:
        assert c.get("/api/v1/health", headers={"Host": host}).status_code == 200


def test_host_guard_also_protects_the_spa_and_docs(cfg, tmp_path):
    static = tmp_path / "web"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html>ok")
    app = create_app(Config(data_dir=cfg.data_dir, port=8765, static_dir=static))
    with TestClient(app, base_url=ORIGIN) as c:
        for path in ("/", "/week", "/api/docs", "/api/openapi.json"):
            assert c.get(path, headers={"Host": "evil.example:8765"}).status_code == 400
            assert c.get(path).status_code == 200


def test_dev_mode_allows_the_vite_host_and_origin_only_in_dev(tmp_path):
    dev_app = create_app(Config(data_dir=tmp_path / "dev", port=8765, dev=True, static_dir=tmp_path / "x"))
    prod_app = create_app(Config(data_dir=tmp_path / "prod", port=8765, static_dir=tmp_path / "x"))
    with TestClient(dev_app, base_url="http://localhost:5173") as c:
        assert c.get("/api/v1/health").status_code == 200
        key = security.read_login_key(dev_app.state.cfg)
        session = c.post(
            "/api/v1/session/login", json={"key": key}, headers={"Origin": "http://localhost:5173"}
        )
        assert session.status_code == 200
        ok = c.put(
            "/api/v1/settings",
            json={},
            headers={"Origin": "http://localhost:5173", "X-CSRF-Token": session.json()["csrf_token"]},
        )
        assert ok.status_code == 200
    with TestClient(prod_app, base_url="http://localhost:5173") as c:
        assert c.get("/api/v1/health").status_code == 400


# --------------------------------------------------------------------------- browser writes: Origin / Sec-Fetch-Site


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_valid_browser_write_passes_for_every_unsafe_method(probes, client, method):
    r = client.request(method, f"{PROBE}/browser")
    assert r.status_code == 200 and r.json() == {"kind": "browser"}


@pytest.mark.parametrize(
    "origin",
    [
        "http://evil.example",
        "https://127.0.0.1:8765",
        "http://127.0.0.1:9999",
        "http://127.0.0.1",
        "http://127.0.0.1:8765.evil.example",
        "null",
        "http://localhost:5173",
        "HTTP://127.0.0.1:8765",
    ],
)
def test_cross_origin_write_is_rejected_even_with_valid_csrf(probes, client, anon_client, origin):
    token = csrf_token_of(client)
    r = raw_write(anon_client, origin=origin, token=token)
    assert r.status_code == 403 and code(r) == "origin_rejected"


def test_localhost_alias_origin_is_an_allowed_same_machine_origin(probes, client, anon_client):
    r = raw_write(
        anon_client, origin="http://localhost:8765", token=csrf_token_of(client), session=session_of(client)
    )
    assert r.status_code == 200


def test_write_without_origin_is_rejected_unless_fetch_metadata_says_same_origin(probes, client, anon_client):
    token, session = csrf_token_of(client), session_of(client)
    r = raw_write(anon_client, origin=None, token=token, session=session)
    assert r.status_code == 403 and code(r) == "origin_rejected"
    r = raw_write(anon_client, origin=None, site="same-site", token=token, session=session)
    assert r.status_code == 403 and code(r) == "origin_rejected"
    r = raw_write(anon_client, origin=None, site="none", token=token, session=session)
    assert r.status_code == 403
    r = raw_write(anon_client, origin=None, site="same-origin", token=token, session=session)
    assert r.status_code == 200


def test_cross_site_fetch_metadata_is_rejected_for_writes_and_reads(probes, client, anon_client):
    token = csrf_token_of(client)
    r = raw_write(anon_client, site="cross-site", token=token)
    assert r.status_code == 403 and code(r) == "origin_rejected"
    r = anon_client.get(
        f"{PROBE}/read", headers={"Sec-Fetch-Site": "cross-site", "Cookie": f"lo_csrf={token}"}
    )
    assert r.status_code == 403 and code(r) == "origin_rejected"
    r = anon_client.get(
        f"{PROBE}/read", headers={"Sec-Fetch-Site": "same-origin", "Cookie": session_of(client)}
    )
    assert r.status_code == 200


def test_cross_origin_read_with_foreign_origin_header_is_rejected(probes, client, anon_client):
    r = anon_client.get(
        f"{PROBE}/read",
        headers={"Origin": "http://evil.example", "Cookie": f"lo_csrf={csrf_token_of(client)}"},
    )
    assert r.status_code == 403 and code(r) == "origin_rejected"


# --------------------------------------------------------------------------- browser writes: CSRF double submit


def test_missing_csrf_header_is_rejected(probes, client, anon_client):
    r = raw_write(anon_client, cookie=csrf_token_of(client), session=session_of(client))
    assert r.status_code == 403 and code(r) == "csrf_failed"


def test_missing_csrf_cookie_is_rejected(probes, client, anon_client):
    r = raw_write(anon_client, header=csrf_token_of(client), session=session_of(client))
    assert r.status_code == 403 and code(r) == "csrf_failed"


def test_missing_both_csrf_parts_is_rejected(probes, client, anon_client):
    r = raw_write(anon_client, session=session_of(client))
    assert r.status_code == 403 and code(r) == "csrf_failed"


def test_csrf_pair_without_a_login_session_is_login_required_not_csrf_failed(probes, client, anon_client):
    """Authentication first: whatever an unauthenticated client forges, it learns nothing about CSRF acceptance."""
    good = csrf_token_of(client)
    for r in (
        raw_write(anon_client, token=good),  # a perfectly valid pair, but nobody is logged in
        raw_write(anon_client, token="attacker-chosen-value"),
        raw_write(anon_client),
    ):
        assert r.status_code == 401 and code(r) == "login_required"


def test_cookie_and_header_must_match(probes, client, anon_client, app, cfg):
    other = make_other_token(app)
    good = csrf_token_of(client)
    r = raw_write(anon_client, cookie=good, header=other, session=session_of(client))
    assert r.status_code == 403 and code(r) == "csrf_failed"


def make_other_token(app) -> str:
    """A second validly signed token (same secret) so mismatch is tested independently of signature checks."""
    return security.make_csrf_value(app.state.server_secret)


def test_tampered_csrf_cookie_is_rejected_even_when_header_matches(probes, client, anon_client):
    good = csrf_token_of(client)
    nonce, sig = good.split(".")
    for forged in (
        f"{nonce}.{sig[:-1]}{'A' if sig[-1] != 'A' else 'B'}",
        f"x{nonce}.{sig}",
        nonce,
        f"{nonce}.",
        ".",
        "a.b.c",
        good + "x",
        "attacker-chosen-value",
    ):
        r = raw_write(anon_client, token=forged, session=session_of(client))
        assert r.status_code == 403 and code(r) == "csrf_failed", forged


def test_csrf_signed_by_another_installation_is_rejected(probes, tmp_path, client, anon_client):
    foreign_cfg = Config(data_dir=tmp_path / "other", port=8765, static_dir=tmp_path / "x")
    foreign_app = create_app(foreign_cfg)
    with make_client(foreign_app, foreign_cfg, "browser") as foreign:
        foreign_token = csrf_token_of(foreign)
    r = raw_write(anon_client, token=foreign_token, session=session_of(client))
    assert r.status_code == 403 and code(r) == "csrf_failed"


def test_forged_cookie_via_double_submit_without_the_server_secret_fails(probes, client, anon_client):
    forged = "aaaaaaaaaaaaaaaaaaaaaa." + "b" * 43
    assert raw_write(anon_client, token=forged, session=session_of(client)).status_code == 403


def test_csrf_is_not_required_for_safe_methods(probes, client, anon_client):
    r = anon_client.get(f"{PROBE}/browser", headers={"Origin": ORIGIN, "Cookie": session_of(client)})
    assert r.status_code == 200


# --------------------------------------------------------------------------- session / cookie


def test_login_sets_a_strict_script_readable_csrf_cookie_and_returns_the_same_value(app, cfg, login_key):
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        r = c.post("/api/v1/session/login", json={"key": login_key})
        assert r.status_code == 200
        body = r.json()
        assert set(body) == {
            "authenticated",
            "csrf_token",
            "timezone",
            "demo",
            "plan_version",
            "initialized",
            "app_version",
        }
        assert body["authenticated"] is True
        assert body["timezone"] == "America/Chicago" and body["demo"] is False
        assert body["plan_version"] == 0 and body["initialized"] is False
        (cookie,) = [h for h in r.headers.get_list("set-cookie") if h.startswith("lo_csrf=")]
        assert cookie.startswith(f"lo_csrf={body['csrf_token']}")
        assert "samesite=strict" in cookie.lower() and "path=/" in cookie.lower()
        assert "httponly" not in cookie.lower()
        assert security.is_valid_csrf_value(app.state.server_secret, body["csrf_token"])
        assert r.headers["cache-control"] == "no-store"
        again = c.get("/api/v1/session")
        assert again.json()["csrf_token"] == body["csrf_token"]  # a valid cookie is kept: tabs do not fight


def test_session_replaces_a_tampered_csrf_cookie_for_a_logged_in_browser(app, client, anon_client):
    r = anon_client.get(
        "/api/v1/session", headers={"Origin": ORIGIN, "Cookie": f"lo_csrf=garbage; {session_of(client)}"}
    )
    assert r.status_code == 200 and r.json()["authenticated"] is True
    assert security.is_valid_csrf_value(app.state.server_secret, r.json()["csrf_token"])
    assert r.json()["csrf_token"] != "garbage"


def test_session_is_browser_only_and_reflects_state(client, token_client, anon_client, conn):
    r = token_client.get("/api/v1/session")
    assert r.status_code == 403 and code(r) == "token_scope"
    visitor = anon_client.get(
        "/api/v1/session"
    )  # open: a visitor without a login just learns "not logged in"
    assert visitor.status_code == 200 and visitor.json()["authenticated"] is False
    conn.execute(
        "INSERT INTO settings(key,value_json,updated_at) VALUES ('plan','{}','2026-01-01T00:00:00.000000Z')"
    )
    conn.execute(
        "INSERT INTO plan_versions(created_at,source,summary) VALUES ('2026-01-01T00:00:00.000000Z','seed','s')"
    )
    body = client.get("/api/v1/session").json()
    assert body["authenticated"] is True and body["initialized"] is True and body["plan_version"] == 1
    assert visitor.json()["initialized"] is None and visitor.json()["plan_version"] is None


def test_demo_flag_is_reported_by_the_session_even_before_login(tmp_path):
    app = create_app(Config(data_dir=tmp_path / "demo", port=8765, demo=True, static_dir=tmp_path / "x"))
    with TestClient(app, base_url=ORIGIN) as c:
        assert c.get("/api/v1/session", headers={"Origin": ORIGIN}).json()["demo"] is True


# --------------------------------------------------------------------------- reads without proof


def test_reads_need_either_a_token_or_a_login_session(probes, client, token_client, anon_client):
    r = anon_client.get(f"{PROBE}/read")
    assert r.status_code == 401 and code(r) == "login_required"
    # Origin, Fetch Metadata and a CSRF cookie are things a script can set itself: none of them is a login
    for headers in (
        {"Origin": ORIGIN},
        {"Sec-Fetch-Site": "same-origin"},
        {"Origin": ORIGIN, "Cookie": f"lo_csrf={csrf_token_of(client)}"},
    ):
        r = anon_client.get(f"{PROBE}/read", headers=headers)
        assert r.status_code == 401 and code(r) == "login_required", headers
    # typing an API URL into the address bar: no Origin, Sec-Fetch-Site none, but the strict cookie is sent
    r = anon_client.get(f"{PROBE}/read", headers={"Sec-Fetch-Site": "none", "Cookie": session_of(client)})
    assert r.status_code == 200 and r.json()["kind"] == "browser"
    assert token_client.get(f"{PROBE}/read").json() == {"kind": "token", "actor": "api"}


def test_health_is_reachable_without_any_proof(anon_client):
    r = anon_client.get("/api/v1/health")
    assert (
        r.status_code == 200
        and r.json()["status"] == "ok"
        and set(r.json()) == {"status", "version", "proof"}
    )
    assert r.json()["proof"] is None  # a proof only comes with a challenge (test_health_proof.py)


def test_health_still_rejects_an_invalid_bearer_header(anon_client):
    r = anon_client.get("/api/v1/health", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401 and code(r) == "invalid_token"


# --------------------------------------------------------------------------- tokens and scopes


def test_token_can_read_and_propose_but_not_use_browser_only_endpoints(probes, token_client):
    assert token_client.get(f"{PROBE}/read").json() == {"kind": "token", "actor": "api"}
    assert token_client.post(f"{PROBE}/propose").json() == {"kind": "token", "actor": "api"}
    for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        r = token_client.request(method, f"{PROBE}/browser")
        assert r.status_code == 403 and code(r) == "token_scope", method
    assert "API token" in r.json()["error"]["message"] and r.json()["error"]["hint"]
    for path in ("/api/v1/settings", "/api/v1/session", "/api/v1/audit"):
        r = token_client.get(path)
        assert r.status_code == 403 and code(r) == "token_scope", path
    assert token_client.put("/api/v1/settings", json={}).status_code == 403
    assert token_client.post("/api/v1/settings/api-token/rotate").status_code == 403


def test_token_bearer_scheme_is_case_insensitive(probes, api_token, anon_client):
    for scheme in ("Bearer", "bearer", "BEARER"):
        r = anon_client.get(f"{PROBE}/read", headers={"Authorization": f"{scheme} {api_token}"})
        assert r.status_code == 200 and r.json()["kind"] == "token"


@pytest.mark.parametrize(
    "header",
    ["Bearer wrong-token", "Bearer", "Bearer   ", "Basic dXNlcjpwdw==", "Token abc", "abc", "", "Bearer a b"],
)
def test_present_but_invalid_authorization_is_401_on_every_scope(probes, anon_client, header):
    for method, path in [
        ("GET", f"{PROBE}/read"),
        ("GET", f"{PROBE}/browser"),
        ("POST", f"{PROBE}/browser"),
        ("POST", f"{PROBE}/propose"),
        ("GET", "/api/v1/health"),
        ("GET", "/api/v1/session"),
    ]:
        r = anon_client.request(method, path, headers={"Authorization": header})
        assert r.status_code == 401 and code(r) == "invalid_token", (method, path, header)
        assert r.headers["www-authenticate"] == "Bearer"


def test_invalid_token_is_not_rescued_by_valid_browser_proofs(probes, client):
    for path in (f"{PROBE}/read", f"{PROBE}/browser"):
        r = client.get(path, headers={"Authorization": "Bearer nope"})
        assert r.status_code == 401 and code(r) == "invalid_token"
    r = client.post(f"{PROBE}/browser", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_valid_token_needs_no_origin_or_csrf_for_proposals_but_browser_writes_do(
    probes, token_client, anon_client
):
    assert token_client.post(f"{PROBE}/propose").status_code == 200
    assert anon_client.post(f"{PROBE}/propose").status_code == 403  # no Origin: not a browser at all
    # a script that sets Origin itself is a browser-shaped request without a login: 401, never a write
    forged = anon_client.post(f"{PROBE}/propose", headers={"Origin": ORIGIN})
    assert forged.status_code == 401 and code(forged) == "login_required"


def test_token_in_query_string_or_body_or_cookie_is_never_accepted(probes, api_token, anon_client):
    assert anon_client.get(f"{PROBE}/read", params={"token": api_token}).status_code == 401
    assert anon_client.get(f"{PROBE}/read", params={"access_token": api_token}).status_code == 401
    assert anon_client.post(f"{PROBE}/propose", params={"token": api_token}).status_code == 403
    assert anon_client.get(f"{PROBE}/read", headers={"Cookie": f"api_token={api_token}"}).status_code == 401
    assert anon_client.get(f"{PROBE}/read", headers={"X-API-Token": api_token}).status_code == 401


def test_token_client_ignores_cookies_and_origin_for_scope_decisions(probes, api_token, client):
    r = client.get(f"{PROBE}/read", headers={"Authorization": f"Bearer {api_token}"})
    assert r.json()["kind"] == "token"
    r = client.post(f"{PROBE}/browser", headers={"Authorization": f"Bearer {api_token}"})
    assert r.status_code == 403 and code(r) == "token_scope"


def test_verify_token_uses_constant_time_comparison(cfg, app, monkeypatch):
    calls = []
    real = security.hmac.compare_digest

    def spy(a, b):
        calls.append((type(a), type(b)))
        return real(a, b)

    monkeypatch.setattr(security.hmac, "compare_digest", spy)
    token = security.read_token(cfg)
    assert security.verify_token(cfg, token)
    assert not security.verify_token(cfg, token + "x")
    assert not security.verify_token(cfg, "")
    assert not security.verify_token(cfg, "é" * 10)
    assert calls and all(kinds == (bytes, bytes) for kinds in calls)
    assert not security.verify_token(cfg, "x" * 1000)


# --------------------------------------------------------------------------- token lifecycle


def test_rotate_invalidates_old_token_and_returns_the_new_one_once(
    probes, client, token_client, api_token, app, cfg
):
    assert token_client.get(f"{PROBE}/read").status_code == 200
    r = client.post("/api/v1/settings/api-token/rotate")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"token", "note"} and body["token"] != api_token
    assert r.headers["cache-control"] == "no-store"
    assert len(body["token"]) >= 40
    assert security.read_token(cfg) == body["token"]

    old = token_client.get(f"{PROBE}/read")
    assert old.status_code == 401 and code(old) == "invalid_token"
    with TestClient(app, base_url=ORIGIN, headers={"Authorization": f"Bearer {body['token']}"}) as fresh:
        assert fresh.get(f"{PROBE}/read").status_code == 200
    second = client.post("/api/v1/settings/api-token/rotate").json()["token"]
    assert second not in (body["token"], api_token)
    with TestClient(app, base_url=ORIGIN, headers={"Authorization": f"Bearer {body['token']}"}) as stale:
        assert stale.get(f"{PROBE}/read").status_code == 401


def test_rotate_requires_browser_proofs(anon_client, token_client, api_token, cfg):
    assert token_client.post("/api/v1/settings/api-token/rotate").status_code == 403
    assert anon_client.post("/api/v1/settings/api-token/rotate").status_code == 403
    forged = anon_client.post("/api/v1/settings/api-token/rotate", headers={"Origin": ORIGIN})
    assert forged.status_code == 401 and code(forged) == "login_required"
    assert security.read_token(cfg) == api_token


def test_rotation_is_audited_without_the_token(client, conn):
    new_token = client.post("/api/v1/settings/api-token/rotate").json()["token"]
    rows = conn.execute("SELECT * FROM audit_log WHERE entity='token'").fetchall()
    assert len(rows) == 1 and rows[0]["action"] == "rotate" and rows[0]["actor"] == "user"
    assert all(new_token not in str(tuple(r)) for r in rows)


def test_api_token_never_appears_in_any_response_except_rotate(
    app, client, anon_client, token_client, api_token, login_key, cfg, tmp_path
):
    static = tmp_path / "web"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>x</title>")
    (static / "app.js").write_text("console.log(1)")
    web_cfg = Config(data_dir=cfg.data_dir, port=8765, static_dir=static)
    web_app = create_app(web_cfg)
    with make_client(web_app, web_cfg, "browser") as web:
        responses = [
            client.get("/api/v1/session"),
            client.get("/api/v1/health"),
            client.get("/api/v1/settings"),
            client.put("/api/v1/settings", json={"timer_stale_minutes": 25}),
            client.get("/api/v1/audit"),
            client.get("/api/openapi.json"),
            client.get("/api/docs"),
            client.get("/api/v1/nope"),
            client.put("/api/v1/settings", json={"bogus": 1}),
            client.post("/api/v1/health"),
            token_client.get("/api/v1/settings"),
            anon_client.get("/api/v1/settings"),
            anon_client.get("/api/v1/health", headers={"Authorization": f"Bearer {api_token}x"}),
            web.get("/"),
            web.get("/week"),
            web.get("/app.js"),
        ]
    secret = security.ensure_server_secret(cfg).decode()
    for r in responses:
        blob = r.text + " ".join(f"{k}: {v}" for k, v in r.headers.items())
        assert api_token not in blob and secret not in blob and login_key not in blob
    audit_rows = client.get("/api/v1/audit").text
    assert api_token not in audit_rows and login_key not in audit_rows


def test_token_and_secret_files_are_private_and_stable(cfg, app):
    for name in ("api_token", "server_secret"):
        path = cfg.data_dir / name
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(cfg.data_dir.stat().st_mode) == 0o700
    token = security.read_token(cfg)
    secret = (cfg.data_dir / "server_secret").read_text()
    again = create_app(cfg)
    assert security.read_token(cfg) == token and (cfg.data_dir / "server_secret").read_text() == secret
    assert again.state.server_secret == app.state.server_secret


def test_ensure_token_tightens_loose_permissions_and_repairs_corrupt_files(cfg, app):
    path = cfg.data_dir / "api_token"
    original = path.read_text().strip()
    os.chmod(path, 0o644)
    assert security.ensure_token(cfg) == original
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.write_text("short\n")
    repaired = security.ensure_token(cfg)
    assert repaired != "short" and len(repaired) >= 40 and security.read_token(cfg) == repaired
    path.write_text("")
    assert security.read_token(cfg) is None
    assert not security.verify_token(cfg, "")
    assert security.ensure_token(cfg) == security.read_token(cfg)


def test_rotate_token_produces_high_entropy_unique_tokens_with_private_mode(cfg, app):
    seen = {security.rotate_token(cfg) for _ in range(20)}
    assert len(seen) == 20 and all(len(t) >= 40 for t in seen)
    assert stat.S_IMODE((cfg.data_dir / "api_token").stat().st_mode) == 0o600
    assert not list(cfg.data_dir.glob("api_token.tmp*"))


def test_data_dir_permissions_are_only_changed_when_the_app_created_it(tmp_path):
    existing = tmp_path / "mine"
    existing.mkdir()
    os.chmod(existing, 0o755)
    create_app(Config(data_dir=existing, static_dir=tmp_path / "x"))
    assert stat.S_IMODE(existing.stat().st_mode) == 0o755
    assert stat.S_IMODE((existing / "api_token").stat().st_mode) == 0o600
    assert stat.S_IMODE((existing / "learning_os.sqlite3").stat().st_mode) == 0o600


# --------------------------------------------------------------------------- CORS / methods


def test_no_cors_headers_are_ever_sent(probes, client, anon_client):
    for origin in ("http://evil.example", ORIGIN, "null"):
        for r in (
            anon_client.get("/api/v1/health", headers={"Origin": origin}),
            anon_client.options(
                f"{PROBE}/read", headers={"Origin": origin, "Access-Control-Request-Method": "POST"}
            ),
            anon_client.request("POST", f"{PROBE}/browser", headers={"Origin": origin}),
        ):
            assert not any(h.lower().startswith("access-control-") for h in r.headers), r.headers
    preflight = anon_client.options(
        f"{PROBE}/browser", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"}
    )
    assert preflight.status_code in (403, 405)


# --------------------------------------------------------------------------- SPA serving


@pytest.fixture
def spa(tmp_path, cfg):
    static = tmp_path / "web"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><html><body>INDEX</body></html>")
    (static / "assets" / "app-abc123.js").write_text("console.log('app')")
    (static / ".hidden").write_text("HIDDEN")
    (tmp_path / "outside-secret.txt").write_text("TOP-SECRET-OUTSIDE")
    (cfg.data_dir.parent / "secret_sibling.txt").write_text("SIBLING-SECRET")
    os.symlink(tmp_path / "outside-secret.txt", static / "leak.txt")
    os.symlink(tmp_path, static / "escape-dir")
    app = create_app(Config(data_dir=cfg.data_dir, port=8765, static_dir=static))
    with TestClient(app, base_url=ORIGIN) as c:
        yield c, static


def _log_in(c, cfg) -> None:
    key = security.read_login_key(cfg)
    assert c.post("/api/v1/session/login", json={"key": key}, headers={"Origin": ORIGIN}).status_code == 200


def test_spa_index_is_served_no_store_and_hands_a_csrf_cookie_only_to_a_logged_in_browser(spa, cfg):
    c, _ = spa
    r = c.get("/")
    assert r.status_code == 200 and "INDEX" in r.text
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["content-type"].startswith("text/html")
    assert "set-cookie" not in r.headers  # a visitor without a login gets the page and nothing else
    _log_in(c, cfg)
    cookie = c.get("/").headers["set-cookie"]
    assert (
        cookie.startswith("lo_csrf=")
        and "samesite=strict" in cookie.lower()
        and "httponly" not in cookie.lower()
    )
    assert c.head("/").status_code == 200


def test_spa_history_fallback_for_client_routes_but_not_for_api_or_missing_assets(spa, cfg):
    c, _ = spa
    for route in ("/week", "/effort", "/ai", "/week/2027-01-04", "/some/deep/route"):
        r = c.get(route)
        assert r.status_code == 200 and "INDEX" in r.text and "set-cookie" not in r.headers, route
    _log_in(c, cfg)
    for route in ("/week", "/some/deep/route"):
        assert "lo_csrf" in c.get(route).headers["set-cookie"], route
    r = c.get("/assets/app-abc123.js")
    assert r.status_code == 200 and "console.log('app')" in r.text
    assert "lo_csrf" not in r.headers.get("set-cookie", "")
    for missing in ("/assets/missing.js", "/favicon.ico", "/nope.css"):
        r = c.get(missing)
        assert r.status_code == 404 and code(r) == "not_found"
    for api in ("/api/v1/unknown", "/api/unknown", "/api"):
        r = c.get(api)
        assert r.status_code == 404 and code(r) == "not_found" and "INDEX" not in r.text
    assert c.post("/week").status_code == 405


def test_spa_responses_carry_nosniff_and_the_restrictive_csp(spa):
    c, _ = spa
    expected = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    for path in ("/", "/week", "/assets/app-abc123.js", "/assets/missing.js"):
        r = c.get(path)
        assert r.headers["content-security-policy"] == expected, path
        assert r.headers["x-content-type-options"] == "nosniff"
    api = c.get("/api/v1/health")
    assert api.headers["x-content-type-options"] == "nosniff" and "content-security-policy" not in api.headers
    assert api.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "path",
    [
        "/../outside-secret.txt",
        "/%2e%2e/outside-secret.txt",
        "/%2e%2e%2foutside-secret.txt",
        "/..%2foutside-secret.txt",
        "/assets/../../outside-secret.txt",
        "/assets/%2e%2e/%2e%2e/outside-secret.txt",
        "/assets/..%2f..%2foutside-secret.txt",
        "//etc/passwd",
        "/%2fetc/passwd",
        "/leak.txt",
        "/escape-dir/outside-secret.txt",
        "/.hidden",
        "/assets/.%2e/.hidden",
        "/%00",
        "/assets/app.js%00.txt",
        "/..\\..\\outside-secret.txt",
        "/%2e%2e%5coutside-secret.txt",
        "/../secret_sibling.txt",
        "/..%2f..%2fdata%2fapi_token",
        "/assets/../../data/api_token",
    ],
)
def test_spa_never_serves_files_outside_the_static_directory(spa, path):
    c, static = spa
    r = c.get(path)
    body = r.text
    for secret in (
        "TOP-SECRET-OUTSIDE",
        "SIBLING-SECRET",
        "HIDDEN",
        "root:",
        security.read_token(static.parent / "data") or "-none-",
    ):
        assert secret not in body, (path, secret)
    assert r.status_code in (200, 400, 404, 422)
    if r.status_code == 200:
        assert "INDEX" in body  # only ever the SPA shell


def test_spa_missing_build_gives_a_clear_404(app, anon_client):
    r = anon_client.get("/")
    assert r.status_code == 404 and code(r) == "frontend_not_built"
    assert "scripts" in r.json()["error"]["hint"]


# --------------------------------------------------------------------------- request body limits


def test_oversized_body_is_rejected_by_content_length(probes, token_client):
    big = b'{"k":"' + b"a" * (512 * 1024) + b'"}'
    r = token_client.post(f"{PROBE}/echo", content=big, headers={"content-type": "application/json"})
    assert r.status_code == 413 and code(r) == "payload_too_large"
    ok = token_client.post(f"{PROBE}/echo", json={"k": "a" * 1000})
    assert ok.status_code == 200 and ok.json() == {"keys": 1}


def test_oversized_streamed_body_without_content_length_is_rejected(probes, token_client):
    def chunks():
        yield b'{"k":"'
        for _ in range(80):
            yield b"a" * 8192
        yield b'"}'

    r = token_client.post(f"{PROBE}/echo", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413 and code(r) == "payload_too_large"


def test_backup_paths_allow_larger_bodies_up_to_five_megabytes(probes, client):
    body = b'{"k":"' + b"a" * (1024 * 1024) + b'"}'
    r = client.post(BACKUP_PROBE, content=body, headers={"content-type": "application/json"})
    assert r.status_code == 200 and r.json() == {"keys": 1}
    huge = b'{"k":"' + b"a" * (5 * 1024 * 1024 + 10) + b'"}'
    r = client.post(BACKUP_PROBE, content=huge, headers={"content-type": "application/json"})
    assert r.status_code == 413 and code(r) == "payload_too_large"


# --------------------------------------------------------------------------- router registry


def test_main_only_skips_router_modules_that_do_not_exist(tmp_path, monkeypatch):
    import app.main as main
    import app.routers as routers_pkg

    package_dir = tmp_path / "extra_routers"
    package_dir.mkdir()
    (package_dir / "broken.py").write_text(
        "import module_that_definitely_does_not_exist_xyz\nrouter = None\n"
    )
    (package_dir / "good.py").write_text(
        "from fastapi import APIRouter\nrouter = APIRouter(prefix='/api/v1/_good')\n\n@router.get('/ping')\n"
        "def ping():\n    return {'pong': True}\n"
    )
    monkeypatch.setattr(routers_pkg, "__path__", [*routers_pkg.__path__, str(package_dir)])
    cfg = Config(data_dir=tmp_path / "d", static_dir=tmp_path / "x")

    monkeypatch.setattr(main, "ROUTER_MODULES", ["system", "not_written_yet", "good"])
    app = main.create_app(cfg)
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        assert c.get("/api/v1/_good/ping").json() == {"pong": True}
        assert c.get("/api/v1/health").status_code == 200

    monkeypatch.setattr(main, "ROUTER_MODULES", ["system", "broken"])
    with pytest.raises(ModuleNotFoundError, match="module_that_definitely_does_not_exist_xyz"):
        main.create_app(cfg)


def test_openapi_and_docs_are_served_under_api(app, anon_client):
    r = anon_client.get("/api/openapi.json")
    assert r.status_code == 200
    schema = r.json()
    assert "/api/v1/health" in schema["paths"] and "/api/v1/session" in schema["paths"]
    assert "/api/v1/settings/api-token/rotate" in schema["paths"]
    assert anon_client.get("/api/docs").status_code == 200
    assert anon_client.get("/docs").status_code in (404,)
    assert anon_client.get("/openapi.json").status_code in (404,)


def test_the_docs_page_cdn_dependency_is_disclosed_once_and_plainly(app, anon_client):
    """/api/docs loads Swagger UI from a CDN (audit A7): the description and AGENT_API.md must say so."""
    page = anon_client.get("/api/docs").text
    assert "cdn.jsdelivr.net" in page  # the fact being disclosed
    description = app.openapi()["info"]["description"]
    assert "cdn.jsdelivr.net" in description and "/api/openapi.json" in description and "联网" in description
    agent_api = (Path(__file__).resolve().parents[2] / "docs" / "AGENT_API.md").read_text(encoding="utf-8")
    assert "cdn.jsdelivr.net" in agent_api and "离线" in agent_api and "/api/openapi.json" in agent_api


def test_app_creation_is_idempotent_on_the_same_data_dir(cfg, app, conn):
    before = conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
    create_app(cfg)
    create_app(cfg)
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == before == 1


def test_principal_actor_values():
    assert Principal("browser").actor == "user" and Principal("token").actor == "api"
    assert Principal("browser").is_browser and not Principal("token").is_browser


def test_static_index_mtime_helper_paths_are_pathlib(cfg):
    assert isinstance(cfg.static_dir, Path) and cfg.static_dir.is_absolute()


# --------------------------------------------------------------------------- openapi dump


def test_openapi_dump_writes_schema_without_touching_real_data(tmp_path, monkeypatch, capsys):
    from app import openapi_dump

    untouched = tmp_path / "must-not-exist"
    monkeypatch.setenv("LEARNING_OS_DATA_DIR", str(untouched))
    out = tmp_path / "out" / "openapi.json"
    assert openapi_dump.main(["--out", str(out)]) == 0
    import json

    schema = json.loads(out.read_text(encoding="utf-8"))
    assert schema["openapi"].startswith("3.") and "/api/v1/health" in schema["paths"]
    assert "/api/v1/settings" in schema["paths"]
    assert not untouched.exists()
    assert openapi_dump.main(["--out", "-"]) == 0
    assert json.loads(capsys.readouterr().out)["info"]["title"]
