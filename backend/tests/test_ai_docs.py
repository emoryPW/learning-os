"""docs/AGENT_API.md must stay true: its JSON examples validate, its endpoints and error codes exist."""

from __future__ import annotations

import json
import re

import pytest
from jsonschema import Draft202012Validator
from test_ai_support import EXAMPLES_DIR, REPO_ROOT

from app import cli
from app.main import ROUTER_MODULES
from app.schemas.ops import OP_NAMES, parse_operations
from app.schemas.proposal import AI_PROMPT, proposal_json_schema

DOC = REPO_ROOT / "docs" / "AGENT_API.md"
BACKEND_APP = REPO_ROOT / "backend" / "app"


@pytest.fixture(scope="module")
def text() -> str:
    return DOC.read_text(encoding="utf-8")


def json_blocks(text: str) -> list:
    blocks = []
    for match in re.finditer(r"```json\n(.*?)\n```", text, flags=re.S):
        blocks.append(json.loads(match.group(1)))
    return blocks


def test_the_prompt_is_embedded_verbatim(text):
    assert AI_PROMPT in text


def test_every_proposal_json_in_the_doc_satisfies_the_schema(text):
    validator = Draft202012Validator(proposal_json_schema())
    proposals = [
        b for b in json_blocks(text) if isinstance(b, dict) and "operations" in b and "schema_version" in b
    ]
    assert len(proposals) >= 3
    for block in proposals:
        errors = list(validator.iter_errors(block))
        assert not errors, [(list(e.path), e.message) for e in errors]


def test_every_single_operation_example_is_a_valid_operation(text):
    ops = [b for b in json_blocks(text) if isinstance(b, dict) and "op" in b]
    assert {b["op"] for b in ops} == set(OP_NAMES)
    for op in ops:
        parse_operations([op], actor="proposal")


def test_the_doc_contains_the_example_files(text):
    embedded = json_blocks(text)
    for name in ("proposal.example.json", "proposal.stable-phase.example.json"):
        example = json.loads((EXAMPLES_DIR / name).read_text(encoding="utf-8"))
        assert example in embedded, f"{name} is not shown verbatim in the doc"


def test_every_ai_endpoint_is_documented(app, text):
    paths = {
        path.replace("{proposal_id}", "{id}")
        for path in app.openapi()["paths"]
        if path.startswith("/api/v1/ai")
    }
    assert len(paths) == 10
    for path in sorted(paths):
        relative = path.removeprefix("/api/v1")
        assert relative in text, f"{relative} is missing from AGENT_API.md"


def test_documented_error_codes_exist_in_the_code(text):
    section = text.split("## 9. 错误码")[1].split("## 10.")[0]
    codes = set()
    for line in section.splitlines():
        if line.startswith("| `"):
            for code in re.findall(r"`([a-z_]+)`", line.split("|")[1]):
                codes.add(code)
    assert {
        "stale_plan_version",
        "token_scope",
        "forbidden_field",
        "proposal_id_conflict",
        "protected_block",
    } <= codes
    source = "\n".join(p.read_text(encoding="utf-8") for p in BACKEND_APP.rglob("*.py"))
    missing = sorted(code for code in codes if f'"{code}"' not in source)
    assert not missing, f"documented but not in the code: {missing}"


def test_error_codes_the_ai_channel_raises_are_documented(text):
    section = text.split("## 9. 错误码")[1].split("## 10.")[0]
    for code in (
        "invalid_json",
        "invalid_proposal",
        "forbidden_field",
        "payload_too_large",
        "proposal_id_conflict",
        "too_many_pending",
        "proposal_not_found",
        "confirmation_required",
        "proposal_rejected",
        "proposal_already_applied",
        "future_plan_version",
        "stale_plan_version",
        "warnings_require_ack",
        "token_scope",
    ):
        assert f"`{code}`" in section, code


def test_cli_commands_and_exit_codes_are_documented(text):
    section = text.split("## 10. 命令行")[1].split("## 11.")[0]
    commands = {
        a
        for action in cli.build_parser()._actions
        if hasattr(action, "choices") and action.choices
        for a in action.choices
    }
    assert {"export-context", "submit-proposal", "schemas", "token", "openapi"} <= commands
    for command in ("export-context", "submit-proposal", "schemas", "token show", "token rotate", "openapi"):
        assert command in section
    for code in range(6):
        assert f"`{code}`" in section
    assert "不能应用" in section


def test_permissions_table_matches_the_real_scopes(text):
    section = text.split("## 2. 权限边界")[1].split("## 3.")[0]
    assert "`POST /ai/proposals/{id}/apply` | **B**" in section
    assert "`403 token_scope`" in section
    assert "`POST /ai/proposals` | P" in section


def test_the_doc_states_the_honest_limits(text):
    assert "不会**让 ChatGPT" in text or "本身**不会**让" in text
    assert "MCP" in text and "没有" in text
    assert "同一个系统用户" in text or "同一系统用户" in text


def test_the_doc_leaks_no_secret(text):
    assert "ROUTER_MODULES" and "ai" in ROUTER_MODULES
    looks_like_a_token = r"(?=[A-Za-z0-9_-]*[A-Z])(?=[A-Za-z0-9_-]*[0-9])(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{40,}"
    assert not re.search(looks_like_a_token, text), "something that looks like a token is in the doc"
    assert "Bearer <token>" in text
