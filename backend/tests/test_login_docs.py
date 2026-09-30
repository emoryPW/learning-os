"""The login-round-2 documentation stays true: ARCHITECTURE.md section 3.5 and AGENT_API.md describe the flags, error
codes, files and MAC domains that the code really has."""

from __future__ import annotations

import re

import pytest
from test_ai_support import REPO_ROOT

from app import cli, security

ARCH = REPO_ROOT / "docs" / "ARCHITECTURE.md"
AGENT = REPO_ROOT / "docs" / "AGENT_API.md"


@pytest.fixture(scope="module")
def arch() -> str:
    return ARCH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def agent() -> str:
    return AGENT.read_text(encoding="utf-8")


def section(text: str, start: str, end: str) -> str:
    return text.split(start, 1)[1].split(end, 1)[0]


def test_architecture_section_35_describes_the_round_two_mechanisms(arch):
    s35 = section(arch, "### 3.5 Security", "## 4. Python module contracts")
    for needle in (
        "single-use",
        "t1.<expires_unix>.<nonce>.<sig>",
        "lo_ticket:v1:",
        "LOGIN_TICKET_LIFETIME_SECONDS",
        "TicketLedger",
        "login_ticket_expired",
        "login_ticket_used",
        "login_throttled",
        "register_failure",
        "session_epoch",
        "session_epoch_missing",
        "?challenge=",
        "lo_health:v1:",
        "exit code 5",
        "Residual risks",
        "LO-RT-1",
        "--permanent",
        "browser history",
        "退出登录",
    ):
        assert needle in s35, needle


def test_architecture_names_every_mac_domain_the_code_registers(arch):
    s35 = section(arch, "### 3.5 Security", "## 4. Python module contracts")
    for domain in security.MAC_DOMAINS:
        assert f"`{domain.decode()}" in s35, domain


def test_architecture_sections_4_and_5_are_not_stale_any_more(arch):
    s4 = section(arch, "## 4. Python module contracts", "## 5. HTTP API")
    s5 = section(arch, "## 5. HTTP API", "## 6. Default weekly template")
    assert "require_session" not in arch and "require_session" not in s4
    assert "require_open" in s4 and "authenticate_login" in s4 and "mint_login_ticket" in s4
    assert "sets CSRF cookie" not in s5
    for row in ("| GET /health | public |", "| GET /session | open |", "| POST /session/login | open |"):
        assert row in s5, row
    assert "| POST /session/logout | B |" in s5
    assert "login_ticket_expired" in s5 and "session_epoch" in arch


def test_architecture_lists_the_epoch_file_next_to_the_other_secrets(arch):
    assert "api_token, login_key, server_secret, session_epoch" in arch


def test_the_agent_doc_documents_the_new_flags_codes_and_exit_code(agent):
    cli_section = section(agent, "## 10. 命令行", "## 11.")
    assert "login-url [--port N] [--verify] [--permanent]" in cli_section
    assert "submit-proposal FILE [--port N]" in cli_section
    assert re.search(r"`5`", cli_section) and "login-url --verify" in cli_section
    errors = section(agent, "## 9. 错误码", "## 10.")
    for code in ("login_ticket_expired", "login_ticket_used", "login_throttled", "invalid_login_key"):
        assert f"`{code}`" in errors, code
    assert "?challenge=" in agent and "lo_health:v1:" in agent
    assert "会让**所有**浏览器的会话一起失效" in agent
    assert "对带 token 的工具来说这一节没有任何变化" in agent


def test_the_parser_really_has_the_documented_flags_and_exit_code():
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if getattr(a, "choices", None) and "login-url" in a.choices)
    login_flags = {o for a in sub.choices["login-url"]._actions for o in a.option_strings}
    assert {"--port", "--verify", "--permanent"} <= login_flags
    submit_flags = {o for a in sub.choices["submit-proposal"]._actions for o in a.option_strings}
    assert "--port" in submit_flags
    assert cli.EXIT_UNVERIFIED == 5 and "5" in parser.epilog


def test_gitignore_covers_every_secret_file_name():
    ignored = {line.strip() for line in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()}
    for name in (
        security.TOKEN_FILENAME,
        security.LOGIN_KEY_FILENAME,
        security.SECRET_FILENAME,
        security.SESSION_EPOCH_FILENAME,
    ):
        assert name in ignored, name
