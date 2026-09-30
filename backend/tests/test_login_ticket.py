"""Single-use login tickets (LO-RT-3): the link that `login-url` prints carries a 90-second, one-shot ticket instead
of the long-lived key, so a copy left in the browser history is worthless. Real app, real SQLite and files; the
only test double is the frozen clock."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import security, timeutil
from app.config import Config
from app.main import create_app

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
API = "/api/v1"
NOW = "2026-09-29T15:00:00Z"
TICKET_RE = re.compile(r"t1\.[0-9]{10}\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}")


def code(response) -> str | None:
    try:
        return response.json()["error"]["code"]
    except Exception:
        return None


def anon(app) -> TestClient:
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def login(client: TestClient, credential: str):
    return client.post(f"{API}/session/login", json={"key": credential})


def mint(app, **kw) -> str:
    return security.mint_login_ticket(app.state.server_secret, app.state.cfg.port, **kw)


def hmac_b64(secret: bytes, message: str) -> str:
    digest = hmac.new(secret, message.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


# --------------------------------------------------------------------------- the ticket itself


def test_a_ticket_has_the_documented_format_and_signature(app, freeze):
    freeze(NOW)
    ticket = mint(app)
    assert TICKET_RE.fullmatch(ticket)
    version, expires, nonce, signature = ticket.split(".")
    assert version == "t1" and int(expires) == int(timeutil.utcnow().timestamp()) + 90
    # re-derived here from the documented formula, independently of the code under test
    message = f"lo_ticket:v1:{PORT}:{expires}:{nonce}"
    assert signature == hmac_b64(app.state.server_secret, message)
    assert mint(app) != ticket  # a fresh nonce every time
    assert security.LOGIN_TICKET_LIFETIME_SECONDS == 90


def test_the_lifetime_is_an_argument_for_tests_and_the_clock_is_the_app_clock(app, freeze):
    freeze(NOW)
    short = mint(app, lifetime_seconds=5)
    assert int(short.split(".")[1]) == int(timeutil.utcnow().timestamp()) + 5
    at = timeutil.parse_utc("2027-01-01T00:00:00Z")
    assert int(mint(app, now=at).split(".")[1]) == int(at.timestamp()) + 90


# --------------------------------------------------------------------------- logging in with it


def test_a_ticket_logs_in_exactly_once_and_yields_a_normal_session(app, cfg):
    ticket = mint(app)
    with anon(app) as c:
        first = login(c, ticket)
        assert first.status_code == 200
        body = first.json()
        assert body["authenticated"] is True and security.is_valid_csrf_value(
            app.state.server_secret, body["csrf_token"]
        )
        header = next(h for h in first.headers.get_list("set-cookie") if h.startswith("lo_session_"))
        lowered = header.lower()
        assert "httponly" in lowered and "samesite=strict" in lowered and "max-age=2592000" in lowered
        assert c.get(f"{API}/plan/status").status_code == 200  # the session works like a key login's

        again = login(anon(app), ticket)
        assert again.status_code == 401 and code(again) == "login_ticket_used"
        assert "set-cookie" not in again.headers
        error = again.json()["error"]
        assert "make open" in error["hint"] and "一次" in error["message"]
    # the long-lived key is untouched by all of this and still logs in
    key = security.read_login_key(cfg)
    assert login(anon(app), key).status_code == 200


def test_a_ticket_expires_after_ninety_seconds_of_the_app_clock(app, freeze):
    clock = freeze(NOW)
    fresh = mint(app)
    late = mint(app)
    clock.advance(seconds=89)
    assert login(anon(app), fresh).status_code == 200
    clock.advance(seconds=1)  # 90 s after minting
    r = login(anon(app), late)
    assert r.status_code == 401 and code(r) == "login_ticket_expired"
    assert "set-cookie" not in r.headers
    error = r.json()["error"]
    assert "90" in error["message"] and "make open" in error["hint"]
    # an expired ticket stays expired, and a used one stays used (even after it would have expired)
    assert code(login(anon(app), late)) == "login_ticket_expired"
    assert code(login(anon(app), fresh)) == "login_ticket_expired"


def test_a_ticket_minted_for_another_port_or_another_secret_is_invalid(app, cfg, tmp_path, freeze):
    freeze(NOW)
    secret = app.state.server_secret
    other_port = security.mint_login_ticket(secret, PORT + 1)
    other_secret = security.mint_login_ticket(b"0" * 64, PORT)
    other_instance = create_app(Config(data_dir=tmp_path / "second", port=PORT, static_dir=tmp_path / "x"))
    foreign = security.mint_login_ticket(other_instance.state.server_secret, PORT)
    assert other_instance.state.server_secret != secret
    for ticket in (other_port, other_secret, foreign):
        r = login(anon(app), ticket)
        assert r.status_code == 401 and code(r) == "invalid_login_key", ticket
        assert "set-cookie" not in r.headers
    # the same port and secret is the only thing that works, and none of the attempts consumed it
    good = security.mint_login_ticket(secret, PORT)
    assert login(anon(app), good).status_code == 200


def test_tampered_truncated_and_junk_tickets_are_all_plain_invalid_never_500(app, freeze):
    freeze(NOW)
    ticket = mint(app)
    version, expires, nonce, signature = ticket.split(".")
    flipped = signature[:-1] + ("A" if signature[-1] != "A" else "B")
    candidates = [
        f"{version}.{expires}.{nonce}.{flipped}",
        f"{version}.{int(expires) + 60}.{nonce}.{signature}",  # a longer life is not for the taking
        f"{version}.{expires}.{nonce[::-1]}.{signature}",
        f"t2.{expires}.{nonce}.{signature}",
        f"{version}.{expires}.{nonce}",
        f"{version}.{expires}.{nonce}.{signature}.extra",
        ticket + "x",
        ticket[:-3],
        ticket.upper(),
        "t1....",
        "t1.-1.aaaaaaaaaaaaaaaaaaaaaa." + "b" * 43,
        f"t1.{'9' * 400}.{nonce}.{signature}",
        f"t1.²³.{nonce}.{signature}",  # Unicode digits are not digits
        "t1." + "é" * 60,
    ]
    for value in candidates:
        app.state.login_throttle.reset()  # this test is about the verdict, not about the lock
        r = login(anon(app), value[:256])
        assert r.status_code in (401, 422), value[:50]
        if r.status_code == 401:
            assert code(r) == "invalid_login_key", value[:50]
    assert login(anon(app), ticket).status_code == 200  # the real one was never touched by any of them


def test_a_forged_signature_is_invalid_before_anyone_learns_whether_it_would_be_expired(app, freeze):
    freeze(NOW)
    stamp = int(timeutil.utcnow().timestamp())
    nonce = "n" * 22
    for expires in (stamp - 3600, stamp + 3600):
        forged = f"t1.{expires}.{nonce}.{'c' * 43}"
        assert code(login(anon(app), forged)) == "invalid_login_key"


def test_the_key_and_a_ticket_are_both_accepted_and_the_key_is_not_a_ticket(app, login_key, freeze):
    freeze(NOW)
    assert login(anon(app), login_key).status_code == 200
    assert login(anon(app), mint(app)).status_code == 200
    assert not TICKET_RE.fullmatch(login_key) and "." not in login_key


def test_a_token_cannot_be_used_as_a_ticket_or_mint_one(app, api_token, token_client, freeze):
    freeze(NOW)
    assert code(login(anon(app), api_token)) == "invalid_login_key"
    r = token_client.post(f"{API}/session/login", json={"key": mint(app)}, headers={"Origin": ORIGIN})
    assert r.status_code == 403 and code(r) == "token_scope"
    # the refused request did not burn the ticket: token_scope is decided before the credential is looked at
    ticket = mint(app)
    token_client.post(f"{API}/session/login", json={"key": ticket}, headers={"Origin": ORIGIN})
    assert login(anon(app), ticket).status_code == 200


def test_a_ticket_needs_the_browser_origin_rules_like_the_key(app, freeze):
    freeze(NOW)
    ticket = mint(app)
    with TestClient(app, base_url=ORIGIN) as c:
        for headers in ({}, {"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
            r = c.post(f"{API}/session/login", json={"key": ticket}, headers=headers)
            assert r.status_code == 403 and code(r) == "origin_rejected", headers
    assert login(anon(app), ticket).status_code == 200  # still unused after those refusals


# --------------------------------------------------------------------------- one use means one, even in parallel


def test_parallel_logins_with_one_ticket_produce_exactly_one_session(app, freeze):
    freeze(NOW)
    ticket = mint(app)
    threads = 16
    barrier = threading.Barrier(threads)

    def attempt(_: int):
        with anon(app) as c:
            barrier.wait()
            r = login(c, ticket)
            return r.status_code, code(r), "set-cookie" in r.headers

    with ThreadPoolExecutor(threads) as pool:
        results = list(pool.map(attempt, range(threads)))
    assert Counter((status, error) for status, error, _ in results) == {
        (200, None): 1,
        (401, "login_ticket_used"): threads - 1,
    }
    assert sum(1 for _, _, cookie in results if cookie) == 1


def test_the_used_nonce_set_lives_on_the_app_and_is_pruned_when_entries_expire(app, freeze):
    clock = freeze(NOW)
    ledger = app.state.login_tickets
    assert len(ledger) == 0
    assert login(anon(app), mint(app)).status_code == 200
    assert len(ledger) == 1
    clock.advance(seconds=60)
    assert login(anon(app), mint(app)).status_code == 200
    assert len(ledger) == 2  # the first is still inside its 90 seconds
    clock.advance(seconds=31)  # the first expired 1 s ago, the second has 59 s left
    assert login(anon(app), mint(app)).status_code == 200
    assert len(ledger) == 2  # first pruned; the second and the new one remain
    clock.advance(hours=1)
    assert login(anon(app), mint(app)).status_code == 200
    assert len(ledger) == 1


# --------------------------------------------------------------------------- nothing leaks


def test_neither_key_nor_ticket_is_echoed_logged_or_stored(app, cfg, login_key, freeze, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    clock = freeze(NOW)
    used, expired = mint(app), mint(app)
    secrets_seen = {login_key, used, expired}
    blobs: list[str] = []

    def add(response):
        blobs.append(response.text + "\n" + "\n".join(f"{k}: {v}" for k, v in response.headers.items()))

    with anon(app) as c:
        add(login(c, used))
        add(login(c, used))  # used
        clock.advance(seconds=91)
        add(login(c, expired))  # expired
        bad = security.mint_login_ticket(b"1" * 64, PORT)
        secrets_seen.add(bad)
        add(login(c, bad))  # invalid
        add(login(c, login_key))
        add(c.get(f"{API}/session"))
    out = capsys.readouterr()
    database = cfg.db_path.read_bytes().decode("latin-1")
    for secret in secrets_seen:
        assert not any(secret in blob for blob in blobs)
        assert secret not in caplog.text and secret not in out.out and secret not in out.err
        assert secret not in database


def test_the_ticket_never_appears_in_the_log_of_a_real_server_process(live_server):
    import httpx

    base, data = live_server["base"], live_server["data"]
    secret = (data / "server_secret").read_text().strip().encode()
    ticket = security.mint_login_ticket(secret, live_server["port"])
    with httpx.Client(base_url=base, headers={"Origin": base}, timeout=20) as c:
        assert c.post("/api/v1/session/login", json={"key": ticket}).status_code == 200
        replay = c.post("/api/v1/session/login", json={"key": ticket})
        assert replay.status_code == 401 and replay.json()["error"]["code"] == "login_ticket_used"
        assert c.get(f"/?login={ticket}").status_code in (200, 404)  # even pasted into a URL by mistake
    log = live_server["log"].read_text()
    assert ticket not in log and ticket.split(".")[3] not in log and "Traceback" not in log


def test_parallel_ticket_logins_against_a_real_server_still_produce_one_session(live_server):
    import httpx

    base, data = live_server["base"], live_server["data"]
    secret = (data / "server_secret").read_text().strip().encode()
    ticket = security.mint_login_ticket(secret, live_server["port"])
    threads = 12
    barrier = threading.Barrier(threads)

    def attempt(_: int):
        with httpx.Client(base_url=base, headers={"Origin": base}, timeout=20) as c:
            barrier.wait()
            r = c.post("/api/v1/session/login", json={"key": ticket})
            return r.status_code, (r.json().get("error") or {}).get("code")

    with ThreadPoolExecutor(threads) as pool:
        results = list(pool.map(attempt, range(threads)))
    assert Counter(results) == {(200, None): 1, (401, "login_ticket_used"): threads - 1}


@pytest.mark.parametrize("bad", ["", " ", "t1", "t1."])
def test_an_empty_or_stub_credential_is_the_usual_validation_or_invalid_key(app, bad):
    r = login(anon(app), bad)
    assert (r.status_code, code(r)) in {(422, "validation_error"), (401, "invalid_login_key")}
