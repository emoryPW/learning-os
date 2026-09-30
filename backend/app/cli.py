"""Command line entry: `python -m app.cli <command>` (run from the backend/ directory, venv active).

Works directly on the local database through the same services as the HTTP API (no HTTP, no token needed), so it
also works while the server is stopped. It can export context and SUBMIT proposals; it can never apply one:
applying stays a browser-only, explicitly confirmed action. It can also mint a login link (login-url) and show the
local login key (login-key): being able to read the data directory is exactly the trust the login key stands for.
Secrets are only ever printed to stdout, never logged.

login-url prints a link with a single-use ticket (valid 90 seconds) so nothing reusable lands in the browser
history; --permanent prints the long-lived key instead (discouraged: it stays in the history). --verify first asks
the server on that port to prove, with an HMAC over a fresh challenge, that it holds this data directory's secret,
and prints nothing when it cannot. The probe is a plain GET without any credential.

Exit codes
  0  success (submit-proposal: stored and valid; or an identical proposal that is already applied)
  1  unexpected error
  2  usage or environment problem (bad arguments, missing file, no database yet)
  3  refused: malformed or oversized proposal, proposal_id conflict, plan not initialised, other rules
  4  submit-proposal: stored, but it cannot be applied as it is (validity invalid or stale) or it was rejected
  5  login-url --verify: the server on the port could not be verified as this data directory's Learning OS
     (nothing listens, it does not answer like Learning OS, it sends no proof, or the proof does not match); no
     link was printed
"""

from __future__ import annotations

import argparse
import hmac
import http.client
import json
import os
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from . import db, security
from .config import HOST, Config
from .constants import MAX_PROPOSAL_BYTES
from .errors import AppError
from .schemas.proposal import context_json_schema, proposal_json_schema
from .security import Principal
from .services import audit, context_export, proposals

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_REFUSED, EXIT_NOT_APPLICABLE, EXIT_UNVERIFIED = 0, 1, 2, 3, 4, 5

# The identity probe: one short GET to 127.0.0.1, no proxy, no redirect, nothing sent but a random challenge.
PROBE_TIMEOUT_SECONDS = 2.0
MAX_PROBE_BYTES = 4096

# The CLI runs as the local OS user with direct file access to the database, so exporting private text (when the
# flags are given) is the same trust level as the browser. Submitting is recorded with the least privilege
# needed (propose only).
EXPORT_PRINCIPAL = "browser"
SUBMIT_PRINCIPAL = Principal("token")

VALIDITY_TEXT = {
    "valid": "有效，可以在浏览器里确认",
    "invalid": "无效（有阻断错误，不能应用）",
    "stale": "基于旧的计划版本（需要重新预览）",
}
STATUS_TEXT = {"pending": "待确认", "applied": "已应用", "rejected": "已拒绝"}


class CliError(Exception):
    def __init__(self, message: str, hint: str | None = None, code: int = EXIT_USAGE) -> None:
        super().__init__(message)
        self.message, self.hint, self.code = message, hint, code


# =========================================================================== plumbing


def _config(args: argparse.Namespace) -> Config:
    env = dict(os.environ)
    data_dir = getattr(args, "data_dir", None)
    if data_dir:
        env["LEARNING_OS_DATA_DIR"] = str(data_dir)
    try:
        return Config.from_env(env)
    except ValueError as exc:
        raise CliError(str(exc)) from None


def _open_db(cfg: Config) -> sqlite3.Connection:
    if not cfg.db_path.is_file():
        raise CliError(
            f"数据库不存在：{cfg.db_path}",
            "请先启动一次应用（scripts/start.sh）创建数据，或用 --data-dir / LEARNING_OS_DATA_DIR 指定数据目录。",
        )
    conn = db.connect(cfg.db_path)
    db.migrate(conn)
    return conn


def _effective_port(cfg: Config, port: int | None) -> int:
    """--port when given, otherwise the configured port (LEARNING_OS_PORT, default 8765)."""
    if port is None:
        return cfg.port
    if not 1 <= port <= 65535:
        raise CliError(f"端口必须在 1 到 65535 之间，当前的 --port 是 {port}。", "例如 --port 8765。")
    return port


ProbeOutcome = Literal["verified", "wrong_proof", "no_proof", "no_answer", "refused"]


@dataclass(frozen=True)
class ProbeResult:
    outcome: ProbeOutcome


def probe_health(port: int, secret: bytes) -> ProbeResult:
    """Ask the server on 127.0.0.1:<port> to prove that it holds `secret` (GET /api/v1/health?challenge=...).

    Only a random challenge is sent: no credential, no cookie, no body, no proxy (http.client never uses one) and
    no redirect is followed. verified: the proof matches. wrong_proof: a proof of another secret (another data
    directory, or an impostor). no_proof: an HTTP answer that has no proof (an older Learning OS, or another
    program). no_answer: connected, but nothing usable came back in time. refused: nothing listens. Never raises."""
    challenge = security.new_health_challenge()
    expected = security.health_proof(secret, challenge)
    conn = http.client.HTTPConnection(HOST, port, timeout=PROBE_TIMEOUT_SECONDS)
    try:
        conn.request("GET", f"/api/v1/health?challenge={challenge}", headers={"Accept": "application/json"})
        response = conn.getresponse()
        status, raw = response.status, response.read(MAX_PROBE_BYTES + 1)
    except ConnectionRefusedError:
        return ProbeResult("refused")
    except (OSError, http.client.HTTPException):
        return ProbeResult("no_answer")
    finally:
        conn.close()
    try:
        body = json.loads(raw) if status == 200 and len(raw) <= MAX_PROBE_BYTES else None
    except ValueError:
        body = None
    proof = body.get("proof") if isinstance(body, dict) else None
    if not isinstance(proof, str):
        return ProbeResult("no_proof")
    matches = hmac.compare_digest(proof.encode("utf-8"), expected.encode("ascii"))
    return ProbeResult("verified" if matches else "wrong_proof")


def _make_dirs(path: Path, *, private: bool) -> None:
    """mkdir -p. With private=True every directory THIS call creates is 0700; one that already exists is never
    touched (never chmod a directory the user made)."""
    missing = [p for p in (path, *path.parents) if not p.exists()]
    for directory in reversed(missing):
        if private:
            directory.mkdir(mode=0o700, exist_ok=True)
            directory.chmod(0o700)  # mkdir's mode is masked by the umask; the intent is exactly 0700
        else:
            directory.mkdir(exist_ok=True)


def _write_text(path: Path, text: str, *, private: bool = False) -> None:
    """Atomic write. private=True: the file is created 0600 (never briefly world-readable) and its missing
    parent directories 0700."""
    _make_dirs(path.parent, private=private)
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o666)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if private:
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _out_dir(raw: str) -> Path:
    path = Path(raw).expanduser()
    if path.exists() and not path.is_dir():
        raise CliError(f"--out 必须是目录，但 {path} 是一个文件。", "请换一个目录名。")
    return path


# =========================================================================== commands


def cmd_export_context(args: argparse.Namespace) -> int:
    cfg = _config(args)
    out = _out_dir(args.out)
    conn = _open_db(cfg)
    try:
        options = {
            "days_back": args.days_back,
            "days_forward": args.days_forward,
            "include_notes": args.include_notes,
            "include_links": args.include_links,
            "include_reviews": args.include_reviews,
        }
        bundle = context_export.export_bundle(conn, options, EXPORT_PRINCIPAL)
    finally:
        conn.close()
    ctx = bundle["context"]
    json_path, md_path = out / "context.json", out / "context.md"
    # context.* may contain private notes, links and reviews (when opted in): 0600 files in a 0700 directory
    _write_text(json_path, _json_text(ctx), private=True)
    _write_text(
        md_path,
        bundle["markdown"] if bundle["markdown"].endswith("\n") else bundle["markdown"] + "\n",
        private=True,
    )
    opts = ctx["options"]
    allowed = ctx["allowed_range"]

    def flag(on: bool) -> str:
        return "已包含" if on else "未包含"

    print(f"已导出上下文（计划版本 {ctx['plan_version']}，今天 {ctx['today']}，时区 {ctx['timezone']}）：")
    print(f"  JSON      {json_path.resolve()}")
    print(f"  Markdown  {md_path.resolve()}")
    print(
        f"范围：最近 {opts['days_back']} 天执行摘要 + 未来 {opts['days_forward']} 天计划；"
        f"备注{flag(opts['include_notes'])}，链接{flag(opts['include_links'])}，复盘{flag(opts['include_reviews'])}。"
    )
    print(
        f"允许修改的日期范围：{allowed['start_date']} 至 {allowed['end_date']}"
        if allowed
        else "没有开放任何可修改的日期（days_forward=0）。"
    )
    print(
        "把 context.md（或 context.json）和提示词一起交给外部 AI（提示词见 GET /api/v1/ai/prompt 或 AI 协作页），"
    )
    print("再用 submit-proposal 提交它返回的 proposal JSON。")
    return EXIT_OK


def _signed(value: int) -> str:
    return f"{value:+d}"


def _warn_if_preview_port_is_foreign(cfg: Config, port: int) -> None:
    """The preview URL only helps when the server on that port is this data directory's. A listener that answers
    with a wrong or missing proof is not; nothing listening (server stopped) or no usable answer is not accused."""
    secret = security.read_server_secret(cfg)
    if secret is None:
        return
    outcome = probe_health(port, secret).outcome
    if outcome not in ("no_proof", "wrong_proof"):
        return
    why = (
        "它的身份证明与本数据目录不符"
        if outcome == "wrong_proof"
        else "它没有给出 Learning OS 的身份证明（可能是别的程序，或没有更新的旧实例）"
    )
    print(
        f"警告：端口 {port} 上运行的是另一个实例（{why}），上面的预览地址属于它，在那里看不到刚提交的提案。",
        file=sys.stderr,
    )
    print(
        "提示：用 --port 指定本数据目录的服务所用的端口；或先停止那个实例，再用 make start 启动本数据目录的服务。",
        file=sys.stderr,
    )


def cmd_submit_proposal(args: argparse.Namespace) -> int:
    cfg = _config(args)
    port = _effective_port(cfg, args.port)
    path = Path(args.file).expanduser()
    if not path.is_file():
        raise CliError(f"找不到提案文件：{path}", "请给出 proposal.json 的路径。")
    if path.stat().st_size > MAX_PROPOSAL_BYTES * 2:
        raise CliError(
            f"提案文件太大（{path.stat().st_size // 1024} KB，上限 {MAX_PROPOSAL_BYTES // 1024} KB）。",
            "请拆成几份较小的提案。",
            EXIT_REFUSED,
        )
    raw = path.read_bytes()
    conn = _open_db(cfg)
    try:
        result = proposals.create(conn, raw, "cli", SUBMIT_PRINCIPAL)
    finally:
        conn.close()
    preview = result["preview"]
    status, validity = result["status"], result["validity"]
    print(f"提案 {result['proposal_id']}")
    print(
        f"状态：{STATUS_TEXT[status]}（{status}）；有效性："
        + (VALIDITY_TEXT[validity] if validity else "不适用（已有结论）")
    )
    if result["idempotent"]:
        print("这是重复提交（相同的 proposal_id 和内容），没有新建任何内容。")
    totals = preview["totals"]
    print(
        f"基于计划版本 {preview['base_plan_version']}（当前 {preview['current_plan_version']}）；"
        f"操作 {totals['operations']} 项：新增 {totals['blocks_added']}、修改 {totals['blocks_updated']}、"
        f"取消 {totals['blocks_cancelled']}、模板 {totals['template_sets_created']}；"
        f"已安排工作时长净变化 {_signed(totals['net_work_minutes_delta'])} 分钟。"
    )
    loads = [d for d in preview["daily_load"] if d["delta_minutes"]]
    if loads:
        print(
            "每日工作负荷变化（分钟）："
            + "；".join(f"{d['date']} {_signed(d['delta_minutes'])}" for d in loads[:14])
            + ("；…" if len(loads) > 14 else "")
        )
    for warning in preview["warnings"]:
        print(f"提醒（应用时需要你确认）：{warning['message']}")
    for error in preview["errors"]:
        where = f"（操作 #{error['op_index']}）" if error.get("op_index") is not None else ""
        print(f"错误 [{error['code']}]{where}：{error['message']}")
    print(f"预览与确认地址：http://{cfg.host}:{port}{result['preview_url']}")
    _warn_if_preview_port_is_foreign(cfg, port)
    print("提案只是待确认，不会修改计划；请在浏览器里查看预览并确认。")
    if validity == "valid" or (validity is None and status == "applied"):
        return EXIT_OK
    return EXIT_NOT_APPLICABLE


def cmd_schemas(args: argparse.Namespace) -> int:
    out = _out_dir(args.out)
    for name, schema in (
        ("proposal.schema.json", proposal_json_schema()),
        ("context.schema.json", context_json_schema()),
    ):
        _write_text(out / name, _json_text(schema))
        print(f"已写入 {(out / name).resolve()}")
    return EXIT_OK


def cmd_token(args: argparse.Namespace) -> int:
    cfg = _config(args)
    if args.action == "show":
        token = security.read_token(cfg)
        if token is None:
            raise CliError(
                "还没有生成 API token。",
                "请先启动一次应用（scripts/start.sh）；token 会保存在数据目录的 api_token 文件里。",
            )
        print(token)
        print("（token 只应保存在你自己的机器上，不要提交到 git 或发给别人）", file=sys.stderr)
        return EXIT_OK
    if not cfg.data_dir.is_dir():
        raise CliError(f"数据目录不存在：{cfg.data_dir}", "请先启动一次应用创建数据目录。")
    token = security.rotate_token(cfg)
    if cfg.db_path.is_file():
        conn = db.connect(cfg.db_path)
        try:
            db.migrate(conn)
            with db.tx(conn):
                audit.log(
                    conn,
                    "token",
                    "api_token",
                    "rotate",
                    "user",
                    note="API token 已轮换（内容不记录，来自命令行）",
                )
        finally:
            conn.close()
    print(token)
    print("旧 token 已立即失效；请更新使用它的脚本或工具。", file=sys.stderr)
    return EXIT_OK


def _login_key(cfg: Config) -> str:
    key = security.read_login_key(cfg)
    if key is None:
        raise CliError(
            "还没有生成登录密钥。",
            "请先启动一次应用（scripts/start.sh）；登录密钥会保存在数据目录的 login_key 文件里。",
        )
    return key


def _server_secret(cfg: Config) -> bytes:
    secret = security.read_server_secret(cfg)
    if secret is None:
        raise CliError(
            "还没有生成服务器密钥（数据目录里的 server_secret）。",
            "请先启动一次应用（scripts/start.sh）；启动时会自动生成。",
        )
    return secret


_UNVERIFIED_ADVICE = "没有生成登录链接。用 lsof -nP -iTCP:{port} -sTCP:LISTEN 可以看到是谁占用了这个端口。"


def _unverified(cfg: Config, port: int, outcome: ProbeOutcome) -> CliError:
    """The exit-5 message for each way the server on the port failed to prove itself."""
    if outcome == "refused":
        return CliError(
            f"端口 {port} 上没有程序在监听：Learning OS 没有运行，没有生成登录链接。",
            "先运行 make start（演示实例用 make demo），再重新运行；端口不是默认的 8765 时加 --port。",
            EXIT_UNVERIFIED,
        )
    if outcome == "no_answer":
        return CliError(
            f"端口 {port} 上有程序在监听，但它没有按 Learning OS 的方式应答"
            f"（{PROBE_TIMEOUT_SECONDS:g} 秒内没有回应、连接被关闭，或不是 HTTP）。",
            _UNVERIFIED_ADVICE.format(port=port)
            + "如果是 Learning OS 卡住了，请 make stop 后重新 make start。",
            EXIT_UNVERIFIED,
        )
    if outcome == "no_proof":
        return CliError(
            f"端口 {port} 上的程序有回应，但没有提供身份证明：它可能是别的程序，或是没有更新的旧版 Learning OS。",
            _UNVERIFIED_ADVICE.format(port=port) + "旧版实例请 make stop 后重新 make start。",
            EXIT_UNVERIFIED,
        )
    return CliError(
        f"端口 {port} 上的服务器不属于当前数据目录（{cfg.data_dir}）：它的身份证明与本数据目录的 server_secret 不符。"
        "那是另一个数据目录的 Learning OS 实例，或是冒充的程序。",
        "先停止另一个实例（make stop），或用启动它时相同的 LEARNING_OS_DATA_DIR / LEARNING_OS_PORT 再运行；"
        "没有生成登录链接，也没有把任何凭据发给它。",
        EXIT_UNVERIFIED,
    )


def cmd_login_url(args: argparse.Namespace) -> int:
    cfg = _config(args)
    port = _effective_port(cfg, args.port)
    key = _login_key(cfg) if args.permanent else None
    secret = _server_secret(cfg) if args.verify or key is None else b""
    if args.verify:
        outcome = probe_health(port, secret).outcome
        if outcome != "verified":
            raise _unverified(cfg, port, outcome)
    # Minted only now, after any verification, and never sent anywhere. Exactly one line on stdout: the credential
    # sits in the URL fragment, which a browser never sends to any server.
    credential = key if key is not None else security.mint_login_ticket(secret, port)
    print(f"http://{cfg.host}:{port}/#login={credential}")
    return EXIT_OK


def cmd_login_key(args: argparse.Namespace) -> int:
    cfg = _config(args)
    if args.action == "show":
        print(_login_key(cfg))
        print("（登录密钥只应保存在你自己的机器上，不要提交到 git 或发给别人）", file=sys.stderr)
        return EXIT_OK
    if not cfg.data_dir.is_dir():
        raise CliError(f"数据目录不存在：{cfg.data_dir}", "请先启动一次应用创建数据目录。")
    key = security.rotate_login_key(cfg)
    if cfg.db_path.is_file():
        conn = db.connect(cfg.db_path)
        try:
            db.migrate(conn)
            with db.tx(conn):
                audit.log(
                    conn,
                    "login_key",
                    "login_key",
                    "rotate",
                    "user",
                    note="登录密钥已轮换（内容不记录，来自命令行），所有登录会话失效",
                )
        finally:
            conn.close()
    print(key)
    print("所有浏览器的登录会话已立即失效；请用 make open 或 login-url 重新登录。", file=sys.stderr)
    return EXIT_OK


def cmd_openapi(args: argparse.Namespace) -> int:
    from . import openapi_dump

    return openapi_dump.main(["--out", args.out])


def cmd_demo_seed(args: argparse.Namespace) -> int:
    from . import demo
    from .main import create_app

    cfg = _config(args)
    demo.ensure_demo_config(cfg)  # refuse before anything is created outside a demo data directory
    create_app(cfg)  # the server's own data-dir preparation: 0700 dir, migrated 0600 database, token, secret
    conn = _open_db(cfg)
    try:
        result = demo.seed(cfg, conn, weeks=args.weeks)
    finally:
        conn.close()
    if result["seeded"]:
        print(
            f"已生成演示数据（{cfg.data_dir}）：计划从 {result['start_date']} 开始，"
            f"{result['records']} 条实际投入（到 {result['through']} 为止），{result['day_logs']} 条每日复盘。"
        )
    elif result["reason"] == "already_seeded":
        print(f"演示数据已存在（{cfg.data_dir}），没有重复生成。")
    else:
        print(f"演示数据目录里已有计划或记录（{cfg.data_dir}），保持原样，没有写入演示数据。")
    print("这些都是演示数据，与真实数据库隔离；删除该目录即可重置演示。")
    return EXIT_OK


# =========================================================================== parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="Learning OS 命令行：导出给 AI 的上下文、提交计划调整提案、生成 JSON Schema、管理 API token 和登录密钥。",
        epilog=(
            "退出码：0 成功；1 意外错误；2 用法/环境问题；3 被拒绝；4 提案已存储但当前不能应用；"
            "5 login-url --verify 没能确认端口上的服务器身份。"
        ),
    )
    parser.add_argument(
        "--data-dir", default=None, help="数据目录（默认取 LEARNING_OS_DATA_DIR，否则 <项目>/data）"
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True, metavar="命令")

    export = sub.add_parser("export-context", parents=[common], help="导出 context.json 和 context.md")
    export.add_argument("--out", required=True, help="输出目录（不存在会创建）")
    export.add_argument("--days-back", type=int, default=14, help="最近执行摘要的天数，默认 14")
    export.add_argument("--days-forward", type=int, default=14, help="未来计划的天数，默认 14")
    export.add_argument("--include-notes", action="store_true", help="包含任务备注、投入备注（默认不包含）")
    export.add_argument("--include-links", action="store_true", help="包含产出链接（默认不包含）")
    export.add_argument("--include-reviews", action="store_true", help="包含每日复盘文字（默认不包含）")
    export.set_defaults(func=cmd_export_context)

    submit = sub.add_parser(
        "submit-proposal", parents=[common], help="提交 proposal.json，打印预览摘要和确认地址"
    )
    submit.add_argument("file", help="proposal.json 的路径")
    submit.add_argument(
        "--port", type=int, default=None, help="预览地址使用的端口（默认取 LEARNING_OS_PORT，否则 8765）"
    )
    submit.set_defaults(func=cmd_submit_proposal)

    schemas = sub.add_parser(
        "schemas", parents=[common], help="生成 proposal.schema.json 和 context.schema.json"
    )
    schemas.add_argument("--out", required=True, help="输出目录")
    schemas.set_defaults(func=cmd_schemas)

    token = sub.add_parser("token", parents=[common], help="查看或轮换 API token")
    token.add_argument("action", choices=("show", "rotate"))
    token.set_defaults(func=cmd_token)

    login_url = sub.add_parser(
        "login-url",
        parents=[common],
        help="打印一行登录链接：默认带 90 秒内有效的一次性登录票据（在 # 之后，不会发给任何服务器）",
    )
    login_url.add_argument(
        "--port", type=int, default=None, help="端口（默认取 LEARNING_OS_PORT，否则 8765）"
    )
    login_url.add_argument(
        "--verify",
        action="store_true",
        help="先让该端口上的服务器用 server_secret 证明身份，证明不了（没运行、没回应、无证明、证明不符）"
        "就不打印链接，退出码 5",
    )
    login_url.add_argument(
        "--permanent",
        action="store_true",
        help="改为打印带长期登录密钥的链接（不推荐：它会留在浏览器历史里，永不过期直到轮换密钥）",
    )
    login_url.set_defaults(func=cmd_login_url)

    login_key = sub.add_parser(
        "login-key", parents=[common], help="查看或轮换本地登录密钥（轮换会让所有登录失效）"
    )
    login_key.add_argument("action", choices=("show", "rotate"))
    login_key.set_defaults(func=cmd_login_key)

    openapi = sub.add_parser("openapi", parents=[common], help="导出 OpenAPI 文档")
    openapi.add_argument("--out", required=True, help="输出文件，或 - 表示标准输出")
    openapi.set_defaults(func=cmd_openapi)

    demo_seed = sub.add_parser(
        "demo-seed",
        parents=[common],
        help="仅演示模式（LEARNING_OS_DEMO=1）：向隔离的 demo 数据目录写入演示数据，已有数据时不做任何事",
    )
    demo_seed.add_argument("--weeks", type=int, default=10, help="生成过去多少周的演示记录，默认 10")
    demo_seed.set_defaults(func=cmd_demo_seed)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except CliError as exc:
        print(f"错误：{exc.message}", file=sys.stderr)
        if exc.hint:
            print(f"提示：{exc.hint}", file=sys.stderr)
        return exc.code
    except AppError as exc:
        print(f"被拒绝 [{exc.code}]：{exc.message}", file=sys.stderr)
        if exc.hint:
            print(f"提示：{exc.hint}", file=sys.stderr)
        for item in exc.details.get("errors", [])[:10] if isinstance(exc.details.get("errors"), list) else []:
            if isinstance(item, dict) and "path" in item:
                print(f"  - {item['path']}：{item['message']}", file=sys.stderr)
        return EXIT_REFUSED
    except (sqlite3.Error, RuntimeError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
