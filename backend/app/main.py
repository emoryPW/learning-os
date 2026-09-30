"""Application factory: `uvicorn app.main:create_app --factory` (or `python -m app.main`)."""

from __future__ import annotations

import importlib
import importlib.util
from pathlib import PurePosixPath

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import FileResponse, Response

from . import db, security
from .config import Config
from .constants import APP_NAME, APP_VERSION
from .errors import AppError, install_error_handlers

ROUTER_MODULES = ["system", "settings", "plan", "days", "today", "records", "timer", "effort", "ai", "backup"]


# Everything Learning OS itself ever puts at the top of its data directory (plus macOS Finder litter).
_OWN_ENTRIES = frozenset(
    {
        security.TOKEN_FILENAME,
        security.LOGIN_KEY_FILENAME,
        security.SECRET_FILENAME,
        security.SESSION_EPOCH_FILENAME,
        "learning_os.sqlite3",
        "learning_os.sqlite3-wal",
        "learning_os.sqlite3-shm",
        "learning_os.sqlite3-journal",
        "backups",
        "logs",
        "demo",
        "server.pid",
        ".DS_Store",
    }
)


def _is_own_entry(name: str) -> bool:
    if name in _OWN_ENTRIES:
        return True
    # atomic-write leftovers: "<own file>.tmp<pid><hex>"
    stem, sep, _ = name.partition(".tmp")
    return bool(sep) and stem in _OWN_ENTRIES


def _prepare_data_dir(cfg: Config) -> None:
    """Create the data directory 0700. A pre-existing one is tightened only when it is provably ours: it already
    holds Learning OS files and nothing else. An empty pre-made directory, or one with anything else in it
    (LEARNING_OS_DATA_DIR pointed at a home or shared folder), keeps its permissions; our files inside are 0600."""
    if not cfg.data_dir.exists():
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        cfg.data_dir.chmod(0o700)
        return
    try:
        names = [entry.name for entry in cfg.data_dir.iterdir()]
        if names and all(_is_own_entry(name) for name in names):
            cfg.data_dir.chmod(0o700)
    except OSError:
        pass


def _include_routers(app: FastAPI) -> None:
    """Mount every listed router module. Only a module file that does not exist yet is skipped."""
    for name in ROUTER_MODULES:
        module_name = f"{__package__}.routers.{name}"
        if importlib.util.find_spec(module_name) is None:
            continue
        module = importlib.import_module(module_name)
        app.include_router(module.router)


def _not_found() -> AppError:
    return AppError(
        "not_found", "找不到请求的资源。", "请检查地址是否正确；接口列表见 /api/docs。", status=404
    )


def _register_spa(app: FastAPI, cfg: Config) -> None:
    """Serve the built frontend from cfg.static_dir with history-API fallback. Never leaves static_dir."""

    async def spa(request: Request) -> Response:
        rel = request.path_params.get("full_path", "").lstrip("/")
        if rel == "api" or rel.startswith("api/"):
            raise _not_found()
        root = cfg.static_dir
        index = root / "index.html"
        if not index.is_file():
            raise AppError(
                "frontend_not_built",
                "前端页面尚未构建。",
                "请先运行 scripts/setup.sh 构建前端；开发时请使用 scripts/dev.sh 并访问 http://localhost:5173。",
                status=404,
            )
        if rel:
            parts = PurePosixPath(rel).parts
            if any(part.startswith(".") for part in parts):
                raise _not_found()
            try:
                candidate = (root / rel).resolve()
                inside = candidate.is_relative_to(root)
            except (ValueError, OSError):
                raise _not_found() from None
            if not inside:
                raise _not_found()
            if candidate.is_file() and candidate != index.resolve():
                return FileResponse(candidate, headers={"Cache-Control": "no-cache"})
            if candidate != index.resolve() and PurePosixPath(rel).suffix:
                raise _not_found()
        response = FileResponse(index, headers={"Cache-Control": "no-store"})
        if security.has_session(request):
            security.issue_csrf(
                request, response
            )  # never hand a CSRF cookie to a visitor who is not logged in
        return response

    app.router.add_route("/{full_path:path}", spa, methods=["GET", "HEAD"], include_in_schema=False)


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config.from_env()
    _prepare_data_dir(cfg)
    conn = db.connect(cfg.db_path)
    try:
        db.migrate(conn)
    finally:
        conn.close()
    try:
        cfg.db_path.chmod(0o600)
    except OSError:
        pass
    security.ensure_token(cfg)
    security.ensure_login_key(cfg)
    secret = security.ensure_server_secret(cfg)
    security.ensure_session_epoch(cfg)

    app = FastAPI(
        title=f"{APP_NAME} API",
        version=APP_VERSION,
        description=(
            "本机单用户学习与求职计划应用的接口。只监听 127.0.0.1；"
            "读取与提交提案可使用 API token，应用提案等写操作只能由已用本地登录密钥或一次性登录链接登录的浏览器界面确认。"
            "注意：本页（/api/docs）的 Swagger UI 需要联网从 CDN（cdn.jsdelivr.net）加载，离线时是空白页；"
            "离线请直接使用机器可读的 /api/openapi.json 或 docs/AGENT_API.md，日常使用不依赖本页。"
        ),
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
    )
    app.state.cfg = cfg
    app.state.server_secret = secret
    app.state.login_throttle = security.LoginThrottle()
    app.state.login_tickets = security.TicketLedger()

    install_error_handlers(app)
    app.add_middleware(security.BodyLimitMiddleware)
    app.add_middleware(security.HostGuard, allowed_hosts=cfg.allowed_hosts)
    app.add_middleware(security.SecurityHeadersMiddleware)

    _include_routers(app)
    _register_spa(app, cfg)
    return app


def run() -> None:
    import uvicorn

    cfg = Config.from_env()
    uvicorn.run(
        create_app(cfg), host=cfg.host, port=cfg.port, log_level="info", log_config=_uvicorn_log_config()
    )


def _uvicorn_log_config() -> dict:
    """uvicorn's default logging, with query strings stripped from access-log lines (a token or secret pasted into
    a URL by mistake must not end up in a terminal or log file)."""
    import copy

    from uvicorn.config import LOGGING_CONFIG

    config = copy.deepcopy(LOGGING_CONFIG)
    config.setdefault("filters", {})["redact_query"] = {"()": "app.security.RedactQueryFilter"}
    config["handlers"]["access"].setdefault("filters", []).append("redact_query")
    return config


if __name__ == "__main__":
    run()
