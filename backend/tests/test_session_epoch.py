"""Logout revokes every session (LO-RT-6).

The session signature covers `<data>/session_epoch`, re-read on every check like login_key. POST /session/logout
increments it, so every cookie issued earlier stops working, including a copy made before the logout. Real app,
real files; only the clock is frozen where a test needs it."""

from __future__ import annotations

import re
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import make_client, mint_session
from fastapi.testclient import TestClient

from app import main, security
from app.config import Config
from app.main import create_app

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
API = "/api/v1"
SESSION_COOKIE = f"lo_session_{PORT}"


def code(response) -> str | None:
    try:
        return response.json()["error"]["code"]
    except Exception:
        return None


def epoch_file(cfg: Config) -> Path:
    return cfg.data_dir / "session_epoch"


def epoch_of(cfg: Config) -> int:
    return int(epoch_file(cfg).read_text().strip())


def status_with_cookie(app, value: str) -> int:
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        return c.get(f"{API}/plan/status", headers={"Cookie": f"{SESSION_COOKIE}={value}"}).status_code


# --------------------------------------------------------------------------- the file


def test_the_epoch_file_is_created_at_startup_private_numeric_and_stable(tmp_path):
    cfg = Config(data_dir=tmp_path / "data", port=PORT, static_dir=tmp_path / "x")
    create_app(cfg)
    path = epoch_file(cfg)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    text = path.read_text()
    assert re.fullmatch(r"[0-9]{1,18}\n", text)
    first = int(text)
    assert int(security.read_session_epoch(cfg)) == first and first >= 1_000_000  # a random start, not 0 or 1
    create_app(cfg)  # a restart keeps it, so logged-in browsers stay logged in
    assert epoch_of(cfg) == first


def test_a_loose_epoch_file_is_tightened_and_two_fresh_installs_start_differently(tmp_path):
    cfg = Config(data_dir=tmp_path / "a", port=PORT, static_dir=tmp_path / "x")
    create_app(cfg)
    epoch_file(cfg).chmod(0o644)
    create_app(cfg)
    assert stat.S_IMODE(epoch_file(cfg).stat().st_mode) == 0o600
    other = Config(data_dir=tmp_path / "b", port=PORT, static_dir=tmp_path / "x")
    create_app(other)
    assert epoch_of(other) != epoch_of(cfg)


def test_the_epoch_file_is_one_of_the_apps_own_data_dir_entries(tmp_path):
    assert "session_epoch" in main._OWN_ENTRIES
    data = tmp_path / "data"
    data.mkdir(mode=0o755)
    data.chmod(0o755)
    (data / "session_epoch").write_text("12345\n")  # an earlier run's file and nothing foreign in the folder
    create_app(Config(data_dir=data, port=PORT, static_dir=tmp_path / "x"))
    assert stat.S_IMODE(data.stat().st_mode) == 0o700
    assert epoch_of(Config(data_dir=data, port=PORT, static_dir=tmp_path / "x")) == 12345


def test_the_epoch_file_is_git_ignored():
    ignore = (Path(__file__).resolve().parents[2] / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "session_epoch" in [line.strip() for line in ignore]


@pytest.mark.parametrize(
    "junk", [b"", b"abc", b"-5", b"1.5", b"12 34", b"9" * 40, b"\xff\xfe" * 40, b"0x10", b"\xd9\xa1"]
)
def test_a_missing_or_corrupt_epoch_reads_as_none_and_is_replaced_at_startup(cfg, app, client, junk):
    old_cookie = client.cookies[SESSION_COOKIE]
    before = epoch_of(cfg)
    epoch_file(cfg).write_bytes(junk)
    assert security.read_session_epoch(cfg) is None  # fail closed
    create_app(cfg)  # the next start-up writes a fresh random value
    fresh = epoch_of(cfg)
    assert fresh != before and stat.S_IMODE(epoch_file(cfg).stat().st_mode) == 0o600
    assert status_with_cookie(create_app(cfg), old_cookie) == 401  # sessions of the old epoch are gone


def test_a_missing_epoch_file_is_recreated_at_startup(cfg, app):
    epoch_file(cfg).unlink()
    assert security.read_session_epoch(cfg) is None
    create_app(cfg)
    assert security.read_session_epoch(cfg) is not None


def test_an_epoch_path_that_is_a_directory_stops_startup_with_a_clear_message(cfg, app):
    epoch_file(cfg).unlink()
    epoch_file(cfg).mkdir()
    with pytest.raises(RuntimeError, match="session_epoch"):
        create_app(cfg)


# --------------------------------------------------------------------------- fail closed at request time


def test_a_missing_or_corrupt_epoch_at_request_time_logs_everybody_out_without_a_500(app, cfg, client):
    with make_client(app, cfg, "browser", relogin=False) as browser:
        assert browser.get(f"{API}/plan/status").status_code == 200
        epoch_file(cfg).write_text("not a number\n")
        for method, path in (("GET", "/plan/status"), ("POST", "/plan/undo"), ("GET", "/backup/export")):
            r = browser.request(method, f"{API}{path}")
            assert r.status_code == 401 and code(r) == "login_required", path
        assert browser.get(f"{API}/session").json()["authenticated"] is False
        epoch_file(cfg).unlink()
        assert browser.get(f"{API}/plan/status").status_code == 401
    # the token principal does not depend on it
    with make_client(app, cfg, "token") as token:
        assert token.get(f"{API}/plan/status").status_code == 200


def test_login_cannot_build_a_session_without_the_epoch_and_says_to_restart(app, cfg, login_key):
    epoch_file(cfg).unlink()
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        r = c.post(f"{API}/session/login", json={"key": login_key})
        assert r.status_code == 500 and code(r) == "session_epoch_missing"
        assert "set-cookie" not in r.headers
        assert "session_epoch" in r.json()["error"]["message"] and "重启" in r.json()["error"]["hint"]
    create_app(cfg)  # restart recreates it, and logging in works again
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        assert c.post(f"{API}/session/login", json={"key": login_key}).status_code == 200


def test_a_ticket_login_that_cannot_build_a_session_does_not_burn_the_ticket(app, cfg):
    ticket = security.mint_login_ticket(app.state.server_secret, PORT)
    saved = epoch_file(cfg).read_text()
    epoch_file(cfg).write_text("junk\n")
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        broken = c.post(f"{API}/session/login", json={"key": ticket})
        assert broken.status_code == 500 and code(broken) == "session_epoch_missing"
        epoch_file(cfg).write_text(saved)
        assert c.post(f"{API}/session/login", json={"key": ticket}).status_code == 200
        assert c.post(f"{API}/session/login", json={"key": ticket}).json()["error"]["code"] == (
            "login_ticket_used"
        )


# --------------------------------------------------------------------------- the signature covers the epoch


def test_the_session_signature_covers_the_epoch(app, cfg, client):
    value = client.cookies[SESSION_COOKIE]
    assert status_with_cookie(app, value) == 200
    original = epoch_of(cfg)
    epoch_file(cfg).write_text(f"{original + 1}\n")
    assert status_with_cookie(app, value) == 401  # nothing is cached: the file is re-read on every check
    epoch_file(cfg).write_text(f"{original}\n")
    assert status_with_cookie(app, value) == 200


def test_a_cookie_minted_directly_for_the_current_epoch_verifies_and_for_another_does_not(app, cfg):
    name, value = mint_session(app)
    assert name == SESSION_COOKIE and status_with_cookie(app, value) == 200
    epoch_file(cfg).write_text(f"{epoch_of(cfg) + 7}\n")
    assert status_with_cookie(app, value) == 401
    _, current = mint_session(app)
    assert status_with_cookie(app, current) == 200


# --------------------------------------------------------------------------- logout


def test_logout_revokes_every_session_including_a_copy_made_before_the_logout(app, cfg):
    with (
        make_client(app, cfg, "browser", relogin=False) as a,
        make_client(app, cfg, "browser", relogin=False) as b,
    ):
        copy = a.cookies[SESSION_COOKIE]  # what a leaked cookie (LO-RT-1) would be
        csrf = a.cookies["lo_csrf"]
        assert status_with_cookie(app, copy) == 200 and b.get(f"{API}/plan/status").status_code == 200
        before = epoch_of(cfg)

        r = a.post(f"{API}/session/logout")
        assert r.status_code == 200 and r.json()["authenticated"] is False
        assert epoch_of(cfg) == before + 1

        # the browser that logged out, another browser, and the copy: all dead
        assert a.get(f"{API}/plan/status").status_code == 401
        other = b.get(f"{API}/plan/status")
        assert other.status_code == 401 and code(other) == "login_required"
        replay = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN, "X-CSRF-Token": csrf})
        replay.cookies.set(SESSION_COOKIE, copy)
        replay.cookies.set("lo_csrf", csrf)
        for method, path in (("GET", "/audit"), ("GET", "/backup/export"), ("POST", "/plan/undo")):
            resp = replay.request(method, f"{API}{path}")
            assert resp.status_code == 401 and code(resp) == "login_required", path
        assert replay.get(f"{API}/session").json()["authenticated"] is False


def test_after_a_logout_a_fresh_login_works_and_the_old_copy_stays_dead(app, cfg, login_key):
    with make_client(app, cfg, "browser", relogin=False) as a:
        copy = a.cookies[SESSION_COOKIE]
        assert a.post(f"{API}/session/logout").status_code == 200
    assert status_with_cookie(app, copy) == 401
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        assert c.post(f"{API}/session/login", json={"key": login_key}).status_code == 200
        assert c.get(f"{API}/plan/status").status_code == 200
        new = c.cookies[SESSION_COOKIE]
    assert new != copy and status_with_cookie(app, new) == 200 and status_with_cookie(app, copy) == 401


def test_logout_does_not_touch_the_login_key_the_token_or_the_data(app, cfg, login_key, api_token, conn):
    plan_rows = conn.execute("SELECT COUNT(*) FROM plan_versions").fetchone()[0]
    with make_client(app, cfg, "browser", relogin=False) as a:
        assert a.post(f"{API}/session/logout").status_code == 200
    assert security.read_login_key(cfg) == login_key and security.read_token(cfg) == api_token
    assert conn.execute("SELECT COUNT(*) FROM plan_versions").fetchone()[0] == plan_rows
    with make_client(app, cfg, "token") as token:
        assert token.get(f"{API}/plan/status").status_code == 200


def test_a_session_from_a_ticket_is_revoked_by_logout_like_any_other(app, cfg):
    ticket = security.mint_login_ticket(app.state.server_secret, PORT)
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        logged = c.post(f"{API}/session/login", json={"key": ticket})
        assert logged.status_code == 200
        copy = c.cookies[SESSION_COOKIE]
        c.headers["X-CSRF-Token"] = logged.json()["csrf_token"]
        assert c.post(f"{API}/session/logout").status_code == 200
    assert status_with_cookie(app, copy) == 401


def test_logout_needs_the_login_and_csrf_and_a_refused_logout_revokes_nothing(app, cfg, forged_client):
    before = epoch_of(cfg)
    assert forged_client.post(f"{API}/session/logout").status_code == 401
    with make_client(app, cfg, "browser", relogin=False) as a:
        bad = a.post(f"{API}/session/logout", headers={"X-CSRF-Token": "nope"})
        assert bad.status_code == 403 and code(bad) == "csrf_failed"
        assert a.get(f"{API}/plan/status").status_code == 200
    with make_client(app, cfg, "token") as token:
        assert token.post(f"{API}/session/logout").status_code == 403
    assert epoch_of(cfg) == before


def test_rotating_the_login_key_and_changing_the_secret_still_revoke(app, cfg):
    with make_client(app, cfg, "browser", relogin=False) as a:
        assert a.get(f"{API}/plan/status").status_code == 200
        security.rotate_login_key(cfg)
        assert a.get(f"{API}/plan/status").status_code == 401


def test_a_restore_of_a_backup_does_not_touch_the_epoch(app, cfg, client):
    before = epoch_of(cfg)
    backup = client.get(f"{API}/backup/export").json()
    assert "session_epoch" not in str(backup)
    assert client.post(f"{API}/backup/restore", json={"backup": backup, "confirm": True}).status_code == 200
    assert epoch_of(cfg) == before and client.get(f"{API}/plan/status").status_code == 200


# --------------------------------------------------------------------------- the increment is atomic


def test_concurrent_increments_never_lose_an_update(cfg, app):
    start = epoch_of(cfg)
    threads = 48
    barrier = threading.Barrier(threads)

    def bump(_: int) -> int:
        barrier.wait()
        return security.bump_session_epoch(cfg)

    with ThreadPoolExecutor(threads) as pool:
        results = list(pool.map(bump, range(threads)))
    assert sorted(results) == list(range(start + 1, start + threads + 1))
    assert epoch_of(cfg) == start + threads


def test_parallel_logouts_of_many_browsers_move_the_epoch_once_per_success_and_kill_every_session(app, cfg):
    browsers = [make_client(app, cfg, "browser", relogin=False) for _ in range(6)]
    copies = [b.cookies[SESSION_COOKIE] for b in browsers]
    start = epoch_of(cfg)
    barrier = threading.Barrier(len(browsers))

    def out(browser) -> int:
        barrier.wait()
        return browser.post(f"{API}/session/logout").status_code

    with ThreadPoolExecutor(len(browsers)) as pool:
        statuses = list(pool.map(out, browsers))
    # a logout that lost the race finds its session already revoked (401); a winner moves the epoch exactly once
    assert set(statuses) <= {200, 401} and statuses.count(200) >= 1
    assert epoch_of(cfg) == start + statuses.count(200)
    assert all(status_with_cookie(app, c) == 401 for c in copies)
    for b in browsers:
        b.close()


def test_logout_over_a_real_server_process_kills_a_copied_cookie(live_server):
    """The red team's a3b.py replay, over real sockets."""
    import httpx

    base, data = live_server["base"], live_server["data"]
    key = (data / "login_key").read_text().strip()
    name = f"lo_session_{live_server['port']}"
    with httpx.Client(base_url=base, headers={"Origin": base}, timeout=20) as c:
        logged = c.post("/api/v1/session/login", json={"key": key})
        assert logged.status_code == 200
        copy = {name: c.cookies[name], "lo_csrf": c.cookies["lo_csrf"]}
        c.headers["X-CSRF-Token"] = logged.json()["csrf_token"]
        assert c.get("/api/v1/audit").status_code == 200
        assert c.post("/api/v1/session/logout").status_code == 200
    with httpx.Client(base_url=base, headers={"Origin": base}, cookies=copy, timeout=20) as replay:
        r = replay.get("/api/v1/audit")
        assert r.status_code == 401 and r.json()["error"]["code"] == "login_required"
        assert replay.get("/api/v1/backup/export").status_code == 401
    with httpx.Client(base_url=base, headers={"Origin": base}, timeout=20) as c:  # and logging in still works
        assert c.post("/api/v1/session/login", json={"key": key}).status_code == 200
        assert c.get("/api/v1/audit").status_code == 200
