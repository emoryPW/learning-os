"""The whole AI loop against a REAL uvicorn process over real HTTP (no TestClient), real clock, temp data dir.

This is what docs/AGENT_API.md describes: an API token can read the context and submit a proposal; only the local
browser (here: an httpx client that behaves like the SPA) can confirm it.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from app import timeutil

BACKEND = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    data = tmp_path / "data"
    log_path = tmp_path / "server.log"
    port = free_port()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LEARNING_OS_DATA_DIR": str(data),
        "LEARNING_OS_PORT": str(port),
        "LEARNING_OS_STATIC_DIR": str(tmp_path / "no-static"),
        "PYTHONUNBUFFERED": "1",
    }
    with log_path.open("w") as log:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=BACKEND,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        base = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"server exited early:\n{log_path.read_text()}")
                try:
                    if httpx.get(f"{base}/api/v1/health", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.2)
            else:
                raise RuntimeError("server did not start")
            yield {"base": base, "port": port, "data": data, "env": env, "log": log_path}
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_the_whole_loop_over_real_http(server):
    base, data = server["base"], server["data"]
    token = (data / "api_token").read_text().strip()
    assert len(token) >= 32 and (data / "api_token").stat().st_mode & 0o777 == 0o600

    api = httpx.Client(base_url=base, headers={"Authorization": f"Bearer {token}"}, timeout=20)
    browser = httpx.Client(base_url=base, headers={"Origin": base}, timeout=20)
    login_key = (data / "login_key").read_text().strip()
    login = browser.post("/api/v1/session/login", json={"key": login_key})
    assert login.status_code == 200 and login.json()["authenticated"] is True
    browser.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    # the token is not a login key: it cannot mint a session, and a bare client cannot read anything private
    assert api.post("/api/v1/session/login", json={"key": login_key}).status_code == 403
    assert httpx.get(f"{base}/api/v1/plan/status", headers={"Origin": base}).status_code == 401

    # first-run setup is a browser action; a token cannot do it
    today = timeutil.local_today("America/Chicago")
    monday = timeutil.week_start(today)
    assert api.post("/api/v1/plan/init", json={"start_date": monday}).status_code == 403
    assert browser.post("/api/v1/plan/init", json={"start_date": monday}).status_code == 200

    status = api.get("/api/v1/plan/status").json()
    assert status["initialized"] and status["plan_version"] == 1

    context = api.get("/api/v1/ai/context")
    assert context.status_code == 200
    ctx = context.json()
    tomorrow = timeutil.add_days(today, 1)
    assert ctx["allowed_range"] == {"start_date": tomorrow, "end_date": timeutil.add_days(today, 14)}
    assert token not in context.text
    assert api.get("/api/v1/ai/context", params={"include_notes": "true"}).status_code == 403

    editable = [
        (day["date"], block)
        for day in ctx["upcoming_plan"]["days"]
        for block in day["blocks"]
        if block["proposal_editable"] and block["kind"] == "work"
    ]
    assert editable
    target_date, target = editable[0]
    proposal = {
        **ctx["proposal_header"],
        "proposal_id": "a3c9e5b1-6d24-4f80-92ce-7b1d0f4a8e63",
        "summary": "真实服务器上的端到端提案",
        "operations": [
            {
                "op": "update_block",
                "block_id": target["id"],
                "changes": {"title": "端到端：限时模拟"},
                "reason": "验证 token 只能提交、不能应用",
            }
        ],
    }
    created = api.post("/api/v1/ai/proposals", json=proposal)
    assert created.status_code == 201, created.text
    assert created.json()["validity"] == "valid" and created.json()["idempotent"] is False
    again = api.post(
        "/api/v1/ai/proposals", content=json.dumps(proposal), headers={"Content-Type": "application/json"}
    )
    assert again.status_code == 200 and again.json()["idempotent"] is True

    url = f"/api/v1/ai/proposals/{proposal['proposal_id']}"
    denied = api.post(f"{url}/apply", json={"confirm": True})
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "token_scope"
    assert api.get("/api/v1/plan/status").json()["plan_version"] == 1
    wrong = httpx.post(
        f"{base}/api/v1/ai/proposals", json=proposal, headers={"Authorization": "Bearer nope"}, timeout=20
    )
    assert wrong.status_code == 401
    bare = httpx.post(f"{base}/api/v1/ai/proposals", json=proposal, timeout=20)
    assert bare.status_code == 403 and bare.json()["error"]["code"] == "origin_rejected"
    foreign = httpx.post(
        f"{base}/api/v1/ai/proposals/{proposal['proposal_id']}/apply",
        json={"confirm": True},
        headers={"Origin": "https://evil.example"},
        timeout=20,
    )
    assert foreign.status_code == 403

    assert browser.post(f"{url}/apply", json={}).status_code == 422
    applied = browser.post(f"{url}/apply", json={"confirm": True})
    assert applied.status_code == 200 and applied.json()["applied_version"] == 2
    assert browser.post(f"{url}/apply", json={"confirm": True}).json()["idempotent"] is True

    versions = api.get("/api/v1/plan/versions").json()
    assert versions["current_version"] == 2
    newest = versions["items"][0]
    assert (newest["source"], newest["proposal_id"]) == ("proposal", proposal["proposal_id"])
    day = api.get(f"/api/v1/plan/days/{target_date}").json()
    assert "端到端：限时模拟" in [b["title"] for b in day["blocks"]]

    # the CLI works on the same data directory while the server is running
    out = data.parent / "cli-out"
    exported = subprocess.run(
        [sys.executable, "-m", "app.cli", "export-context", "--out", str(out)],
        cwd=BACKEND,
        env=server["env"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert exported.returncode == 0, exported.stderr
    assert json.loads((out / "context.json").read_text())["plan_version"] == 2

    log = server["log"].read_text()
    assert token not in log and "Traceback" not in log
    assert "POST /api/v1/ai/proposals" in log


def test_rotating_the_token_locks_out_the_old_one_immediately(server):
    base, data = server["base"], server["data"]
    old = (data / "api_token").read_text().strip()
    assert (
        httpx.get(
            f"{base}/api/v1/ai/prompt", headers={"Authorization": f"Bearer {old}"}, timeout=20
        ).status_code
        == 200
    )
    rotated = subprocess.run(
        [sys.executable, "-m", "app.cli", "token", "rotate"],
        cwd=BACKEND,
        env=server["env"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    new = rotated.stdout.strip()
    assert rotated.returncode == 0 and new != old
    assert (
        httpx.get(
            f"{base}/api/v1/ai/prompt", headers={"Authorization": f"Bearer {old}"}, timeout=20
        ).status_code
        == 401
    )
    assert (
        httpx.get(
            f"{base}/api/v1/ai/prompt", headers={"Authorization": f"Bearer {new}"}, timeout=20
        ).status_code
        == 200
    )
    log = server["log"].read_text()
    assert old not in log and new not in log
