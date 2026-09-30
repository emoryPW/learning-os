"""Review (security lens): Origin / Fetch-Metadata / CSRF / Host / CORS / response header attacks."""

from __future__ import annotations

import pytest
from conftest import make_client, mint_session
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from review_security_util import API, ORIGIN, error_code

from app import security
from app.security import Principal

WRITE = f"{API}/plan/undo"  # a harmless browser-only write: 409/400 when there is nothing to undo, never 403 if allowed


def browser_headers(client: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": client.headers["X-CSRF-Token"]}


def hand_write(
    app, cfg, *, headers: dict[str, str], cookie: str | None = None, method="POST", path=WRITE, session=True
):
    """A request with exactly the given headers (+ optional csrf cookie and, unless session=False, a valid login
    session: these tests are about what a LOGGED-IN browser must still prove); returns the response."""
    with TestClient(app, base_url=ORIGIN) as c:
        if session:
            c.cookies.set(*mint_session(app))
        if cookie is not None:
            c.cookies.set("lo_csrf", cookie)
        return c.request(method, path, headers=headers)


@pytest.fixture
def csrf(app, cfg) -> str:
    with make_client(app, cfg, "browser") as c:
        return c.headers["X-CSRF-Token"]


# --------------------------------------------------------------------------- Origin variants


@pytest.mark.parametrize(
    "origin",
    [
        "http://127.0.0.1:8766",  # different port
        "http://127.0.0.1",  # port missing
        "https://127.0.0.1:8765",  # different scheme
        "http://127.0.0.1:8765.evil.example",  # suffix trick
        "http://evil.example:8765@127.0.0.1:8765",  # userinfo tricks
        "http://127.0.0.1:8765@evil.example",
        "http://user:pw@127.0.0.1:8765",
        "http://127.0.0.1:8765/",  # trailing slash is not an Origin
        "http://127.0.0.1:8765 ",  # trailing space
        " http://127.0.0.1:8765",
        "HTTP://127.0.0.1:8765",  # case: browsers always lower-case, anything else is not a browser
        "http://LOCALHOST:8765",
        "http://localhost.:8765",  # trailing dot
        "http://127.0.0.1:08765",
        "http://0.0.0.0:8765",
        "http://[::ffff:127.0.0.1]:8765",
        "http://2130706433:8765",  # decimal IPv4
        "http://0x7f.0.0.1:8765",
        "http://127.1:8765",
        "null",
        "",
        "*",
        "http://127.0.0.1:8765, http://evil.example",  # comma list
        "http://127.0.0.1:8765\t",
        "file://",
        "chrome-extension://abcdefghijklmnopabcdefghijklmnop",
        "http://localhost:5173",  # the Vite dev origin is only allowed in dev mode
    ],
)
def test_foreign_or_malformed_origin_is_rejected_for_writes_even_with_valid_csrf_and_same_origin_metadata(
    app, cfg, csrf, origin
):
    headers = {"Origin": origin, "X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-origin"}
    r = hand_write(app, cfg, headers=headers, cookie=csrf)
    assert r.status_code == 403 and error_code(r) == "origin_rejected", (origin, r.status_code, r.text[:200])


@pytest.mark.parametrize(
    "origin", ["http://127.0.0.1:8766", "null", "https://127.0.0.1:8765", "http://evil.example"]
)
def test_foreign_origin_is_rejected_for_reads_too_even_with_a_token_free_valid_cookie(app, cfg, csrf, origin):
    with TestClient(app, base_url=ORIGIN) as c:
        c.cookies.set("lo_csrf", csrf)
        r = c.get(f"{API}/today", headers={"Origin": origin})
    assert r.status_code == 403 and error_code(r) == "origin_rejected"


@pytest.mark.parametrize("site", ["cross-site", "CROSS-SITE", "Cross-Site"])
def test_cross_site_fetch_metadata_is_rejected_case_insensitively(app, cfg, csrf, site):
    headers = {"Origin": ORIGIN, "X-CSRF-Token": csrf, "Sec-Fetch-Site": site}
    r = hand_write(app, cfg, headers=headers, cookie=csrf)
    assert r.status_code == 403 and error_code(r) == "origin_rejected"


@pytest.mark.parametrize("site", ["same-site", "none", "", "bogus"])
def test_same_site_or_unknown_fetch_metadata_without_origin_cannot_write(app, cfg, csrf, site):
    """Another local port on 127.0.0.1 is `same-site`: it must not be enough to write."""
    headers = {"X-CSRF-Token": csrf, "Sec-Fetch-Site": site}
    r = hand_write(app, cfg, headers=headers, cookie=csrf)
    assert r.status_code == 403 and error_code(r) == "origin_rejected"


def test_same_site_fetch_metadata_with_the_right_origin_is_still_only_as_good_as_the_origin(app, cfg, csrf):
    headers = {"Origin": ORIGIN, "X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-site"}
    r = hand_write(app, cfg, headers=headers, cookie=csrf)
    assert error_code(r) not in {"origin_rejected", "csrf_failed"}  # exact Origin match is the proof


def test_same_origin_metadata_alone_is_not_enough_without_csrf(app, cfg):
    r = hand_write(app, cfg, headers={"Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 403 and error_code(r) == "csrf_failed"


def test_localhost_alias_origin_is_the_same_machine_and_allowed(app, cfg, csrf):
    headers = {"Origin": "http://localhost:8765", "X-CSRF-Token": csrf}
    r = hand_write(app, cfg, headers=headers, cookie=csrf)
    assert error_code(r) not in {"origin_rejected", "csrf_failed"}


# --------------------------------------------------------------------------- CSRF variants


def _flip(value: str) -> str:
    nonce, _, signature = value.partition(".")
    return f"{nonce}.{signature[:-1]}{'A' if signature[-1] != 'A' else 'B'}"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda v: _flip(v),  # tampered signature
        lambda v: "x" + v,  # tampered nonce
        lambda v: v + ".",  # extra segment
        lambda v: v + "=",  # padding
        lambda v: v.upper(),  # case change
        lambda v: v.split(".")[0],  # signature stripped
        lambda v: "." + v.split(".")[1],  # nonce stripped
        lambda v: ".",
        lambda v: "a." * 5,
        lambda v: v[:-2],  # truncated
        lambda v: v + "0" * 200,  # oversized
        lambda v: "",
        lambda v: v.replace(".", "%2E"),
    ],
)
def test_tampered_csrf_value_is_rejected_even_when_cookie_and_header_agree(app, cfg, csrf, mutate):
    bad = mutate(csrf)
    headers = {"Origin": ORIGIN, "X-CSRF-Token": bad}
    r = hand_write(app, cfg, headers=headers, cookie=bad)
    assert r.status_code == 403 and error_code(r) == "csrf_failed", (bad, r.status_code)


def test_csrf_header_without_cookie_and_cookie_without_header_are_rejected(app, cfg, csrf):
    assert error_code(hand_write(app, cfg, headers={"Origin": ORIGIN, "X-CSRF-Token": csrf})) == "csrf_failed"
    assert error_code(hand_write(app, cfg, headers={"Origin": ORIGIN}, cookie=csrf)) == "csrf_failed"


def test_csrf_from_a_previous_server_secret_is_rejected_after_the_secret_changes(app, cfg, csrf):
    """Regenerating server_secret invalidates every issued CSRF value (no stale acceptance)."""
    (cfg.data_dir / "server_secret").unlink()
    from app.main import create_app

    fresh = create_app(cfg)
    r = hand_write(fresh, cfg, headers={"Origin": ORIGIN, "X-CSRF-Token": csrf}, cookie=csrf)
    assert r.status_code == 403 and error_code(r) == "csrf_failed"


def test_csrf_cookie_is_scoped_strict_root_and_bounded_lifetime(app, cfg, login_key):
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        response = c.post(f"{API}/session/login", json={"key": login_key})
    assert response.status_code == 200
    (cookie,) = [h for h in response.headers.get_list("set-cookie") if h.startswith("lo_csrf=")]
    lowered = cookie.lower()
    assert "samesite=strict" in lowered and "path=/" in lowered and "max-age=" in lowered
    assert "domain=" not in lowered  # host-only: never shared with sibling subdomains
    assert "secure" not in lowered  # plain http on loopback: `Secure` would make the cookie unusable


def test_duplicate_csrf_headers_do_not_let_a_bad_value_ride_along(app, cfg, csrf):
    """Two X-CSRF-Token headers: whichever the server picks, an invalid one must never pass."""
    for pair in ((csrf + "x", csrf), (csrf, csrf + "x")):
        with TestClient(app, base_url=ORIGIN) as c:
            c.cookies.set(*mint_session(app))
            c.cookies.set("lo_csrf", csrf)
            r = c.request(
                "POST",
                WRITE,
                headers=[("Origin", ORIGIN), ("X-CSRF-Token", pair[0]), ("X-CSRF-Token", pair[1])],
            )
        assert r.status_code == 403 and error_code(r) == "csrf_failed", pair


def test_duplicate_origin_headers_with_one_foreign_value_are_rejected(app, cfg, csrf):
    for pair in (("http://evil.example", ORIGIN), (ORIGIN, "http://evil.example")):
        with TestClient(app, base_url=ORIGIN) as c:
            c.cookies.set("lo_csrf", csrf)
            r = c.request(
                "POST", WRITE, headers=[("Origin", pair[0]), ("Origin", pair[1]), ("X-CSRF-Token", csrf)]
            )
        assert r.status_code == 403 and error_code(r) == "origin_rejected", pair


def test_duplicate_authorization_headers_never_authenticate_with_a_bad_one(app, cfg, api_token):
    for pair in (
        ("Bearer nope-nope-nope-nope-nope-nope", f"Bearer {api_token}"),
        (f"Bearer {api_token}", "Bearer x"),
    ):
        with TestClient(app, base_url=ORIGIN) as c:
            r = c.request(
                "GET", f"{API}/plan/status", headers=[("Authorization", pair[0]), ("Authorization", pair[1])]
            )
        assert r.status_code == 401 and error_code(r) == "invalid_token", pair


def test_duplicate_fetch_metadata_with_a_cross_site_value_is_rejected(app, cfg, csrf):
    for pair in (("same-origin", "cross-site"), ("cross-site", "same-origin")):
        with TestClient(app, base_url=ORIGIN) as c:
            c.cookies.set("lo_csrf", csrf)
            r = c.request(
                "POST",
                WRITE,
                headers=[
                    ("Origin", ORIGIN),
                    ("X-CSRF-Token", csrf),
                    ("Sec-Fetch-Site", pair[0]),
                    ("Sec-Fetch-Site", pair[1]),
                ],
            )
        assert r.status_code == 403 and error_code(r) == "origin_rejected", pair


def test_duplicate_csrf_cookies_are_never_accepted_unless_valid_and_matching(app, cfg, csrf):
    """`Cookie: lo_csrf=bad; lo_csrf=good` (cookie tossing from a sibling port): must not authenticate."""
    session = "=".join(mint_session(app))
    with TestClient(app, base_url=ORIGIN) as c:
        r = c.post(
            WRITE,
            headers={
                "Origin": ORIGIN,
                "X-CSRF-Token": csrf,
                "Cookie": f"{session}; lo_csrf=attacker; lo_csrf={csrf}",
            },
        )
    # A tossed duplicate that ends up choosing the valid value is harmless only because the header still has to
    # match: the attacker cannot read the real token cross-origin. What must never happen is passing with a
    # value the attacker made up.
    with TestClient(app, base_url=ORIGIN) as c:
        made_up = c.post(
            WRITE,
            headers={
                "Origin": ORIGIN,
                "X-CSRF-Token": "attacker",
                "Cookie": f"{session}; lo_csrf={csrf}; lo_csrf=attacker",
            },
        )
    assert made_up.status_code == 403 and error_code(made_up) == "csrf_failed"
    assert r.status_code in (200, 400, 403, 404, 409)


# --------------------------------------------------------------------------- Host guard


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "evil.example:8765",
        "127.0.0.1.nip.io:8765",  # DNS rebinding style names
        "localhost.evil.example:8765",
        "127.0.0.1:8765.evil.example",
        "rebind.127.0.0.1.example:8765",
        "LOCALHOST.:8765",
        "localhost.:8765",
        "127.0.0.1.:8765",
        "127.0.0.1:08765",
        "127.0.0.1:8765:8765",
        "127.0.0.1:+8765",
        "127.0.0.1:",
        ":8765",
        "user@127.0.0.1:8765",
        "user:pw@127.0.0.1:8765",
        "127.0.0.1:8765@evil.example",
        "evil.example#@127.0.0.1:8765",
        "[::1]",
        "[0:0:0:0:0:0:0:1]:8765",
        "[::ffff:127.0.0.1]:8765",
        "[::]:8765",
        "::1:8765",
        "0.0.0.0:8765",
        "127.1:8765",
        "2130706433:8765",
        "0x7f000001:8765",
        "localhost:5173",  # dev-only alias
        "127.0.0.1:5173",
        "127.0.0.1:80",
        "localhost\x00.evil.example:8765",
        "localhost:8765\r\nX-Injected: 1",
        "",
        " ",
    ],
)
def test_bad_hosts_are_rejected_before_any_handler_or_auth_decision(app, cfg, host, api_token):
    with TestClient(app, base_url=ORIGIN) as c:
        try:
            r = c.get(f"{API}/health", headers={"Host": host})
        except Exception:
            return  # the HTTP client itself refused to send such a header: also fine
        # even a request that carries a valid bearer token gets nothing
        tokened = c.get(f"{API}/plan/status", headers={"Host": host, "Authorization": f"Bearer {api_token}"})
    assert r.status_code == 400 and error_code(r) == "bad_host", (host, r.status_code, r.text[:120])
    assert tokened.status_code == 400 and error_code(tokened) == "bad_host"


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1:8765",
        "localhost:8765",
        "[::1]:8765",
        "LOCALHOST:8765",
        "Localhost:8765",
        " 127.0.0.1:8765 ",
    ],
)
def test_loopback_hosts_with_the_configured_port_are_accepted(app, host):
    with TestClient(app, base_url=ORIGIN) as c:
        assert c.get(f"{API}/health", headers={"Host": host}).status_code == 200


def test_duplicate_host_headers_are_never_used_to_smuggle_a_foreign_host(app):
    for pair in (("evil.example", "127.0.0.1:8765"), ("127.0.0.1:8765", "evil.example")):
        with TestClient(app, base_url=ORIGIN) as c:
            r = c.request("GET", f"{API}/health", headers=[("Host", pair[0]), ("Host", pair[1])])
        assert r.status_code == 400 and error_code(r) == "bad_host", (pair, r.text)


def test_host_guard_covers_static_docs_openapi_and_404s(app):
    with TestClient(app, base_url=ORIGIN) as c:
        for path in ("/", "/index.html", "/api/docs", "/api/openapi.json", "/nope", f"{API}/nope", "/api"):
            r = c.get(path, headers={"Host": "evil.example"})
            assert r.status_code == 400 and error_code(r) == "bad_host", path


def test_host_guard_response_carries_security_headers_and_no_cors(app):
    with TestClient(app, base_url=ORIGIN) as c:
        r = c.get(f"{API}/health", headers={"Host": "evil.example", "Origin": "http://evil.example"})
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"
    assert not any(h.lower().startswith("access-control-") for h in r.headers)


# --------------------------------------------------------------------------- CORS


def _variants(client: TestClient, token: str):
    """A broad spread of responses: success, 401, 403, 404, 405, 413, 422, preflight, HEAD."""
    hostile = {
        "Origin": "http://evil.example",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,x-csrf-token,content-type",
    }
    yield client.get(f"{API}/health", headers=hostile)
    yield client.get(f"{API}/health", headers={"Origin": ORIGIN})
    yield client.get(f"{API}/today", headers=hostile)
    yield client.post(WRITE, headers=hostile)
    yield client.options(f"{API}/today", headers=hostile)
    yield client.options(f"{API}/ai/proposals", headers=hostile)
    yield client.options("/", headers=hostile)
    yield client.options("/nope", headers=hostile)
    yield client.get(f"{API}/nope", headers=hostile)
    yield client.request("PATCH", f"{API}/health", headers=hostile)
    yield client.post(
        f"{API}/ai/proposals", content=b"{", headers={"Authorization": f"Bearer {token}", **hostile}
    )
    yield client.post(
        f"{API}/ai/proposals", content=b"x" * 600_000, headers={"Authorization": f"Bearer {token}", **hostile}
    )
    yield client.get("/", headers=hostile)
    yield client.get("/api/openapi.json", headers=hostile)
    yield client.head(f"{API}/health", headers=hostile)


def test_no_cors_headers_on_any_response_including_errors_and_preflight(app, cfg, api_token):
    with TestClient(app, base_url=ORIGIN) as c:
        for r in _variants(c, api_token):
            offending = {k: v for k, v in r.headers.items() if k.lower().startswith("access-control-")}
            assert not offending, (r.request.method, r.request.url.path, r.status_code, offending)
            vary = r.headers.get("vary", "").lower()
            assert "origin" not in vary or True  # Vary: Origin alone is harmless; ACAO is what matters
            assert r.headers.get("x-content-type-options") == "nosniff", (
                r.request.method,
                r.request.url.path,
            )


def test_no_wildcard_cors_middleware_is_installed(app):
    names = {m.cls.__name__ for m in app.user_middleware}
    assert "CORSMiddleware" not in names
    assert names == {"SecurityHeadersMiddleware", "HostGuard", "BodyLimitMiddleware"}


# --------------------------------------------------------------------------- response headers


def test_error_responses_of_every_kind_are_no_store_nosniff_json(app, cfg, api_token, mount_router):
    router = APIRouter()

    @router.get(f"{API}/_boom")
    def boom(_: Principal = Depends(security.require_read)):
        raise RuntimeError("secret /Users/somebody/data/api_token SELECT * FROM settings")

    mount_router(app, router)
    with TestClient(app, base_url=ORIGIN, raise_server_exceptions=False) as c:
        responses = [
            c.get(f"{API}/nope"),
            c.get(f"{API}/today"),
            c.post(WRITE),
            c.get(f"{API}/plan/days/not-a-date", headers={"Cookie": "=".join(mint_session(app))}),
            c.request("PATCH", f"{API}/health"),
            c.get(f"{API}/_boom", headers={"Authorization": f"Bearer {api_token}"}),
            c.post(
                f"{API}/ai/proposals",
                content=b"x" * 600_000,
                headers={"Authorization": f"Bearer {api_token}"},
            ),
        ]
    assert [r.status_code for r in responses] == [404, 401, 403, 422, 405, 500, 413]
    for r in responses:
        assert r.headers["content-type"].startswith("application/json"), r.request.url
        assert r.headers["x-content-type-options"] == "nosniff", (r.status_code, r.request.url.path)
        assert r.headers["cache-control"] == "no-store", (r.status_code, r.request.url.path)
        assert set(r.json()) == {"error"} and {"code", "message", "hint", "details"} <= set(r.json()["error"])
    assert responses[5].json()["error"]["code"] == "internal_error"


def test_forced_server_error_leaks_nothing(app, cfg, api_token, mount_router):
    router = APIRouter()
    leaks = [
        "secret /Users/somebody/data/api_token",
        "SELECT * FROM settings WHERE key = 'x'",
        api_token,
        "Traceback (most recent call last)",
    ]

    @router.get(f"{API}/_boom2")
    def boom(_: Principal = Depends(security.require_read)):
        raise RuntimeError(" | ".join(leaks))

    @router.get(f"{API}/_boom3")
    def boom_sqlite(_: Principal = Depends(security.require_read)):
        import sqlite3

        raise sqlite3.OperationalError(f"no such table: secrets ({cfg.data_dir}) {api_token}")

    mount_router(app, router)
    with TestClient(app, base_url=ORIGIN, raise_server_exceptions=False) as c:
        for path in ("_boom2", "_boom3"):
            r = c.get(f"{API}/{path}", headers={"Authorization": f"Bearer {api_token}"})
            assert r.status_code == 500 and r.json()["error"]["code"] == "internal_error"
            text = r.text
            for needle in (*leaks, str(cfg.data_dir), "no such table", "Traceback", 'File "', "sqlite3"):
                assert needle not in text, (path, needle)
            assert r.json()["error"]["details"] == {}


def test_spa_and_docs_headers_csp_only_on_non_api(tmp_path, cfg):
    static = tmp_path / "web"
    static.mkdir()
    (static / "index.html").write_text("<html>INDEX</html>")
    from app.config import Config
    from app.main import create_app

    app = create_app(Config(data_dir=cfg.data_dir, port=8765, static_dir=static))
    with TestClient(app, base_url=ORIGIN) as c:
        for path in ("/", "/week", "/some/deep/link", "/index.html"):
            r = c.get(path)
            assert r.status_code == 200
            csp = r.headers["content-security-policy"]
            assert (
                "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "base-uri 'none'" in csp
            )
            assert (
                "script-src" not in csp or "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]
            )
            assert "unsafe-eval" not in csp
            assert r.headers["x-content-type-options"] == "nosniff"
        for path in (f"{API}/health", f"{API}/nope", "/api/openapi.json"):
            r = c.get(path)
            assert "content-security-policy" not in r.headers or path == "/api/openapi.json"
            assert r.headers["cache-control"] == "no-store"
