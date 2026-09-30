"""Shared fixtures. All of them use a REAL SQLite database in a pytest tmp dir; nothing is mocked.

cfg          Config with an isolated tmp data dir, port 8765 and a static_dir that does not exist (so the SPA
             fallback never depends on whether frontend/dist has been built).
app          create_app(cfg): migrated DB, API token, login key and server secret already created.
conn         a migrated sqlite3 connection to cfg.db_path (autocommit mode, Row factory). Works without `app`,
             so service tests can use just `conn`. Close/lifecycle handled by the fixture.
client       browser-like TestClient (BrowserClient): base_url http://127.0.0.1:<port>, `Origin` header, logged in
             through POST /api/v1/session/login with the key read from <data>/login_key (so its cookie jar holds
             the HttpOnly `lo_session_<port>` session and `lo_csrf`), X-CSRF-Token set. Can call every B/R/P
             endpoint. Tests freeze the clock far beyond the 30-day session, so when a request answers 401
             login_required the client logs in again once and retries (what a person would do); pass
             `make_client(..., relogin=False)` (or use a plain TestClient) to test refusals.
token_client TestClient with `Authorization: Bearer <api token>` and nothing else (no cookies, no Origin):
             passes R and P endpoints, gets 403 token_scope on B endpoints.
anon_client  TestClient with a correct Host but no proofs at all: everything except the open routes is rejected.
forged_client  a browser impostor that reached the loopback port but cannot read the data directory: it sets its
             own allowed Origin and holds a VALIDLY SIGNED CSRF cookie + header (minted here with the server secret,
             more than any real outsider can get), but has no login. It must get 401/403 on every protected route.
login_key    the current login key string (read from the data dir).
live_server  a REAL uvicorn process (temp data dir, free port, log file) for tests that must go over a socket:
             {"base", "port", "data", "env", "log"}. Stopped after the test.
freeze       callable `freeze(dt_or_iso_str)` that freezes timeutil.utcnow() and returns the handle
             (`.set(dt)`, `.advance(minutes=5)`). The clock is always restored after each test.
api_token    the current API token string (read from the data dir).
mount_router callable `mount_router(app, router)`: include an extra APIRouter (for probe endpoints in tests)
             ahead of the SPA catch-all (works before or after requests were made to `app`).

Never use a bare `TestClient(app)`: its default Host "testserver" is rejected by the Host guard (400 bad_host).

Helpers: `make_client(app, cfg, kind)` builds extra clients ("browser" | "token" | "anon" | "forged"), e.g. to
simulate a second browser tab: two `make_client(app, cfg, "browser")` share the DB but have separate cookie jars.
Frozen times must be timezone-aware datetimes or ISO strings ending in 'Z'.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

warnings.filterwarnings("ignore", message=".*httpx.*starlette.testclient.*")

from fastapi.testclient import TestClient  # noqa: E402
from test_scripts_support import script_env  # noqa: E402, F401  (fixture shared by the scripts tests)

from app import security, timeutil  # noqa: E402
from app.config import Config  # noqa: E402
from app.db import connect, migrate  # noqa: E402
from app.main import create_app  # noqa: E402

TEST_PORT = 8765


@pytest.fixture(autouse=True)
def _restore_clock() -> Iterator[None]:
    yield
    timeutil.unfreeze()


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return Config(data_dir=tmp_path / "data", port=TEST_PORT, static_dir=tmp_path / "no-static-dir")


@pytest.fixture
def app(cfg: Config):
    return create_app(cfg)


@pytest.fixture
def conn(cfg: Config) -> Iterator:
    connection = connect(cfg.db_path)
    migrate(connection)
    yield connection
    connection.close()


class BrowserClient(TestClient):
    """A TestClient that behaves like the SPA: logged in, Origin and CSRF header set on every request."""

    def __init__(self, app, cfg: Config, *, relogin: bool = True) -> None:
        base = f"http://127.0.0.1:{cfg.port}"
        super().__init__(app, base_url=base, headers={"Origin": base})
        self._cfg = cfg
        self.relogin = relogin
        self.login()

    def login(self):
        key = security.read_login_key(self._cfg)
        assert key, "login key file missing"
        response = super().request("POST", "/api/v1/session/login", json={"key": key})
        assert response.status_code == 200, response.text
        self.headers["X-CSRF-Token"] = response.json()["csrf_token"]
        return response

    def request(self, method, url, **kwargs):
        response = super().request(method, url, **kwargs)
        if self.relogin and response.status_code == 401 and _error_code(response) == "login_required":
            self.login()
            response = super().request(method, url, **kwargs)
        return response


def mint_session(app) -> tuple[str, str]:
    """(cookie name, value) of a valid login session, signed directly with the server secret. For hand-built
    requests that must carry a session but are testing something else (CSRF, Origin) about it."""
    cfg = app.state.cfg
    value = security.make_session_value(cfg, app.state.server_secret)
    assert value, "login key file missing"
    return security.session_cookie_name(cfg), value


def _error_code(response) -> str | None:
    try:
        return response.json()["error"]["code"]
    except Exception:
        return None


def make_client(app, cfg: Config, kind: str = "browser", *, relogin: bool = True) -> TestClient:
    base = f"http://127.0.0.1:{cfg.port}"
    if kind == "anon":
        return TestClient(app, base_url=base)
    if kind == "token":
        token = security.read_token(cfg)
        assert token, "api token file missing"
        return TestClient(app, base_url=base, headers={"Authorization": f"Bearer {token}"})
    if kind == "browser":
        return BrowserClient(app, cfg, relogin=relogin)
    if kind == "forged":
        csrf = security.make_csrf_value(app.state.server_secret)
        forged = TestClient(app, base_url=base, headers={"Origin": base, "X-CSRF-Token": csrf})
        forged.cookies.set("lo_csrf", csrf)
        return forged
    raise ValueError(f"unknown client kind: {kind}")


@pytest.fixture
def client(app, cfg: Config) -> Iterator[TestClient]:
    with make_client(app, cfg, "browser") as c:
        yield c


@pytest.fixture
def token_client(app, cfg: Config) -> Iterator[TestClient]:
    with make_client(app, cfg, "token") as c:
        yield c


@pytest.fixture
def anon_client(app, cfg: Config) -> Iterator[TestClient]:
    with make_client(app, cfg, "anon") as c:
        yield c


@pytest.fixture
def forged_client(app, cfg: Config) -> Iterator[TestClient]:
    with make_client(app, cfg, "forged") as c:
        yield c


@pytest.fixture
def login_key(app, cfg: Config) -> str:
    key = security.read_login_key(cfg)
    assert key
    return key


@pytest.fixture
def api_token(app, cfg: Config) -> str:
    token = security.read_token(cfg)
    assert token
    return token


@pytest.fixture
def freeze() -> Callable[..., timeutil.freeze]:
    def _freeze(value):
        return timeutil.freeze(value)

    return _freeze


@pytest.fixture
def live_server(tmp_path: Path) -> Iterator[dict]:
    import httpx

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    data = tmp_path / "live-data"
    log_path = tmp_path / "live-server.log"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LEARNING_OS_DATA_DIR": str(data),
        "LEARNING_OS_PORT": str(port),
        "LEARNING_OS_STATIC_DIR": str(tmp_path / "no-static"),
        "PYTHONUNBUFFERED": "1",
    }
    backend = Path(__file__).resolve().parents[1]
    with log_path.open("w") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "app.main"], cwd=backend, env=env, stdout=log, stderr=subprocess.STDOUT
        )
        base = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 30
            while True:
                if proc.poll() is not None:
                    raise RuntimeError(f"server exited early:\n{log_path.read_text()}")
                try:
                    if httpx.get(f"{base}/api/v1/health", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    raise RuntimeError("server did not start")
                time.sleep(0.2)
            yield {"base": base, "port": port, "data": data, "env": env, "log": log_path}
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.fixture
def mount_router():
    def _mount(app, router) -> None:
        app.include_router(router)
        routes = app.router.routes
        for index, route in enumerate(routes):
            if getattr(route, "path", "") == "/{full_path:path}":
                routes.append(routes.pop(index))
                break

    return _mount
