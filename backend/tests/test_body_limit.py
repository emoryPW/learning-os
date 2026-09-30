"""BodyLimitMiddleware: the application must never execute a request whose body exceeds the limit (audit A2).

The bodies are driven through the real ASGI app as separate `http.request` messages, which is how a chunked upload
reaches the application behind uvicorn (TestClient always delivers a body as a single message). Every oversized
body starts with a COMPLETE, valid JSON document followed by whitespace padding: that is the shape that used to be
executed and committed while the client was told 413.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import APIRouter, Depends

from app import security
from app.constants import MAX_BACKUP_BYTES, MAX_JSON_BODY_BYTES
from app.security import Principal

API = "/api/v1"


@pytest.fixture
def probe_calls(app, mount_router) -> list[int]:
    """Real routes behind the real gate that record every time the application actually executes them."""
    calls: list[int] = []
    router = APIRouter()

    @router.post(f"{API}/_body_probe")
    def probe(payload: dict, _: Principal = Depends(security.require_propose)):
        calls.append(len(payload))
        return {"keys": len(payload)}

    @router.post(f"{API}/backup/_body_probe")
    def backup_probe(payload: dict, _: Principal = Depends(security.require_browser)):
        calls.append(len(payload))
        return {"keys": len(payload)}

    mount_router(app, router)
    return calls


def _forward_headers(client) -> dict[str, str]:
    """Host plus whatever proofs the client carries (Authorization, Origin, CSRF header, cookies)."""
    headers = {"host": client.base_url.netloc.decode(), "content-type": "application/json"}
    for name in ("authorization", "origin", "x-csrf-token"):
        if name in client.headers:
            headers[name] = client.headers[name]
    cookies = [f"{k}={v}" for k, v in client.cookies.items()]
    if cookies:
        headers["cookie"] = "; ".join(cookies)
    return headers


def post_messages(app, client, path: str, messages: list[dict], extra: dict[str, str] | None = None):
    """Deliver `messages` (ASGI receive events) to a POST of `path`; returns (status, parsed json body)."""
    headers = {**_forward_headers(client), **(extra or {})}
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8765),
    }
    queue = list(messages)
    sent: list[dict] = []

    async def receive():
        return queue.pop(0) if queue else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], json.loads(body or b"null")


def chunked(body: bytes, size: int) -> list[dict]:
    pieces = [body[i : i + size] for i in range(0, len(body), size)] or [b""]
    return [
        {"type": "http.request", "body": piece, "more_body": index < len(pieces) - 1}
        for index, piece in enumerate(pieces)
    ]


def json_then_padding(total: int, doc: bytes = b'{"k":1}') -> bytes:
    return doc + b" " * (total - len(doc))


def test_chunked_valid_record_plus_oversize_padding_creates_nothing(app, client, freeze):
    """The audit's reproduction: valid JSON in the first chunk, 600 KB of spaces after it."""
    freeze("2026-09-29T20:00:00Z")
    record = json.dumps(
        {
            "date": "2026-09-28",
            "start_time": "15:00",
            "end_time": "15:20",
            "level": "low",
            "category": "review",
            "note": "CHUNKED_PARTIAL",
        }
    ).encode()
    messages = [
        {"type": "http.request", "body": record, "more_body": True},
        {"type": "http.request", "body": b" " * 614_400, "more_body": False},
    ]
    status, body = post_messages(app, client, f"{API}/records", messages, {"transfer-encoding": "chunked"})
    assert status == 413 and body["error"]["code"] == "payload_too_large"
    listed = client.get(f"{API}/records", params={"start": "2026-09-28", "end": "2026-09-28"}).json()
    assert listed["items"] == []


def test_oversize_chunked_body_never_reaches_the_handler(app, token_client, probe_calls):
    body = json_then_padding(MAX_JSON_BODY_BYTES + 5000)
    status, out = post_messages(
        app, token_client, f"{API}/_body_probe", chunked(body, 8192), {"transfer-encoding": "chunked"}
    )
    assert status == 413 and out["error"]["details"]["limit_bytes"] == MAX_JSON_BODY_BYTES
    assert probe_calls == []


def test_a_lying_small_content_length_does_not_help_an_oversize_body(app, token_client, probe_calls):
    body = json_then_padding(MAX_JSON_BODY_BYTES + 1)
    status, out = post_messages(
        app, token_client, f"{API}/_body_probe", chunked(body, 4096), {"content-length": "20"}
    )
    assert status == 413 and out["error"]["code"] == "payload_too_large"
    assert probe_calls == []


def test_declared_oversize_content_length_is_refused_without_reading_the_body(app, token_client, probe_calls):
    status, out = post_messages(
        app,
        token_client,
        f"{API}/_body_probe",
        chunked(b'{"k":1}', 4096),
        {"content-length": str(MAX_JSON_BODY_BYTES + 1)},
    )
    assert status == 413 and out["error"]["code"] == "payload_too_large"
    assert probe_calls == []


def test_a_body_of_exactly_the_limit_is_replayed_to_the_application_intact(app, token_client, probe_calls):
    body = json_then_padding(MAX_JSON_BODY_BYTES)
    assert len(body) == MAX_JSON_BODY_BYTES
    status, out = post_messages(app, token_client, f"{API}/_body_probe", chunked(body, 30_000))
    assert status == 200 and out == {"keys": 1}
    assert probe_calls == [1]


def test_one_byte_over_the_limit_is_refused_without_running_the_handler(app, token_client, probe_calls):
    body = json_then_padding(MAX_JSON_BODY_BYTES + 1)
    status, _ = post_messages(app, token_client, f"{API}/_body_probe", chunked(body, 1000))
    assert status == 413
    assert probe_calls == []


def test_backup_paths_use_the_five_megabyte_limit_for_chunked_bodies_too(app, client, probe_calls):
    inside = json_then_padding(MAX_BACKUP_BYTES)
    status, out = post_messages(app, client, f"{API}/backup/_body_probe", chunked(inside, 65_536))
    assert status == 200 and out == {"keys": 1}
    over = json_then_padding(MAX_BACKUP_BYTES + 1)
    status, out = post_messages(app, client, f"{API}/backup/_body_probe", chunked(over, 65_536))
    assert status == 413 and out["error"]["details"]["limit_bytes"] == MAX_BACKUP_BYTES
    assert probe_calls == [1]


def test_a_client_that_disconnects_mid_body_never_runs_the_handler(app, token_client, probe_calls):
    """Only a prefix arrives, then http.disconnect: a truncated body must not be treated as complete."""
    messages = [
        {"type": "http.request", "body": b'{"k":1}', "more_body": True},
        {"type": "http.disconnect"},
    ]
    post_messages(app, token_client, f"{API}/_body_probe", messages, {"transfer-encoding": "chunked"})
    assert probe_calls == []


def test_an_empty_body_and_safe_methods_pass_straight_through(app, token_client, probe_calls):
    status, out = post_messages(app, token_client, f"{API}/_body_probe", [{"type": "http.request"}])
    assert status == 422 and out["error"]["code"] == "validation_error"
    assert probe_calls == []
    assert token_client.get(f"{API}/plan/status").status_code == 200
