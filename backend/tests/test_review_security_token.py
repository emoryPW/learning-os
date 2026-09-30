"""Review (security lens): the API token and server secret lifecycle, file modes, and leak scans."""

from __future__ import annotations

import inspect
import json
import os
import re
import stat
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
from conftest import make_client, mint_session
from fastapi.testclient import TestClient
from review_security_util import API, ORIGIN, ROUTE_SCOPES, fill

from app import security
from app.config import Config
from app.main import create_app

MODE_RE = re.compile(r"^[A-Za-z0-9_-]{43,}$")


@contextmanager
def umask(value: int):
    old = os.umask(value)
    try:
        yield
    finally:
        os.umask(old)


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# --------------------------------------------------------------------------- file modes


@pytest.mark.parametrize("mask", [0o000, 0o002, 0o022])
def test_private_files_are_never_created_group_or_world_accessible_whatever_the_umask(tmp_path, mask):
    with umask(mask):
        cfg = Config(data_dir=tmp_path / "fresh" / "data", static_dir=tmp_path / "x")
        app = create_app(cfg)
        with make_client(app, cfg, "browser") as c:
            assert c.post(f"{API}/settings/api-token/rotate").status_code == 200  # rewrites the token file
            assert c.get(f"{API}/backup/export").status_code == 200
            # a restore writes the pre-restore snapshot into backups/
            backup = c.get(f"{API}/backup/export").json()
            restored = c.post(f"{API}/backup/restore", json={"backup": backup, "confirm": True})
            assert restored.status_code == 200, restored.text
            # keep a second connection open so SQLite has -wal / -shm files on disk
            conn = __import__("app.db", fromlist=["connect"]).connect(cfg.db_path)
            try:
                conn.execute("SELECT 1 FROM settings").fetchall()
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("ROLLBACK")
                offenders = {}
                for path in [cfg.data_dir, *cfg.data_dir.rglob("*")]:
                    m = mode(path)
                    if m & 0o077:
                        offenders[str(path.relative_to(cfg.data_dir.parent))] = oct(m)
                assert offenders == {}, offenders
                names = {p.name for p in cfg.data_dir.iterdir()}
                assert {"api_token", "server_secret", "learning_os.sqlite3", "backups"} <= names
                assert mode(cfg.data_dir) == 0o700 and mode(cfg.backups_dir) == 0o700
                snapshots = list(cfg.backups_dir.glob("pre-restore-*.json"))
                assert snapshots and all(mode(p) == 0o600 for p in snapshots)
            finally:
                conn.close()
            assert not [p for p in cfg.data_dir.rglob("*") if ".tmp" in p.name or p.name.endswith(".tmp")]


def test_database_is_never_briefly_world_readable_when_the_data_dir_already_exists(tmp_path):
    """Pre-existing 0755 data directory + umask 0: the DB file must be created 0600, not chmod-ed afterwards."""
    data = tmp_path / "shared"
    data.mkdir()
    os.chmod(data, 0o755)
    seen: list[int] = []
    import app.db as dbmod

    real_connect = dbmod.connect

    def spying_connect(path):
        conn = real_connect(path)
        seen.append(mode(Path(path)))
        return conn

    dbmod.connect = spying_connect
    try:
        with umask(0):
            create_app(Config(data_dir=data, static_dir=tmp_path / "x"))
    finally:
        dbmod.connect = real_connect
    assert seen and all(m & 0o077 == 0 for m in seen), [oct(m) for m in seen]


def test_an_existing_loose_learning_os_data_directory_is_tightened_but_foreign_directories_are_not(tmp_path):
    ours = tmp_path / "ours"
    ours.mkdir()
    os.chmod(ours, 0o755)
    create_app(Config(data_dir=ours, static_dir=tmp_path / "x"))  # first start on an EMPTY pre-made dir
    os.chmod(ours, 0o755)  # now it holds our files (api_token, sqlite): provably ours
    create_app(Config(data_dir=ours, static_dir=tmp_path / "x"))
    assert mode(ours) == 0o700

    foreign = tmp_path / "home_like"
    foreign.mkdir()
    (foreign / "photos").write_text("not ours")
    os.chmod(foreign, 0o755)
    create_app(Config(data_dir=foreign, static_dir=tmp_path / "x"))
    assert mode(foreign) == 0o755  # never chmod a directory that is not (provably) ours


def test_loose_server_secret_and_database_modes_are_repaired_at_startup(tmp_path):
    cfg = Config(data_dir=tmp_path / "d", static_dir=tmp_path / "x")
    create_app(cfg)
    for name in ("server_secret", "api_token", "learning_os.sqlite3"):
        os.chmod(cfg.data_dir / name, 0o666)
    create_app(cfg)
    for name in ("server_secret", "api_token", "learning_os.sqlite3"):
        assert mode(cfg.data_dir / name) == 0o600, name


def test_token_and_secret_have_at_least_256_bits_and_are_distinct(app, cfg):
    token = security.read_token(cfg)
    secret = cfg.secret_path.read_text().strip()
    assert token and MODE_RE.match(token), token  # token_urlsafe(32) -> 43 chars, 256 bits
    assert len(secret) >= 64 and re.fullmatch(r"[0-9a-f]+", secret)
    assert token != secret and token not in secret
    tokens = {security.rotate_token(cfg) for _ in range(50)}
    assert len(tokens) == 50 and all(MODE_RE.match(t) for t in tokens)


def test_constant_time_comparison_is_used_and_no_plain_equality_touches_secrets():
    source = inspect.getsource(security)
    assert source.count("hmac.compare_digest") >= 3  # token, csrf header/cookie, csrf signature
    for line in source.splitlines():
        code = line.split("#")[0]
        if re.search(
            r"\b(token|stored|presented|signature|secret|cookie|header)\b\s*(==|!=)\s*[\w\"']", code
        ):
            pytest.fail(f"plain comparison on a secret-looking name: {line.strip()}")


def test_a_corrupt_or_unreadable_token_file_fails_closed_without_a_server_error(app, cfg):
    path = cfg.data_dir / "api_token"
    with make_client(app, cfg, "anon") as anon:
        for junk in (b"\xff\xfe\x00\x81binary" * 8, b"", b"short", b"\n\n\n", b"a" * 5000):
            path.write_bytes(junk)
            r = anon.get(
                f"{API}/plan/status", headers={"Authorization": "Bearer anything-at-all-0123456789abcdef"}
            )
            assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_token", (
                junk[:10],
                r.status_code,
            )
        # the token file is missing entirely: nobody authenticates, including with an empty guess
        path.unlink()
        for guess in ("x" * 43, "", "None", "null"):
            r = anon.get(f"{API}/plan/status", headers={"Authorization": f"Bearer {guess}"})
            assert r.status_code == 401


def test_startup_repairs_a_binary_token_file_instead_of_crashing(tmp_path):
    cfg = Config(data_dir=tmp_path / "d", static_dir=tmp_path / "x")
    create_app(cfg)
    (cfg.data_dir / "api_token").write_bytes(b"\xff\xfe\xfd" * 30)
    (cfg.data_dir / "server_secret").write_bytes(b"\xff\xfe\xfd" * 30)
    create_app(cfg)
    token = security.read_token(cfg)
    assert token and MODE_RE.match(token)


# --------------------------------------------------------------------------- rotation


def test_rotation_only_works_for_the_browser_and_returns_the_token_exactly_once(app, cfg):
    with make_client(app, cfg, "browser") as browser, make_client(app, cfg, "token") as tok:
        old = security.read_token(cfg)
        assert tok.post(f"{API}/settings/api-token/rotate").status_code == 403
        assert security.read_token(cfg) == old  # a token cannot rotate itself (or anything else)
        first = browser.post(f"{API}/settings/api-token/rotate")
        assert first.status_code == 200 and first.headers["cache-control"] == "no-store"
        new = first.json()["token"]
        assert new == security.read_token(cfg) != old
        # nowhere else does the new token appear: not in settings, session, audit, backup, ai context
        for path in (
            "/settings",
            "/session",
            "/audit?limit=500",
            "/backup/export",
            "/backup/list",
            "/ai/context",
        ):
            text = browser.get(f"{API}{path}").text
            assert new not in text and old not in text, path
        second = browser.post(f"{API}/settings/api-token/rotate").json()["token"]
        assert second not in (new, old)


def test_old_token_stops_working_immediately_even_with_concurrent_use(app, cfg):
    with make_client(app, cfg, "browser") as browser:
        old = security.read_token(cfg)
        results: list[int] = []
        stop = threading.Event()

        def hammer():
            with TestClient(app, base_url=ORIGIN, headers={"Authorization": f"Bearer {old}"}) as c:
                while not stop.is_set():
                    results.append(c.get(f"{API}/plan/status").status_code)

        thread = threading.Thread(target=hammer)
        thread.start()
        try:
            assert browser.post(f"{API}/settings/api-token/rotate").status_code == 200
        finally:
            stop.set()
            thread.join()
        with TestClient(app, base_url=ORIGIN, headers={"Authorization": f"Bearer {old}"}) as c:
            assert c.get(f"{API}/plan/status").status_code == 401
        # the sequence of statuses is 200...200 then 401...401: it never goes back to 200 after the first 401
        seen_401 = False
        for status in results:
            if status == 401:
                seen_401 = True
            assert not (seen_401 and status == 200), results


def test_cli_rotation_takes_effect_immediately_in_a_running_app(app, cfg, api_token):
    with TestClient(app, base_url=ORIGIN, headers={"Authorization": f"Bearer {api_token}"}) as c:
        assert c.get(f"{API}/plan/status").status_code == 200
        new = security.rotate_token(cfg)  # what `python -m app.cli token rotate` does
        assert c.get(f"{API}/plan/status").status_code == 401
        c.headers["Authorization"] = f"Bearer {new}"
        assert c.get(f"{API}/plan/status").status_code == 200


# --------------------------------------------------------------------------- the token is only ever an Authorization header


@pytest.mark.parametrize(
    "name", ["token", "access_token", "api_token", "api_key", "key", "bearer", "authorization"]
)
def test_token_in_query_string_body_cookie_or_other_headers_is_never_accepted(app, cfg, api_token, name):
    with TestClient(app, base_url=ORIGIN) as c:
        r = c.get(f"{API}/plan/status", params={name: api_token})
        assert r.status_code == 401 and api_token not in r.text
        c.cookies.set(name, api_token)
        assert c.get(f"{API}/plan/status").status_code == 401
        c.cookies.clear()
        for header in ("X-API-Token", "X-Api-Key", "Proxy-Authorization", "X-Authorization", "Token"):
            assert c.get(f"{API}/plan/status", headers={header: api_token}).status_code == 401
        assert c.get(f"{API}/plan/status", headers={"Authorization": f"Basic {api_token}"}).status_code == 401
        assert c.get(f"{API}/plan/status", headers={"Authorization": api_token}).status_code == 401
        assert c.get(f"{API}/plan/status", headers={"Authorization": f"Bearer{api_token}"}).status_code == 401
        assert (
            c.get(f"{API}/plan/status", headers={"Authorization": f"Bearer {api_token} extra"}).status_code
            == 401
        )
        proposals = c.post(f"{API}/ai/proposals", json={name: api_token})
        assert (
            proposals.status_code == 403
        )  # no header: it is not a token client, and no browser proofs either


def test_bearer_prefix_is_case_insensitive_but_token_is_exact(app, cfg, api_token):
    with TestClient(app, base_url=ORIGIN) as c:
        for scheme in ("Bearer", "bearer", "BEARER", "bEaReR"):
            assert (
                c.get(f"{API}/plan/status", headers={"Authorization": f"{scheme} {api_token}"}).status_code
                == 200
            )
        for guess in (
            api_token.upper(),
            api_token.lower() if api_token.lower() != api_token else api_token + "A",
            api_token[:-1],
            api_token + "A",
            " " + api_token[1:],
            api_token + "\x00",
            api_token[::-1],
        ):
            r = c.get(f"{API}/plan/status", headers={"Authorization": f"Bearer {guess}"})
            assert r.status_code == 401, guess


def test_extremely_long_or_non_ascii_authorization_values_do_not_crash(app, cfg):
    with TestClient(app, base_url=ORIGIN) as c:
        for value in (
            "Bearer " + "A" * 100_000,
            "Bearer 令牌令牌令牌令牌令牌令牌令牌令牌令牌令牌",
            "Bearer é" * 3,
            "ÿ" * 50,
        ):
            try:
                r = c.get(
                    f"{API}/plan/status",
                    headers={"Authorization": value.encode("latin-1", "ignore").decode("latin-1")},
                )
            except UnicodeEncodeError:
                continue
            assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_token"


# --------------------------------------------------------------------------- leak sweeps


def _all_get_paths():
    return [fill(path) for (method, path) in ROUTE_SCOPES if method == "GET"]


def test_token_and_secret_never_appear_in_any_get_response_body_or_header(app, cfg):
    token = security.read_token(cfg)
    secret = cfg.secret_path.read_text().strip()
    with make_client(app, cfg, "browser") as browser, make_client(app, cfg, "token") as tok:
        browser.post(f"{API}/plan/init", json={"start_date": "2026-10-05", "weeks": 2})
        clients = [browser, tok]
        responses = []
        for client in clients:
            for path in _all_get_paths():
                responses.append(client.get(path))
            responses.append(client.get("/api/openapi.json"))
            responses.append(client.get("/api/docs"))
            responses.append(client.get("/"))
            responses.append(client.get(f"{API}/nope"))
        for r in responses:
            blob = r.text + "\n".join(f"{k}: {v}" for k, v in r.headers.items())
            assert token not in blob and secret not in blob, r.request.url
        # the session cookie is a CSRF value (nonce.mac): it is not derived reversibly from the secret
        assert secret not in browser.cookies.get("lo_csrf", "") and token not in browser.cookies.get(
            "lo_csrf", ""
        )


def test_presented_secrets_are_never_echoed_in_error_responses(app, cfg):
    marker = "SECRETMARKER0123456789abcdefghijklmnopqrstuv"
    with TestClient(app, base_url=ORIGIN) as c:
        for path in _all_get_paths()[:20]:
            r = c.get(
                path, headers={"Authorization": f"Bearer {marker}", "X-CSRF-Token": marker, "Origin": marker}
            )
            assert marker not in r.text and marker not in str(dict(r.headers)), path
        c.cookies.set(*mint_session(app))  # logged in, so the wrong CSRF pair is what gets refused
        c.cookies.set("lo_csrf", marker)
        r = c.post(f"{API}/plan/undo", headers={"Origin": ORIGIN, "X-CSRF-Token": marker})
        assert r.status_code == 403 and marker not in r.text
        r = c.post(f"{API}/ai/proposals", headers={"Authorization": f"Bearer {marker}"}, content=marker)
        assert marker not in r.text


def test_openapi_and_docs_carry_no_secret_values_or_example_tokens(app, cfg, api_token):
    with TestClient(app, base_url=ORIGIN) as c:
        text = c.get("/api/openapi.json").text + c.get("/api/docs").text
    assert api_token not in text and cfg.secret_path.read_text().strip() not in text
    spec = json.loads(c.get("/api/openapi.json").text) if False else app.openapi()
    dumped = json.dumps(spec)
    assert str(cfg.data_dir) not in dumped and "Users" not in dumped
    assert not re.search(r"[A-Za-z0-9_-]{43}", " ".join(re.findall(r'"example":\s*"([^"]*)"', dumped)))


def test_hostile_requests_leave_no_secret_in_logs_or_stdio(app, cfg, api_token, caplog, capsys):
    import logging

    caplog.set_level(logging.DEBUG)
    secret = cfg.secret_path.read_text().strip()
    with TestClient(app, base_url=ORIGIN, raise_server_exceptions=False) as anon:
        hostile = [
            ("GET", f"{API}/plan/status?token={api_token}", {}),
            ("GET", f"{API}/plan/status", {"Authorization": f"Bearer {api_token}x"}),
            (
                "POST",
                f"{API}/ai/proposals",
                {"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"},
            ),
            ("POST", f"{API}/backup/restore", {"Origin": "http://evil.example"}),
            ("GET", f"/../../etc/passwd?x={secret}", {}),
            ("GET", f"{API}/audit", {"Host": "evil.example", "Authorization": f"Bearer {api_token}"}),
        ]
        for method, path, headers in hostile:
            anon.request(method, path, headers=headers, content=b"{" if method == "POST" else None)
    out = capsys.readouterr()
    # httpx/httpcore are the *test client* echoing the URLs this test chose to send; they are not the server.
    server_records = [r for r in caplog.records if not r.name.startswith(("httpx", "httpcore"))]
    everything = "\n".join(r.getMessage() for r in server_records) + out.out + out.err
    assert api_token not in everything
    assert secret not in everything
    assert not (
        cfg.logs_dir.exists()
        and any(
            api_token in p.read_text(errors="ignore") or secret in p.read_text(errors="ignore")
            for p in cfg.logs_dir.rglob("*")
            if p.is_file()
        )
    )
    # the application itself never writes the token to any logger record
    for record in server_records:
        assert api_token not in record.getMessage() and secret not in record.getMessage()


def test_the_real_server_access_log_drops_query_strings():
    """uvicorn's access log is configured by app.main.run(); a token pasted into a URL must not be printed."""
    import logging

    from app.main import _uvicorn_log_config

    config = _uvicorn_log_config()
    assert "redact_query" in config["handlers"]["access"]["filters"]
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", "/api/v1/plan/status?token=SECRET123", "1.1", 401),
        None,
    )
    assert security.RedactQueryFilter().filter(record)
    line = record.getMessage()
    assert "SECRET123" not in line and "/api/v1/plan/status?[redacted]" in line and "401" in line
    plain = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", "/api/v1/today", "1.1", 200),
        None,
    )
    security.RedactQueryFilter().filter(plain)
    assert plain.getMessage() == '127.0.0.1:5000 - "GET /api/v1/today HTTP/1.1" 200'
