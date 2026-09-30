"""The local login key and the session cookie (audit A1): a browser needs a credential that a mere loopback client
cannot obtain. Real app, real SQLite, real files in a tmp data directory; the only test double is the frozen clock."""

from __future__ import annotations

import json
import logging
import re
import stat

from conftest import make_client, mint_session
from fastapi.testclient import TestClient

from app import security, timeutil
from app.config import Config
from app.constants import APP_VERSION
from app.main import create_app

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
API = "/api/v1"
SESSION_COOKIE = f"lo_session_{PORT}"
NOW = "2026-09-29T15:00:00Z"


def code(response) -> str | None:
    try:
        return response.json()["error"]["code"]
    except Exception:
        return None


def login(client: TestClient, key: str, **headers):
    return client.post(f"{API}/session/login", json={"key": key}, headers={"Origin": ORIGIN, **headers})


def cookie_headers(response) -> list[str]:
    return response.headers.get_list("set-cookie")


def cookie_named(response, name: str) -> str:
    (header,) = [h for h in cookie_headers(response) if h.startswith(f"{name}=")]
    return header


def session_value(client: TestClient) -> str:
    return client.cookies[SESSION_COOKIE]


def fresh(app) -> TestClient:
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def status_with_cookie(app, value: str, name: str = SESSION_COOKIE) -> int:
    with fresh(app) as c:
        return c.get(f"{API}/plan/status", headers={"Cookie": f"{name}={value}"}).status_code


# --------------------------------------------------------------------------- the key file


def test_login_key_is_created_at_startup_private_stable_and_not_the_api_token(tmp_path):
    cfg = Config(data_dir=tmp_path / "data", port=PORT, static_dir=tmp_path / "x")
    create_app(cfg)
    path = cfg.data_dir / "login_key"
    key = path.read_text().strip()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert re.fullmatch(r"[A-Za-z0-9_-]{43,}", key) and key != security.read_token(cfg)
    assert cfg.login_key_path == path
    create_app(cfg)  # a restart keeps the key
    assert path.read_text().strip() == key


def test_ensure_login_key_tightens_a_loose_file_and_replaces_junk(cfg, app):
    path = cfg.data_dir / "login_key"
    key = path.read_text().strip()
    path.chmod(0o644)
    assert security.ensure_login_key(cfg) == key and stat.S_IMODE(path.stat().st_mode) == 0o600
    path.write_bytes(b"\xff\xfe" * 40)
    assert security.read_login_key(cfg) is None  # junk reads as "no key": fail closed
    create_app(cfg)
    assert security.read_login_key(cfg) not in (None, key)


def test_login_key_is_one_of_the_apps_own_data_dir_entries_so_the_dir_is_still_tightened(tmp_path):
    data = tmp_path / "data"
    data.mkdir(mode=0o755)
    data.chmod(0o755)
    (data / "login_key").write_text("x" * 43 + "\n")  # an earlier run's key and nothing foreign in the folder
    create_app(Config(data_dir=data, port=PORT, static_dir=tmp_path / "x"))
    assert stat.S_IMODE(data.stat().st_mode) == 0o700


def test_verify_login_key_reads_the_file_every_time_and_rejects_junk(cfg, app):
    key = security.read_login_key(cfg)
    assert security.verify_login_key(cfg, key)
    for wrong in ("", " " + key, key + " ", key[:-1], key + "x", "é" * 40, "\ud800" * 30, "a" * 300):
        assert not security.verify_login_key(cfg, wrong), wrong
    rotated = security.rotate_login_key(cfg)
    assert (
        rotated != key and not security.verify_login_key(cfg, key) and security.verify_login_key(cfg, rotated)
    )


# --------------------------------------------------------------------------- GET /session without a login


def test_unauthenticated_session_reveals_nothing_and_sets_no_cookie(app, anon_client, forged_client):
    for c in (anon_client, forged_client):
        r = c.get(f"{API}/session")
        assert r.status_code == 200
        assert r.json() == {
            "authenticated": False,
            "demo": False,
            "app_version": APP_VERSION,
            "csrf_token": None,
            "timezone": None,
            "plan_version": None,
            "initialized": None,
        }
        assert "set-cookie" not in r.headers


def test_a_junk_or_foreign_session_cookie_is_the_same_as_none(app, anon_client):
    for value in ("", "junk", "v1.1.2.3", "v1." + "9" * 40 + ".x.y"):
        r = anon_client.get(
            f"{API}/session", headers={"Origin": ORIGIN, "Cookie": f"{SESSION_COOKIE}={value}"}
        )
        assert r.status_code == 200 and r.json()["authenticated"] is False and "set-cookie" not in r.headers


def test_session_needs_the_origin_rules_and_refuses_tokens(app, anon_client, token_client):
    cross = anon_client.get(f"{API}/session", headers={"Sec-Fetch-Site": "cross-site"})
    assert cross.status_code == 403 and code(cross) == "origin_rejected"
    foreign = anon_client.get(f"{API}/session", headers={"Origin": "http://evil.example"})
    assert foreign.status_code == 403 and code(foreign) == "origin_rejected"
    assert code(token_client.get(f"{API}/session")) == "token_scope"
    bad = anon_client.get(f"{API}/session", headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401 and code(bad) == "invalid_token"


# --------------------------------------------------------------------------- login


def test_login_with_the_right_key_returns_the_full_session_and_both_cookies(app, cfg, login_key, anon_client):
    r = login(anon_client, login_key)
    assert r.status_code == 200
    body = r.json()
    assert body["authenticated"] is True and body["demo"] is False and body["app_version"] == APP_VERSION
    assert (
        body["timezone"] == "America/Chicago" and body["initialized"] is False and body["plan_version"] == 0
    )
    assert security.is_valid_csrf_value(app.state.server_secret, body["csrf_token"])
    assert cookie_named(r, SESSION_COOKIE) and cookie_named(r, "lo_csrf").startswith(
        f"lo_csrf={body['csrf_token']}"
    )
    assert login_key not in r.text and all(login_key not in h for h in cookie_headers(r))
    # the cookie alone (no Origin, no CSRF) now opens reads, and /session reports the login
    anon_client.headers.pop("Origin", None)
    assert anon_client.get(f"{API}/plan/status").status_code == 200
    assert anon_client.get(f"{API}/session").json()["authenticated"] is True


def test_session_cookie_flags_name_and_lifetime(app, cfg, login_key, anon_client):
    r = login(anon_client, login_key)
    header = cookie_named(r, SESSION_COOKIE)
    lowered = header.lower()
    assert SESSION_COOKIE == f"lo_session_{cfg.port}" == security.session_cookie_name(cfg)
    assert "httponly" in lowered and "samesite=strict" in lowered and "path=/" in lowered
    assert "max-age=2592000" in lowered  # 30 days
    assert "secure" not in lowered and "domain=" not in lowered  # plain http on loopback, host-only
    value = header.split(";")[0].split("=", 1)[1]
    version, expires, nonce, signature = value.split(".")
    assert version == "v1" and int(expires) > 0 and len(nonce) >= 16 and len(signature) >= 20
    # the CSRF cookie stays readable by the SPA
    csrf = cookie_named(r, "lo_csrf").lower()
    assert "httponly" not in csrf and "samesite=strict" in csrf


def test_session_value_carries_the_expiry_of_the_app_clock(app, cfg, login_key, freeze):
    freeze(NOW)
    with fresh(app) as c:
        value = login(c, login_key).headers.get_list("set-cookie")[0].split(";")[0].split("=", 1)[1]
    expires = int(value.split(".")[1])
    assert expires == int(timeutil.parse_utc(NOW).timestamp()) + 30 * 24 * 3600


def test_wrong_key_is_401_with_a_chinese_explanation_no_cookie_and_no_echo(app, anon_client):
    wrong = "not-the-key-" + "z" * 30
    r = login(anon_client, wrong)
    assert r.status_code == 401 and code(r) == "invalid_login_key"
    error = r.json()["error"]
    assert "密钥" in error["message"] and "login_key" in error["hint"] and "make open" in error["hint"]
    assert wrong not in r.text and "set-cookie" not in r.headers


def test_login_body_is_validated_and_never_echoed(app, anon_client, login_key):
    long_key = "K" * 300
    for body in ({"key": long_key}, {"key": ""}, {}, {"key": 5}, {"key": login_key, "extra": 1}, [login_key]):
        r = anon_client.post(f"{API}/session/login", json=body, headers={"Origin": ORIGIN})
        assert r.status_code == 422 and code(r) == "validation_error", body
        assert long_key not in r.text and login_key not in r.text
    junk = anon_client.post(
        f"{API}/session/login", content=b"{" + login_key.encode(), headers={"Origin": ORIGIN}
    )
    assert junk.status_code == 422 and login_key not in junk.text


def test_login_throttle_five_failures_then_429_with_retry_after_and_success_resets(
    app, anon_client, login_key, freeze
):
    clock = freeze(NOW)
    for _ in range(4):
        assert code(login(anon_client, "wrong-key-" + "a" * 30)) == "invalid_login_key"
    assert login(anon_client, login_key).status_code == 200  # a success resets the counter
    for _ in range(5):
        assert code(login(anon_client, "wrong-key-" + "a" * 30)) == "invalid_login_key"

    locked = login(anon_client, "wrong-key-" + "a" * 30)
    assert locked.status_code == 429 and code(locked) == "login_throttled"
    assert locked.headers["retry-after"] == "60"
    assert locked.json()["error"]["details"]["retry_after_seconds"] == 60
    assert "60" in locked.json()["error"]["message"] and locked.json()["error"]["hint"]
    assert "set-cookie" not in locked.headers
    # wrong attempts stay refused and the lock does not slide forward; the right key is never refused (LO-RT-4,
    # see test_login_throttle.py for the rest of the semantics)
    clock.advance(seconds=20)
    still = login(anon_client, "wrong-key-" + "a" * 30)
    assert still.status_code == 429 and still.headers["retry-after"] == "40"
    assert login(anon_client, login_key).status_code == 200
    clock.advance(seconds=41)
    assert login(anon_client, login_key).status_code == 200


def test_the_throttle_counts_only_wrong_keys_not_origin_failures(app, anon_client, login_key, freeze):
    freeze(NOW)
    for _ in range(8):
        assert login(anon_client, "x" * 30, Origin="http://evil.example").status_code == 403
    assert login(anon_client, login_key).status_code == 200


def test_login_uses_the_browser_origin_rules_and_refuses_tokens(app, anon_client, token_client, login_key):
    def post(headers, key=login_key, client=anon_client):
        return client.post(f"{API}/session/login", json={"key": key}, headers=headers)

    for headers in (
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
        {"Origin": ORIGIN, "Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "cross-site"},
        {},  # no Origin, no fetch metadata: a script, not the app page
        {"Sec-Fetch-Site": "same-site"},
    ):
        r = post(headers)
        assert r.status_code == 403 and code(r) == "origin_rejected", headers
        assert "set-cookie" not in r.headers  # not even the right key logs a foreign page in
    dup = anon_client.post(
        f"{API}/session/login",
        json={"key": login_key},
        headers=[("Origin", ORIGIN), ("Origin", "http://evil.example")],
    )
    assert dup.status_code == 403 and code(dup) == "origin_rejected"
    same_origin = post({"Sec-Fetch-Site": "same-origin"})
    assert same_origin.status_code == 200  # a same-origin fetch without an Origin header is accepted
    token = post({}, client=token_client)  # a token can neither log in nor mint a session
    assert token.status_code == 403 and code(token) == "token_scope" and "set-cookie" not in token.headers
    bad = post({"Authorization": "Bearer nope"})
    assert bad.status_code == 401 and code(bad) == "invalid_token"


def test_login_does_not_need_csrf_or_a_previous_session(app, login_key, anon_client):
    assert "X-CSRF-Token" not in anon_client.headers and not anon_client.cookies
    assert login(anon_client, login_key).status_code == 200


# --------------------------------------------------------------------------- session lifetime and validity


def test_session_survives_a_second_app_instance_on_the_same_data_dir(app, cfg, client):
    second = create_app(cfg)  # a restart: same secret file, same login key file
    with TestClient(second, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        c.cookies.update(client.cookies)
        assert c.get(f"{API}/plan/status").status_code == 200
        assert c.get(f"{API}/session").json()["authenticated"] is True


def test_session_becomes_invalid_after_login_key_rotation(app, cfg):
    with make_client(
        app, cfg, "browser", relogin=False
    ) as client:  # the default client would just log in again
        assert client.get(f"{API}/plan/status").status_code == 200
        new_key = security.rotate_login_key(cfg)
        stale = client.get(f"{API}/plan/status")
        assert stale.status_code == 401 and code(stale) == "login_required"
        write = client.post(f"{API}/plan/undo")
        assert write.status_code == 401 and code(write) == "login_required"
        assert client.get(f"{API}/session").json()["authenticated"] is False
    with fresh(app) as c:  # the new key works, the old cookie does not
        assert login(c, new_key).status_code == 200
        assert c.get(f"{API}/plan/status").status_code == 200


def test_session_becomes_invalid_when_the_server_secret_changes(app, cfg, client):
    value = session_value(client)
    (cfg.data_dir / "server_secret").unlink()
    restarted = create_app(cfg)  # a new secret is generated at start-up
    assert restarted.state.server_secret != app.state.server_secret
    assert status_with_cookie(restarted, value) == 401
    assert status_with_cookie(app, value) == 200  # the still-running instance keeps its own secret


def test_session_expires_after_thirty_days_on_the_app_clock(app, cfg, login_key, freeze):
    clock = freeze(NOW)
    with make_client(app, cfg, "browser", relogin=False) as c:
        assert c.get(f"{API}/plan/status").status_code == 200
        clock.advance(days=29, hours=23)
        assert c.get(f"{API}/plan/status").status_code == 200
        clock.advance(hours=2)  # 30 days and 1 hour after login
        expired = c.get(f"{API}/plan/status")
        assert expired.status_code == 401 and code(expired) == "login_required"
        clock.advance(days=1)
        assert c.get(f"{API}/session").json()["authenticated"] is False
        assert login(c, login_key).status_code == 200  # logging in again works
        assert c.get(f"{API}/plan/status").status_code == 200


def test_tampered_truncated_and_junk_session_cookies_are_401_never_500(app, client):
    good = session_value(client)
    version, expires, nonce, signature = good.split(".")
    flipped = signature[:-1] + ("A" if signature[-1] != "A" else "B")
    candidates = [
        f"{version}.{expires}.{nonce}.{flipped}",  # signature
        f"{version}.{int(expires) + 1}.{nonce}.{signature}",  # expiry moved forward
        f"{version}.{expires}.{nonce[::-1]}.{signature}",  # nonce
        f"v2.{expires}.{nonce}.{signature}",  # version
        f"{version}.{expires}.{nonce}",  # truncated: no signature
        f"{version}.{expires}",
        good[:-5],
        good + "x",
        good + ".extra",
        good.upper(),
        "",
        ".",
        "....",
        "v1",
        "v1.abc.def.ghi",
        "v1.-1.aaaaaaaaaaaaaaaaaaaaaa.bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        "v1." + "9" * 400 + f".{nonce}.{signature}",
        "é" * 60,
        "%00" * 30,
        "a" * 5000,
        good + "²",
        f"v1.²³.{nonce}.{signature}",  # Unicode digits are not digits
    ]
    for value in candidates:
        try:
            status = status_with_cookie(app, value)
        except UnicodeEncodeError:
            continue  # cannot even be sent as a header
        assert status == 401, value[:60]
    assert status_with_cookie(app, good) == 200


def test_a_session_cookie_minted_for_another_port_is_refused(app, cfg, tmp_path, client):
    """Same data directory, so same secret and same key: only the port is different."""
    other_cfg = Config(data_dir=cfg.data_dir, port=8799, static_dir=tmp_path / "x")
    other = create_app(other_cfg)
    other_name, other_value = mint_session(other)
    assert other_name == "lo_session_8799" and other_name != SESSION_COOKIE
    # the cookie under its own name is simply not looked at by this instance ...
    assert status_with_cookie(app, other_value, name=other_name) == 401
    # ... and renamed to this instance's cookie name its signature (bound to port 8799) does not verify
    assert status_with_cookie(app, other_value) == 401
    with TestClient(
        other, base_url="http://127.0.0.1:8799", headers={"Origin": "http://127.0.0.1:8799"}
    ) as o:
        o.cookies.set(other_name, other_value)
        assert o.get(f"{API}/plan/status").status_code == 200


def test_another_port_does_not_log_this_instance_out(app, cfg, tmp_path, client):
    """Cookies are host-scoped, not port-scoped: a demo server on another port must not clobber the real session."""
    demo_cfg = Config(data_dir=tmp_path / "demo-data", port=8766, demo=True, static_dir=tmp_path / "x")
    demo = create_app(demo_cfg)
    demo_key = security.read_login_key(demo_cfg)
    with TestClient(demo, base_url="http://127.0.0.1:8766", headers={"Origin": "http://127.0.0.1:8766"}) as d:
        d.cookies.update(client.cookies)  # the same browser jar carries both instances' cookies
        r = d.post(f"{API}/session/login", json={"key": demo_key})
        assert r.status_code == 200 and r.json()["demo"] is True
        assert cookie_named(r, "lo_session_8766")
        names = {c.name for c in d.cookies.jar}
        assert {"lo_session_8765", "lo_session_8766"} <= names
        client.cookies.update(d.cookies)
    assert client.get(f"{API}/plan/status").status_code == 200  # the real instance is still logged in


# --------------------------------------------------------------------------- logout


def test_logout_needs_the_session_and_csrf_and_clears_both_cookies(app, cfg, forged_client, token_client):
    r = forged_client.post(f"{API}/session/logout")
    assert r.status_code == 401 and code(r) == "login_required"
    assert code(token_client.post(f"{API}/session/logout")) == "token_scope"
    with make_client(app, cfg, "browser", relogin=False) as client:
        no_csrf = client.post(f"{API}/session/logout", headers={"X-CSRF-Token": "x"})
        assert no_csrf.status_code == 403 and code(no_csrf) == "csrf_failed"

        r = client.post(f"{API}/session/logout")
        assert r.status_code == 200 and r.json()["authenticated"] is False and r.json()["csrf_token"] is None
        expired = {h.split("=")[0]: h.lower() for h in cookie_headers(r)}
        assert set(expired) == {SESSION_COOKIE, "lo_csrf"}
        assert all("max-age=0" in h for h in expired.values())
        assert SESSION_COOKIE not in client.cookies  # the browser dropped it
        after = client.get(f"{API}/plan/status")
        assert after.status_code == 401 and code(after) == "login_required"


def test_logout_signs_out_every_browser(app, cfg):
    """LO-RT-6: the session epoch moves on logout, so a second browser (or a copied cookie) is logged out too.
    The full revocation matrix is in test_session_epoch.py."""
    with (
        make_client(app, cfg, "browser", relogin=False) as a,
        make_client(app, cfg, "browser", relogin=False) as b,
    ):
        assert a.post(f"{API}/session/logout").status_code == 200
        assert a.get(f"{API}/plan/status").status_code == 401
        other = b.get(f"{API}/plan/status")
        assert other.status_code == 401 and code(other) == "login_required"


# --------------------------------------------------------------------------- what a loopback-only client can and cannot do


def test_the_audit_reproduction_forged_origin_and_csrf_gets_nothing(app, cfg, forged_client):
    """curl: GET /session for a cookie, then Origin + X-CSRF-Token on writes. The cookie never comes now."""
    r = forged_client.get(f"{API}/session")
    assert r.status_code == 200 and "set-cookie" not in r.headers and r.json()["csrf_token"] is None
    ops = {
        "operations": [{"op": "cancel_block", "block_id": "b_20261007_wed_53001"}],
        "confirm_protected": True,
    }
    for method, path, body in (
        ("POST", "/plan/operations", ops),
        ("POST", "/settings/api-token/rotate", None),
        ("GET", "/backup/export", None),
        ("POST", "/ai/proposals/0b7c7d63-8f6c-4c85-9d3a-53d0c8f0a111/apply", {"confirm": True}),
        ("POST", "/backup/restore", {"backup": {}, "confirm": True}),
    ):
        r = forged_client.request(method, f"{API}{path}", json=body)
        assert r.status_code == 401 and code(r) == "login_required", (method, path)
    assert security.read_token(cfg)  # untouched


def test_a_token_holder_cannot_become_the_browser(app, cfg, api_token, login_key, token_client):
    """The API token is read+propose only: it is not a login key, so no request path turns it into a session."""
    with fresh(app) as c:
        r = login(c, api_token)
        assert r.status_code == 401 and code(r) == "invalid_login_key" and "set-cookie" not in r.headers
    r = token_client.post(f"{API}/session/login", json={"key": login_key}, headers={"Origin": ORIGIN})
    assert r.status_code == 403 and code(r) == "token_scope" and "set-cookie" not in r.headers
    assert token_client.post(f"{API}/plan/undo", headers={"Origin": ORIGIN}).status_code == 403
    assert token_client.get(f"{API}/plan/status").status_code == 200  # R and P keep working


def test_forged_session_cookies_signed_without_the_secret_never_verify(app, cfg, forged_client):
    now = int(timeutil.utcnow().timestamp())
    fake = f"v1.{now + 999999}.aaaaaaaaaaaaaaaaaaaaaa.{'b' * 43}"
    forged_client.cookies.set(SESSION_COOKIE, fake)
    for method, path in (("GET", "/plan/status"), ("POST", "/plan/undo"), ("GET", "/backup/export")):
        r = forged_client.request(method, f"{API}{path}")
        assert r.status_code == 401 and code(r) == "login_required", path


def test_a_stolen_cookie_without_the_matching_csrf_pair_still_cannot_write(app, client, anon_client):
    """SameSite=Strict keeps the cookie from other sites; CSRF and Origin stay as the second line."""
    cookie = f"{SESSION_COOKIE}={session_value(client)}"
    r = anon_client.post(f"{API}/plan/undo", headers={"Origin": ORIGIN, "Cookie": cookie})
    assert r.status_code == 403 and code(r) == "csrf_failed"
    r = anon_client.post(f"{API}/plan/undo", headers={"Cookie": cookie})
    assert r.status_code == 403 and code(r) == "origin_rejected"
    assert anon_client.get(f"{API}/plan/status", headers={"Cookie": cookie}).status_code == 200


# --------------------------------------------------------------------------- the key never leaks


def _every_get_path(app) -> list[str]:
    paths = []
    for path, item in app.openapi()["paths"].items():
        if "get" in item and "{" not in path:
            paths.append(path)
    return sorted(paths)


def test_the_login_key_never_appears_in_logs_exports_openapi_or_any_error_body(
    app, cfg, client, token_client, anon_client, forged_client, login_key, caplog, capsys
):
    caplog.set_level(logging.DEBUG)
    blobs: list[str] = []

    def add(response):
        blobs.append(response.text + "\n" + "\n".join(f"{k}: {v}" for k, v in response.headers.items()))

    # successes: backup export, context exports, settings, audit, session, openapi and the docs page
    for path in (
        "/backup/export",
        "/backup/list",
        "/ai/context",
        "/settings",
        "/audit?limit=500",
        "/session",
        "/plan/status",
    ):
        add(client.get(f"{API}{path}"))
    add(client.post(f"{API}/ai/context/export", json={"include_notes": True, "include_links": True}))
    add(anon_client.get("/api/openapi.json"))
    add(anon_client.get("/api/docs"))
    add(token_client.get(f"{API}/ai/context"))
    for path in _every_get_path(app):
        for c in (client, token_client, anon_client, forged_client):
            add(c.get(path))
    # errors of every gate: 401 login_required / invalid_login_key / invalid_token, 403 x3, 413, 422, 429, 404, 405
    add(forged_client.get(f"{API}/settings"))
    add(login(anon_client, "wrong-" + "q" * 40))
    add(login(anon_client, login_key + "x"))
    add(anon_client.post(f"{API}/session/login", json={"key": "K" * 400}, headers={"Origin": ORIGIN}))
    add(anon_client.post(f"{API}/session/login", content=login_key.encode(), headers={"Origin": ORIGIN}))
    add(anon_client.post(f"{API}/session/login", json={"key": login_key}, headers={"Origin": "http://evil"}))
    add(anon_client.get(f"{API}/settings", headers={"Authorization": f"Bearer {login_key}"}))
    add(client.post(f"{API}/plan/undo", headers={"X-CSRF-Token": login_key}))
    add(client.post(f"{API}/records", content=b"x" * 600_000, headers={"content-type": "application/json"}))
    add(anon_client.get(f"{API}/nope"))
    add(anon_client.request("PATCH", f"{API}/health"))
    for _ in range(6):
        add(login(anon_client, "wrong-" + "q" * 40))  # ends in 429
    for blob in blobs:
        assert login_key not in blob
    assert login_key not in json.dumps(app.openapi())
    assert login_key not in caplog.text
    out = capsys.readouterr()
    assert login_key not in out.out and login_key not in out.err
    # ... and it is not in the database either
    assert login_key not in cfg.db_path.read_bytes().decode("latin-1")


def test_logs_of_a_real_server_process_do_not_contain_the_login_key(live_server):
    import httpx

    base, data = live_server["base"], live_server["data"]
    key = (data / "login_key").read_text().strip()
    with httpx.Client(base_url=base, headers={"Origin": base}, timeout=20) as c:
        assert c.post("/api/v1/session/login", json={"key": key}).status_code == 200
        assert c.post("/api/v1/session/login", json={"key": key + "x"}).status_code == 401
        assert c.get("/api/v1/plan/status").status_code == 200
        assert c.get(f"/?login={key}").status_code in (200, 404)  # even a key pasted into a URL by mistake
    log = live_server["log"].read_text()
    assert key not in log and "Traceback" not in log
    assert "POST /api/v1/session/login" in log  # the access log line exists, without the key in it


def test_a_real_server_refuses_a_chunked_oversize_body_and_commits_nothing(live_server):
    """The A2 regression over a real socket: a valid record followed by 600 KB of padding, sent chunked."""
    import httpx

    base, data = live_server["base"], live_server["data"]
    key = (data / "login_key").read_text().strip()
    today = timeutil.local_today("America/Chicago")
    record = json.dumps(
        {
            "date": today,
            "start_time": "00:01",
            "end_time": "00:20",
            "level": "low",
            "category": "review",
            "note": "CHUNKED_PARTIAL",
        }
    ).encode()

    def body():
        yield record
        for _ in range(75):
            yield b" " * 8192

    with httpx.Client(base_url=base, headers={"Origin": base}, timeout=20) as c:
        logged = c.post("/api/v1/session/login", json={"key": key})
        c.headers["X-CSRF-Token"] = logged.json()["csrf_token"]
        r = c.post("/api/v1/records", content=body(), headers={"content-type": "application/json"})
        assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"
        listed = c.get("/api/v1/records", params={"start": today, "end": today}).json()
        assert listed["items"] == []


def test_the_key_and_session_never_reach_a_backup_or_survive_a_restore(app, cfg, client, login_key):
    backup = client.get(f"{API}/backup/export").json()
    text = json.dumps(backup)
    assert login_key not in text and "login_key" not in text and "lo_session" not in text
    restored = client.post(f"{API}/backup/restore", json={"backup": backup, "confirm": True})
    assert restored.status_code == 200, restored.text
    assert security.read_login_key(cfg) == login_key  # a restore never touches the credential files
    assert client.get(f"{API}/plan/status").status_code == 200  # ... so the session survives it
