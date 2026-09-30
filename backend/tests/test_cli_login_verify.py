"""CLI identity check and login tickets (LO-RT-2, LO-RT-3): `login-url [--port N] [--verify] [--permanent]` and the
preview-URL check of `submit-proposal --port N`. Real files, REAL subprocess servers and a real fake listener (the
squatter) that records every byte it receives."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
from plan_helpers import add_op
from squatter import Squatter
from test_ai_support import NOW, build_scenario, make_proposal

from app import cli, security, timeutil
from app.config import Config
from app.main import create_app

BACKEND = Path(__file__).resolve().parents[1]
TICKET_LINK = re.compile(
    r"http://127\.0\.0\.1:(\d+)/#login=(t1\.[0-9]{10}\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43})"
)
CREDENTIAL_HEADERS = {
    "authorization",
    "cookie",
    "x-csrf-token",
    "origin",
    "sec-fetch-site",
    "proxy-authorization",
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("LEARNING_OS_DATA_DIR", "LEARNING_OS_DEMO", "LEARNING_OS_PORT", "LEARNING_OS_DEV"):
        monkeypatch.delenv(name, raising=False)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run(cfg, *args) -> int:
    return cli.main(["--data-dir", str(cfg.data_dir), *[str(a) for a in args]])


def cli_process(
    data: Path, *args, port: int | None = None, timeout: float = 60
) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LEARNING_OS_DATA_DIR": str(data)}
    if port is not None:
        env["LEARNING_OS_PORT"] = str(port)
    return subprocess.run(
        [sys.executable, "-m", "app.cli", *[str(a) for a in args]],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def secrets_of(data: Path) -> list[str]:
    return [
        (data / "login_key").read_text().strip(),
        (data / "api_token").read_text().strip(),
        (data / "server_secret").read_text().strip(),
    ]


def post_login(base: str, credential: str) -> httpx.Response:
    with httpx.Client(base_url=base, headers={"Origin": base}, timeout=20) as c:
        return c.post("/api/v1/session/login", json={"key": credential})


# --------------------------------------------------------------------------- login-url: the default is a ticket


def test_login_url_prints_exactly_one_line_with_a_fresh_single_use_ticket(app, cfg, login_key, capsys):
    assert run(cfg, "login-url") == 0
    out = capsys.readouterr()
    assert out.err == ""
    match = TICKET_LINK.fullmatch(out.out.removesuffix("\n"))
    assert match and out.out.count("\n") == 1 and out.out.startswith("http://127.0.0.1:8765/#login=t1.")
    ticket = match.group(2)
    assert login_key not in out.out  # the long-lived key is not in the link any more
    secret = app.state.server_secret
    assert security.check_login_ticket(secret, 8765, ticket) == "valid"
    assert run(cfg, "login-url") == 0
    assert capsys.readouterr().out != out.out  # a fresh ticket per call
    # it is a real login credential, and only for one login
    from fastapi.testclient import TestClient

    origin = "http://127.0.0.1:8765"
    with TestClient(app, base_url=origin, headers={"Origin": origin}) as c:
        assert c.post("/api/v1/session/login", json={"key": ticket}).status_code == 200
        replay = c.post("/api/v1/session/login", json={"key": ticket})
        assert replay.json()["error"]["code"] == "login_ticket_used"


def test_the_ticket_is_minted_for_the_printed_port_and_lasts_ninety_seconds(app, cfg, freeze, capsys):
    clock = freeze(NOW)
    assert run(cfg, "login-url", "--port", 9123) == 0
    ticket = TICKET_LINK.fullmatch(capsys.readouterr().out.strip()).group(2)
    secret = app.state.server_secret
    assert int(ticket.split(".")[1]) == int(timeutil.utcnow().timestamp()) + 90
    assert security.check_login_ticket(secret, 9123, ticket) == "valid"
    assert security.check_login_ticket(secret, 8765, ticket) == "invalid"  # another port: not this server's
    clock.advance(seconds=90)
    assert security.check_login_ticket(secret, 9123, ticket) == "expired"


def test_the_port_option_beats_the_environment_and_the_default(app, cfg, capsys, monkeypatch):
    assert run(cfg, "login-url") == 0
    assert capsys.readouterr().out.startswith("http://127.0.0.1:8765/#login=t1.")
    monkeypatch.setenv("LEARNING_OS_PORT", "8877")
    assert run(cfg, "login-url") == 0
    assert capsys.readouterr().out.startswith("http://127.0.0.1:8877/#login=t1.")
    assert run(cfg, "login-url", "--port", 8123) == 0
    assert capsys.readouterr().out.startswith("http://127.0.0.1:8123/#login=t1.")


def test_minting_a_ticket_writes_nothing_and_never_touches_the_database(app, cfg, conn, capsys):
    before_files = sorted(p.name for p in cfg.data_dir.iterdir())
    before_rows = {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("audit_log", "settings")
    }
    assert run(cfg, "login-url") == 0
    capsys.readouterr()
    assert sorted(p.name for p in cfg.data_dir.iterdir()) == before_files
    assert {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before_rows} == before_rows


def test_a_dev_mode_server_accepts_tickets_for_the_vite_port_and_no_other_server_does(tmp_path, capsys):
    """make dev: the browser opens the link on Vite (5173), which proxies to the server on another port."""
    from fastapi.testclient import TestClient

    dev_cfg = Config(data_dir=tmp_path / "dev-data", port=8765, dev=True, static_dir=tmp_path / "x")
    dev_app = create_app(dev_cfg)
    assert run(dev_cfg, "login-url", "--port", 5173) == 0
    line = capsys.readouterr().out.strip()
    assert line.startswith("http://127.0.0.1:5173/#login=t1.")
    ticket = line.split("#login=", 1)[1]
    origin = "http://127.0.0.1:5173"
    with TestClient(dev_app, base_url=origin, headers={"Origin": origin}) as c:
        assert c.post("/api/v1/session/login", json={"key": ticket}).status_code == 200
        assert c.post("/api/v1/session/login", json={"key": ticket}).json()["error"]["code"] == (
            "login_ticket_used"
        )
    secret = dev_app.state.server_secret
    assert security.check_login_ticket(secret, 5173, ticket) == "valid"  # signed for the Vite port ...
    assert security.check_login_ticket(secret, 8765, ticket) == "invalid"  # ... and for that port only
    other = security.mint_login_ticket(dev_app.state.server_secret, 9999)
    with TestClient(dev_app, base_url=origin, headers={"Origin": origin}) as c:
        assert c.post("/api/v1/session/login", json={"key": other}).json()["error"]["code"] == (
            "invalid_login_key"
        )


def test_a_production_server_does_not_accept_a_ticket_for_the_vite_port(app, cfg):
    from fastapi.testclient import TestClient

    ticket = security.mint_login_ticket(app.state.server_secret, 5173)
    origin = f"http://127.0.0.1:{cfg.port}"
    with TestClient(app, base_url=origin, headers={"Origin": origin}) as c:
        r = c.post("/api/v1/session/login", json={"key": ticket})
        assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_login_key"


def test_permanent_prints_the_long_lived_key_link_as_before(app, cfg, login_key, capsys):
    assert run(cfg, "login-url", "--permanent") == 0
    out = capsys.readouterr()
    assert out.out == f"http://127.0.0.1:{cfg.port}/#login={login_key}\n" and out.err == ""
    assert run(cfg, "login-url", "--permanent", "--port", 9123) == 0
    assert capsys.readouterr().out == f"http://127.0.0.1:9123/#login={login_key}\n"


def test_the_help_says_that_permanent_ends_up_in_the_browser_history(capsys):
    with pytest.raises(SystemExit):
        cli.main(["login-url", "--help"])
    text = capsys.readouterr().out
    assert "--permanent" in text and "--verify" in text and "历史" in text
    assert cli.EXIT_UNVERIFIED == 5 and re.search(
        r"^\s+5\s+", cli.__doc__, re.M
    )  # documented in the docstring


@pytest.mark.parametrize("port", ["0", "70000", "-5"])
def test_a_bad_port_is_a_usage_error_and_prints_no_credential(app, cfg, login_key, capsys, port):
    for extra in ((), ("--permanent",), ("--verify",)):
        assert run(cfg, "login-url", f"--port={port}", *extra) == 2
        out = capsys.readouterr()
        assert out.out == "" and login_key not in out.err and "端口" in out.err


def test_without_the_files_it_needs_login_url_is_a_usage_error_that_says_which(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert cli.main(["--data-dir", str(empty), "login-url"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "服务器密钥" in out.err and "提示：" in out.err
    assert cli.main(["--data-dir", str(empty), "login-url", "--permanent"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "还没有生成登录密钥" in out.err
    assert cli.main(["--data-dir", str(empty), "login-url", "--verify"]) == 2
    assert capsys.readouterr().out == ""


# --------------------------------------------------------------------------- --verify against real servers


def test_verify_against_the_real_server_prints_a_ticket_link_that_logs_in_once(live_server):
    data, port, base = live_server["data"], live_server["port"], live_server["base"]
    done = cli_process(data, "login-url", "--verify", port=port)
    assert done.returncode == 0 and done.stderr == "", done.stderr
    match = TICKET_LINK.fullmatch(done.stdout.removesuffix("\n"))
    assert match and int(match.group(1)) == port and done.stdout.count("\n") == 1
    ticket = match.group(2)
    assert post_login(base, ticket).status_code == 200
    replay = post_login(base, ticket)
    assert replay.status_code == 401 and replay.json()["error"]["code"] == "login_ticket_used"


def test_verify_with_permanent_prints_the_key_link_only_after_the_proof_matched(live_server):
    data, port = live_server["data"], live_server["port"]
    key = (data / "login_key").read_text().strip()
    done = cli_process(data, "login-url", "--verify", "--permanent", "--port", port)
    assert done.returncode == 0 and done.stdout == f"http://127.0.0.1:{port}/#login={key}\n"


def test_verify_against_a_server_of_another_data_directory_exits_5_and_sends_it_nothing_but_a_probe(
    live_server, tmp_path
):
    """A leftover instance on the port belongs to another data directory: its proof cannot match ours."""
    other = tmp_path / "other-data"
    create_app(Config(data_dir=other, port=live_server["port"], static_dir=tmp_path / "x"))
    done = cli_process(other, "login-url", "--verify", port=live_server["port"])
    assert done.returncode == 5 and done.stdout == ""
    assert "与本数据目录" in done.stderr and "提示：" in done.stderr and "另一个数据目录" in done.stderr
    for value in secrets_of(other):
        assert value not in done.stderr
    log = live_server["log"].read_text()
    assert "POST" not in log and "session/login" not in log  # no credential ever reached that server
    assert "GET /api/v1/health?[redacted]" in log


# --------------------------------------------------------------------------- --verify against a squatter (LO-RT-2)


@pytest.mark.parametrize(
    ("mode", "phrase"),
    [
        ("no_proof", "没有提供身份证明"),  # {"status":"ok"} only: the red team's squat.py
        ("null_proof", "没有提供身份证明"),
        ("wrong_proof", "与本数据目录"),
        ("echo_challenge", "与本数据目录"),
    ],
)
@pytest.mark.parametrize("extra", [(), ("--permanent",)])
def test_a_squatter_gets_one_credential_free_get_and_no_link_is_printed(app, cfg, mode, phrase, extra):
    with Squatter(mode) as squat:
        done = cli_process(cfg.data_dir, "login-url", "--verify", *extra, "--port", squat.port)
        assert done.returncode == 5, (done.returncode, done.stdout, done.stderr)
        assert done.stdout == ""  # nothing usable on stdout: no key, no ticket, no URL
        assert phrase in done.stderr and "提示：" in done.stderr and "没有生成登录链接" in done.stderr
        assert "Traceback" not in done.stderr
        # exactly one request, a plain GET of the health probe, and nothing else
        assert len(squat.requests) == 1
        (line,) = squat.request_lines()
        assert re.fullmatch(r"GET /api/v1/health\?challenge=[A-Za-z0-9_-]{16,64} HTTP/1\.[01]", line), line
        assert squat.header_names().isdisjoint(CREDENTIAL_HEADERS), squat.header_names()
        assert squat.requests[0].endswith(b"\r\n\r\n")  # no body
        for value in secrets_of(cfg.data_dir):
            assert value not in squat.text and value not in done.stderr and value not in done.stdout
        assert "login=" not in squat.text and "t1." not in squat.text


@pytest.mark.parametrize(
    ("mode", "phrase"),
    [
        ("garbage", "没有按 Learning OS 的方式应答"),  # not HTTP at all
        ("html", "没有提供身份证明"),  # an HTTP server, but not the health JSON
        ("error", "没有提供身份证明"),
    ],
)
def test_a_listener_that_does_not_speak_the_health_protocol_is_refused_too(app, cfg, mode, phrase):
    with Squatter(mode) as squat:
        done = cli_process(cfg.data_dir, "login-url", "--verify", "--port", squat.port)
        assert done.returncode == 5 and done.stdout == "" and phrase in done.stderr
        assert len(squat.requests) == 1 and squat.header_names().isdisjoint(CREDENTIAL_HEADERS)


def test_a_listener_that_never_answers_is_given_up_on_after_the_probe_timeout(app, cfg):
    with Squatter("silent") as squat:
        started = time.monotonic()
        done = cli_process(cfg.data_dir, "login-url", "--verify", "--port", squat.port)
        assert done.returncode == 5 and done.stdout == "" and "没有按 Learning OS 的方式应答" in done.stderr
        assert time.monotonic() - started < 30  # bounded by the short probe timeout, not hanging
        assert len(squat.requests) == 1


def test_nothing_listening_is_its_own_case_with_its_own_advice(app, cfg):
    done = cli_process(cfg.data_dir, "login-url", "--verify", "--port", free_port())
    assert done.returncode == 5 and done.stdout == ""
    assert "没有程序在监听" in done.stderr and "make start" in done.stderr


def test_every_verification_uses_a_fresh_random_challenge(app, cfg):
    seen = []
    for _ in range(3):
        with Squatter("no_proof") as squat:
            cli_process(cfg.data_dir, "login-url", "--verify", "--port", squat.port)
            seen.append(squat.challenge())
    assert len(set(seen)) == 3 and all(re.fullmatch(security.HEALTH_CHALLENGE_PATTERN, c) for c in seen)


def test_the_probe_reports_each_case_and_never_raises(app, cfg, monkeypatch):
    secret = app.state.server_secret
    with Squatter("no_proof") as squat:
        assert cli.probe_health(squat.port, secret).outcome == "no_proof"
    with Squatter("wrong_proof") as squat:
        assert cli.probe_health(squat.port, secret).outcome == "wrong_proof"
    with Squatter("garbage") as squat:
        assert cli.probe_health(squat.port, secret).outcome == "no_answer"
    assert cli.probe_health(free_port(), secret).outcome == "refused"
    monkeypatch.setattr(cli, "PROBE_TIMEOUT_SECONDS", 0.3)
    with Squatter("silent") as squat:
        assert cli.probe_health(squat.port, secret).outcome == "no_answer"


def test_the_probe_accepts_only_the_proof_of_this_secret(live_server, tmp_path):
    secret = (live_server["data"] / "server_secret").read_text().strip().encode()
    assert cli.probe_health(live_server["port"], secret).outcome == "verified"
    assert cli.probe_health(live_server["port"], b"1" * 64).outcome == "wrong_proof"


# --------------------------------------------------------------------------- submit-proposal --port


@pytest.fixture
def scenario(app, conn, freeze, cfg):
    freeze(NOW)
    build_scenario(conn)
    return conn


def proposal_file(tmp_path: Path) -> Path:
    body = make_proposal(1, [add_op("2026-10-13", "20:00", "20:30", "预览地址检查", "coding", "补练习")])
    path = tmp_path / "proposal.json"
    path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return path


def submit(cfg, tmp_path, *extra) -> int:
    return run(cfg, "submit-proposal", proposal_file(tmp_path), *extra)


def test_submit_proposal_port_option_sets_the_preview_url(scenario, cfg, tmp_path, capsys, monkeypatch):
    port = free_port()  # nothing listens there: no warning either
    assert submit(cfg, tmp_path, "--port", port) == 0
    out = capsys.readouterr()
    assert f"http://127.0.0.1:{port}/ai?proposal=" in out.out and out.err == ""
    monkeypatch.setenv("LEARNING_OS_PORT", str(free_port()))
    other = free_port()
    assert submit(cfg, tmp_path, "--port", other) == 0  # an identical resubmission is idempotent
    assert f"http://127.0.0.1:{other}/ai?proposal=" in capsys.readouterr().out


def test_submit_proposal_bad_port_is_a_usage_error_and_stores_nothing(scenario, cfg, tmp_path, capsys):
    assert submit(cfg, tmp_path, "--port", 70000) == 2
    assert "端口" in capsys.readouterr().err
    assert scenario.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


@pytest.mark.parametrize("mode", ["no_proof", "wrong_proof", "echo_challenge", "null_proof", "html", "error"])
def test_submit_warns_when_the_preview_port_belongs_to_another_instance(
    scenario, cfg, tmp_path, capsys, mode
):
    with Squatter(mode) as squat:
        assert submit(cfg, tmp_path, "--port", squat.port) == 0  # the proposal itself is fine
        out = capsys.readouterr()
        assert f"http://127.0.0.1:{squat.port}/ai?proposal=" in out.out
        assert "警告" in out.err and "另一个实例" in out.err and "--port" in out.err
        assert "警告" not in out.out
        # one credential-free GET, no proposal content, no secrets
        assert len(squat.requests) == 1 and squat.request_lines()[0].startswith(
            "GET /api/v1/health?challenge="
        )
        assert squat.header_names().isdisjoint(CREDENTIAL_HEADERS)
        assert "预览地址检查" not in squat.text
        for value in secrets_of(cfg.data_dir):
            assert value not in squat.text and value not in out.err


def test_submit_does_not_warn_when_nothing_answers_or_the_answer_is_not_http(
    scenario, cfg, tmp_path, capsys, monkeypatch
):
    assert submit(cfg, tmp_path, "--port", free_port()) == 0
    assert capsys.readouterr().err == ""  # the server is simply stopped
    monkeypatch.setattr(cli, "PROBE_TIMEOUT_SECONDS", 0.3)
    for mode in ("garbage", "silent"):
        with Squatter(mode) as squat:
            assert submit(cfg, tmp_path, "--port", squat.port) == 0
            assert capsys.readouterr().err == ""  # cannot tell whose it is: no accusation either way


def test_submit_does_not_warn_when_the_port_belongs_to_this_data_directory(scenario, cfg, tmp_path, capsys):
    import uvicorn

    port = free_port()
    served = create_app(Config(data_dir=cfg.data_dir, port=port, static_dir=cfg.static_dir))
    server = uvicorn.Server(uvicorn.Config(served, host="127.0.0.1", port=port, log_config=None))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not server.started:
            assert time.monotonic() < deadline, "in-process server did not start"
            time.sleep(0.05)
        assert cli.probe_health(port, served.state.server_secret).outcome == "verified"
        assert submit(cfg, tmp_path, "--port", port) == 0
        out = capsys.readouterr()
        assert f"http://127.0.0.1:{port}/ai?proposal=" in out.out and out.err == ""
    finally:
        server.should_exit = True
        thread.join(timeout=20)
