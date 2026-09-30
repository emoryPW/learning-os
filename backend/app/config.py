"""Runtime configuration. The server only ever binds 127.0.0.1."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEV_FRONTEND_PORT = 5173
LOCAL_HOSTNAMES = ("127.0.0.1", "localhost", "[::1]")

REPO_ROOT = Path(__file__).resolve().parents[2]


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _allowed_ports(port: int, dev: bool) -> tuple[int, ...]:
    return (port, DEV_FRONTEND_PORT) if dev else (port,)


@dataclass(frozen=True)
class Config:
    data_dir: Path
    port: int = DEFAULT_PORT
    dev: bool = False
    demo: bool = False
    static_dir: Path = field(default_factory=lambda: REPO_ROOT / "frontend" / "dist")
    host: str = HOST
    db_path: Path = None  # type: ignore[assignment]  # defaults to <data_dir>/learning_os.sqlite3

    def __post_init__(self) -> None:
        object.__setattr__(self, "data_dir", Path(self.data_dir).expanduser().resolve())
        object.__setattr__(self, "static_dir", Path(self.static_dir).expanduser().resolve())
        default_db = self.data_dir / "learning_os.sqlite3"
        object.__setattr__(
            self, "db_path", default_db if self.db_path is None else Path(self.db_path).resolve()
        )
        if self.host != HOST:
            raise ValueError("Learning OS 只允许监听 127.0.0.1。")
        if not (1 <= self.port <= 65535):
            raise ValueError("端口必须在 1 到 65535 之间。")

    @property
    def token_path(self) -> Path:
        return self.data_dir / "api_token"

    @property
    def login_key_path(self) -> Path:
        return self.data_dir / "login_key"

    @property
    def secret_path(self) -> Path:
        return self.data_dir / "server_secret"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def allowed_hosts(self) -> frozenset[str]:
        ports = _allowed_ports(self.port, self.dev)
        return frozenset(f"{name}:{p}" for name in LOCAL_HOSTNAMES for p in ports)

    @property
    def allowed_origins(self) -> frozenset[str]:
        ports = _allowed_ports(self.port, self.dev)
        return frozenset(f"http://{name}:{p}" for name in LOCAL_HOSTNAMES for p in ports)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        e = os.environ if env is None else env
        data_dir = Path(e.get("LEARNING_OS_DATA_DIR") or REPO_ROOT / "data").expanduser().resolve()
        demo = _truthy(e.get("LEARNING_OS_DEMO"))
        if demo:
            data_dir = data_dir / "demo"
        raw_port = (e.get("LEARNING_OS_PORT") or "").strip()
        try:
            port = int(raw_port) if raw_port else DEFAULT_PORT
        except ValueError as exc:
            raise ValueError(f"LEARNING_OS_PORT 必须是整数，当前为 {raw_port!r}。") from exc
        static = e.get("LEARNING_OS_STATIC_DIR")
        static_dir = Path(static).expanduser().resolve() if static else REPO_ROOT / "frontend" / "dist"
        return cls(
            data_dir=data_dir,
            port=port,
            dev=_truthy(e.get("LEARNING_OS_DEV")),
            demo=demo,
            static_dir=static_dir,
        )
