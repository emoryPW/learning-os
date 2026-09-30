"""CLI: login-url, login-key show|rotate, and the file modes of export-context (audit A1 and A8)."""

from __future__ import annotations

import json
import logging
import os
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from conftest import make_client
from test_ai_support import NOW, build_scenario

from app import cli, security

BACKEND = Path(__file__).resolve().parents[1]
API = "/api/v1"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("LEARNING_OS_DATA_DIR", "LEARNING_OS_DEMO", "LEARNING_OS_PORT", "LEARNING_OS_DEV"):
        monkeypatch.delenv(name, raising=False)


def run(cfg, *args) -> int:
    return cli.main(["--data-dir", str(cfg.data_dir), *[str(a) for a in args]])


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@contextmanager
def umask(value: int):
    old = os.umask(value)
    try:
        yield
    finally:
        os.umask(old)


# --------------------------------------------------------------------------- login-url


def test_login_url_permanent_prints_exactly_one_line_with_the_key_in_the_fragment(
    app, cfg, login_key, capsys
):
    assert run(cfg, "login-url", "--permanent") == 0
    out = capsys.readouterr()
    assert out.out == f"http://127.0.0.1:{cfg.port}/#login={login_key}\n"
    assert out.err == ""


def test_login_url_permanent_port_option_and_environment(app, cfg, login_key, capsys, monkeypatch):
    assert run(cfg, "login-url", "--permanent", "--port", 9123) == 0
    assert capsys.readouterr().out == f"http://127.0.0.1:9123/#login={login_key}\n"
    monkeypatch.setenv("LEARNING_OS_PORT", "8877")
    assert run(cfg, "login-url", "--permanent") == 0
    assert capsys.readouterr().out == f"http://127.0.0.1:8877/#login={login_key}\n"
    assert run(cfg, "login-url", "--permanent", "--port", 8123) == 0  # the option wins over the environment
    assert capsys.readouterr().out == f"http://127.0.0.1:8123/#login={login_key}\n"


def test_login_url_defaults_to_the_documented_port(app, cfg, login_key, capsys):
    assert run(cfg, "login-url") == 0
    assert capsys.readouterr().out.startswith("http://127.0.0.1:8765/#login=t1.")
    assert run(cfg, "login-url", "--permanent") == 0
    assert capsys.readouterr().out.startswith("http://127.0.0.1:8765/#login=")


@pytest.mark.parametrize("port", ["0", "70000", "-5"])
def test_login_url_rejects_a_bad_port_without_printing_the_key(app, cfg, login_key, capsys, port):
    assert run(cfg, "login-url", f"--port={port}") == 2
    out = capsys.readouterr()
    assert out.out == "" and login_key not in out.err and "端口" in out.err


def test_login_url_without_a_key_is_a_usage_error(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert cli.main(["--data-dir", str(empty), "login-url", "--permanent"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "还没有生成登录密钥" in out.err and "提示：" in out.err


def test_login_url_works_as_a_real_process_and_the_url_logs_in(app, cfg, login_key, client):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LEARNING_OS_DATA_DIR": str(cfg.data_dir)}

    def real_process(*extra):
        return subprocess.run(
            [sys.executable, "-m", "app.cli", "login-url", "--port", str(cfg.port), *extra],
            cwd=BACKEND,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    origin = f"http://127.0.0.1:{cfg.port}"
    done = real_process()
    assert done.returncode == 0 and done.stderr == ""
    assert done.stdout.count("\n") == 1 and done.stdout.startswith(f"{origin}/#login=t1.")
    assert login_key not in done.stdout
    # the SPA takes the ticket from the fragment and posts it; here a fresh client does the same
    ticket = done.stdout.strip().split("#login=", 1)[1]
    with make_client(app, cfg, "anon") as c:
        r = c.post(f"{API}/session/login", json={"key": ticket}, headers={"Origin": origin})
        assert r.status_code == 200
        again = c.post(f"{API}/session/login", json={"key": ticket}, headers={"Origin": origin})
        assert again.status_code == 401 and again.json()["error"]["code"] == "login_ticket_used"
    # the permanent link is still the key itself
    permanent = real_process("--permanent")
    assert permanent.returncode == 0 and permanent.stdout == f"{origin}/#login={login_key}\n"


# --------------------------------------------------------------------------- login-key


def test_login_key_show(app, cfg, login_key, capsys):
    assert run(cfg, "login-key", "show") == 0
    out = capsys.readouterr()
    assert out.out.strip() == login_key and login_key not in out.err


def test_login_key_show_without_a_key_is_a_usage_error(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert cli.main(["--data-dir", str(empty), "login-key", "show"]) == 2
    assert "还没有生成登录密钥" in capsys.readouterr().err
    assert cli.main(["--data-dir", str(tmp_path / "nope"), "login-key", "rotate"]) == 2


def test_login_key_rotate_replaces_the_key_ends_every_session_and_is_audited(
    app, cfg, login_key, conn, capsys
):
    with make_client(app, cfg, "browser", relogin=False) as browser, make_client(app, cfg, "token") as token:
        assert browser.get(f"{API}/plan/status").status_code == 200
        assert run(cfg, "login-key", "rotate") == 0
        out = capsys.readouterr()
        new = out.out.strip()
        assert new != login_key and new == security.read_login_key(cfg) and len(new) >= 32
        assert "登录会话已立即失效" in out.err and new not in out.err
        stale = browser.get(f"{API}/plan/status")
        assert stale.status_code == 401 and stale.json()["error"]["code"] == "login_required"
        assert token.get(f"{API}/plan/status").status_code == 200  # the API token is a different secret
        assert (
            browser.post(f"{API}/session/login", json={"key": login_key}).json()["error"]["code"]
            == "invalid_login_key"
        )
        assert browser.post(f"{API}/session/login", json={"key": new}).status_code == 200
    assert mode(cfg.login_key_path) == 0o600
    rows = conn.execute("SELECT actor, action, note FROM audit_log WHERE entity = 'login_key'").fetchall()
    assert [(r["actor"], r["action"]) for r in rows] == [("user", "rotate")]
    assert login_key not in json.dumps([tuple(r) for r in rows]) and new not in json.dumps(
        [tuple(r) for r in rows]
    )


def test_login_key_output_is_only_on_stdout_and_never_logged(app, cfg, login_key, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    assert run(cfg, "login-url", "--permanent") == 0
    assert run(cfg, "login-key", "show") == 0
    assert run(cfg, "login-key", "rotate") == 0
    out = capsys.readouterr()
    assert login_key not in out.err and login_key not in caplog.text
    new = security.read_login_key(cfg)
    assert new not in out.err and new not in caplog.text
    assert out.out.count(new) == 1  # printed once, by rotate


# --------------------------------------------------------------------------- export-context file modes (A8)


@pytest.fixture
def scenario(app, conn, freeze, cfg):
    freeze(NOW)
    build_scenario(conn)
    return conn


@pytest.mark.parametrize("mask", [0o000, 0o022, 0o077])
def test_export_context_writes_0600_files_into_a_new_0700_directory(scenario, cfg, tmp_path, mask, capsys):
    out = tmp_path / "share" / "nested" / "ctx"
    with umask(mask):
        assert run(cfg, "export-context", "--out", out, "--include-notes", "--include-links") == 0
    capsys.readouterr()
    for name in ("context.json", "context.md"):
        assert mode(out / name) == 0o600, name
    for directory in (out, out.parent, out.parent.parent):
        assert mode(directory) == 0o700, directory
    assert tmp_path.stat().st_mode & 0o777 != 0  # the pre-existing tmp_path itself was not reset to anything
    leftovers = [p.name for p in out.iterdir() if p.name.startswith(".")]
    assert leftovers == []


def test_export_context_never_chmods_a_directory_that_already_exists(scenario, cfg, tmp_path, capsys):
    out = tmp_path / "already-there"
    out.mkdir()
    out.chmod(0o755)
    (out / "context.json").write_text("old", encoding="utf-8")
    (out / "context.json").chmod(0o644)
    with umask(0o022):
        assert run(cfg, "export-context", "--out", out, "--include-notes") == 0
    capsys.readouterr()
    assert mode(out) == 0o755  # the user's own directory keeps its mode
    assert mode(out / "context.json") == 0o600 and mode(out / "context.md") == 0o600
    assert json.loads((out / "context.json").read_text(encoding="utf-8"))["plan_version"] == 1


def test_schemas_output_is_not_private(app, cfg, tmp_path, capsys):
    out = tmp_path / "schemas-out"
    with umask(0o022):
        assert run(cfg, "schemas", "--out", out) == 0
    capsys.readouterr()
    assert mode(out / "proposal.schema.json") == 0o644  # public documents: normal modes
