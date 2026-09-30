"""Throttle semantics of POST /session/login (LO-RT-4 and LO-RT-5).

The credential is verified FIRST: a correct key or a valid ticket is never refused because of the throttle, so a
loopback client that sends five wrong keys a minute cannot lock the owner out. Only wrong credentials are counted,
and check-and-record is one atomic step, so a parallel burst cannot exceed the limit."""

from __future__ import annotations

import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from app import security

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
API = "/api/v1"
NOW = "2026-09-29T15:00:00Z"
WRONG = "wrong-key-" + "a" * 30


def code(response) -> str | None:
    try:
        return response.json()["error"]["code"]
    except Exception:
        return None


def anon(app) -> TestClient:
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def login(client: TestClient, credential: str):
    return client.post(f"{API}/session/login", json={"key": credential})


def mint(app) -> str:
    return security.mint_login_ticket(app.state.server_secret, app.state.cfg.port)


def lock(client: TestClient) -> None:
    for _ in range(security.LOGIN_FAILURE_LIMIT):
        assert code(login(client, WRONG)) == "invalid_login_key"
    assert code(login(client, WRONG)) == "login_throttled"


# --------------------------------------------------------------------------- correct credentials are never refused


def test_the_correct_key_is_accepted_while_wrong_attempts_are_throttled(app, login_key, freeze):
    freeze(NOW)
    with anon(app) as c:
        lock(c)
        ok = login(c, login_key)
        assert ok.status_code == 200 and ok.json()["authenticated"] is True
        assert any(h.startswith("lo_session_") for h in ok.headers.get_list("set-cookie"))
        # the success reset the counter: five more wrong attempts are counted again before the next lock
        for _ in range(5):
            assert code(login(c, WRONG)) == "invalid_login_key"
        assert code(login(c, WRONG)) == "login_throttled"


def test_a_valid_ticket_is_accepted_while_throttled_and_resets_the_counter(app, freeze):
    freeze(NOW)
    with anon(app) as c:
        lock(c)
        assert login(c, mint(app)).status_code == 200
        for _ in range(5):
            assert code(login(c, WRONG)) == "invalid_login_key"


def test_five_wrong_keys_a_minute_never_keep_the_owner_out(app, login_key, freeze):
    """The red team's lock.py: 5 wrong attempts every minute used to refuse the right key at every moment."""
    clock = freeze(NOW)
    for minute in range(4):
        with anon(app) as attacker:
            for _ in range(5):
                assert login(attacker, WRONG).status_code == 401
        clock.advance(seconds=1)
        with anon(app) as owner:
            r = login(owner, login_key)
            assert r.status_code == 200, (minute, r.text)
        clock.advance(seconds=30)
        with anon(app) as owner:
            assert login(owner, mint(app)).status_code == 200


def test_wrong_attempts_still_get_the_429_and_it_does_not_slide_forward(app, login_key, freeze):
    clock = freeze(NOW)
    with anon(app) as c:
        lock(c)
        clock.advance(seconds=20)
        again = login(c, WRONG)  # refused, and NOT counted again
        assert again.status_code == 429 and again.headers["retry-after"] == "40"
        assert again.json()["error"]["details"]["retry_after_seconds"] == 40
        assert "set-cookie" not in again.headers
        clock.advance(seconds=41)  # 61 s after the first counted failure
        assert code(login(c, WRONG)) == "invalid_login_key"  # counted again: the lock has expired


def test_the_lock_message_says_what_still_works_and_never_echoes_the_credential(app, login_key, freeze):
    freeze(NOW)
    with anon(app) as c:
        for _ in range(5):
            login(c, WRONG)
        r = login(c, WRONG)
    error = r.json()["error"]
    assert r.status_code == 429 and "60" in error["message"]
    assert "login_key" in error["hint"] and "make open" in error["hint"]
    assert WRONG not in r.text and login_key not in r.text


def test_used_and_expired_tickets_are_not_counted_and_are_answered_even_while_locked(app, freeze):
    """A ticket with a valid signature is not a guess: it cannot burn attempts, and its holder gets the useful
    answer (run make open again) rather than a lock message."""
    clock = freeze(NOW)
    used, stale = mint(app), mint(app)
    with anon(app) as c:
        assert login(c, used).status_code == 200
        clock.advance(seconds=91)
        for _ in range(8):
            assert code(login(c, used)) == "login_ticket_expired"
            assert code(login(c, stale)) == "login_ticket_expired"
        fresh_used = mint(app)
        assert login(c, fresh_used).status_code == 200
        for _ in range(8):
            assert code(login(c, fresh_used)) == "login_ticket_used"
        for _ in range(5):  # all five wrong attempts are still available
            assert code(login(c, WRONG)) == "invalid_login_key"
        assert code(login(c, WRONG)) == "login_throttled"
        assert code(login(c, used)) == "login_ticket_expired"  # answered while locked


def test_origin_and_validation_failures_are_not_counted(app, login_key, freeze):
    freeze(NOW)
    with anon(app) as c:
        for _ in range(8):
            r = c.post(f"{API}/session/login", json={"key": WRONG}, headers={"Origin": "http://evil.example"})
            assert r.status_code == 403
            assert c.post(f"{API}/session/login", json={"key": ""}).status_code == 422
        assert login(c, login_key).status_code == 200
        for _ in range(5):
            assert code(login(c, WRONG)) == "invalid_login_key"


# --------------------------------------------------------------------------- atomic under load (LO-RT-5)


def _burst(make_call, total: int = 120):
    barrier = threading.Barrier(total)

    def attempt(i: int):
        barrier.wait()
        return make_call(i)

    with ThreadPoolExecutor(total) as pool:
        return list(pool.map(attempt, range(total)))


def test_a_parallel_burst_of_120_wrong_keys_yields_exactly_five_401_and_the_rest_429(app, freeze):
    freeze(NOW)

    def call(i: int):
        with anon(app) as c:
            r = login(c, f"wrong-{i}-" + "b" * 30)
            return r.status_code, code(r)

    results = _burst(call)
    assert Counter(results) == {(401, "invalid_login_key"): 5, (429, "login_throttled"): 115}


def test_the_owner_gets_in_right_after_a_burst(app, login_key, freeze):
    freeze(NOW)

    def call(i: int):
        with anon(app) as c:
            return login(c, f"wrong-{i}-" + "b" * 30).status_code

    assert Counter(_burst(call, 60)) == {401: 5, 429: 55}
    with anon(app) as c:
        assert login(c, login_key).status_code == 200


def test_the_same_burst_against_a_real_server_process(live_server):
    """The red team's a4d.py, as a regression test: real sockets, real threads inside uvicorn."""
    import httpx

    base, data = live_server["base"], live_server["data"]
    key = (data / "login_key").read_text().strip()

    def call(i: int):
        with httpx.Client(base_url=base, headers={"Origin": base}, timeout=30) as c:
            r = c.post("/api/v1/session/login", json={"key": f"wrong-{i}-" + "c" * 30})
            return r.status_code, r.json()["error"]["code"]

    results = _burst(call)
    assert Counter(results) == {(401, "invalid_login_key"): 5, (429, "login_throttled"): 115}
    with httpx.Client(base_url=base, headers={"Origin": base}, timeout=30) as c:
        locked = c.post("/api/v1/session/login", json={"key": "still-wrong-" + "d" * 30})
        assert locked.status_code == 429 and int(locked.headers["retry-after"]) >= 1
        assert c.post("/api/v1/session/login", json={"key": key}).status_code == 200  # never locked out
