"""scripts/start.sh, open.sh and demo.sh against real servers: the login link comes only from
`python -m app.cli login-url --verify` (a single-use ticket), and no script ever sends a credential anywhere (LO-RT-2,
LO-RT-3). The squatter is a fake listener that records every byte it receives."""

from __future__ import annotations

import subprocess

import pytest
from squatter import Squatter
from test_scripts_support import BASH, SCRIPTS, TICKET_LINK, darwin_only

CREDENTIAL_HEADERS = {"authorization", "cookie", "x-csrf-token", "origin", "sec-fetch-site"}


# --------------------------------------------------------------------------- the scripts themselves


@pytest.mark.parametrize("path", sorted(SCRIPTS.glob("*.sh")), ids=lambda p: p.name)
def test_every_script_parses_with_bash_3_2(path):
    done = subprocess.run([BASH, "-n", str(path)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def code_of(path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


def test_no_script_posts_a_credential_or_prints_the_permanent_key():
    for path in sorted(SCRIPTS.glob("*.sh")):
        code = code_of(path)
        assert "session/login" not in code, f"{path.name} talks to the login endpoint"
        assert "-X POST" not in code and "--data" not in code, f"{path.name} sends a request body"
        assert "--permanent" not in code and "login-key" not in code, f"{path.name} would print the key"
    assert "login-url --verify" in code_of(SCRIPTS / "_common.sh")
    assert code_of(SCRIPTS / "_common.sh").count("app.cli login-url") == 1, "one place makes login links"


# --------------------------------------------------------------------------- happy path


def test_start_open_stop_with_single_use_ticket_links(script_env):
    started = script_env.run("start.sh")
    assert started.returncode == 0, started.stdout + started.stderr
    assert "Learning OS 已启动" in started.stdout
    start_link = TICKET_LINK.search(started.stdout)
    assert start_link is not None, started.stdout
    assert int(start_link[1]) == script_env.port
    (server_pid,) = script_env.listeners()
    assert script_env.pid_from_file() == server_pid
    assert not script_env.lock_dir.exists()

    opened = script_env.run("open.sh")
    assert opened.returncode == 0, opened.stdout + opened.stderr
    ((port, ticket),) = TICKET_LINK.findall(opened.stdout)
    assert int(port) == script_env.port
    assert "90 秒" in opened.stdout
    assert ticket != start_link[2]

    first = script_env.login(ticket)
    assert first.status_code == 200, first.text
    assert first.json()["authenticated"] is True
    assert any(h.startswith(f"lo_session_{port}=") for h in first.headers.get_list("set-cookie"))
    replay = script_env.login(ticket)
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "login_ticket_used"
    assert script_env.login(start_link[2]).status_code == 200  # the link start.sh printed is its own ticket

    secrets = script_env.secrets()
    shown = started.stdout + started.stderr + opened.stdout + opened.stderr
    log = "".join(p.read_text(errors="replace") for p in script_env.log_dir.glob("*"))
    for name, value in secrets.items():
        assert value not in shown, f"{name} was printed"
        assert value not in log, f"{name} reached the server log"
    assert ticket not in log and start_link[2] not in log

    curl = script_env.curl_lines()
    assert curl, "start.sh polls /health with curl"
    assert not any("session" in line or "POST" in line or "--data" in line for line in curl), curl

    again = script_env.run("start.sh")
    assert again.returncode == 0
    assert "已经在运行" in again.stdout
    assert script_env.pid_from_file() == server_pid

    stopped = script_env.run("stop.sh")
    assert stopped.returncode == 0, stopped.stdout + stopped.stderr
    assert "已停止" in stopped.stdout
    assert script_env.listeners() == []
    assert not script_env.pid_file.exists()

    nothing = script_env.run("open.sh")
    assert nothing.returncode == 5
    assert "没有程序在监听" in nothing.stderr
    assert "#login=" not in nothing.stdout


@darwin_only
def test_open_hands_exactly_the_printed_ticket_link_to_the_browser(script_env):
    assert script_env.run("start.sh").returncode == 0
    opened = script_env.run("open.sh", no_open=False)
    assert opened.returncode == 0, opened.stdout + opened.stderr
    ((port, ticket),) = TICKET_LINK.findall(opened.stdout)
    assert script_env.opened() == [f"http://127.0.0.1:{port}/#login={ticket}"]
    assert script_env.login(ticket).status_code == 200


@darwin_only
def test_start_opens_the_browser_with_a_ticket_link_once(script_env):
    started = script_env.run("start.sh", no_open=False)
    assert started.returncode == 0, started.stdout + started.stderr
    (call,) = script_env.opened()
    match = TICKET_LINK.fullmatch(call)
    assert match is not None, call
    assert script_env.login(match[2]).status_code == 200


def test_demo_instance_gets_its_own_ticket_and_data_directory(script_env):
    env = {"LEARNING_OS_DEMO_PORT": str(script_env.port), "LEARNING_OS_PORT": None}
    started = script_env.run("demo.sh", **env)
    assert started.returncode == 0, started.stdout + started.stderr
    demo_data = script_env.data / "demo"
    assert (demo_data / "server.pid").is_file()
    assert not (script_env.data / "server.pid").exists()
    opened = script_env.run("demo.sh", "open", **env)
    assert opened.returncode == 0, opened.stdout + opened.stderr
    ((port, ticket),) = TICKET_LINK.findall(opened.stdout)
    assert int(port) == script_env.port
    logged_in = script_env.login(ticket)
    assert logged_in.status_code == 200
    assert logged_in.json()["demo"] is True
    stopped = script_env.run("demo.sh", "stop", **env)
    assert stopped.returncode == 0, stopped.stdout + stopped.stderr
    assert script_env.listeners() == []


# --------------------------------------------------------------------------- LO-RT-2: a squatter learns nothing

MODES = {
    "no_proof": "没有提供身份证明",
    "null_proof": "没有提供身份证明",
    "html": "没有提供身份证明",
    "error": "没有提供身份证明",
    "wrong_proof": "不属于当前数据目录",
    "echo_challenge": "不属于当前数据目录",
    "garbage": "没有按 Learning OS 的方式应答",
}


@pytest.mark.parametrize(("mode", "message"), MODES.items())
def test_open_refuses_a_listener_that_cannot_prove_it_holds_the_secret(script_env, mode, message):
    script_env.create_data_dir()
    secrets = script_env.secrets()
    with Squatter(mode) as squatter:
        done = script_env.run("open.sh", no_open=False, LEARNING_OS_PORT=str(squatter.port))
        assert done.returncode == 5, done.stdout + done.stderr
        assert message in done.stderr
        assert "make open" in done.stderr  # the fallback is named ...
        assert (
            "不要在那个端口的页面里输入登录密钥" in done.stderr
        )  # ... without sending the key to the impostor
        assert "#login=" not in done.stdout + done.stderr
        assert script_env.opened() == [], "the browser was pointed at an unverified listener"
        (line,) = squatter.request_lines()
        assert line.startswith("GET /api/v1/health?challenge="), line
        assert not squatter.header_names() & CREDENTIAL_HEADERS
        for value in secrets.values():
            assert value not in squatter.text
        assert "POST" not in squatter.text


def test_open_refuses_a_listener_that_never_answers(script_env):
    script_env.create_data_dir()
    with Squatter("silent") as squatter:
        done = script_env.run("open.sh", no_open=False, LEARNING_OS_PORT=str(squatter.port))
        assert done.returncode == 5, done.stdout + done.stderr
        assert "没有按 Learning OS 的方式应答" in done.stderr
        assert script_env.opened() == []
        assert len(squatter.requests) == 1


def test_open_says_when_nothing_listens_and_opens_nothing(script_env):
    script_env.create_data_dir()
    done = script_env.run("open.sh", no_open=False)
    assert done.returncode == 5
    assert "没有程序在监听" in done.stderr
    assert "make start" in done.stderr
    assert done.stdout.strip() == ""
    assert script_env.opened() == []


def test_open_without_a_server_secret_is_a_usage_problem(script_env):
    script_env.data.mkdir()
    done = script_env.run("open.sh", no_open=False)
    assert done.returncode == 2
    assert "服务器密钥" in done.stderr
    assert "#login=" not in done.stdout
    assert script_env.opened() == []


def test_start_refuses_a_port_that_another_program_holds_and_says_nothing_to_it(script_env):
    with Squatter("no_proof") as squatter:
        done = script_env.run("start.sh", no_open=False, LEARNING_OS_PORT=str(squatter.port))
        assert done.returncode == 1, done.stdout + done.stderr
        assert "已被占用" in done.stderr
        assert squatter.requests == [], "start.sh must not even talk to the program that holds the port"
    assert not script_env.pid_file.exists()
    assert not script_env.lock_dir.exists()
    assert script_env.opened() == []


@pytest.mark.parametrize("value", ["abc", "0", "70000", "-1"])
def test_open_rejects_a_bad_port_before_doing_anything(script_env, value):
    script_env.create_data_dir()
    done = script_env.run("open.sh", "--port", value, no_open=False)
    assert done.returncode == 2
    assert "端口" in done.stderr
    assert done.stdout.strip() == ""
    assert script_env.opened() == []
