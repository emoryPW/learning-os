"""Server identity challenge (LO-RT-2): GET /api/v1/health?challenge=<nonce> answers with an HMAC proof that only a
process holding <data>/server_secret can produce. The endpoint stays public and data-free."""

from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
import re

import pytest

from app import security
from app.constants import APP_VERSION

API = "/api/v1"
CHALLENGE = "abcdefghijklmnop0123456789_-ABCD"


def code(response) -> str | None:
    try:
        return response.json()["error"]["code"]
    except Exception:
        return None


def independent_proof(secret: bytes, challenge: str) -> str:
    """The documented formula, written out again here: base64url(HMAC-SHA256(secret, b"lo_health:v1:" + c))."""
    digest = hmac.new(secret, b"lo_health:v1:" + challenge.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


# --------------------------------------------------------------------------- the endpoint


def test_health_without_a_challenge_has_a_null_proof_and_nothing_else(anon_client):
    r = anon_client.get(f"{API}/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": APP_VERSION, "proof": None}
    assert "set-cookie" not in r.headers


def test_health_with_a_challenge_returns_the_documented_proof(app, cfg, anon_client):
    r = anon_client.get(f"{API}/health", params={"challenge": CHALLENGE})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"status", "version", "proof"} and body["status"] == "ok"
    secret = cfg.secret_path.read_text().strip().encode()
    assert body["proof"] == independent_proof(secret, CHALLENGE) == security.health_proof(secret, CHALLENGE)
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", body["proof"])  # 32 bytes, base64url, no padding
    assert "set-cookie" not in r.headers
    # deterministic per challenge, different per challenge
    again = anon_client.get(f"{API}/health", params={"challenge": CHALLENGE}).json()["proof"]
    other = anon_client.get(f"{API}/health", params={"challenge": CHALLENGE[::-1]}).json()["proof"]
    assert again == body["proof"] and other != body["proof"]


def test_the_proof_needs_the_secret_of_this_data_directory(tmp_path, anon_client, cfg):
    from app.config import Config
    from app.main import create_app

    other = create_app(Config(data_dir=tmp_path / "other", port=8765, static_dir=tmp_path / "x"))
    a = anon_client.get(f"{API}/health", params={"challenge": CHALLENGE}).json()["proof"]
    assert other.state.server_secret != cfg.secret_path.read_text().strip().encode()
    assert security.health_proof(other.state.server_secret, CHALLENGE) != a


@pytest.mark.parametrize("length", [16, 24, 64])
def test_challenge_lengths_within_the_limits_are_accepted(anon_client, length):
    assert anon_client.get(f"{API}/health", params={"challenge": "x" * length}).status_code == 200


@pytest.mark.parametrize(
    "bad",
    [
        "x" * 15,
        "x" * 65,
        "",
        "a" * 15 + "+",
        "a" * 16 + "=",
        "a" * 16 + ".",
        "a" * 16 + ":",
        "a" * 16 + " ",
        "a" * 16 + "é",
        "a" * 16 + "%0A",
        "a" * 16 + "\n",
        "../" + "a" * 16,
    ],
)
def test_a_malformed_challenge_is_a_validation_error_and_yields_no_proof(anon_client, bad):
    r = anon_client.get(f"{API}/health", params={"challenge": bad})
    assert r.status_code == 422 and code(r) == "validation_error"
    assert "proof" not in r.json()


def test_the_health_endpoint_is_still_public_data_free_and_bearer_checked(anon_client, forged_client):
    for c in (anon_client, forged_client):
        r = c.get(f"{API}/health", params={"challenge": CHALLENGE})
        assert r.status_code == 200 and set(r.json()) == {"status", "version", "proof"}
    r = anon_client.get(
        f"{API}/health", params={"challenge": CHALLENGE}, headers={"Authorization": "Bearer wrong"}
    )
    assert r.status_code == 401 and code(r) == "invalid_token" and "proof" not in r.text


def test_a_foreign_web_page_cannot_read_the_proof(anon_client):
    r = anon_client.get(
        f"{API}/health", params={"challenge": CHALLENGE}, headers={"Origin": "http://evil.example"}
    )
    assert r.status_code == 403 and code(r) == "origin_rejected" and "proof" not in r.text
    r = anon_client.get(
        f"{API}/health", params={"challenge": CHALLENGE}, headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert r.status_code == 403


def test_the_openapi_document_declares_the_challenge_and_the_proof(app):
    op = app.openapi()["paths"][f"{API}/health"]["get"]
    (param,) = [p for p in op["parameters"] if p["name"] == "challenge"]
    assert param["in"] == "query" and param["required"] is False
    assert param["schema"]["anyOf"][0]["minLength"] == 16 and param["schema"]["anyOf"][0]["maxLength"] == 64
    health = app.openapi()["components"]["schemas"]["HealthOut"]
    assert set(health["properties"]) == {"status", "version", "proof"}
    assert set(health["required"]) == {"status", "version", "proof"}


# --------------------------------------------------------------------------- domain separation


def test_a_health_proof_cannot_be_replayed_as_any_other_mac_in_the_code_base(app, cfg, anon_client, freeze):
    """The proof is a MAC of a chosen string under the server secret, so it must not double as a CSRF value, a
    session signature, a login-key fingerprint or a login ticket. Each is tried with the proof standing in for the
    signature, over challenges chosen to mimic the other MACs' inputs as closely as the alphabet allows."""
    freeze("2026-09-29T15:00:00Z")
    secret = app.state.server_secret
    now = 1_790_000_000
    nonce = "Q" * 22
    tries = [
        CHALLENGE,
        nonce,
        "lo_csrf" + "_" * 16,
        "lo_session_v1_" + "9" * 12,
        "lo_ticket_v1_8765_" + "1" * 12,
    ]
    for challenge in tries:
        proof = anon_client.get(f"{API}/health", params={"challenge": challenge}).json()["proof"]
        # CSRF: <nonce>.<sig> with nonce = the challenge
        assert not security.is_valid_csrf_value(secret, f"{challenge}.{proof}")
        # session cookie
        assert not security.is_valid_session_value(cfg, secret, f"v1.{now}.{challenge}.{proof}")
        # login ticket
        ticket = f"t1.{now}.{challenge}.{proof}"
        assert security.check_login_ticket(secret, cfg.port, ticket) == "invalid"
    # login key fingerprint and the session-cookie signature are keyed differently from the proof
    key = security.read_login_key(cfg)
    fingerprint = security._key_fingerprint(secret, key)
    assert fingerprint != security.health_proof(secret, CHALLENGE)


def test_every_mac_goes_through_one_helper_and_no_domain_is_a_prefix_of_another():
    """Static guard against a future MAC that would share a message space with the health proof."""
    source = inspect.getsource(security)
    assert source.count("hmac.new(") == 1  # _mac() is the only place a MAC is made
    domains = [d.decode() for d in security.MAC_DOMAINS]
    assert set(domains) == {"lo_csrf:", "lo_login_key:", "lo_session:v1:", "lo_ticket:v1:", "lo_health:v1:"}
    for a in domains:
        for b in domains:
            assert a == b or not a.startswith(b), (a, b)
    with pytest.raises(ValueError):
        security._mac(b"0" * 64, b"lo_anything:", "x")  # a MAC without a registered domain cannot be made


def test_the_health_challenge_alphabet_cannot_produce_the_separators_of_other_macs():
    """Session and ticket messages are colon-separated, and the challenge alphabet has no colon or dot."""
    assert re.fullmatch(security.HEALTH_CHALLENGE_PATTERN, "a" * 16)
    for char in ":.,; =+/\n":
        assert not re.fullmatch(security.HEALTH_CHALLENGE_PATTERN, "a" * 16 + char)
    with pytest.raises(ValueError):
        security.health_proof(b"0" * 64, "short")
    with pytest.raises(ValueError):
        security.health_proof(b"0" * 64, "lo_csrf:" + "a" * 16)


# --------------------------------------------------------------------------- over a real socket


def test_a_real_server_proves_its_identity_and_its_access_log_redacts_the_challenge(live_server):
    import httpx

    base, data = live_server["base"], live_server["data"]
    secret = (data / "server_secret").read_text().strip().encode()
    challenge = security.new_health_challenge()
    assert re.fullmatch(security.HEALTH_CHALLENGE_PATTERN, challenge)
    r = httpx.get(f"{base}/api/v1/health", params={"challenge": challenge}, timeout=10)
    assert r.status_code == 200 and r.json()["proof"] == independent_proof(secret, challenge)
    assert httpx.get(f"{base}/api/v1/health", timeout=10).json()["proof"] is None
    log = live_server["log"].read_text()
    assert challenge not in log and "GET /api/v1/health?[redacted]" in log
