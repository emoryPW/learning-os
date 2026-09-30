"""Local-only authorization (ARCHITECTURE.md section 3.5).

Principals
  token    valid `Authorization: Bearer <api token>`; never ambient, so no CSRF is needed.
  browser  no bearer header; must be logged in (HttpOnly session cookie obtained with the local login key from
           <data>/login_key, or with a single-use login ticket minted from the server secret) AND prove it is
           the app's own page (same-origin, CSRF double-submit on writes).

Scopes (FastAPI dependencies)
  require_read     R  browser (logged in) or token
  require_browser  B  browser (logged in) only; a token gets 403 token_scope
  require_propose  P  browser (logged in) or token
  require_open     B  browser origin checks only, no login: GET /session and POST /session/login
  require_public   R  like require_read but no login and no session; used only by the health probe

An Authorization header that is present but not a valid token is always 401 invalid_token, on every scope.
A browser without a valid session cookie is 401 login_required on every scope except require_open/require_public.

Honest boundary: Origin, Sec-Fetch-Site and CSRF only tell a malicious web page from the app's own page; anyone can
forge them from a script. What authenticates the browser is the login key (or a ticket minted from the server
secret), which lives in the 0700 data directory. A process that can read that directory can read login_key,
server_secret, session_epoch and api_token (and the database) and is not defended against. A process that can only
reach the loopback port cannot do anything. Residual risks (other local listeners receive the session cookie, the
permanent key link in the history, ...) are listed in ARCHITECTURE.md section 3.5.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import math
import os
import re
import secrets
import stat
import threading
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import Request, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import timeutil
from .config import DEV_FRONTEND_PORT
from .constants import MAX_BACKUP_BYTES, MAX_JSON_BODY_BYTES
from .errors import AppError, error_response

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_COOKIE = "lo_csrf"
CSRF_HEADER = "X-CSRF-Token"
CSRF_MAX_AGE_SECONDS = 30 * 24 * 3600
TOKEN_FILENAME = "api_token"
LOGIN_KEY_FILENAME = "login_key"
SECRET_FILENAME = "server_secret"
SESSION_EPOCH_FILENAME = "session_epoch"
MAX_TOKEN_LENGTH = 256
MAX_LOGIN_KEY_LENGTH = MAX_TOKEN_LENGTH

SESSION_COOKIE_PREFIX = "lo_session_"
SESSION_VERSION = "v1"
SESSION_MAX_AGE_SECONDS = 30 * 24 * 3600
MAX_SESSION_VALUE_LENGTH = 256
LOGIN_FAILURE_LIMIT = 5
LOGIN_FAILURE_WINDOW_SECONDS = 60

TICKET_VERSION = "t1"
LOGIN_TICKET_LIFETIME_SECONDS = 90
HEALTH_CHALLENGE_PATTERN = r"[A-Za-z0-9_-]{16,64}"
_HEALTH_CHALLENGE = re.compile(HEALTH_CHALLENGE_PATTERN)

SPA_CSP = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)

ScopeName = Literal["R", "B", "P"]
GateMode = Literal["session", "open"]

# Only declares the bearer scheme in OpenAPI (Swagger's Authorize button); the real check reads the raw header.
_bearer_docs = HTTPBearer(
    auto_error=False, description="API token from <data>/api_token (read and propose scopes only)."
)


@dataclass(frozen=True)
class Principal:
    kind: Literal["token", "browser"]

    @property
    def actor(self) -> str:
        """Value for audit_log.actor / plan_versions.actor."""
        return "api" if self.kind == "token" else "user"

    @property
    def is_browser(self) -> bool:
        return self.kind == "browser"


# --------------------------------------------------------------------------- private files


def _data_dir(cfg_or_path: Any) -> Path:
    return Path(getattr(cfg_or_path, "data_dir", cfg_or_path))


def _write_private(path: Path, text: str) -> None:
    """Write a 0600 file atomically (temp file in the same directory + rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


# A secret file must hold exactly one value in its expected alphabet. Anything else (binary junk, a truncated or
# hand-edited file) reads as "no secret": requests fail closed with 401 and the next startup writes a fresh one.
_TOKEN_FORMAT = re.compile(rf"[A-Za-z0-9_-]{{20,{MAX_TOKEN_LENGTH}}}")
_SECRET_FORMAT = re.compile(r"[0-9a-f]{32,256}")
_MAX_SECRET_FILE_BYTES = 4096


def _read_secret_file(path: Path, fmt: re.Pattern[str]) -> str | None:
    try:
        with open(path, "rb") as fh:
            raw = fh.read(_MAX_SECRET_FILE_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError:
        return None  # unreadable (permissions, a directory in its place): treat as absent, never crash
    if len(raw) > _MAX_SECRET_FILE_BYTES:
        return None
    try:
        value = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    return value if fmt.fullmatch(value) else None


def _ensure_private_mode(path: Path) -> None:
    try:
        if stat.S_IMODE(path.stat().st_mode) != 0o600:
            os.chmod(path, 0o600)
    except FileNotFoundError:
        pass


def _ensure_secret_file(path: Path, make: Any, fmt: re.Pattern[str]) -> str:
    existing = _read_secret_file(path, fmt)
    if existing is not None:
        _ensure_private_mode(path)
        return existing
    if path.is_dir():
        raise RuntimeError(f"{path} 是一个目录，无法写入密钥文件；请移走它后重新启动。")
    value = make()
    _write_private(path, value)
    return value


class RedactQueryFilter(logging.Filter):
    """uvicorn.access formats (client, method, path_with_query, http_version, status); drop the query part."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) and "?" in args[2]:
            record.args = (*args[:2], args[2].split("?", 1)[0] + "?[redacted]", *args[3:])
        return True


# --------------------------------------------------------------------------- API token


def token_path(cfg_or_path: Any) -> Path:
    return _data_dir(cfg_or_path) / TOKEN_FILENAME


def ensure_token(cfg_or_path: Any) -> str:
    """Create the API token file (0600) on first start; otherwise keep it. Returns the current token."""
    return _ensure_secret_file(token_path(cfg_or_path), lambda: secrets.token_urlsafe(32), _TOKEN_FORMAT)


def read_token(cfg_or_path: Any) -> str | None:
    return _read_secret_file(token_path(cfg_or_path), _TOKEN_FORMAT)


def rotate_token(cfg_or_path: Any) -> str:
    """Replace the token atomically. The old one stops working immediately. Returns the new token."""
    token = secrets.token_urlsafe(32)
    _write_private(token_path(cfg_or_path), token)
    return token


def verify_token(cfg_or_path: Any, presented: str) -> bool:
    """Constant-time comparison against the token file (read each time so a CLI rotation takes effect at once)."""
    if not presented or len(presented) > MAX_TOKEN_LENGTH:
        return False
    stored = read_token(cfg_or_path)
    if stored is None:
        return False
    return hmac.compare_digest(presented.encode("utf-8"), stored.encode("utf-8"))


def _parse_bearer(header_value: str) -> str | None:
    scheme, _, credentials = header_value.strip().partition(" ")
    if scheme.lower() != "bearer":
        return None
    credentials = credentials.strip()
    return credentials or None


# --------------------------------------------------------------------------- local login key


def login_key_path(cfg_or_path: Any) -> Path:
    return _data_dir(cfg_or_path) / LOGIN_KEY_FILENAME


def ensure_login_key(cfg_or_path: Any) -> str:
    """Create the login key file (0600) on first start; otherwise keep it. Same alphabet as the API token, but a
    different secret: the key logs the browser in, the token only reads and proposes."""
    return _ensure_secret_file(login_key_path(cfg_or_path), lambda: secrets.token_urlsafe(32), _TOKEN_FORMAT)


def read_login_key(cfg_or_path: Any) -> str | None:
    return _read_secret_file(login_key_path(cfg_or_path), _TOKEN_FORMAT)


def rotate_login_key(cfg_or_path: Any) -> str:
    """Replace the key atomically. Every session cookie is bound to the key, so all of them stop working."""
    key = secrets.token_urlsafe(32)
    _write_private(login_key_path(cfg_or_path), key)
    return key


def verify_login_key(cfg_or_path: Any, presented: str) -> bool:
    """Constant-time comparison against the key file (read each time so a CLI rotation takes effect at once)."""
    if not presented or len(presented) > MAX_LOGIN_KEY_LENGTH:
        return False
    stored = read_login_key(cfg_or_path)
    if stored is None:
        return False
    return hmac.compare_digest(presented.encode("utf-8", "replace"), stored.encode("utf-8"))


class LoginThrottle:
    """In-memory (per process) brake on WRONG login credentials: LOGIN_FAILURE_LIMIT failures within the window,
    then every further wrong attempt is refused until the oldest failure ages out. It never sees a correct
    credential (the caller verifies first), so it cannot lock the owner out; a success resets it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._failures: deque[float] = deque()

    def register_failure(self) -> int | None:
        """One atomic step for a wrong credential. Returns None when the failure was counted (the caller answers
        401), or the whole seconds to wait when the limit is already reached (429; refused attempts are not
        counted, so the lock does not slide forward)."""
        now = timeutil.utcnow().timestamp()
        with self._lock:
            while self._failures and now - self._failures[0] >= LOGIN_FAILURE_WINDOW_SECONDS:
                self._failures.popleft()
            if len(self._failures) >= LOGIN_FAILURE_LIMIT:
                wait = math.ceil(self._failures[0] + LOGIN_FAILURE_WINDOW_SECONDS - now)
                return max(
                    1, min(wait, LOGIN_FAILURE_WINDOW_SECONDS)
                )  # a clock stepped back never locks longer
            self._failures.append(now)
            return None

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()


# --------------------------------------------------------------------------- MACs

# Every MAC in the application is HMAC-SHA256 under the server secret over `domain + body`, made by _mac() and by
# nothing else. Each purpose owns a domain prefix and no prefix is a prefix of another, so a MAC made for one
# purpose (for instance the public health proof, whose input the caller chooses) is never a valid MAC of another.

_CSRF_DOMAIN = b"lo_csrf:"
_KEY_FINGERPRINT_DOMAIN = b"lo_login_key:"
_SESSION_DOMAIN = f"lo_session:{SESSION_VERSION}:".encode()
_TICKET_DOMAIN = b"lo_ticket:v1:"
_HEALTH_DOMAIN = b"lo_health:v1:"
MAC_DOMAINS = (_CSRF_DOMAIN, _KEY_FINGERPRINT_DOMAIN, _SESSION_DOMAIN, _TICKET_DOMAIN, _HEALTH_DOMAIN)


def _mac(secret: bytes, domain: bytes, body: str) -> bytes:
    if domain not in MAC_DOMAINS:
        raise ValueError("unknown MAC domain")
    return hmac.new(secret, domain + body.encode("utf-8"), hashlib.sha256).digest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def read_server_secret(cfg_or_path: Any) -> bytes | None:
    """The secret without creating it (the CLI must not invent a secret the server has never seen)."""
    value = _read_secret_file(_data_dir(cfg_or_path) / SECRET_FILENAME, _SECRET_FORMAT)
    return value.encode("utf-8") if value is not None else None


# --------------------------------------------------------------------------- server identity (health proof)


def health_proof(secret: bytes, challenge: str) -> str:
    """base64url(HMAC-SHA256(secret, b"lo_health:v1:" + challenge)) without padding. Only a process that holds the
    secret can make it, and nothing usable can be derived from it (see the domain note above)."""
    if not _HEALTH_CHALLENGE.fullmatch(challenge):
        raise ValueError("challenge must be 16-64 characters of [A-Za-z0-9_-]")
    return _b64(_mac(secret, _HEALTH_DOMAIN, challenge))


def new_health_challenge() -> str:
    return secrets.token_urlsafe(24)


# --------------------------------------------------------------------------- server secret and CSRF


def ensure_server_secret(cfg_or_path: Any) -> bytes:
    path = _data_dir(cfg_or_path) / SECRET_FILENAME
    return _ensure_secret_file(path, lambda: secrets.token_hex(32), _SECRET_FORMAT).encode("utf-8")


def _sign(secret: bytes, nonce: str) -> str:
    return _b64(_mac(secret, _CSRF_DOMAIN, nonce))


def make_csrf_value(secret: bytes) -> str:
    nonce = secrets.token_urlsafe(16)
    return f"{nonce}.{_sign(secret, nonce)}"


def is_valid_csrf_value(secret: bytes, value: str | None) -> bool:
    if not value or len(value) > 128:
        return False
    nonce, dot, signature = value.partition(".")
    if not dot or not nonce or not signature or "." in signature:
        return False
    return hmac.compare_digest(signature.encode("utf-8"), _sign(secret, nonce).encode("utf-8"))


def _server_secret(request: Request) -> bytes:
    return request.app.state.server_secret


def issue_csrf(request: Request, response: Response) -> str:
    """Set the `lo_csrf` cookie (SameSite=Strict, readable by the SPA) and return its value.

    An already valid cookie is kept, so several tabs never invalidate each other's token.
    """
    secret = _server_secret(request)
    current = request.cookies.get(CSRF_COOKIE)
    value = current if is_valid_csrf_value(secret, current) else make_csrf_value(secret)
    response.set_cookie(
        CSRF_COOKIE,
        value,
        max_age=CSRF_MAX_AGE_SECONDS,
        path="/",
        samesite="strict",
        httponly=False,
        secure=False,
    )
    return value


# --------------------------------------------------------------------------- login session cookie

# lo_session_<port> = v1.<expires_unix>.<nonce>.<sig>. The signature (HMAC-SHA256, server secret) covers the
# version, the port, the expiry, the nonce, a fingerprint of the CURRENT login key and the CURRENT session epoch
# (<data>/session_epoch), so rotating the key or the secret, or logging out (which moves the epoch), invalidates every
# session at once, and a cookie minted for another port never verifies here. The port is in the cookie NAME because
# cookies are host-scoped, not port-scoped: the demo server must not log the real one out. Sessions are otherwise
# stateless: nothing per session is stored, the key file and the epoch file are re-read on every check.

_SESSION_FORMAT = re.compile(
    rf"{SESSION_VERSION}\.(?P<expires>[0-9]{{1,12}})\.(?P<nonce>[A-Za-z0-9_-]{{16,64}})\.(?P<sig>[A-Za-z0-9_-]{{20,64}})"
)
_EPOCH_FORMAT = re.compile(r"[0-9]{1,18}")
_epoch_lock = threading.Lock()


def session_cookie_name(cfg: Any) -> str:
    return f"{SESSION_COOKIE_PREFIX}{cfg.port}"


def session_epoch_path(cfg_or_path: Any) -> Path:
    return _data_dir(cfg_or_path) / SESSION_EPOCH_FILENAME


def ensure_session_epoch(cfg_or_path: Any) -> str:
    """Create the epoch file (0600) on first start; a missing or corrupt one is replaced by a fresh random value,
    which also ends every session issued under the lost one."""
    return _ensure_secret_file(
        session_epoch_path(cfg_or_path), lambda: str(1_000_000 + secrets.randbelow(2**48)), _EPOCH_FORMAT
    )


def read_session_epoch(cfg_or_path: Any) -> str | None:
    return _read_secret_file(session_epoch_path(cfg_or_path), _EPOCH_FORMAT)


def bump_session_epoch(cfg_or_path: Any) -> int:
    """Increment the epoch atomically (one lock for the read-modify-write, temp file + rename for the write) and
    return the new value. An unreadable file is replaced by a fresh random value: either way the old epoch is gone."""
    with _epoch_lock:
        current = read_session_epoch(cfg_or_path)
        new = int(current) + 1 if current is not None else 1_000_000 + secrets.randbelow(2**48)
        _write_private(session_epoch_path(cfg_or_path), str(new))
        return new


def _key_fingerprint(secret: bytes, login_key: str) -> str:
    return _mac(secret, _KEY_FINGERPRINT_DOMAIN, login_key).hex()


def _sign_session(secret: bytes, port: int, expires: int, nonce: str, fingerprint: str, epoch: str) -> str:
    return _b64(_mac(secret, _SESSION_DOMAIN, f"{port}:{expires}:{nonce}:{fingerprint}:{epoch}"))


def _session_material(cfg: Any) -> tuple[str, str] | None:
    """(login key, epoch) as they are on disk right now; None when either is missing or corrupt (fail closed)."""
    login_key = read_login_key(cfg)
    epoch = read_session_epoch(cfg)
    return (login_key, epoch) if login_key is not None and epoch is not None else None


def make_session_value(cfg: Any, secret: bytes, now: datetime | None = None) -> str | None:
    """A fresh session value bound to the current login key and epoch; None when either file is unusable."""
    material = _session_material(cfg)
    if material is None:
        return None
    login_key, epoch = material
    expires = int((now or timeutil.utcnow()).timestamp()) + SESSION_MAX_AGE_SECONDS
    nonce = secrets.token_urlsafe(16)
    signature = _sign_session(secret, cfg.port, expires, nonce, _key_fingerprint(secret, login_key), epoch)
    return f"{SESSION_VERSION}.{expires}.{nonce}.{signature}"


def is_valid_session_value(cfg: Any, secret: bytes, value: str | None, now: datetime | None = None) -> bool:
    """Constant-time signature check; junk of any kind is simply invalid (never an exception)."""
    if not value or len(value) > MAX_SESSION_VALUE_LENGTH:
        return False
    match = _SESSION_FORMAT.fullmatch(value)
    if match is None:
        return False
    if int(match["expires"]) <= int((now or timeutil.utcnow()).timestamp()):
        return False
    material = _session_material(cfg)
    if material is None:
        return False
    login_key, epoch = material
    expected = _sign_session(
        secret, cfg.port, int(match["expires"]), match["nonce"], _key_fingerprint(secret, login_key), epoch
    )
    return hmac.compare_digest(match["sig"].encode("ascii"), expected.encode("ascii"))


def has_session(request: Request) -> bool:
    cfg = request.app.state.cfg
    return is_valid_session_value(cfg, _server_secret(request), request.cookies.get(session_cookie_name(cfg)))


def _session_state_missing(cfg: Any) -> AppError:
    if read_login_key(cfg) is None:
        return AppError(
            "login_key_missing",
            "服务器的登录密钥文件不存在或已损坏，无法建立登录会话。",
            "请重启 Learning OS（启动时会重新生成 login_key），再用 make open 登录。",
            status=500,
        )
    return AppError(
        "session_epoch_missing",
        "服务器的会话代数文件（数据目录里的 session_epoch）不存在或已损坏，无法建立登录会话。",
        "请重启 Learning OS（启动时会重新生成 session_epoch），再用 make open 登录。",
        status=500,
    )


def issue_session(request: Request, response: Response) -> None:
    """Set the HttpOnly, SameSite=Strict session cookie. Only POST /session/login calls this, after the key check."""
    cfg = request.app.state.cfg
    value = make_session_value(cfg, _server_secret(request))
    if value is None:
        raise _session_state_missing(cfg)
    response.set_cookie(
        session_cookie_name(cfg),
        value,
        max_age=SESSION_MAX_AGE_SECONDS,
        path="/",
        samesite="strict",
        httponly=True,
        secure=False,
    )


def clear_session(request: Request, response: Response) -> None:
    """Sign out EVERY browser: move the session epoch (every cookie ever issued stops verifying, a copy made before
    now included), then expire this browser's two cookies (the flags must match the ones they were set with)."""
    cfg = request.app.state.cfg
    bump_session_epoch(cfg)
    response.delete_cookie(session_cookie_name(cfg), path="/", samesite="strict", httponly=True, secure=False)
    response.delete_cookie(CSRF_COOKIE, path="/", samesite="strict", httponly=False, secure=False)


# --------------------------------------------------------------------------- login tickets and POST /session/login

# t1.<expires_unix>.<nonce>.<sig>: what `python -m app.cli login-url` puts in the link (after `#login=`). The
# signature covers the port, the expiry and the nonce under the server secret, so the CLI (which reads the secret file)
# can mint one without talking to the server and the server can verify it without storing it. It is valid once: the
# server remembers the nonces it has accepted until they expire. A ticket that ends up in the browser history is
# therefore worthless after 90 seconds. Not covered by a restart: a server restarted inside those 90 seconds has
# forgotten which nonces it accepted.

_TICKET_FORMAT = re.compile(
    rf"{TICKET_VERSION}\.(?P<expires>[0-9]{{1,12}})\.(?P<nonce>[A-Za-z0-9_-]{{16,64}})\.(?P<sig>[A-Za-z0-9_-]{{20,64}})"
)
TicketCheck = Literal["valid", "invalid", "expired"]


def _ticket_signature(secret: bytes, port: int, expires: int, nonce: str) -> str:
    return _b64(_mac(secret, _TICKET_DOMAIN, f"{port}:{expires}:{nonce}"))


def mint_login_ticket(
    secret: bytes,
    port: int,
    *,
    now: datetime | None = None,
    lifetime_seconds: int = LOGIN_TICKET_LIFETIME_SECONDS,
) -> str:
    """A fresh login ticket for the server on `port`. The clock is the app clock (timeutil), so tests can freeze it."""
    expires = int((now or timeutil.utcnow()).timestamp()) + lifetime_seconds
    nonce = secrets.token_urlsafe(16)
    return f"{TICKET_VERSION}.{expires}.{nonce}.{_ticket_signature(secret, port, expires, nonce)}"


def ticket_ports(cfg: Any) -> tuple[int, ...]:
    """The ports a ticket may be signed for: this server's, plus the Vite dev port in dev mode (the browser opens the
    link on 5173 and Vite proxies to this server; `login-url --port 5173` signs for it). Same rule as Origin/Host."""
    return (cfg.port, DEV_FRONTEND_PORT) if getattr(cfg, "dev", False) else (cfg.port,)


def _parse_ticket(value: str) -> re.Match[str] | None:
    return _TICKET_FORMAT.fullmatch(value) if len(value) <= MAX_LOGIN_KEY_LENGTH else None


def check_login_ticket(secret: bytes, port: int, value: str, now: datetime | None = None) -> TicketCheck:
    """Signature first, expiry second, so that a forged ticket never learns whether it would have been expired.
    Does NOT consume the ticket (see TicketLedger)."""
    match = _parse_ticket(value)
    if match is None:
        return "invalid"
    expires = int(match["expires"])
    expected = _ticket_signature(secret, port, expires, match["nonce"])
    if not hmac.compare_digest(match["sig"].encode("ascii"), expected.encode("ascii")):
        return "invalid"
    return "expired" if expires <= int((now or timeutil.utcnow()).timestamp()) else "valid"


def check_login_ticket_for(
    secret: bytes, ports: Sequence[int], value: str, now: datetime | None = None
) -> TicketCheck:
    """check_login_ticket against several acceptable ports: valid or expired if the signature is right for any."""
    verdicts = {check_login_ticket(secret, port, value, now) for port in ports}
    return "valid" if "valid" in verdicts else "expired" if "expired" in verdicts else "invalid"


class TicketLedger:
    """The nonces of the tickets this process has accepted, until they expire (an expired ticket is refused on its
    own, so forgetting it is safe). Thread-safe; the only way a ticket is consumed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._used: dict[str, int] = {}

    def __len__(self) -> int:
        with self._lock:
            return len(self._used)

    def redeem(
        self, secret: bytes, ports: Sequence[int], value: str, now: datetime | None = None
    ) -> Literal["ok", "invalid", "expired", "used"]:
        """Verify (signature for any of `ports`, then expiry) AND consume in one step under the lock: of any number of
        parallel redemptions of one valid ticket exactly one gets "ok"."""
        moment = now or timeutil.utcnow()
        with self._lock:
            now_ts = int(moment.timestamp())
            for nonce in [n for n, expires in self._used.items() if expires <= now_ts]:
                del self._used[nonce]
            verdict = check_login_ticket_for(secret, ports, value, moment)
            if verdict != "valid":
                return verdict
            match = _parse_ticket(value)
            assert match is not None  # "valid" implies it parsed
            if match["nonce"] in self._used:
                return "used"
            self._used[match["nonce"]] = int(match["expires"])
            return "ok"


def _ticket_error(code: str, message: str) -> AppError:
    return AppError(
        code,
        message,
        "请在终端再运行一次 make open（或 python -m app.cli login-url）获得新的登录链接；"
        "也可以直接粘贴数据目录里 login_key 文件的内容登录。",
        status=401,
    )


def authenticate_login(request: Request, presented: str) -> None:
    """Check the credential of POST /session/login: the long-lived login key or a login ticket. Returns on
    success, raises AppError otherwise.

    The credential is verified FIRST, in constant time, and a correct key or ticket is never refused because of the
    throttle: five wrong requests a minute from any loopback client must not lock the owner out. Only WRONG
    credentials reach the throttle, and it counts them in one atomic step (no parallel burst gets more than the
    limit). A ticket with a valid signature that is expired or already used is not a guess, so it is not counted
    and is always answered with its own code. Nothing presented is ever echoed, logged or stored.
    """
    state = request.app.state
    cfg, secret = state.cfg, state.server_secret
    throttle: LoginThrottle = state.login_throttle

    if verify_login_key(cfg, presented):
        throttle.reset()
        return
    ports = ticket_ports(cfg)
    if check_login_ticket_for(secret, ports, presented) != "invalid" and _session_material(cfg) is None:
        raise _session_state_missing(cfg)  # decided before a ticket is used up
    verdict = state.login_tickets.redeem(secret, ports, presented)
    if verdict == "expired":
        raise _ticket_error("login_ticket_expired", "这个登录链接已过期（一次性链接只有 90 秒有效）。")
    if verdict == "used":
        raise _ticket_error("login_ticket_used", "这个登录链接已经用过了（一次性链接只能登录一次）。")
    if verdict == "ok":
        throttle.reset()
        return
    wait = throttle.register_failure()
    if wait is not None:
        raise AppError(
            "login_throttled",
            f"登录密钥或登录链接连续出错 {LOGIN_FAILURE_LIMIT} 次，暂时不再受理错误的尝试，请 {wait} 秒后再试。",
            "确认密钥后再试；正确的登录密钥或 make open 生成的新链接不受这个限制，随时可以登录。"
            "密钥在数据目录的 login_key 文件里。",
            status=429,
            details={"retry_after_seconds": wait},
            headers={"Retry-After": str(wait)},
        )
    raise AppError(
        "invalid_login_key",
        "登录密钥或登录链接不正确。",
        "运行 make open 会直接打开已登录的页面；也可以复制数据目录里 login_key 文件的全部内容粘贴到登录框（不含空格和换行）。",
        status=401,
    )


# --------------------------------------------------------------------------- request gate


def _origin_rejected(message: str, hint: str, details: dict[str, Any] | None = None) -> AppError:
    return AppError("origin_rejected", message, hint, status=403, details=details)


_PROGRAMMATIC_HINT = (
    "请在应用界面中操作；脚本或外部工具请使用 API token（请求头 Authorization: Bearer <token>）。"
)


def login_required() -> AppError:
    return AppError(
        "login_required",
        "需要先登录：请求没有有效的登录会话，或登录已过期、已在某处退出登录、已被登录密钥的轮换作废。",
        "请在浏览器打开 Learning OS 并输入登录密钥：运行 make open 会直接打开已登录的页面，"
        "也可以把数据目录里 login_key 文件的内容粘贴到登录框。脚本或外部工具请改用 API token（只能读取和提交提案）。",
        status=401,
    )


def _repeated(request: Request, name: str) -> bool:
    """True when a header that a security decision reads appears more than once (ambiguous: never guess)."""
    return len(request.headers.getlist(name)) > 1


def _check_origin(request: Request) -> None:
    """The browser-origin rules. They tell a malicious web page from the app's own page; they are not a login."""
    cfg = request.app.state.cfg
    origin = request.headers.get("origin")
    site = (request.headers.get("sec-fetch-site") or "").lower()

    if _repeated(request, "origin") or _repeated(request, "sec-fetch-site"):
        raise _origin_rejected(
            "请求带有重复的 Origin 或 Sec-Fetch-Site 头，无法确认来源，已被拒绝。",
            "浏览器不会发送重复的来源头；请从应用自己的页面操作，脚本请改用 API token。",
        )
    if site == "cross-site":
        raise _origin_rejected(
            "请求来自其他网站，已被拒绝。",
            "Learning OS 只接受来自应用自身页面的浏览器请求。",
            {"sec_fetch_site": site},
        )
    if origin is not None and origin not in cfg.allowed_origins:
        raise _origin_rejected(
            "请求的来源（Origin）不在允许范围内，已被拒绝。",
            f"请从应用自己的地址打开页面后再操作，例如 http://127.0.0.1:{cfg.port}。",
            {"origin": origin[:200]},
        )
    if request.method.upper() not in SAFE_METHODS and origin is None and site != "same-origin":
        raise _origin_rejected("写操作缺少 Origin 头，无法确认请求来自应用页面。", _PROGRAMMATIC_HINT)


def _check_csrf(request: Request) -> None:
    cookie = request.cookies.get(CSRF_COOKIE)
    header = request.headers.get(CSRF_HEADER.lower())
    if (
        _repeated(request, CSRF_HEADER.lower())
        or not cookie
        or not header
        or not hmac.compare_digest(cookie.encode("utf-8"), header.encode("utf-8"))
        or not is_valid_csrf_value(_server_secret(request), cookie)
    ):
        raise AppError(
            "csrf_failed",
            "缺少或无效的 CSRF 校验，写操作已被拒绝。",
            "请刷新页面后重试；脚本或外部工具请改用 API token。",
            status=403,
        )


def _browser_gate(request: Request, *, mode: GateMode) -> None:
    """Origin rules, then the login session, then CSRF on unsafe methods.

    The session is required on every protected route, reads included, and is checked BEFORE CSRF: whatever a client
    without a session forged (Origin, cookie, X-CSRF-Token), it gets 401 login_required and learns nothing about
    which CSRF values would be accepted. A logged-in browser with a missing or wrong CSRF pair gets 403 csrf_failed.
    """
    _check_origin(request)
    if mode == "open":
        return
    if not has_session(request):
        raise login_required()
    if request.method.upper() not in SAFE_METHODS:
        _check_csrf(request)


def _resolve(request: Request, scope: ScopeName, *, mode: GateMode = "session") -> Principal:
    auth = request.headers.get("authorization")
    if auth is not None:
        token = _parse_bearer(auth)
        if (
            _repeated(request, "authorization")
            or token is None
            or not verify_token(request.app.state.cfg, token)
        ):
            raise AppError(
                "invalid_token",
                "API token 无效，或已被轮换。",
                "请使用当前的 token（数据目录中的 api_token 文件，或在「AI 协作与设置」页轮换后获得的新 token），"
                "格式为 Authorization: Bearer <token>。",
                status=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        if scope == "B":
            raise AppError(
                "token_scope",
                "该操作只能由本人在应用界面中确认，API token 无权执行。",
                "API token 只能读取上下文和提交计划调整提案；请在浏览器中打开 Learning OS 完成确认。",
                status=403,
            )
        return Principal("token")
    _browser_gate(request, mode=mode)
    return Principal("browser")


def require_read(
    request: Request, _docs: HTTPAuthorizationCredentials | None = Security(_bearer_docs)
) -> Principal:
    return _resolve(request, "R")


def require_browser(request: Request) -> Principal:
    return _resolve(request, "B")


def require_propose(
    request: Request, _docs: HTTPAuthorizationCredentials | None = Security(_bearer_docs)
) -> Principal:
    return _resolve(request, "P")


def require_open(request: Request) -> Principal:
    """GET /session and POST /session/login: the calls that (re)establish a session need no session themselves."""
    return _resolve(request, "B", mode="open")


def require_public(
    request: Request, _docs: HTTPAuthorizationCredentials | None = Security(_bearer_docs)
) -> Principal:
    return _resolve(request, "R", mode="open")


# --------------------------------------------------------------------------- ASGI middleware


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", ()):
        if key == name:
            return value.decode("latin-1")
    return None


def _is_api_path(path: str) -> bool:
    return path == "/api" or path.startswith("/api/")


class HostGuard:
    """Reject any request whose Host is not the configured loopback name:port (blocks DNS rebinding)."""

    def __init__(self, app: ASGIApp, allowed_hosts: frozenset[str] | set[str]) -> None:
        self.app = app
        self.allowed = frozenset(h.lower() for h in allowed_hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        hosts = [v for k, v in scope.get("headers", ()) if k == b"host"]
        # exactly one Host header: with several, different components could pick different ones
        host = hosts[0].decode("latin-1").strip().lower() if len(hosts) == 1 else ""
        if host in self.allowed:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        response = error_response(
            400,
            "bad_host",
            "请求的 Host 不是本机地址，已被拒绝。",
            "请通过 http://127.0.0.1:<端口> 或 http://localhost:<端口> 访问 Learning OS。",
        )
        await response(scope, receive, send)


class SecurityHeadersMiddleware:
    """nosniff everywhere; no-store on the API; a restrictive CSP for the SPA (not for the Swagger page)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        api = _is_api_path(scope.get("path", ""))

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                if api:
                    headers.setdefault("Cache-Control", "no-store")
                else:
                    headers.setdefault("Content-Security-Policy", SPA_CSP)
            await send(message)

        await self.app(scope, receive, send_with_headers)


class BodyLimitMiddleware:
    """413 for oversized request bodies; the application never sees a body that crossed the limit.

    A body is buffered (at most limit + one message) BEFORE the application is called, then replayed. Answering 413
    after the fact is not enough: a chunked upload whose first chunk is a complete JSON document would already have
    been executed and committed. The limits are 512 KB and 5 MB, so buffering is cheap.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    @staticmethod
    def _limit_for(path: str) -> int:
        return MAX_BACKUP_BYTES if path.startswith("/api/v1/backup") else MAX_JSON_BODY_BYTES

    @staticmethod
    def _too_large(limit: int) -> Any:
        return error_response(
            413,
            "payload_too_large",
            f"请求内容超过上限 {limit // 1024} KB。",
            "请缩小内容后重试；备份恢复的上限为 5 MB，其余请求为 512 KB。",
            {"limit_bytes": limit},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"].upper() in SAFE_METHODS:
            await self.app(scope, receive, send)
            return
        limit = self._limit_for(scope.get("path", ""))
        declared = _header(scope, b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await self._too_large(limit)(scope, receive, send)
            return

        buffered: list[Message] = []
        received = 0
        while True:
            message = await receive()
            buffered.append(message)
            if message["type"] != "http.request":
                break  # http.disconnect: the client is gone; replay it so the app sees an incomplete body
            received += len(message.get("body", b""))
            if received > limit:
                await self._too_large(limit)(scope, receive, send)
                return
            if not message.get("more_body", False):
                break

        async def replay() -> Message:
            if buffered:
                return buffered.pop(0)
            return await receive()  # after the body: only http.disconnect is left to say

        await self.app(scope, replay, send)
