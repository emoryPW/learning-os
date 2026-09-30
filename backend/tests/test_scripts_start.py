"""scripts/start.sh and stop.sh: the start lock, the pid file that must belong to the listener, and log rotation
(ops-docs O1, O9). Real scripts, real servers, temp data directories, free ports."""

from __future__ import annotations

import select
import signal
import subprocess
import sys
import time

import pytest
from squatter import Squatter
from test_scripts_support import dead_pid, pid_alive

CREDENTIAL_HEADERS = {"authorization", "cookie", "x-csrf-token", "origin", "sec-fetch-site"}
FIVE_MB = 5 * 1024 * 1024


def read_log(script_env) -> str:
    return (script_env.log_dir / "server.log").read_text(errors="replace")


def hold_lock_with(script_env, pid: int) -> None:
    script_env.data.mkdir(mode=0o700, exist_ok=True)
    script_env.lock_dir.mkdir()
    (script_env.lock_dir / "pid").write_text(f"{pid}\n")


def fake_start_script() -> subprocess.Popen:
    """A live process whose command line names start.sh: what the lock recognises as a running start script."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)", "start.sh"])


def assert_started_and_recorded(script_env, done) -> int:
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Learning OS 已启动" in done.stdout
    (server_pid,) = script_env.listeners()
    assert script_env.pid_from_file() == server_pid
    assert not script_env.lock_dir.exists()
    return server_pid


# --------------------------------------------------------------------------- O1: concurrent starts


def test_two_concurrent_starts_leave_one_server_and_a_pid_file_that_stops_it(script_env):
    first, second = script_env.popen("start.sh"), script_env.popen("start.sh")
    outputs = [p.communicate(timeout=120)[0] for p in (first, second)]
    assert (first.returncode, second.returncode) == (0, 0), outputs
    started = [o for o in outputs if "Learning OS 已启动" in o]
    lost = [o for o in outputs if "输给了它" in o]
    assert len(started) == 1 and len(lost) == 1, outputs
    assert "没有改动 PID 文件" in lost[0]

    (server_pid,) = script_env.listeners()
    assert script_env.pid_from_file() == server_pid, "the pid file must name the process that really listens"
    assert not script_env.lock_dir.exists()
    log = read_log(script_env)
    assert log.count("Uvicorn running on") == 1
    assert "address already in use" not in log.lower()

    stopped = script_env.run("stop.sh")
    assert stopped.returncode == 0, stopped.stdout + stopped.stderr
    assert "已停止" in stopped.stdout
    assert script_env.listeners() == []
    assert not script_env.pid_file.exists()
    assert not pid_alive(server_pid)


def test_a_child_that_lost_the_port_never_gets_a_pid_file(script_env):
    # start.sh believes the port is free (lsof reports nothing) while another program already answers on it: the
    # child cannot bind and exits, and nothing may claim that the "server" started or write its pid.
    script_env.stub("lsof", "exit 1")
    with Squatter("no_proof") as squatter:
        done = script_env.run("start.sh", no_open=False, LEARNING_OS_PORT=str(squatter.port))
        assert done.returncode == 1, done.stdout + done.stderr
        assert "没有正常启动" in done.stderr
        assert "Learning OS 已启动" not in done.stdout
        assert not script_env.pid_file.exists()
        assert script_env.opened() == []
        assert squatter.request_lines() and all(
            line.startswith("GET /api/v1/health") for line in squatter.request_lines()
        )
        assert not squatter.header_names() & CREDENTIAL_HEADERS
    assert not script_env.lock_dir.exists()


def test_start_without_a_built_frontend_stops_before_taking_the_lock(script_env):
    (script_env.static / "index.html").unlink()
    done = script_env.run("start.sh")
    assert done.returncode == 1
    assert "找不到构建好的前端" in done.stderr
    assert not script_env.pid_file.exists()
    assert not script_env.lock_dir.exists()


# --------------------------------------------------------------------------- the lock itself


def test_a_lock_left_by_a_dead_start_script_is_recovered(script_env):
    hold_lock_with(script_env, dead_pid())
    done = script_env.run("start.sh")
    assert_started_and_recorded(script_env, done)


def test_a_lock_whose_pid_now_belongs_to_another_program_is_recovered(script_env):
    other = subprocess.Popen(["sleep", "300"])
    script_env.extra_procs.append(other)
    hold_lock_with(script_env, other.pid)
    done = script_env.run("start.sh")
    assert_started_and_recorded(script_env, done)
    assert pid_alive(other.pid), "start.sh must never touch the process that merely owns the recorded pid"


def test_start_waits_for_a_live_start_script_and_takes_over_when_it_dies(script_env):
    holder = fake_start_script()
    script_env.extra_procs.append(holder)
    hold_lock_with(script_env, holder.pid)
    waiter = script_env.popen("start.sh")
    script_env.extra_procs.append(waiter)
    ready, _, _ = select.select([waiter.stdout], [], [], 30)
    assert ready, "start.sh should say that it is waiting for the other start.sh"
    first_line = waiter.stdout.readline()
    assert f"另一个 start.sh（PID {holder.pid}）正在启动" in first_line
    assert waiter.poll() is None
    assert not script_env.pid_file.exists()

    holder.terminate()
    holder.wait()
    rest = waiter.communicate(timeout=120)[0]
    assert waiter.returncode == 0, first_line + rest
    assert "Learning OS 已启动" in rest
    (server_pid,) = script_env.listeners()
    assert script_env.pid_from_file() == server_pid
    assert not script_env.lock_dir.exists()


def test_start_gives_up_without_touching_anything_when_the_holder_never_finishes(script_env):
    holder = fake_start_script()
    script_env.extra_procs.append(holder)
    hold_lock_with(script_env, holder.pid)
    script_env.stub("sleep", "exec /bin/sleep 0")  # do not really wait the 45 seconds
    done = script_env.run("start.sh", timeout=60)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "持有启动锁" in done.stderr
    assert (script_env.lock_dir / "pid").read_text().strip() == str(holder.pid), "the holder's lock stays"
    assert not script_env.pid_file.exists()
    assert script_env.listeners() == []


def test_stop_says_when_a_start_is_still_in_progress(script_env):
    holder = fake_start_script()
    script_env.extra_procs.append(holder)
    hold_lock_with(script_env, holder.pid)
    done = script_env.run("stop.sh")
    assert done.returncode == 0
    assert "正在启动" in done.stdout
    assert (script_env.lock_dir / "pid").exists()


@pytest.mark.parametrize("state", ["no data directory", "empty data directory", "lock directory without pid"])
def test_stop_with_nothing_running_says_so_cleanly_and_prints_nothing_on_stderr(script_env, state):
    if state != "no data directory":
        script_env.data.mkdir(mode=0o700)
    if state == "lock directory without pid":
        script_env.lock_dir.mkdir()
    done = script_env.run("stop.sh")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "没有在运行" in done.stdout
    assert done.stderr == "", "'already stopped' is not an error, so stderr stays empty"
    assert not script_env.pid_file.exists()


# --------------------------------------------------------------------------- foreground mode


def test_foreground_start_records_the_listener_and_cleans_up_on_sigterm(script_env):
    proc = script_env.popen("start.sh", "--foreground")
    script_env.extra_procs.append(proc)
    deadline = time.monotonic() + 60
    while not script_env.pid_file.exists():
        assert proc.poll() is None, proc.communicate()[0]
        assert time.monotonic() < deadline, "the foreground server never recorded its pid"
        time.sleep(0.2)
    (server_pid,) = script_env.listeners()
    assert script_env.pid_from_file() == server_pid
    assert not script_env.lock_dir.exists()

    proc.send_signal(signal.SIGTERM)
    proc.communicate(timeout=30)
    assert proc.returncode == 143
    assert script_env.listeners() == []
    assert not script_env.pid_file.exists()
    assert not pid_alive(server_pid)


# --------------------------------------------------------------------------- O9: log rotation


def write_old_logs(script_env, *, size: int) -> None:
    script_env.log_dir.mkdir(parents=True)
    with (script_env.log_dir / "server.log").open("wb") as fh:
        fh.write(b"OLD-CURRENT\n")
        fh.truncate(size)
    for n in (1, 2, 3):
        (script_env.log_dir / f"server.log.{n}").write_text(f"old-{n}", encoding="utf-8")


def test_a_log_over_5_mb_is_rotated_at_start_and_three_old_files_are_kept(script_env):
    write_old_logs(script_env, size=FIVE_MB + 1)
    done = script_env.run("start.sh")
    assert_started_and_recorded(script_env, done)
    logs = script_env.log_dir
    rotated = (logs / "server.log.1").read_bytes()
    assert len(rotated) == FIVE_MB + 1 and rotated.startswith(b"OLD-CURRENT\n")
    assert (logs / "server.log.2").read_text() == "old-1"
    assert (logs / "server.log.3").read_text() == "old-2"
    assert not (logs / "server.log.4").exists(), "at most three old files are kept"
    assert sorted(p.name for p in logs.iterdir()) == [
        "server.log",
        "server.log.1",
        "server.log.2",
        "server.log.3",
    ]
    fresh = read_log(script_env)
    assert len(fresh) < 100_000
    assert "启动 Learning OS" in fresh and "OLD-CURRENT" not in fresh
    assert (logs / "server.log").stat().st_mode & 0o077 == 0, "the new log is private to this user"


@pytest.mark.parametrize("size", [FIVE_MB, 12])
def test_a_log_of_at_most_5_mb_is_appended_to_not_rotated(script_env, size):
    write_old_logs(script_env, size=size)
    done = script_env.run("start.sh")
    assert_started_and_recorded(script_env, done)
    logs = script_env.log_dir
    assert (logs / "server.log.1").read_text() == "old-1"
    assert (logs / "server.log.3").read_text() == "old-3"
    text = (logs / "server.log").read_bytes()
    assert text.startswith(b"OLD-CURRENT\n") and b"Uvicorn running on" in text


def test_stop_ends_what_start_began_and_removes_the_pid_file(script_env):
    server_pid = assert_started_and_recorded(script_env, script_env.run("start.sh"))
    stopped = script_env.run("stop.sh")
    assert stopped.returncode == 0, stopped.stdout + stopped.stderr
    assert f"PID {server_pid}" in stopped.stdout
    assert script_env.listeners() == []
    again = script_env.run("stop.sh")
    assert again.returncode == 0
    assert "没有在运行" in again.stdout
    assert again.stderr == ""
