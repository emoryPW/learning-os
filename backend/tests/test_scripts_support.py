"""Helpers for the script tests (test_scripts_*.py): they run the REAL scripts/*.sh, with real servers, against a temp
data directory and a free port. Plain helper module: no tests here.

Every test gets its own directory (LEARNING_OS_DATA_DIR, a static dir holding only an index.html so nothing depends on
frontend/dist, LEARNING_OS_NO_OPEN=1 unless asked otherwise) and a `bin/` directory in front of PATH with two recording
stubs: `open` (the macOS browser launcher: every call is appended to open.calls) and `curl` (logs its arguments, then runs
the real curl). The fixture stops whatever the scripts started and deletes the directory, also when the test fails.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
BACKEND = REPO / "backend"
VENV_PYTHON = BACKEND / ".venv" / "bin" / "python"

TICKET_LINK = re.compile(
    r"http://127\.0\.0\.1:(\d+)/#login=(t1\.[0-9]{10}\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43})"
)
KEY_LINK = re.compile(r"/#login=([A-Za-z0-9_-]{43})(?![A-Za-z0-9_.-])")

# The Makefile runs the scripts with /bin/bash (3.2 on macOS): so do the tests, to catch anything newer than that.
BASH = "/bin/bash" if Path("/bin/bash").exists() else "bash"

darwin_only = pytest.mark.skipif(
    sys.platform != "darwin", reason="the scripts open the browser with macOS `open`"
)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop_pid(pid: int) -> None:
    for sig, wait in ((signal.SIGTERM, 10.0), (signal.SIGKILL, 5.0)):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if not pid_alive(pid):
                return
            time.sleep(0.1)


def dead_pid() -> int:
    """The PID of a process that has just ended (and been reaped)."""
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


class ScriptEnv:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.data = root / "data"
        self.static = root / "static"
        self.bin = root / "bin"
        self.open_calls = root / "open.calls"
        self.curl_calls = root / "curl.calls"
        self.port = free_port()
        self.extra_procs: list[subprocess.Popen] = []
        self.static.mkdir()
        (self.static / "index.html").write_text("<!doctype html><title>test</title>\n", encoding="utf-8")
        self.bin.mkdir()
        self.stub("open", f'printf "%s\\n" "$*" >> "{self.open_calls}"')
        real_curl = shutil.which("curl") or "/usr/bin/curl"
        self.stub("curl", f'printf "%s\\n" "$*" >> "{self.curl_calls}"\nexec "{real_curl}" "$@"')

    # ------------------------------------------------------------------ environment

    def stub(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def env(self, *, no_open: bool = True, **extra: str | None) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("LEARNING_OS_")}
        env["PATH"] = f"{self.bin}{os.pathsep}{env.get('PATH', '/usr/bin:/bin')}"
        env["LEARNING_OS_DATA_DIR"] = str(self.data)
        env["LEARNING_OS_PORT"] = str(self.port)
        env["LEARNING_OS_STATIC_DIR"] = str(self.static)
        if no_open:
            env["LEARNING_OS_NO_OPEN"] = "1"
        for name, value in extra.items():
            if value is None:
                env.pop(name, None)
            else:
                env[name] = value
        return env

    # ------------------------------------------------------------------ running scripts

    def run(
        self, script: str, *args: str, timeout: float = 120, no_open: bool = True, **env: str | None
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [BASH, str(SCRIPTS / script), *args],
            env=self.env(no_open=no_open, **env),
            cwd=self.root,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )

    def popen(self, script: str, *args: str, no_open: bool = True, **env: str | None) -> subprocess.Popen:
        """The script with stdout and stderr merged into one pipe (read it with communicate())."""
        return subprocess.Popen(
            [BASH, str(SCRIPTS / script), *args],
            env=self.env(no_open=no_open, **env),
            cwd=self.root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
        )

    # ------------------------------------------------------------------ what happened

    def listeners(self) -> list[int]:
        out = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{self.port}", "-sTCP:LISTEN", "-t"], capture_output=True, text=True
        ).stdout
        return sorted({int(item) for item in out.split()} - {os.getpid()})

    @property
    def pid_file(self) -> Path:
        return self.data / "server.pid"

    @property
    def lock_dir(self) -> Path:
        return self.data / "start.lock"

    @property
    def log_dir(self) -> Path:
        return self.data / "logs"

    def pid_from_file(self) -> int:
        return int(self.pid_file.read_text().strip())

    def opened(self) -> list[str]:
        return self.open_calls.read_text().splitlines() if self.open_calls.exists() else []

    def curl_lines(self) -> list[str]:
        return self.curl_calls.read_text().splitlines() if self.curl_calls.exists() else []

    def secrets(self) -> dict[str, str]:
        return {
            name: (self.data / name).read_text().strip()
            for name in ("login_key", "api_token", "server_secret")
        }

    def create_data_dir(self) -> None:
        """What the server's own start-up creates (database, login key, token, server secret, session epoch), without
        starting a server: for tests that only need the secrets to exist."""
        from app.config import Config
        from app.main import create_app

        create_app(Config(data_dir=self.data, port=self.port, static_dir=self.static))

    def login(self, credential: str, port: int | None = None) -> httpx.Response:
        port = port or self.port
        return httpx.post(
            f"http://127.0.0.1:{port}/api/v1/session/login",
            json={"key": credential},
            headers={"Origin": f"http://127.0.0.1:{port}"},
            timeout=10,
        )

    # ------------------------------------------------------------------ cleanup

    def cleanup(self) -> None:
        for proc in self.extra_procs:
            if proc.poll() is None:
                stop_pid(proc.pid)
            proc.wait()
        try:
            subprocess.run(
                [BASH, str(SCRIPTS / "stop.sh")],
                env=self.env(),
                cwd=self.root,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=40,
            )
        except (subprocess.SubprocessError, OSError):
            pass
        for pid in self.listeners():
            stop_pid(pid)  # a server the test left behind (demo instance, orphaned child)


@pytest.fixture
def script_env() -> Iterator[ScriptEnv]:
    if not VENV_PYTHON.exists():
        pytest.skip("backend/.venv is missing: the scripts run the backend from it (scripts/setup.sh)")
    root = Path(tempfile.mkdtemp(prefix="lo-scripts-")).resolve()
    env = ScriptEnv(root)
    try:
        yield env
    finally:
        try:
            env.cleanup()
        finally:
            shutil.rmtree(root, ignore_errors=True)
