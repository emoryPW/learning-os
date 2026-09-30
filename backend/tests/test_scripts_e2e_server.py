"""scripts/e2e-server.sh with the data directory that playwright.config.ts makes (E2E_DATA_DIR): the server uses it, a CLI
run on it can mint a login ticket that the server accepts, it is removed when the server stops, and a directory that
is not a learning-os-e2e.XXXXXX under the temp root is refused and left alone."""

from __future__ import annotations

import secrets
import signal
import subprocess
import sys
import time

import httpx
from test_scripts_support import BACKEND, BASH, SCRIPTS, TICKET_LINK

LOGIN_KEY = "e2e-" + "k" * 40


def e2e_env(script_env, tmp_root, **extra):
    env = script_env.env(**extra)
    env["TMPDIR"] = str(tmp_root)
    env["E2E_PORT"] = str(script_env.port)
    env["E2E_STATIC_DIR"] = str(script_env.static)
    env["E2E_LOGIN_KEY"] = LOGIN_KEY
    for name in ("LEARNING_OS_DATA_DIR", "LEARNING_OS_PORT", "LEARNING_OS_STATIC_DIR", "LEARNING_OS_NO_OPEN"):
        env.pop(name, None)
    return env


def start_e2e_server(script_env, env):
    proc = subprocess.Popen(
        [BASH, str(SCRIPTS / "e2e-server.sh")],
        env=env,
        cwd=script_env.root,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
    )
    script_env.extra_procs.append(proc)
    deadline = time.monotonic() + 60
    while True:
        if proc.poll() is not None:
            raise AssertionError(f"e2e-server.sh exited early ({proc.returncode}): {proc.stdout.read()}")
        try:
            if httpx.get(f"http://127.0.0.1:{script_env.port}/api/v1/health", timeout=1).status_code == 200:
                return proc
        except httpx.HTTPError:
            pass
        assert time.monotonic() < deadline, "the e2e server did not start"
        time.sleep(0.2)


def stop_e2e_server(proc) -> int:
    proc.send_signal(signal.SIGTERM)
    proc.communicate(timeout=30)
    return proc.returncode


def cli(data_dir, *args) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "app.cli", *args],
        cwd=BACKEND,
        env={"PATH": "/usr/bin:/bin", "LEARNING_OS_DATA_DIR": str(data_dir)},
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_the_given_data_dir_is_used_serves_a_verified_ticket_and_is_removed_at_exit(script_env):
    tmp_root = script_env.root / "tmp"
    tmp_root.mkdir()
    data_dir = tmp_root / f"learning-os-e2e.{secrets.token_hex(3)}"
    data_dir.mkdir(mode=0o700)
    proc = start_e2e_server(script_env, e2e_env(script_env, tmp_root, E2E_DATA_DIR=str(data_dir)))

    assert (data_dir / "login_key").read_text() == LOGIN_KEY
    assert (data_dir / "learning_os.sqlite3").is_file()
    assert (data_dir / "session_epoch").is_file()
    assert [p.name for p in tmp_root.iterdir()] == [data_dir.name], "no second data directory was made"

    # What the specs do: the CLI reads the same data dir, proves the server, and prints one ticket link.
    minted = cli(data_dir, "login-url", "--verify", "--port", str(script_env.port))
    assert minted.returncode == 0, minted.stderr
    ((port, ticket),) = TICKET_LINK.findall(minted.stdout)
    assert int(port) == script_env.port
    assert script_env.login(ticket).status_code == 200
    assert script_env.login(ticket).json()["error"]["code"] == "login_ticket_used"
    assert script_env.login(LOGIN_KEY).status_code == 200

    assert stop_e2e_server(proc) == 143
    assert not data_dir.exists(), "the data directory is removed when the server stops"
    assert script_env.listeners() == []


def test_without_a_given_data_dir_it_makes_its_own_and_removes_it(script_env):
    tmp_root = script_env.root / "tmp"
    tmp_root.mkdir()
    proc = start_e2e_server(script_env, e2e_env(script_env, tmp_root))
    (made,) = list(tmp_root.iterdir())
    assert made.name.startswith("learning-os-e2e.") and (made / "login_key").read_text() == LOGIN_KEY
    stop_e2e_server(proc)
    assert list(tmp_root.iterdir()) == []


def refused(script_env, tmp_root, value: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [BASH, str(SCRIPTS / "e2e-server.sh")],
        env=e2e_env(script_env, tmp_root, E2E_DATA_DIR=value),
        cwd=script_env.root,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )


def test_a_directory_that_is_not_a_temp_e2e_dir_is_refused_and_never_removed(script_env):
    tmp_root = script_env.root / "tmp"
    tmp_root.mkdir()
    precious = tmp_root / "precious"
    precious.mkdir()
    (precious / "keep.txt").write_text("real data")
    outside = script_env.root / "learning-os-e2e.abcdef"  # right name, wrong parent
    outside.mkdir()
    (outside / "keep.txt").write_text("real data")
    for candidate in (precious, outside, tmp_root, script_env.root):
        done = refused(script_env, tmp_root, str(candidate))
        assert done.returncode == 2, (candidate, done.stderr)
        assert "拒绝使用" in done.stderr
    assert (precious / "keep.txt").read_text() == "real data"
    assert (outside / "keep.txt").read_text() == "real data"
    assert script_env.listeners() == []


def test_a_symlink_or_a_missing_directory_is_refused(script_env):
    tmp_root = script_env.root / "tmp"
    tmp_root.mkdir()
    target = tmp_root / "learning-os-e2e.aaaaaa"
    target.mkdir()
    (target / "keep.txt").write_text("real data")
    link = tmp_root / "learning-os-e2e.bbbbbb"
    link.symlink_to(target)
    done = refused(script_env, tmp_root, str(link))
    assert done.returncode == 2 and "符号链接" in done.stderr
    assert (target / "keep.txt").read_text() == "real data"
    missing = refused(script_env, tmp_root, str(tmp_root / "learning-os-e2e.cccccc"))
    assert missing.returncode == 2 and "已经存在的真实目录" in missing.stderr
    assert not (tmp_root / "learning-os-e2e.cccccc").exists()
